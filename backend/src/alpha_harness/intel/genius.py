"""Genius level and pyramid targets, live from BRAIN.

BRAIN's Genius page rates a consultant each quarter on three thresholds: signals submitted,
pyramids formulated (three submitted Alphas in one region, delay and dataset category) and
combined out-of-sample performance. This module reads the live figures, says how far each is
from the next level, and ranks the pyramids that are worth researching next, so the planner
spends simulations where a submission would move one of the three numbers.

The level thresholds are community-reported, not published by BRAIN: they are settings, and
the screen says so. Pure functions come first so they can be tested without BRAIN.
"""

import asyncio
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import structlog

from ..brain.platform import PYRAMID_MIN_ALPHAS
from . import templates

if TYPE_CHECKING:
    from ..state import AppState

log = structlog.get_logger(__name__)

LEVELS = ("GOLD", "EXPERT", "MASTER", "GRANDMASTER")
#: signals, pyramids, combined performance. Community-reported; edit in settings.
DEFAULT_THRESHOLDS: dict[str, tuple[float, float, float]] = {
    "EXPERT": (20, 10, 0.5),
    "MASTER": (120, 30, 1.0),
    "GRANDMASTER": (220, 60, 2.0),
}
#: A pyramid one submission from lit is worth more than one that is untouched; a lit one still
#: counts for diversification but is the last place to spend simulations.
PROGRESS_WEIGHT = {0: 1.0, 1: 1.25, 2: 1.6}
LIT_WEIGHT = 0.15
#: Seconds a live BRAIN read may take before the screen shows what it has without it.
READ_TIMEOUT = 12.0


def find(body: Any, *names: str) -> Any:
    """First value stored under any of ``names`` (case-insensitive) at any depth, else None."""
    wanted = {n.lower() for n in names}
    stack = [body]
    while stack:
        item = stack.pop(0)
        if isinstance(item, dict):
            for k, v in item.items():
                if str(k).lower() in wanted and v is not None and not isinstance(v, (dict, list)):
                    return v
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return None


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def progress(
    signals: int,
    pyramids: int,
    performance: float | None,
    thresholds: dict[str, tuple[float, float, float]],
    level: str | None = None,
) -> dict[str, Any]:
    """Where the three numbers stand against every level, and the next level to aim for.

    ``reached`` is what the numbers alone would earn; BRAIN also caps each level's slots and
    ranks on tie-breakers, so the level it reports (``level``) is the one that counts.
    """
    rows = []
    reached = "GOLD"
    for name in LEVELS[1:]:
        t = thresholds.get(name)
        if t is None:
            continue
        s, p, c = t
        met = {
            "signals": signals >= s,
            "pyramids": pyramids >= p,
            "performance": performance is not None and performance >= c,
        }
        if all(met.values()):
            reached = name
        rows.append(
            {
                "level": name,
                "signals": {"need": s, "have": signals, "gap": max(0, s - signals)},
                "pyramids": {"need": p, "have": pyramids, "gap": max(0, p - pyramids)},
                "performance": {
                    "need": c,
                    "have": performance,
                    "gap": None if performance is None else round(max(0.0, c - performance), 3),
                },
                "met": met,
            }
        )
    current = level if level in LEVELS else reached
    nxt = next((r for r in rows if LEVELS.index(r["level"]) > LEVELS.index(current)), None)
    return {"current": current, "reachedByNumbers": reached, "next": nxt, "levels": rows}


def rank_pyramids(
    cells: list[dict[str, Any]],
    waiting: dict[tuple[str, str, int], int],
    need_alphas: int = PYRAMID_MIN_ALPHAS,
) -> list[dict[str, Any]]:
    """Every pyramid you can research, best next target first.

    ``cells`` are the grid's ``{categoryId, region, delay, multiplier, alphaCount, synced}``;
    ``waiting`` counts certified, unsubmitted Alphas of yours per pyramid. A pyramid's action:
    ``lit`` (three or more submitted), ``submit`` (certified Alphas already waiting would light
    it) or ``research`` (more Alphas are still needed).
    """
    out = []
    for c in cells:
        if not c.get("synced") or c.get("multiplier") is None:
            continue
        key = (c["categoryId"], c["region"], int(c["delay"]))
        count = int(c.get("alphaCount") or 0)
        need = max(0, need_alphas - count)
        wait = waiting.get(key, 0)
        short = max(0, need - wait)
        mult = float(c["multiplier"])
        if need == 0:
            action, weight = "lit", mult * LIT_WEIGHT
        else:
            action = "submit" if short == 0 else "research"
            weight = mult * PROGRESS_WEIGHT.get(count, 1.6)
        out.append(
            {
                "categoryId": c["categoryId"],
                "region": c["region"],
                "delay": int(c["delay"]),
                "multiplier": mult,
                "submitted": count,
                "need": need,
                "waiting": wait,
                "short": short,
                "action": action,
                "weight": round(weight, 4),
            }
        )
    out.sort(key=lambda r: (-r["weight"], r["region"], r["categoryId"]))
    return out


def weights_of(ranked: list[dict[str, Any]]) -> dict[tuple[str, str, int], float]:
    """Each pyramid's weight scaled to 0..1 against the best, for blending into a field score."""
    top = max((r["weight"] for r in ranked), default=0.0)
    if top <= 0:
        return {}
    return {(r["categoryId"], r["region"], r["delay"]): r["weight"] / top for r in ranked}


def field_factor(weights: dict[tuple[str, str, int], float], key: tuple[str, str, int]) -> float:
    """How much to scale a field's score: 0.3 for a lit or unknown pyramid up to 1.5."""
    return 0.3 + 1.2 * weights.get(key, 0.0)


# -- live reads ---------------------------------------------------------------


async def ranked(state: AppState) -> list[dict[str, Any]]:
    """The pyramid grid for the current quarter, ranked. Empty when BRAIN cannot be reached."""
    from ..catalog.pyramids import pyramid_grid

    try:
        grid = await asyncio.wait_for(pyramid_grid(state.endpoints, state.catalog), READ_TIMEOUT)
    except Exception as exc:
        log.warning("genius.grid_failed", error=str(exc))
        return []
    return rank_pyramids(grid["cells"], await waiting_by_pyramid(state))


async def waiting_by_pyramid(state: AppState) -> dict[tuple[str, str, int], int]:
    """Certified, unsubmitted Alphas of yours per pyramid they would count toward."""
    ids = await state.certifier.certified_ids()
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    alphas = await state.catalog.query(
        f"SELECT alpha_id, expression, region, delay FROM alpha WHERE alpha_id IN ({marks})",
        list(ids),
    )
    cats = defaultdict(set)
    for r in await state.catalog.query(
        "SELECT DISTINCT field_id, region, delay, category_id FROM data_field "
        "WHERE category_id IS NOT NULL"
    ):
        cats[(r["field_id"], r["region"], int(r["delay"]))].add(r["category_id"])
    out: dict[tuple[str, str, int], int] = defaultdict(int)
    for a in alphas:
        seen = set()
        for f in templates.fields_in(str(a["expression"] or "")):
            for cat in cats.get((f, a["region"], int(a["delay"] or 0)), ()):
                seen.add((cat, a["region"], int(a["delay"])))
        for key in seen:
            out[key] += 1
    return dict(out)


async def live(
    state: AppState, thresholds: dict[str, tuple[float, float, float]]
) -> dict[str, Any]:
    """Level, signals, pyramids and performance as BRAIN reports them now.

    The consultant summary's shape is undocumented, so each figure is searched for by its likely
    names and marked ``derived`` when it was rebuilt from the activity endpoints instead.
    """
    from datetime import UTC, datetime, timedelta

    from ..catalog.pyramids import quarter_start

    body: dict[str, Any] = {}
    try:
        body = await asyncio.wait_for(state.endpoints.consultant_summary(), READ_TIMEOUT)
    except Exception as exc:
        log.warning("genius.summary_failed", error=str(exc))
    today = datetime.now(UTC).date()
    start = quarter_start(today)
    sources: dict[str, str] = {}

    level = find(body, "geniusLevel", "level", "currentLevel", "tier")
    level = str(level).upper().replace(" ", "") if level else None
    level = {"GRANDMASTER": "GRANDMASTER", "GRANDMASTERS": "GRANDMASTER"}.get(level or "", level)
    sources["level"] = "brain" if level in LEVELS else "unavailable"
    if level not in LEVELS:
        level = None

    signals = _num(find(body, "signals", "signalCount", "submittedAlphas", "alphaCount"))
    if signals is None:
        try:
            days = await asyncio.wait_for(state.endpoints.submission_activity(), READ_TIMEOUT)
            signals = float(sum(n for d, n in days if d >= start.isoformat()))
            sources["signals"] = "derived"
        except Exception:
            signals, sources["signals"] = 0.0, "unavailable"
    else:
        sources["signals"] = "brain"

    pyramids = _num(
        find(body, "pyramids", "pyramidCount", "formulatedPyramids", "pyramidsFormulated")
    )
    if pyramids is None:
        try:
            after = (start + timedelta(days=93)).isoformat()
            rows = await asyncio.wait_for(
                state.endpoints.pyramid_alphas(start.isoformat(), after), READ_TIMEOUT
            )
            pyramids = float(
                sum(1 for r in rows if int(r.get("alphaCount") or 0) >= PYRAMID_MIN_ALPHAS)
            )
            sources["pyramids"] = "derived"
        except Exception:
            pyramids, sources["pyramids"] = 0.0, "unavailable"
    else:
        sources["pyramids"] = "brain"

    perf = _num(
        find(body, "combinedAlphaPerformance", "combinedPerformance", "combined", "performance")
    )
    sources["performance"] = "brain" if perf is not None else "unavailable"

    out = progress(int(signals or 0), int(pyramids or 0), perf, thresholds, level)
    return out | {
        "quarter": f"{start.year}-Q{(start.month - 1) // 3 + 1}",
        "signals": int(signals or 0),
        "pyramids": int(pyramids or 0),
        "performance": perf,
        "sources": sources,
        "thresholdsNote": "Level thresholds are community-reported, not published by BRAIN. "
        "Edit them in Intelligence settings when BRAIN announces new ones.",
        "reachable": bool(body),
    }


if __name__ == "__main__":
    t = DEFAULT_THRESHOLDS
    p = progress(25, 12, 0.6, t)
    assert p["reachedByNumbers"] == "EXPERT" and p["current"] == "EXPERT", p
    assert p["next"]["level"] == "MASTER" and p["next"]["signals"]["gap"] == 95
    assert p["next"]["met"] == {"signals": False, "pyramids": False, "performance": False}
    assert progress(5, 1, None, t)["current"] == "GOLD"
    # BRAIN's own level beats the arithmetic: slots and tie-breakers decide it.
    assert progress(250, 70, 2.5, t, "MASTER")["current"] == "MASTER"
    assert progress(250, 70, 2.5, t, "MASTER")["next"]["level"] == "GRANDMASTER"
    assert find({"a": {"Level": "Expert"}}, "level") == "Expert"
    assert find({"a": [{"x": 1}, {"signals": 7}]}, "signals") == 7
    cells = [
        {
            "categoryId": "analyst",
            "region": "USA",
            "delay": 1,
            "multiplier": 1.5,
            "alphaCount": 2,
            "synced": True,
        },
        {
            "categoryId": "news",
            "region": "USA",
            "delay": 1,
            "multiplier": 1.5,
            "alphaCount": 0,
            "synced": True,
        },
        {
            "categoryId": "model",
            "region": "ASI",
            "delay": 1,
            "multiplier": 2.0,
            "alphaCount": 3,
            "synced": True,
        },
        {
            "categoryId": "pv",
            "region": "EUR",
            "delay": 1,
            "multiplier": 3.0,
            "alphaCount": 0,
            "synced": False,
        },
    ]
    r = rank_pyramids(cells, {("analyst", "USA", 1): 1})
    assert [x["categoryId"] for x in r] == ["analyst", "news", "model"], r  # unsynced is dropped
    assert r[0]["action"] == "submit" and r[1]["action"] == "research" and r[2]["action"] == "lit"
    assert r[1]["short"] == 3 and r[0]["short"] == 0
    w = weights_of(r)
    assert w[("analyst", "USA", 1)] == 1.0 and field_factor(w, ("zzz", "USA", 1)) == 0.3
    assert field_factor(w, ("analyst", "USA", 1)) == 1.5
    print("genius: all cases as expected")

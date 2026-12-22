"""Data Intelligence: what the vault, the catalog and the allowance say about where the next
submittable Alpha will come from.

Pure reads: nothing here simulates or calls BRAIN. Each function returns plain data the
planner turns into tasks and the screen shows as insights, so every proposed task can be
traced to the numbers behind it.
"""

import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from ..brain.platform import IGNORED_CHECKS
from ..brain.schemas import QUICK_MODE
from ..vault.yields import FIXABLE_CHECKS, REFUSING, SUBMITTED, checks_of, implausible, verdict
from . import templates

if TYPE_CHECKING:
    from ..state import AppState

#: Quick-mode figures worth a Full simulation: enough that a pass is plausible.
QUICK_MIN_SHARPE = 1.0
QUICK_MIN_FITNESS = 0.7
NEUTRALIZATIONS = ("INDUSTRY", "SUBINDUSTRY", "SECTOR", "MARKET")
_NUM = re.compile(r"(?<![\w.])(\d+)(?![\w.])")
#: Each standard window to its neighbour: a different horizon, never a odd one.
_NEXT_WINDOW = {5: 20, 20: 60, 60: 120, 120: 252, 252: 120}


def settings_of(row: dict[str, Any]) -> dict[str, Any]:
    keys = {
        "region": "region",
        "delay": "delay",
        "universe": "universe",
        "decay": "decay",
        "truncation": "truncation",
        "neutralization": "neutralization",
        "pasteurization": "pasteurization",
        "nanHandling": "nan_handling",
        "maxTrade": "max_trade",
    }
    return {k: row.get(col) for k, col in keys.items() if row.get(col) not in (None, "")}


def key_of(expression: str, settings: dict[str, Any]) -> tuple[Any, ...]:
    return (
        " ".join(str(expression).split()),
        settings.get("region"),
        settings.get("delay"),
        settings.get("universe"),
        settings.get("neutralization"),
        settings.get("decay"),
        settings.get("truncation"),
    )


def shift_windows(expression: str) -> str | None:
    """The expression with each standard window moved to the next one, or ``None`` when it has
    no standard window to move."""
    moved = _NUM.sub(lambda m: str(_NEXT_WINDOW.get(int(m.group(1)), m.group(1))), expression)
    return moved if moved != expression else None


def failing(checks: list[dict[str, Any]]) -> list[str]:
    return [
        str(c.get("name"))
        for c in checks
        if str(c.get("result", "")).upper() in REFUSING
        and str(c.get("name", "")).upper() not in IGNORED_CHECKS
    ]


def recipes_for(row: dict[str, Any], names: list[str]) -> list[tuple[str, dict[str, Any], str]]:
    """``(expression, settings, why)`` for a near miss, one move per failing check.

    Only moves that BRAIN's guidance allows: settings and horizons. No noise terms and no
    random tie-breakers: those lower a correlation check by degrading the signal.
    """
    expr = str(row.get("expression") or "")
    s = settings_of(row)
    decay = int(s.get("decay") or 0)
    out: list[tuple[str, dict[str, Any], str]] = []

    def add(e: str, over: dict[str, Any], why: str) -> None:
        out.append((e, {**s, **over}, why))

    sharpe = row.get("sharpe")
    if isinstance(sharpe, int | float) and sharpe <= -1.0:
        add(f"-({expr})", {}, "Sharpe is negative: the signal has the wrong sign")
        return out
    for n in names:
        if n == "HIGH_TURNOVER":
            add(
                expr,
                {"decay": min(decay * 2 + 2, 30)},
                "turnover too high: smooth it with more decay",
            )
            add(
                expr,
                {"decay": min(decay * 3 + 4, 30)},
                "turnover too high: smooth it harder",
            )
            if "ts_decay_linear" not in expr:
                add(
                    f"ts_decay_linear({expr}, 5)",
                    {},
                    "turnover too high: average the signal over 5 days inside the expression",
                )
        elif n == "LOW_TURNOVER":
            add(expr, {"decay": max(decay // 2, 0)}, "turnover too low: less decay")
        elif n == "LOW_FITNESS":
            add(
                expr, {"decay": min(decay + 4, 30)}, "fitness short: trade less for the same return"
            )
            if row.get("turnover") is not None and row["turnover"] < 0.25:
                add(expr, {"truncation": 0.05}, "fitness short at low turnover: cap positions")
            add(
                expr,
                {"decay": min(decay + 4, 30), "truncation": 0.05},
                "fitness short: trade less and cap positions together",
            )
        elif n == "CONCENTRATED_WEIGHT":
            add(expr, {"truncation": 0.04}, "weight concentrated: lower the truncation")
        elif n == "LOW_SUB_UNIVERSE_SHARPE":
            for z in NEUTRALIZATIONS:
                if z != s.get("neutralization"):
                    add(expr, {"neutralization": z}, f"weak in the sub-universe: neutralize by {z}")
        elif n == "SELF_CORRELATION":
            if (moved := shift_windows(expr)) is not None:
                add(moved, {}, "too close to your own alpha: a different horizon")
            add(
                expr,
                {
                    "neutralization": "SUBINDUSTRY"
                    if s.get("neutralization") != "SUBINDUSTRY"
                    else "SECTOR"
                },
                "too close to your own alpha: a different neutralization",
            )
    seen: set[tuple[Any, ...]] = set()
    unique = []
    for e, st, why in out:
        k = key_of(e, st)
        if k not in seen:
            seen.add(k)
            unique.append((e, st, why))
    return unique


async def known_keys(state: AppState) -> set[tuple[Any, ...]]:
    rows = await state.catalog.query(
        "SELECT expression, region, delay, universe, neutralization, decay, truncation FROM alpha "
        "WHERE expression IS NOT NULL"
    )
    return {
        key_of(
            r["expression"],
            {
                k: r[k]
                for k in ("region", "delay", "universe", "neutralization", "decay", "truncation")
            },
        )
        for r in rows
    }


async def near_misses(state: AppState, limit: int = 40) -> list[dict[str, Any]]:
    """Unsubmitted Full-mode Alphas with one or two fixable failures, each with its repairs."""
    rows = await state.catalog.query(
        f"SELECT * EXCLUDE (brain) FROM alpha a WHERE NOT {SUBMITTED} AND a.checks IS NOT NULL "  # noqa: S608
        "AND coalesce(a.simulation_mode, 'FULL') <> ? ORDER BY a.sharpe DESC NULLS LAST LIMIT 4000",
        [QUICK_MODE],
    )
    known = await known_keys(state)
    out = []
    for r in rows:
        checks = checks_of(r.get("checks"))
        names = failing(checks)
        if not names or len(names) > 2 or any(n not in FIXABLE_CHECKS for n in names):
            if not (
                isinstance(r.get("sharpe"), int | float) and r["sharpe"] <= -1.0 and len(names) <= 3
            ):
                continue
        if implausible(r.get("train_sharpe"), r.get("test_sharpe"), r.get("sharpe")):
            continue
        tries = [t for t in recipes_for(r, names) if key_of(t[0], t[1]) not in known]
        if tries:
            out.append(
                {
                    "alphaId": str(r["alpha_id"]),
                    "sharpe": r.get("sharpe"),
                    "failing": names,
                    "tries": tries,
                }
            )
        if len(out) >= limit:
            break
    return out


async def quick_unverified(state: AppState, limit: int = 60) -> list[dict[str, Any]]:
    """Quick-mode Alphas whose figures look like a pass: BRAIN never checks them, so only a
    Full simulation can make them submittable."""
    rows = await state.catalog.query(
        f"SELECT * EXCLUDE (brain) FROM alpha a WHERE NOT {SUBMITTED} AND a.simulation_mode = ? "  # noqa: S608
        "AND a.sharpe >= ? AND coalesce(a.fitness, 0) >= ? ORDER BY a.sharpe DESC LIMIT ?",
        [QUICK_MODE, QUICK_MIN_SHARPE, QUICK_MIN_FITNESS, limit * 3],
    )
    full = {
        key_of(r["expression"], r)
        for r in await state.catalog.query(
            "SELECT expression, region, delay, universe, neutralization, decay, truncation FROM alpha "
            "WHERE coalesce(simulation_mode, 'FULL') <> ?",
            [QUICK_MODE],
        )
    }
    out = []
    for r in rows:
        if implausible(r.get("train_sharpe"), r.get("test_sharpe"), r.get("sharpe")):
            continue
        s = settings_of(r)
        if key_of(r["expression"], s) in full:
            continue
        out.append(
            {
                "alphaId": str(r["alpha_id"]),
                "expression": r["expression"],
                "settings": s,
                "sharpe": r["sharpe"],
            }
        )
        if len(out) >= limit:
            break
    return out


async def failure_histogram(state: AppState) -> list[dict[str, Any]]:
    rows = await state.catalog.query(
        f"SELECT checks FROM alpha a WHERE NOT {SUBMITTED} AND a.checks IS NOT NULL "  # noqa: S608
        "AND coalesce(a.simulation_mode, 'FULL') <> ?",
        [QUICK_MODE],
    )
    count: Counter[str] = Counter()
    for r in rows:
        count.update(failing(checks_of(r["checks"])))
    return [
        {"check": n, "alphas": c, "fixable": n in FIXABLE_CHECKS} for n, c in count.most_common(12)
    ]


async def setting_effectiveness(state: AppState) -> list[dict[str, Any]]:
    """Per neutralization: how many Full-mode Alphas, and what share nothing refuses with Sharpe >= 1."""
    rows = await state.catalog.query(
        "SELECT neutralization, region, sharpe, checks, simulation_mode FROM alpha "
        "WHERE coalesce(simulation_mode, 'FULL') <> ? AND checks IS NOT NULL AND neutralization IS NOT NULL",
        [QUICK_MODE],
    )
    tally: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        v = verdict(checks_of(r["checks"]), r.get("simulation_mode"))
        t = tally[(r["neutralization"], r["region"])]
        t[0] += 1
        t[1] += int(v in ("submittable", "pending") and (r["sharpe"] or 0) >= 1.0)
    out = [
        {
            "neutralization": z,
            "region": reg,
            "alphas": n,
            "good": g,
            # A little shrinkage: a 1-of-1 is not a 100% setting.
            "rate": round((g + 0.5) / (n + 10), 4),
        }
        for (z, reg), (n, g) in tally.items()
        if n >= 20
    ]
    out.sort(key=lambda x: -x["rate"])
    return out[:12]


def _bucket(decay: Any) -> int:
    d = int(decay or 0)
    return 2 if d <= 2 else 5 if d <= 6 else 10 if d <= 12 else 20


def pick_learned(
    rows: list[dict[str, Any]], defaults: dict[str, Any], *, min_n: int = 20, margin: float = 1.25
) -> dict[str, Any]:
    """From ``rows`` (neutralization, decay, good), the neutralization and decay that have given
    this consultant the most clean Sharpe >= 1 alphas, kept only where there is enough evidence
    (``min_n`` alphas) and the gain over the default is real (``margin`` times its rate)."""
    out: dict[str, Any] = {}
    for key, getter, default in (
        ("neutralization", lambda r: r["neutralization"], defaults.get("neutralization")),
        ("decay", lambda r: _bucket(r["decay"]), _bucket(defaults.get("decay"))),
    ):
        tally: dict[Any, list[int]] = defaultdict(lambda: [0, 0])
        for r in rows:
            v = getter(r)
            if v is None:
                continue
            tally[v][0] += 1
            tally[v][1] += int(r["good"])
        rate = {v: (g + 0.5) / (n + 10) for v, (n, g) in tally.items() if n >= min_n}
        if not rate:
            continue
        best = max(rate, key=lambda v: rate[v])
        if best != default and rate[best] >= margin * rate.get(default, 0.0) + 1e-9:
            out[key] = best
    return out


async def learned_settings(state: AppState) -> dict[str, dict[str, Any]]:
    """Per market, the settings that have worked best for you, to use instead of fixed defaults."""
    rows = await state.catalog.query(
        "SELECT neutralization, decay, region, sharpe, checks, simulation_mode FROM alpha "
        "WHERE coalesce(simulation_mode, 'FULL') <> ? AND checks IS NOT NULL",
        [QUICK_MODE],
    )
    by_region: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        v = verdict(checks_of(r["checks"]), r.get("simulation_mode"))
        by_region[str(r["region"])].append(
            {
                "neutralization": r["neutralization"],
                "decay": r["decay"],
                "good": v in ("submittable", "pending") and (r["sharpe"] or 0) >= 1.0,
            }
        )
    defaults = templates.DEFAULT_SETTINGS
    out = {}
    for region, rs in by_region.items():
        picked = pick_learned(rs, defaults)  # a decay bucket is its representative decay
        if picked:
            out[region] = picked
    return out


async def certification_funnel(state: AppState) -> dict[str, Any]:
    """Where alphas stop on the way to submittable, and the most common reason they are refused."""
    from sqlalchemy import select

    from ..db.models import AlphaCertificate

    async with state.db.session() as session:
        certs = (await session.scalars(select(AlphaCertificate))).all()
    by_status = Counter(c.status for c in certs)
    reasons: Counter[str] = Counter()
    waiting: Counter[str] = Counter()
    for c in certs:
        for r in c.requirements or []:
            if r.get("state") == "fail":
                reasons[str(r.get("label") or r.get("id"))] += 1
        for step in c.steps or []:
            waiting[str(step)] += 1
    n = len(certs)
    return {
        "screened": n,
        "certified": by_status.get("certified", 0),
        "screening": by_status.get("screening", 0),
        "refused": by_status.get("refused", 0),
        "certifyRate": round(by_status.get("certified", 0) / n, 3) if n else None,
        "refusedFor": [{"reason": k, "alphas": v} for k, v in reasons.most_common(8)],
        "waitingOn": [{"step": k, "alphas": v} for k, v in waiting.most_common()],
    }


async def funnel(state: AppState) -> dict[str, Any]:
    rows = await state.catalog.query(
        f"SELECT a.simulation_mode AS mode, count(*) AS n FROM alpha a WHERE NOT {SUBMITTED} GROUP BY 1"  # noqa: S608
    )
    by_mode = {str(r["mode"] or "FULL"): int(r["n"]) for r in rows}
    submitted = (await state.catalog.query(f"SELECT count(*) AS n FROM alpha a WHERE {SUBMITTED}"))[
        0
    ]["n"]
    return {
        "quick": by_mode.get(QUICK_MODE, 0),
        "full": sum(v for k, v in by_mode.items() if k != QUICK_MODE),
        "submitted": int(submitted),
    }


__all__ = [
    "certification_funnel",
    "failure_histogram",
    "learned_settings",
    "funnel",
    "near_misses",
    "quick_unverified",
    "recipes_for",
    "setting_effectiveness",
    "shift_windows",
    "templates",
]

if __name__ == "__main__":
    assert shift_windows("rank(ts_delta(close, 20))") == "rank(ts_delta(close, 60))"
    assert shift_windows("rank(close)") is None
    row = {
        "expression": "rank(ts_mean(x, 20))",
        "decay": 4,
        "region": "USA",
        "delay": 1,
        "universe": "TOP3000",
        "neutralization": "INDUSTRY",
        "truncation": 0.08,
        "sharpe": 1.5,
        "turnover": 0.8,
    }
    r = recipes_for(row, ["HIGH_TURNOVER"])
    assert r[0][1]["decay"] == 10, r
    assert {x[1].get("neutralization") for x in recipes_for(row, ["LOW_SUB_UNIVERSE_SHARPE"])} == {
        "SUBINDUSTRY",
        "SECTOR",
        "MARKET",
    }
    sc = recipes_for(row, ["SELF_CORRELATION"])
    ht = recipes_for(row, ["HIGH_TURNOVER"])
    assert [x[1]["decay"] for x in ht[:2]] == [10, 16] and ht[2][0].startswith("ts_decay_linear("), ht
    assert sc[0][0] == "rank(ts_mean(x, 60))" and "noise" not in sc[0][2].lower()
    flip = recipes_for({**row, "sharpe": -1.6}, [])
    assert flip == [
        (
            "-(rank(ts_mean(x, 20)))",
            settings_of(row),
            "Sharpe is negative: the signal has the wrong sign",
        )
    ]
    assert failing(
        [
            {"name": "LOW_SHARPE", "result": "FAIL"},
            {"name": "SELF_CORRELATION", "result": "PENDING"},
        ]
    ) == ["LOW_SHARPE"]
    rows = [{"neutralization": "INDUSTRY", "decay": 4, "good": i < 2} for i in range(30)] + [
        {"neutralization": "SECTOR", "decay": 4, "good": i < 12} for i in range(30)
    ]
    got = pick_learned(rows, {"neutralization": "INDUSTRY", "decay": 4})
    assert got == {"neutralization": "SECTOR"}, got
    assert pick_learned(rows[:10], {"neutralization": "INDUSTRY", "decay": 4}) == {}  # too little evidence
    print("analysis: all cases as expected")

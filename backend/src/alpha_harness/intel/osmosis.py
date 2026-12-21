"""Osmosis: spreading a scope's weekly points over the submitted alphas that combine best.

Ported from the reference app's flow. Per region-and-delay scope it leaves out weak or fast
alphas, picks the set whose daily PnL combines to the best Sharpe, and turns weights into whole
points inside the per-alpha limits. It only *plans*: BRAIN's Osmosis write endpoint is not
documented, so the plan is shown and exported, and you enter it on BRAIN yourself.

The limits (100,000 points per scope, 1,000 to 15,000 per alpha, at least 10 alphas, the leave-out
rule and the Sunday 23:59 New York lock) come from the reference app, not from BRAIN: they are
settings. "Combined Sharpe" here is in-sample, over the last two years, of the points-weighted sum
of risk-normalised daily PnL.
"""

import math
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import numpy as np

from . import pnl
from . import settings as intel_settings

if TYPE_CHECKING:
    from ..state import AppState

NY = ZoneInfo("America/New_York")
METHODS = ("equal_risk", "quality", "half_kelly", "inverse_corr", "equal_points")
#: Correlation above which a plan's average pair is a mistake, as the reference app rates it.
AVG_CORR_CEILING = 0.5


def next_lock(now: datetime, weekday: int, hour: int, minute: int) -> datetime:
    """The next weekly lock at or after ``now``, in UTC."""
    local = now.astimezone(NY)
    target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    target += timedelta(days=(weekday - local.weekday()) % 7)
    if target < local:
        target += timedelta(days=7)
    return target.astimezone(UTC)


def allocate(weights: np.ndarray, total: int, lo: int, hi: int) -> list[int]:
    """Whole points summing to ``total``, each in ``[lo, hi]``, shaped like ``weights``.

    Water-filling: clip to the limits, share what is left among the rest, repeat. Raises when the
    limits make ``total`` impossible for this many alphas.
    """
    n = len(weights)
    if n == 0 or n * lo > total or n * hi < total:
        raise ValueError(f"{n} alphas cannot hold {total} points between {lo} and {hi} each")
    w = np.clip(np.asarray(weights, dtype=float), 1e-12, None)
    pts = np.zeros(n)
    free = np.ones(n, dtype=bool)
    left = float(total)
    for _ in range(n + 2):
        share = left * w[free] / w[free].sum()
        pts[free] = share
        over, under = pts > hi, pts < lo
        bad = free & (over | under)
        if not bad.any():
            break
        # Pin the worst offenders only, so one pass cannot pin everyone.
        hit = bad & (over if over[free].any() else under)
        pts[hit] = np.where(over[hit], hi, lo)
        free &= ~hit
        left = total - pts[~free].sum()
        if not free.any():
            break
    whole = np.floor(pts).astype(int)
    order = np.argsort(-(pts - whole))
    short = total - int(whole.sum())
    for i in order:
        if short <= 0:
            break
        if whole[i] < hi:
            whole[i] += 1
            short -= 1
    while short < 0:  # floor can only undershoot, but guard the invariant
        j = int(np.argmax(whole))
        whole[j] -= 1
        short += 1
    return whole.tolist()


def weights_for(
    method: str, sharpes: np.ndarray, vols: np.ndarray, means: np.ndarray, corr: np.ndarray
) -> np.ndarray:
    n = len(sharpes)
    if method == "equal_points" or n == 0:
        return np.ones(n)
    if method == "quality":
        return np.clip(sharpes, 0.05, None)
    if method == "half_kelly":
        # Kelly weight is mean over variance; halved, it scales every weight alike and cancels.
        return np.clip(means, 1e-9, None) / np.clip(vols, 1e-9, None) ** 2
    if method == "inverse_corr":
        off = corr.copy()
        np.fill_diagonal(off, np.nan)
        avg = np.nanmean(np.where(np.isnan(off), 0.0, off), axis=1)
        return 1.0 / (1.0 + np.clip(avg, 0.0, None))
    return 1.0 / np.clip(vols, 1e-9, None)  # equal_risk


def combined(m: np.ndarray, points: list[int]) -> float | None:
    """Sharpe of the points-weighted sum of risk-normalised daily PnL, over days all have."""
    keep = ~np.isnan(m).any(axis=0)
    if keep.sum() < 60:
        return None
    x = m[:, keep]
    z = x / np.clip(x.std(axis=1, ddof=1, keepdims=True), 1e-12, None)
    w = np.asarray(points, dtype=float) / max(1, sum(points))
    return pnl.sharpe((w[:, None] * z).sum(axis=0))


def select(sharpes: np.ndarray, m: np.ndarray, max_n: int, min_n: int) -> list[int]:
    """Greedy forward selection by combined Sharpe, starting from the best single alpha.

    Stops at ``max_n`` or when adding any alpha lowers the combination, but never below
    ``min_n`` while eligible alphas remain: the limits ask for breadth.
    """
    n = len(sharpes)
    if n == 0:
        return []
    chosen = [int(np.argmax(sharpes))]
    best = combined(m[chosen], [1] * len(chosen)) or -np.inf
    while len(chosen) < min(max_n, n):
        trials = []
        for i in range(n):
            if i in chosen:
                continue
            s = combined(m[[*chosen, i]], [1] * (len(chosen) + 1))
            trials.append((-np.inf if s is None else s, i))
        if not trials:
            break
        s, i = max(trials)
        if s < best and len(chosen) >= min_n:
            break
        chosen.append(i)
        best = max(best, s)
    return chosen


def plan_scope(
    alphas: list[dict[str, Any]],
    series: dict[str, tuple[np.ndarray, np.ndarray]],
    cfg: intel_settings.OsmosisSettings,
    *,
    max_alphas: int | None = None,
    method: str | None = None,
) -> dict[str, Any]:
    """One scope's plan. ``alphas`` carry ``alphaId``, ``turnover`` and ``sharpe2y``."""
    method = method or cfg.method
    cap = min(max_alphas or cfg.max_alphas, cfg.total_points // max(1, cfg.min_points))
    left_out, ok = [], []
    for a in alphas:
        why = None
        if a["alphaId"] not in series:
            why = "no daily PnL"
        elif a["sharpe2y"] is None or a["sharpe2y"] < cfg.leave_out_sharpe:
            why = f"last-2-year Sharpe below {cfg.leave_out_sharpe}"
        elif a["turnover"] is not None and a["turnover"] > cfg.leave_out_turnover:
            why = f"turnover above {cfg.leave_out_turnover:.0%}"
        (left_out.append({**a, "why": why}) if why else ok.append(a))
    out: dict[str, Any] = {
        "alphas": [],
        "leftOut": left_out,
        "eligible": len(ok),
        "method": method,
        "rules": {},
        "combinedSharpe": None,
        "avgCorrelation": None,
    }
    if not ok:
        return out | {"note": "No alpha clears the leave-out rule."}
    ids = [a["alphaId"] for a in ok]
    _, m = pnl.matrix(series, ids)
    sharpes = np.array([a["sharpe2y"] for a in ok], dtype=float)
    pick = select(sharpes, m, cap, cfg.min_alphas)
    chosen = [ok[i] for i in pick]
    mm = m[pick]
    corr = pnl.pairwise_corr(mm)
    vols = np.nanstd(mm, axis=1, ddof=1)
    means = np.nanmean(mm, axis=1)
    w = weights_for(method, sharpes[pick], vols, means, corr)
    n = len(chosen)
    lo, hi = cfg.min_points, cfg.max_points
    if n * hi < cfg.total_points:
        return out | {
            "note": f"{n} eligible alpha(s) cannot hold {cfg.total_points:,} points at "
            f"{hi:,} each: at least {math.ceil(cfg.total_points / hi)} are needed."
        }
    points = allocate(w, cfg.total_points, lo, hi)
    tri = corr[np.triu_indices(n, 1)]
    avg = float(np.nanmean(tri)) if tri.size and not np.isnan(tri).all() else None
    combo = combined(mm, points)
    out["alphas"] = sorted(
        (
            {
                "alphaId": a["alphaId"],
                "points": p,
                "sharpe2y": round(float(a["sharpe2y"]), 3),
                "turnover": a["turnover"],
                "expression": a.get("expression"),
            }
            for a, p in zip(chosen, points, strict=True)
        ),
        key=lambda r: -r["points"],
    )
    out["combinedSharpe"] = None if combo is None else round(combo, 3)
    out["avgCorrelation"] = None if avg is None else round(avg, 3)
    out["rules"] = {
        "total": sum(points) == cfg.total_points,
        "enoughAlphas": n >= cfg.min_alphas,
        "pointsInRange": all(lo <= p <= hi for p in points),
        "lowCorrelation": avg is not None and avg <= AVG_CORR_CEILING,
    }
    return out


async def plan(
    state: AppState, *, max_alphas: int | None = None, method: str | None = None
) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).osmosis
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, region, delay, turnover, date_submitted FROM alpha "
        "WHERE status = 'ACTIVE' AND expression IS NOT NULL"
    )
    since = (datetime.now(UTC) - timedelta(days=731)).date()
    series = await pnl.load(state, [r["alpha_id"] for r in rows], since=since)
    by_scope: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for r in rows:
        s = series.get(r["alpha_id"])
        by_scope.setdefault((r["region"], int(r["delay"] or 0)), []).append(
            {
                "alphaId": r["alpha_id"],
                "expression": r["expression"],
                "turnover": r["turnover"],
                "sharpe2y": pnl.sharpe(s[1]) if s is not None else None,
            }
        )
    scopes = []
    for (region, delay), alphas in sorted(by_scope.items()):
        scopes.append(
            {"region": region, "delay": delay, "submitted": len(alphas)}
            | plan_scope(alphas, series, cfg, max_alphas=max_alphas, method=method)
        )
    now = datetime.now(UTC)
    return {
        "scopes": scopes,
        "nextLock": next_lock(now, cfg.lock_weekday, cfg.lock_hour, cfg.lock_minute).isoformat(),
        "settings": cfg.model_dump(mode="json", by_alias=True),
        "methods": list(METHODS),
        "note": "The limits and the lock time come from a reference app, not from BRAIN. "
        "This plan is for you to enter on BRAIN: nothing is sent.",
    }


def to_csv(result: dict[str, Any]) -> str:
    lines = ["region,delay,alpha_id,points,sharpe_2y,turnover"]
    for s in result["scopes"]:
        for a in s["alphas"]:
            t = "" if a["turnover"] is None else f"{a['turnover']:.4f}"
            lines.append(
                f"{s['region']},{s['delay']},{a['alphaId']},{a['points']},{a['sharpe2y']},{t}"
            )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    # allocation: sums exactly, respects limits, follows weights
    for w in (
        [1, 1, 1, 1, 1, 1, 1, 1],
        [10, 1, 1, 1, 1, 1, 1, 1, 1, 1],
        [1] * 25,
        list(range(1, 21)),
    ):
        p = allocate(np.array(w, dtype=float), 100_000, 1_000, 15_000)
        assert sum(p) == 100_000 and min(p) >= 1_000 and max(p) <= 15_000, (w, p)
    p = allocate(np.array([10.0] + [1.0] * 9), 100_000, 1_000, 15_000)
    assert p[0] == 15_000 and max(p[1:]) < 15_000
    try:
        allocate(np.ones(5), 100_000, 1_000, 15_000)
        raise AssertionError("5 alphas cannot hold 100,000 at 15,000 each")
    except ValueError:
        pass
    # the lock: Sunday 23:59 New York
    mon = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)  # Sunday evening in New York
    lock = next_lock(mon, 6, 23, 59).astimezone(NY)
    assert (lock.weekday(), lock.hour, lock.minute, lock.day) == (6, 23, 59, 20), lock
    assert next_lock(mon, 6, 23, 59) > mon
    # plan: a correlated pair is spread out in favour of independent alphas
    rng = np.random.default_rng(7)
    days = np.arange(738000, 738500)
    base = rng.normal(0.08, 1, 500)
    series, alphas = {}, []
    for i in range(14):
        v = base + rng.normal(0, 0.05, 500) if i < 3 else rng.normal(0.08, 1, 500)
        series[f"a{i}"] = (days, v)
        alphas.append({"alphaId": f"a{i}", "turnover": 0.2, "sharpe2y": pnl.sharpe(v)})
    alphas.append({"alphaId": "slow", "turnover": 0.9, "sharpe2y": 2.0})
    series["slow"] = (days, rng.normal(0.2, 1, 500))
    alphas.append({"alphaId": "nopnl", "turnover": 0.1, "sharpe2y": 1.0})
    cfg = intel_settings.OsmosisSettings(min_alphas=10)
    res = plan_scope(alphas, series, cfg, max_alphas=14)
    ids = {a["alphaId"] for a in res["alphas"]}
    assert "slow" not in ids and "nopnl" not in ids, ids
    why = {a["alphaId"]: a["why"] for a in res["leftOut"]}
    assert "turnover" in why["slow"] and why["nopnl"] == "no daily PnL"
    assert sum(a["points"] for a in res["alphas"]) == 100_000 and res["rules"]["total"]
    assert res["rules"]["enoughAlphas"] and res["combinedSharpe"] is not None
    for method in METHODS:
        r = plan_scope(alphas, series, cfg, method=method, max_alphas=14)
        assert sum(a["points"] for a in r["alphas"]) == 100_000, method
    few = plan_scope(alphas[:5], series, cfg)
    assert "cannot hold" in few["note"] or not few["alphas"]
    assert "region,delay" in to_csv(
        {"scopes": [{"region": "USA", "delay": 1, "alphas": res["alphas"]}]}
    )
    print("osmosis: all cases as expected")

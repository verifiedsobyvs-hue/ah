"""Daily profit-and-loss series as arrays, and the few statistics every tool here shares.

Pure numpy functions first (testable without a vault), then the loader that reads them from
the catalog. A series is ``(ordinal day numbers, pnl)``; matrices align alphas on a union of
days with NaN where one has none.
"""

from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from ..state import AppState

DAYS = 252.0


def sharpe(x: np.ndarray) -> float | None:
    x = x[~np.isnan(x)]
    if len(x) < 20:
        return None
    sd = float(x.std(ddof=1))
    return None if sd == 0 else float(x.mean() / sd * np.sqrt(DAYS))


def yearly_sharpe(days: np.ndarray, x: np.ndarray) -> dict[int, float]:
    years = np.array([date.fromordinal(int(d)).year for d in days])
    out: dict[int, float] = {}
    for y in sorted(set(years.tolist())):
        s = sharpe(x[years == y])
        if s is not None:
            out[int(y)] = round(s, 3)
    return out


def matrix(
    series: dict[str, tuple[np.ndarray, np.ndarray]], ids: list[str]
) -> tuple[np.ndarray, np.ndarray]:
    """``(days, M)`` with one row per id, NaN where an alpha has no value that day."""
    have = [i for i in ids if i in series and len(series[i][0])]
    days = (
        np.unique(np.concatenate([series[i][0] for i in have])) if have else np.array([], dtype=int)
    )
    m = np.full((len(ids), len(days)), np.nan)
    for r, i in enumerate(ids):
        if i in series and len(series[i][0]):
            m[r, np.searchsorted(days, series[i][0])] = series[i][1]
    return days, m


def pairwise_corr(m: np.ndarray, min_overlap: int = 60) -> np.ndarray:
    """Correlation of every pair of rows over the days both have; NaN under ``min_overlap``."""
    valid = (~np.isnan(m)).astype(float)
    x = np.nan_to_num(m)
    n = valid @ valid.T
    sx = x @ valid.T
    sxx = (x * x) @ valid.T
    sxy = x @ x.T
    with np.errstate(divide="ignore", invalid="ignore"):
        cov = n * sxy - sx * sx.T
        var = (n * sxx - sx * sx) * (n * sxx.T - sx.T * sx.T)
        c = cov / np.sqrt(var)
    c[n < min_overlap] = np.nan
    np.fill_diagonal(c, 1.0)
    return c


async def load(
    state: AppState, ids: list[str], *, since: date | None = None
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    sql = f"SELECT alpha_id, date, pnl FROM alpha_pnl WHERE alpha_id IN ({marks})"
    args: list[Any] = list(ids)
    if since:
        sql += " AND date >= ?"
        args.append(since)
    rows = await state.catalog.query(sql + " ORDER BY alpha_id, date", args)
    grouped: dict[str, tuple[list[int], list[float]]] = {}
    for r in rows:
        if r["pnl"] is None:
            continue
        d, v = grouped.setdefault(r["alpha_id"], ([], []))
        d.append(r["date"].toordinal())
        v.append(float(r["pnl"]))
    return {k: (np.array(d), np.array(v)) for k, (d, v) in grouped.items()}


if __name__ == "__main__":
    rng = np.random.default_rng(1)
    a = rng.normal(0.1, 1, 500)
    b = a + rng.normal(0, 0.1, 500)
    c = rng.normal(0, 1, 500)
    days = np.arange(738000, 738500)
    series = {"a": (days, a), "b": (days, b), "c": (days[100:], c[100:])}
    d, m = matrix(series, ["a", "b", "c", "z"])
    assert m.shape == (4, 500) and np.isnan(m[2, :100]).all() and np.isnan(m[3]).all()
    cc = pairwise_corr(m)
    assert cc[0, 1] > 0.98 and abs(cc[0, 2]) < 0.2 and np.isnan(cc[0, 3]) and cc[0, 0] == 1.0
    s = sharpe(a)
    assert s is not None and s > 0 and sharpe(np.ones(50)) is None and sharpe(a[:5]) is None
    ys = yearly_sharpe(days, a)
    assert 1 <= len(ys) <= 3 and all(2015 < y < 2030 for y in ys)
    print("pnl: all cases as expected")

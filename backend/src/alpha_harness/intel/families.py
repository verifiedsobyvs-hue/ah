"""Alpha families: groups of near-duplicates, and a warning before a duplicate is simulated.

Two alphas are the same family when they share an *idea*: the same expression once window
lengths and spacing are ignored, or the same fields and operators in a different order, or (when
both have PnL) daily PnL that correlates at 0.9 or more. Simulations spent on a family you have
already covered mostly return the correlation BRAIN refuses, so the planner checks before it
proposes, and the Lab-style check below can be asked for any list of expressions.
"""

import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import numpy as np

from . import pnl, templates
from .aqp import operators_in

if TYPE_CHECKING:
    from ..state import AppState

_NUM = re.compile(r"(?<![A-Za-z_])-?\d+(\.\d+)?")
PNL_SAME = 0.9


def idea_key(expression: str) -> str:
    """The expression with spacing and every number removed: windows and constants do not make
    a new idea."""
    return _NUM.sub("#", re.sub(r"\s+", "", expression.lower()))


def _shape(expression: str) -> tuple[frozenset[str], frozenset[str]]:
    return frozenset(templates.fields_in(expression)), frozenset(operators_in(expression))


class _Find:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)


def group(
    alphas: list[dict[str, Any]], corr: np.ndarray | None = None, ids: list[str] | None = None
) -> list[list[int]]:
    """Indexes of ``alphas`` grouped into families (singletons included).

    ``alphas`` carry ``expression``, ``region`` and ``delay``: only alphas in the same market are
    ever joined. ``corr`` is a pairwise PnL correlation over ``ids`` when available.
    """
    uf = _Find(len(alphas))
    by_key: dict[tuple[Any, ...], int] = {}
    by_shape: dict[tuple[Any, ...], int] = {}
    for i, a in enumerate(alphas):
        scope = (a["region"], a["delay"])
        e = a["expression"] or ""
        for table, key in (
            (by_key, (*scope, idea_key(e))),
            (by_shape, (*scope, *_shape(e))),
        ):
            if not e:
                continue
            if key in table:
                uf.union(i, table[key])
            else:
                table[key] = i
    if corr is not None and ids is not None:
        pos = {a["alphaId"]: i for i, a in enumerate(alphas)}
        for x, ix in enumerate(ids):
            for y in range(x + 1, len(ids)):
                c = corr[x, y]
                if not np.isnan(c) and c >= PNL_SAME:
                    i, j = pos[ix], pos[ids[y]]
                    if (alphas[i]["region"], alphas[i]["delay"]) == (
                        alphas[j]["region"],
                        alphas[j]["delay"],
                    ):
                        uf.union(i, j)
    out: dict[int, list[int]] = defaultdict(list)
    for i in range(len(alphas)):
        out[uf.find(i)].append(i)
    return list(out.values())


def check(
    items: list[dict[str, Any]], existing: list[dict[str, Any]], cap: int
) -> list[dict[str, Any]]:
    """For each ``{expression, region, delay}``, what the family it would join already holds.

    ``action`` is ``covered`` (a submitted or certified member exists), ``crowded`` (``cap``
    or more variants are already simulated) or ``ok``. ``cap`` of 0 never says crowded.
    """
    keys: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    shapes: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for a in existing:
        e = a["expression"] or ""
        keys[(a["region"], a["delay"], idea_key(e))].append(a)
        shapes[(a["region"], a["delay"], *_shape(e))].append(a)
    out = []
    for it in items:
        e = it["expression"]
        same = keys.get((it["region"], it["delay"], idea_key(e)), [])
        shaped = shapes.get((it["region"], it["delay"], *_shape(e)), [])
        members = {m["alphaId"]: m for m in [*same, *shaped]}.values()
        landed = [m for m in members if m.get("submitted") or m.get("certified")]
        action = "covered" if landed else "crowded" if cap and len(members) >= cap else "ok"
        out.append(
            {
                "expression": e,
                "action": action,
                "members": len(members),
                "landed": len(landed),
                "examples": [m["alphaId"] for m in list(members)[:3]],
            }
        )
    return out


async def existing(state: AppState) -> list[dict[str, Any]]:
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, region, delay, sharpe, status FROM alpha "
        "WHERE expression IS NOT NULL"
    )
    cert = await state.certifier.certified_ids()
    return [
        {
            "alphaId": r["alpha_id"],
            "expression": r["expression"],
            "region": r["region"],
            "delay": r["delay"],
            "sharpe": r["sharpe"],
            "submitted": bool(r["status"] and r["status"] != "UNSUBMITTED"),
            "certified": r["alpha_id"] in cert,
        }
        for r in rows
    ]


async def families(
    state: AppState, min_size: int = 2, with_pnl: bool = True
) -> list[dict[str, Any]]:
    alphas = await existing(state)
    corr, ids = None, None
    if with_pnl and alphas:
        ids = [a["alphaId"] for a in alphas][:600]
        series = await pnl.load(state, ids)
        have = [i for i in ids if i in series]
        if len(have) > 1:
            _, m = pnl.matrix(series, have)
            corr, ids = pnl.pairwise_corr(m), have
    out = []
    for idx in group(alphas, corr, ids):
        if len(idx) < min_size:
            continue
        ms = sorted((alphas[i] for i in idx), key=lambda a: -(a["sharpe"] or -9))
        out.append(
            {
                "size": len(ms),
                "region": ms[0]["region"],
                "delay": ms[0]["delay"],
                "best": ms[0],
                "submitted": sum(1 for a in ms if a["submitted"]),
                "certified": sum(1 for a in ms if a["certified"]),
                "members": [
                    {"alphaId": a["alphaId"], "expression": a["expression"], "sharpe": a["sharpe"]}
                    for a in ms[:8]
                ],
            }
        )
    out.sort(key=lambda f: (-f["size"], f["region"]))
    return out


if __name__ == "__main__":
    assert idea_key("rank(ts_delta( close , 20))") == idea_key("rank(ts_delta(close,5))")
    assert idea_key("rank(ts_delta(close, 5))") != idea_key("rank(ts_delta(open, 5))")
    mk = lambda i, e, r="USA", d=1: {"alphaId": i, "expression": e, "region": r, "delay": d}  # noqa: E731
    al = [
        mk("a", "rank(ts_delta(f1, 5))"),
        mk("b", "rank(ts_delta(f1, 60))"),  # same idea, other window
        mk("c", "ts_delta(rank(f1), 5)"),  # same fields and operators, reordered
        mk("d", "rank(ts_delta(f2, 5))"),  # other field
        mk("e", "rank(ts_delta(f1, 5))", "EUR"),  # same text, other market: never joined
    ]
    fams = sorted(sorted(g) for g in group(al))
    assert fams == [[0, 1, 2], [3], [4]], fams
    # PnL joins what text cannot
    corr = np.array(
        [
            [1, 0.2, 0.2, 0.95, 0],
            [0.2, 1, 0.2, 0.2, 0],
            [0.2, 0.2, 1, 0.2, 0],
            [0.95, 0.2, 0.2, 1, 0],
            [0, 0, 0, 0, 1],
        ]
    )
    assert sorted(sorted(g) for g in group(al, corr, ["a", "b", "c", "d", "e"])) == [
        [0, 1, 2, 3],
        [4],
    ]
    ex = [{**x, "submitted": x["alphaId"] == "a", "certified": False} for x in al]
    r = check([{"expression": "rank(ts_delta(f1, 120))", "region": "USA", "delay": 1}], ex, 4)
    assert r[0]["action"] == "covered" and r[0]["members"] == 3
    r = check([{"expression": "rank(ts_delta(f2, 20))", "region": "USA", "delay": 1}], ex, 1)
    assert r[0]["action"] == "crowded"
    assert (
        check([{"expression": "rank(ts_delta(f2, 20))", "region": "USA", "delay": 1}], ex, 0)[0][
            "action"
        ]
        == "ok"
    )
    assert (
        check([{"expression": "rank(f9)", "region": "USA", "delay": 1}], ex, 4)[0]["action"] == "ok"
    )
    print("families: all cases as expected")

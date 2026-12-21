"""Backtest of the planner: what each kind of task, and each template shape, actually returned.

The planner starts from rough priors for how many simulations end certified and blends them with
the tasks you have run. This reports the observed rates next to the priors, says where the record
is too short to judge, and can adopt your own rates as the priors so the ranking stops leaning on
guesses. "Certified" counts alphas whose certificate is certified now: a rate is only as fresh as
the screening behind it.
"""

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ..db.models import IntelTask
from . import kv

if TYPE_CHECKING:
    from ..state import AppState

PRIORS_KEY = "intel:priors"
#: Simulations a kind needs before its observed rate can replace the prior.
MIN_SIMS = 300
#: A rate this many times the prior either way is worth saying so.
BIG = 2.0


def shape_of(why: str) -> str:
    """``field / shape`` and ``classic / name`` read as their last part."""
    return (why or "").rsplit(" / ", 1)[-1].strip() or "unknown"


def verdict(sims: int, certified: int, prior: float) -> str:
    if sims < MIN_SIMS:
        return f"too early ({sims} of {MIN_SIMS} simulations)"
    rate = certified / sims
    if prior > 0 and rate >= BIG * prior:
        return "beating its prior"
    if prior > 0 and rate <= prior / BIG:
        return "below its prior"
    return "about as expected"


def summarize(
    tasks: list[dict[str, Any]],
    priors: dict[str, float],
    certified_exprs: set[str],
) -> dict[str, Any]:
    """``tasks`` are done tasks as ``{kind, simulated, certified, items: [{e, why}]}``."""
    kinds: dict[str, dict[str, Any]] = {}
    shapes: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for t in tasks:
        k = kinds.setdefault(t["kind"], {"tasks": 0, "simulated": 0, "certified": 0, "dry": 0})
        k["tasks"] += 1
        k["simulated"] += int(t["simulated"] or 0)
        got = int(t["certified"] or 0)
        k["certified"] += got
        k["dry"] = 0 if got else k["dry"] + 1
        for it in t["items"]:
            s = shapes[shape_of(it.get("why", ""))]
            s[0] += 1
            s[1] += 1 if it["e"] in certified_exprs else 0
    rows = []
    for kind, k in kinds.items():
        prior = priors.get(kind, 0.0)
        sims = k["simulated"]
        rows.append(
            {
                "kind": kind,
                **k,
                "per1000": round(1000 * k["certified"] / sims, 2) if sims else None,
                "observed": round(k["certified"] / sims, 4) if sims else None,
                "prior": prior,
                "verdict": verdict(sims, k["certified"], prior),
            }
        )
    rows.sort(key=lambda r: -(r["per1000"] or 0))
    by_shape = [
        {"shape": name, "simulated": n, "certified": c, "per1000": round(1000 * c / n, 2)}
        for name, (n, c) in shapes.items()
        if n >= 5
    ]
    by_shape.sort(key=lambda r: (-r["per1000"], -r["simulated"]))
    adopt = {
        r["kind"]: max(0.001, r["observed"])
        for r in rows
        if r["simulated"] >= MIN_SIMS and r["observed"] is not None
    }
    return {"kinds": rows, "shapes": by_shape, "adoptable": adopt}


async def report(state: AppState) -> dict[str, Any]:
    from .planner import KINDS

    async with state.db.session() as session:
        done = (await session.scalars(select(IntelTask).where(IntelTask.state == "done"))).all()
    tasks = [
        {
            "kind": t.kind,
            "simulated": (t.result or {}).get("simulated") or 0,
            "certified": (t.result or {}).get("certified") or 0,
            "items": (t.params or {}).get("items", []),
        }
        for t in done
        if KINDS.get(t.kind, (None, 0, False))[2]  # only kinds that spend simulations
    ]
    exprs = {i["e"] for t in tasks for i in t["items"]}
    certified: set[str] = set()
    if exprs:
        ids = await state.certifier.certified_ids()
        marks = ", ".join("?" for _ in exprs)
        rows = await state.catalog.query(
            f"SELECT alpha_id, expression FROM alpha WHERE expression IN ({marks})", list(exprs)
        )
        certified = {r["expression"] for r in rows if r["alpha_id"] in ids}
    adopted = await kv.get(state.db, PRIORS_KEY, {})
    priors = {k: adopted.get(k, v[1]) for k, v in KINDS.items()}
    out = summarize(tasks, priors, certified)
    out["adopted"] = adopted
    out["minSims"] = MIN_SIMS
    out["note"] = (
        "Rates are certified alphas per simulation. A certified count only grows as alphas are "
        "screened, so a recent task can look worse than it is."
    )
    return out


async def adopt(state: AppState) -> dict[str, float]:
    """Save the observed rate of every kind with enough simulations as its prior."""
    rep = await report(state)
    chosen = {k: round(v, 5) for k, v in rep["adoptable"].items()}
    if not chosen:
        raise ValueError(f"No kind has {MIN_SIMS} simulations of record yet.")
    await kv.put(state.db, PRIORS_KEY, {**rep["adopted"], **chosen})
    return chosen


async def reset(state: AppState) -> None:
    await kv.put(state.db, PRIORS_KEY, {})


if __name__ == "__main__":
    assert (
        shape_of("fnd_x / level") == "level"
        and shape_of("pyramid news / f9 / peer") == "peer"
        and shape_of("") == "unknown"
    )
    assert verdict(100, 5, 0.01).startswith("too early")
    assert verdict(1000, 30, 0.01) == "beating its prior"
    assert verdict(1000, 2, 0.02) == "below its prior"
    assert verdict(1000, 12, 0.01) == "about as expected"
    items = lambda n, shape: [{"e": f"{shape}{i}", "why": f"f / {shape}"} for i in range(n)]  # noqa: E731
    tasks = [
        {"kind": "explore_fields", "simulated": 200, "certified": 0, "items": items(200, "level")},
        {"kind": "explore_fields", "simulated": 200, "certified": 3, "items": items(0, "x")},
        {
            "kind": "repair_near_misses",
            "simulated": 400,
            "certified": 40,
            "items": items(5, "turn"),
        },
    ]
    r = summarize(
        tasks, {"explore_fields": 0.006, "repair_near_misses": 0.04}, {"level0", "level1", "turn0"}
    )
    by = {k["kind"]: k for k in r["kinds"]}
    assert by["explore_fields"]["simulated"] == 400 and by["explore_fields"]["certified"] == 3
    assert by["explore_fields"]["dry"] == 0 and by["repair_near_misses"]["per1000"] == 100.0
    assert (
        r["kinds"][0]["kind"] == "repair_near_misses"
        and by["repair_near_misses"]["verdict"] == "beating its prior"
    )
    assert {s["shape"]: s["certified"] for s in r["shapes"]} == {"level": 2, "turn": 1}
    assert (
        set(r["adoptable"]) == {"explore_fields", "repair_near_misses"}
        and r["adoptable"]["explore_fields"] == 0.0075
    )
    assert summarize([], {}, set()) == {"kinds": [], "shapes": [], "adoptable": {}}
    print("backtest: all cases as expected")

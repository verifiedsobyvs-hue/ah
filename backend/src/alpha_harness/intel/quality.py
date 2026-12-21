"""Quality score per alpha: how good it is beyond passing, and how much room it has.

The gate answers yes or no. This answers how comfortably: how far its self-correlation sits under
the ceiling, whether its Sharpe holds in every year, whether it faded out of sample, whether it is
strong and survives trading costs. Each part is 0 to 1 and weighted; a part with no data is left
out and the rest are re-weighted, and the screen says which were missing.
"""

from typing import TYPE_CHECKING, Any

import numpy as np

from ..brain.platform import SELF_CORRELATION_CEILING
from . import pnl

if TYPE_CHECKING:
    from ..state import AppState

WEIGHTS = {"headroom": 25, "consistency": 25, "drift": 25, "strength": 15, "cost": 10}
GRADES = ((80, "A"), (65, "B"), (50, "C"), (0, "D"))


def _clip(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def score(
    *,
    sharpe: float | None,
    fitness: float | None,
    self_corr: float | None,
    yearly: dict[int, float],
    train_sharpe: float | None,
    test_sharpe: float | None,
    after_cost: float | None,
    ceiling: float = SELF_CORRELATION_CEILING,
) -> dict[str, Any]:
    parts: dict[str, dict[str, Any]] = {}
    if self_corr is not None:
        room = ceiling - self_corr
        parts["headroom"] = {
            "value": _clip(room / 0.4),
            "detail": f"self-correlation {self_corr:.2f}, {room:+.2f} from the {ceiling:.2f} ceiling",
        }
    if len(yearly) >= 3:
        ys = np.array(list(yearly.values()))
        positive = float((ys > 0).mean())
        floor = float(ys.min())
        parts["consistency"] = {
            "value": _clip(0.5 * positive + 0.5 * _clip(floor / 1.0)),
            "detail": f"{positive:.0%} of {len(ys)} years positive, worst year Sharpe {floor:.2f}",
        }
    if train_sharpe and test_sharpe is not None and train_sharpe > 0:
        ratio = test_sharpe / train_sharpe
        parts["drift"] = {
            "value": _clip(ratio / 0.8),
            "detail": f"held-out Sharpe {test_sharpe:.2f} is {ratio:.0%} of train {train_sharpe:.2f}",
        }
    elif len(yearly) >= 5:
        yrs = sorted(yearly)
        early = np.mean([yearly[y] for y in yrs[:-2]])
        late = np.mean([yearly[y] for y in yrs[-2:]])
        ratio = late / early if early > 0 else 0.0
        parts["drift"] = {
            "value": _clip(ratio / 0.8),
            "detail": f"last 2 years Sharpe {late:.2f} vs earlier {early:.2f} (no held-out test)",
        }
    if sharpe is not None:
        strength = sharpe / 2.0 if fitness is None else min(sharpe / 2.0, fitness / 1.5)
        parts["strength"] = {
            "value": _clip(strength),
            "detail": f"Sharpe {sharpe:.2f}"
            + ("" if fitness is None else f", fitness {fitness:.2f}"),
        }
    if sharpe and after_cost is not None and sharpe > 0:
        parts["cost"] = {
            "value": _clip(after_cost / sharpe),
            "detail": f"keeps {after_cost / sharpe:.0%} of its Sharpe after 5 bps cost",
        }
    used = sum(WEIGHTS[k] for k in parts)
    total = sum(WEIGHTS[k] * p["value"] for k, p in parts.items()) / used * 100 if used else None
    grade = None if total is None else next(g for lo, g in GRADES if total >= lo)
    weak = [f"{k}: {p['detail']}" for k, p in parts.items() if p["value"] < 0.5]
    return {
        "score": None if total is None else round(total, 1),
        "grade": grade,
        "parts": {
            k: {"score": round(p["value"], 3), "weight": WEIGHTS[k], "detail": p["detail"]}
            for k, p in parts.items()
        },
        "missing": [k for k in WEIGHTS if k not in parts],
        # Two or more parts missing: the grade rests on too little to trust.
        "provisional": len(WEIGHTS) - len(parts) >= 2,
        "weak": weak,
    }


async def scores(state: AppState, ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, region, delay, sharpe, fitness, train_sharpe, test_sharpe, "
        f"after_cost_5bps, self_correlation FROM alpha WHERE alpha_id IN ({marks})",
        ids,
    )
    series = await pnl.load(state, ids)
    from sqlalchemy import select

    from ..db.models import AlphaCertificate

    async with state.db.session() as session:
        certs = {
            c.alpha_id: c
            for c in (
                await session.scalars(
                    select(AlphaCertificate).where(AlphaCertificate.alpha_id.in_(ids))
                )
            ).all()
        }
    out = []
    for r in rows:
        s = series.get(r["alpha_id"])
        yearly = pnl.yearly_sharpe(s[0], s[1]) if s is not None else {}
        cert = certs.get(r["alpha_id"])
        corr = (
            cert.self_correlation
            if cert and cert.self_correlation is not None
            else r["self_correlation"]
        )
        out.append(
            {
                "alphaId": r["alpha_id"],
                "expression": r["expression"],
                "region": r["region"],
                "delay": r["delay"],
                "certified": bool(cert and cert.status == "certified"),
                "yearly": yearly,
                **score(
                    sharpe=r["sharpe"],
                    fitness=r["fitness"],
                    self_corr=corr,
                    yearly=yearly,
                    train_sharpe=r["train_sharpe"],
                    test_sharpe=r["test_sharpe"],
                    after_cost=r["after_cost_5bps"],
                ),
            }
        )
    out.sort(key=lambda x: -(x["score"] if x["score"] is not None else -1))
    return out


if __name__ == "__main__":
    strong = score(
        sharpe=1.9,
        fitness=1.4,
        self_corr=0.25,
        yearly={2019: 1.5, 2020: 2.0, 2021: 1.8, 2022: 1.6, 2023: 2.1},
        train_sharpe=1.9,
        test_sharpe=1.8,
        after_cost=1.7,
    )
    assert (
        strong["grade"] == "A"
        and strong["score"] > 85
        and not strong["missing"]
        and not strong["weak"]
    )
    fragile = score(
        sharpe=1.3,
        fitness=0.9,
        self_corr=0.66,
        yearly={2019: 3.0, 2020: 2.5, 2021: -0.4, 2022: 0.2, 2023: -0.3},
        train_sharpe=2.0,
        test_sharpe=0.4,
        after_cost=0.5,
    )
    assert fragile["grade"] == "D" and len(fragile["weak"]) >= 3, fragile
    assert fragile["parts"]["headroom"]["score"] < strong["parts"]["headroom"]["score"]
    # missing parts are left out, not scored as zero
    partial = score(
        sharpe=1.6,
        fitness=1.2,
        self_corr=None,
        yearly={},
        train_sharpe=None,
        test_sharpe=None,
        after_cost=None,
    )
    assert (
        set(partial["missing"]) == {"headroom", "consistency", "drift", "cost"}
        and partial["score"] is not None
    )
    assert (
        score(
            sharpe=None,
            fitness=None,
            self_corr=None,
            yearly={},
            train_sharpe=None,
            test_sharpe=None,
            after_cost=None,
        )["score"]
        is None
    )
    # no held-out test: drift is judged on the last two years against the earlier ones
    d = score(
        sharpe=1.5,
        fitness=1.1,
        self_corr=0.3,
        yearly={2018: 2.0, 2019: 2.0, 2020: 2.0, 2021: 2.0, 2022: 0.5, 2023: 0.5},
        train_sharpe=None,
        test_sharpe=None,
        after_cost=1.2,
    )
    assert d["parts"]["drift"]["score"] < 0.5 and "no held-out" in d["parts"]["drift"]["detail"]
    print("quality: all cases as expected")

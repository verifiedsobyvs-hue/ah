"""The Certification gate: when an Alpha may be called submittable.

BRAIN's checks say whether an Alpha *could* be submitted. They say nothing before they are
asked: a finished simulation leaves ``SELF_CORRELATION``, ``PROD_CORRELATION`` and
``IS_LADDER_SHARPE`` at ``PENDING`` until a submission check runs, and a Quick-mode Alpha is
never checked at all. Calling such an Alpha submittable promises more than was verified.

This module is the one rule for what "submittable" means here, and it is pure: it reads what
is already stored and returns a verdict with every line of its reasoning, so it can be tested
without BRAIN and shown on screen without trusting it. The Certifier (:mod:`.certify`) is what
goes and gets the missing facts.

An Alpha is ``certified`` only when **all** of these hold:

1. it was simulated in Full mode and has not been submitted;
2. BRAIN's submission check has run on it, and nothing is left ``PENDING``;
3. every core check BRAIN ran is ``PASS`` (Sharpe, Fitness, both turnover bounds, weight
   concentration, sub-universe, IS-ladder) and every other check that decides anything is not
   ``FAIL``, ``ERROR`` or ``PENDING``; the figures are re-read against their limits so a
   mislabelled check cannot let one through;
4. its PnL correlation with your own submitted Alphas is measured, recently, and below 0.7,
   or its Sharpe beats every Alpha it collides with by 10%;
5. the same against production, which is what makes it a consultant's submission;
6. it is no straight line (implausible Sharpe) and held up in its test years.

Anything else is ``screening`` (nothing refuses it, steps remain, each named) or ``refused``.
"""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from ..brain.platform import (
    IGNORED_CHECKS,
    IMPLAUSIBLE_SHARPE,
    INVESTABILITY_SHARPE_RATIO,
    MAX_TRADE_REGIONS,
    PROD_CORRELATION_CHECK,
    QUOTA_CHECKS,
    SELF_CORRELATION_CEILING,
    SINGLE_DATASET_CLASS,
)
from ..brain.schemas import QUICK_MODE

State = Literal["pass", "fail", "pending", "warn", "skip"]
Status = Literal["certified", "screening", "refused", "submitted"]

#: Checks that must each be ``PASS`` once BRAIN has checked the Alpha. A check the platform
#: does not run in this market is simply absent from its answer and is skipped, but only
#: after a submission check has really run, never because nothing was asked.
CORE_CHECKS = (
    "LOW_SHARPE",
    "LOW_FITNESS",
    "LOW_TURNOVER",
    "HIGH_TURNOVER",
    "CONCENTRATED_WEIGHT",
    "LOW_SUB_UNIVERSE_SHARPE",
    "IS_LADDER_SHARPE",
    "SELF_CORRELATION",
)
CORE_LABELS = {
    "LOW_SHARPE": "Sharpe",
    "LOW_FITNESS": "Fitness",
    "LOW_TURNOVER": "Turnover floor",
    "HIGH_TURNOVER": "Turnover ceiling",
    "CONCENTRATED_WEIGHT": "Weight concentration",
    "LOW_SUB_UNIVERSE_SHARPE": "Sub-universe Sharpe",
    "IS_LADDER_SHARPE": "IS-ladder Sharpe",
    "SELF_CORRELATION": "Self-correlation (BRAIN's check)",
}
#: Checks where a figure beating its limit is the whole test, re-read here from the stored
#: ``value`` and ``limit``. Turnover's floor and ceiling run opposite ways.
_ABOVE = frozenset({"LOW_SHARPE", "LOW_FITNESS", "LOW_TURNOVER", "LOW_SUB_UNIVERSE_SHARPE"})
_BELOW = frozenset({"HIGH_TURNOVER", "CONCENTRATED_WEIGHT"})

#: A SuperAlpha's turnover band, which replaces the regular 1%-70%.
STEPS = ("full_simulation", "submission_check", "self_correlation", "prod_correlation")


@dataclass(frozen=True, slots=True)
class Policy:
    """How strict the gate is. The defaults are the consultant criteria in BRAIN's docs."""

    self_ceiling: float = SELF_CORRELATION_CEILING
    prod_ceiling: float = 0.7
    #: "Sharpe at least 10% greater than the other correlated Alphas".
    sharpe_escape: float = 1.1
    #: ``advisory`` reports production correlation without letting it refuse an Alpha.
    prod: Literal["enforce", "advisory"] = "enforce"
    #: ``require`` refuses an Alpha never tested in held-out years; ``if_available`` refuses
    #: only one whose test Sharpe collapsed; ``off`` skips the question.
    holdout: Literal["require", "if_available", "off"] = "if_available"
    holdout_keep: float = 0.5
    #: A correlation answer older than this is measured again: it was against yesterday's pool.
    max_correlation_age_hours: float = 24.0
    #: So is a submission check older than this.
    max_check_age_hours: float = 72.0
    implausible_sharpe: float = IMPLAUSIBLE_SHARPE

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> Policy:
        known = {k: v for k, v in (raw or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Collision:
    """One Alpha this one moves with, as BRAIN's correlation answer lists it."""

    alpha_id: str
    correlation: float
    sharpe: float | None


@dataclass(frozen=True, slots=True)
class Correlation:
    """BRAIN's answer to ``/correlations/self`` or ``/correlations/prod``.

    ``collisions`` is filled where BRAIN lists the Alphas (self); production answers with a
    histogram only, so there ``bins_over`` says how many production Alphas sit at or above
    the ceiling and the Sharpe escape cannot be verified.
    """

    maximum: float | None
    minimum: float | None
    collisions: tuple[Collision, ...] = ()
    #: Production Alphas in histogram bins at or above the ceiling, where only bins are given.
    bins_over: int | None = None
    fetched_at: datetime | None = None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def parse_correlation(
    body: dict[str, Any] | None, *, ceiling: float = 0.7, fetched_at: datetime | None = None
) -> Correlation | None:
    """BRAIN's correlation answer, or ``None`` when it holds nothing readable.

    BRAIN answers ``{schema: {properties: [{name}, ...]}, records: [[...]], max, min}``. For
    your own Alphas each record is one Alpha with its correlation and Sharpe; for production
    each record is a histogram bin ``[low, high, count]``. Both are read by property name so
    a reordered column does not change the answer.
    """
    if not isinstance(body, dict) or body.get("cached") is False:
        return None
    maximum, minimum = _num(body.get("max")), _num(body.get("min"))
    names = [
        str(p.get("name", "")).lower()
        for p in (body.get("schema") or {}).get("properties") or []
        if isinstance(p, dict)
    ]
    records = [r for r in body.get("records") or [] if isinstance(r, list)]
    collisions: list[Collision] = []
    bins_over: int | None = None
    if names and "correlation" in names:
        at = {n: i for i, n in enumerate(names)}
        for r in records:
            corr = _num(r[at["correlation"]]) if at["correlation"] < len(r) else None
            ident = r[at["id"]] if "id" in at and at["id"] < len(r) else None
            sharpe = _num(r[at["sharpe"]]) if "sharpe" in at and at["sharpe"] < len(r) else None
            if corr is not None and ident is not None:
                collisions.append(Collision(str(ident), corr, sharpe))
    elif names and {"min", "max"} <= set(names):
        at = {n: i for i, n in enumerate(names)}
        count_at = at.get("alphas", at.get("count", len(names) - 1))
        total = 0
        for r in records:
            low = _num(r[at["min"]]) if at["min"] < len(r) else None
            n = _num(r[count_at]) if count_at < len(r) else None
            if low is not None and n is not None and low >= ceiling - 1e-9:
                total += int(n)
        bins_over = total
    if maximum is None and collisions:
        maximum = max(c.correlation for c in collisions)
    if maximum is None and minimum is None and not collisions and bins_over is None:
        # An empty answer is real ("nothing overlaps") only when BRAIN sent the keys.
        if "max" not in body and "records" not in body:
            return None
    return Correlation(maximum, minimum, tuple(collisions), bins_over, fetched_at)


@dataclass(slots=True)
class Requirement:
    id: str
    label: str
    state: State
    detail: str = ""
    value: float | None = None
    limit: float | None = None


@dataclass(slots=True)
class Standing:
    status: Status
    requirements: list[Requirement] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    self_correlation: float | None = None
    prod_correlation: float | None = None

    @property
    def certified(self) -> bool:
        return self.status == "certified"

    def blockers(self) -> list[Requirement]:
        return [r for r in self.requirements if r.state == "fail"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requirements": [asdict(r) for r in self.requirements],
            "steps": list(self.steps),
            "selfCorrelation": self.self_correlation,
            "prodCorrelation": self.prod_correlation,
        }


def _hours_since(then: datetime | None, now: datetime) -> float | None:
    if then is None:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (now - then).total_seconds() / 3600


def _class_names(raw: Any) -> set[str]:
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except ValueError:
            return set()
    names: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        names.add(
            str(item.get("id") or item.get("name") or "") if isinstance(item, dict) else str(item)
        )
    return names


def _escape(
    mine: float | None, correlated: list[Collision], factor: float
) -> tuple[bool, float | None]:
    """Whether this Alpha's Sharpe beats every Alpha it collides with by ``factor``; and the
    Sharpe it would need. Unknown Sharpe on a colliding Alpha means it cannot be shown."""
    if not correlated:
        return True, None
    if any(c.sharpe is None for c in correlated):
        return False, None
    needed = max(abs(c.sharpe or 0.0) for c in correlated) * factor
    return mine is not None and mine >= needed, needed


def _correlation_requirement(
    rid: str,
    label: str,
    answer: Correlation | None,
    *,
    ceiling: float,
    mine: float | None,
    policy: Policy,
    now: datetime,
    enforced: bool,
    step: str,
    steps: list[str],
) -> Requirement:
    if answer is None:
        steps.append(step)
        return Requirement(rid, label, "pending", "Not measured yet: BRAIN has not been asked.")
    age = _hours_since(answer.fetched_at, now)
    if age is not None and age > policy.max_correlation_age_hours:
        steps.append(step)
        return Requirement(
            rid,
            label,
            "pending",
            f"Measured {age:.0f}h ago, against an older pool. It is measured again before it "
            "counts.",
            answer.maximum,
            ceiling,
        )
    top = answer.maximum
    if top is None or top < ceiling:
        shown = "no overlapping Alpha" if top is None else f"highest {top:.3f}"
        return Requirement(
            rid, label, "pass", f"{shown}, under the {ceiling:.2f} ceiling.", top, ceiling
        )
    over = [c for c in answer.collisions if c.correlation >= ceiling]
    saved, needed = _escape(mine, over, policy.sharpe_escape)
    if saved and over:
        return Requirement(
            rid,
            label,
            "pass",
            f"highest {top:.3f}, over the ceiling, but its Sharpe {mine:.2f} beats every Alpha "
            f"it collides with by {int((policy.sharpe_escape - 1) * 100)}% (needs {needed:.2f}).",
            top,
            ceiling,
        )
    if answer.bins_over:
        why = (
            f"{answer.bins_over} production Alpha(s) sit at or above {ceiling:.2f} and BRAIN does "
            "not list them, so the Sharpe escape cannot be shown."
        )
    elif needed is not None:
        why = f"over the ceiling and its Sharpe {mine or 0:.2f} is below the {needed:.2f} it needs."
    else:
        why = "over the ceiling, and the colliding Alphas' Sharpe is not known."
    state: State = "fail" if enforced else "warn"
    return Requirement(rid, label, state, f"highest {top:.3f}: {why}", top, ceiling)


def evaluate(
    alpha: dict[str, Any],
    checks: list[dict[str, Any]],
    *,
    self_corr: Correlation | None,
    prod_corr: Correlation | None,
    checked_at: datetime | None,
    policy: Policy | None = None,
    now: datetime | None = None,
) -> Standing:
    """The verdict on one stored Alpha. Reads only what it is given."""
    policy = policy or Policy()
    now = now or datetime.now(UTC)
    reqs: list[Requirement] = []
    steps: list[str] = []
    mine = _num(alpha.get("sharpe"))
    status = str(alpha.get("status") or "UNSUBMITTED")

    if status != "UNSUBMITTED":
        return Standing("submitted", [Requirement("unsubmitted", "Not yet submitted", "skip")])

    # 1. Full mode.
    if alpha.get("simulation_mode") == QUICK_MODE:
        steps.append("full_simulation")
        reqs.append(
            Requirement(
                "full_mode",
                "Simulated in Full mode",
                "pending",
                "Quick mode gives the figures but BRAIN will not check or take the Alpha. It "
                "must be simulated again in Full mode.",
            )
        )
    elif mine is None:
        steps.append("full_simulation")
        reqs.append(
            Requirement("full_mode", "Simulated in Full mode", "pending", "No simulation result.")
        )
    else:
        reqs.append(Requirement("full_mode", "Simulated in Full mode", "pass", "Full simulation."))

    # 2. BRAIN's submission check has run, with nothing left pending.
    gating = [
        c for c in checks if str(c.get("name", "")).upper() not in QUOTA_CHECKS | IGNORED_CHECKS
    ]
    # ``PROD_CORRELATION`` is in IGNORED_CHECKS because BRAIN labels it; it is judged below.
    by_name = {str(c.get("name", "")).upper(): c for c in checks}
    pending = [str(c.get("name")) for c in gating if str(c.get("result", "")).upper() == "PENDING"]
    age = _hours_since(checked_at, now)
    if "full_simulation" not in steps:
        if checked_at is None:
            steps.append("submission_check")
            reqs.append(
                Requirement(
                    "checked",
                    "BRAIN submission check run",
                    "pending",
                    "Simulating leaves the correlation and ladder checks pending until BRAIN is "
                    "asked to check the Alpha.",
                )
            )
        elif age is not None and age > policy.max_check_age_hours:
            steps.append("submission_check")
            reqs.append(
                Requirement(
                    "checked", "BRAIN submission check run", "pending", f"Last run {age:.0f}h ago."
                )
            )
        elif pending:
            steps.append("submission_check")
            reqs.append(
                Requirement(
                    "checked",
                    "BRAIN submission check run",
                    "pending",
                    "Still pending after the check: " + ", ".join(pending),
                )
            )
        else:
            reqs.append(
                Requirement("checked", "BRAIN submission check run", "pass", "Nothing pending.")
            )

    ran = checked_at is not None and "submission_check" not in steps
    atom = SINGLE_DATASET_CLASS in _class_names(alpha.get("classifications"))

    # 3. Core checks, each PASS, and re-read from its own figures.
    for name in CORE_CHECKS:
        if name == "SELF_CORRELATION":
            continue  # judged from the measured answer below, which is stricter
        check = by_name.get(name)
        label = CORE_LABELS[name]
        if check is None:
            if ran:
                reqs.append(
                    Requirement(name.lower(), label, "skip", "BRAIN runs no such check here.")
                )
            continue
        result = str(check.get("result", "")).upper()
        value, limit = _num(check.get("value")), _num(check.get("limit"))
        if name == "IS_LADDER_SHARPE" and atom and result != "PASS":
            reqs.append(
                Requirement(
                    name.lower(), label, "skip", "ATOM Alphas skip the IS ladder.", value, limit
                )
            )
            continue
        if result == "PASS":
            wrong = (
                value is not None
                and limit is not None
                and ((name in _ABOVE and value < limit) or (name in _BELOW and value > limit))
            )
            if wrong:
                reqs.append(
                    Requirement(
                        name.lower(),
                        label,
                        "fail",
                        f"BRAIN says PASS but its figure {value:g} is on the wrong side of "
                        f"{limit:g}.",
                        value,
                        limit,
                    )
                )
            else:
                reqs.append(
                    Requirement(name.lower(), label, "pass", _fig(value, limit), value, limit)
                )
        elif result == "PENDING":
            reqs.append(Requirement(name.lower(), label, "pending", "Still pending.", value, limit))
        else:
            # FAIL, ERROR, or WARNING: a threshold missed. WARNING is not a pass here.
            reqs.append(
                Requirement(
                    name.lower(), label, "fail", f"{result}. {_fig(value, limit)}", value, limit
                )
            )

    # Every other check BRAIN runs that decides something.
    core = set(CORE_CHECKS)
    for c in gating:
        name = str(c.get("name", "")).upper()
        if name in core or name == PROD_CORRELATION_CHECK:
            continue
        result = str(c.get("result", "")).upper()
        value, limit = _num(c.get("value")), _num(c.get("limit"))
        if result in {"FAIL", "ERROR"}:
            reqs.append(
                Requirement(
                    name.lower(), name, "fail", f"{result}. {_fig(value, limit)}", value, limit
                )
            )
        elif result == "WARNING":
            reqs.append(
                Requirement(name.lower(), name, "warn", "Warning from BRAIN.", value, limit)
            )

    # Investability: Max Trade off in the Asian markets needs 70% of the Sharpe retained.
    if alpha.get("region") in MAX_TRADE_REGIONS and str(alpha.get("max_trade") or "OFF") != "ON":
        constrained = _investability_sharpe(alpha.get("brain"))
        if constrained is None:
            if ran:
                reqs.append(
                    Requirement(
                        "investability",
                        "Investability Sharpe",
                        "pending",
                        f"Max Trade is off in {alpha.get('region')}; the constrained Sharpe is not "
                        "stored yet.",
                    )
                )
        elif mine is not None and constrained >= INVESTABILITY_SHARPE_RATIO * mine:
            reqs.append(
                Requirement(
                    "investability",
                    "Investability Sharpe",
                    "pass",
                    f"{constrained:.2f} keeps {constrained / mine:.0%} of {mine:.2f}.",
                    constrained,
                    INVESTABILITY_SHARPE_RATIO * (mine or 0),
                )
            )
        else:
            reqs.append(
                Requirement(
                    "investability",
                    "Investability Sharpe",
                    "fail",
                    f"Under investability constraints Sharpe is {constrained:.2f}, below "
                    f"{INVESTABILITY_SHARPE_RATIO:.0%} of {mine or 0:.2f}. Turn Max Trade on.",
                    constrained,
                )
            )

    # 4 + 5. Correlation, measured, not inferred from a label.
    reqs.append(
        _correlation_requirement(
            "self_correlation",
            "Self-correlation (your submitted Alphas)",
            self_corr,
            ceiling=policy.self_ceiling,
            mine=mine,
            policy=policy,
            now=now,
            enforced=True,
            step="self_correlation",
            steps=steps,
        )
    )
    reqs.append(
        _correlation_requirement(
            "prod_correlation",
            "Prod-correlation (all BRAIN Alphas)",
            prod_corr,
            ceiling=policy.prod_ceiling,
            mine=mine,
            policy=policy,
            now=now,
            enforced=policy.prod == "enforce",
            step="prod_correlation",
            steps=steps,
        )
    )

    # 6. No straight lines, and the test years held.
    train, test = _num(alpha.get("train_sharpe")), _num(alpha.get("test_sharpe"))
    if any(s is not None and abs(s) > policy.implausible_sharpe for s in (mine, train, test)):
        reqs.append(
            Requirement(
                "plausible",
                "Plausible Sharpe",
                "fail",
                f"A Sharpe beyond ±{policy.implausible_sharpe:g} in some period is a step "
                "function or a straight line, not a signal.",
            )
        )
    else:
        reqs.append(Requirement("plausible", "Plausible Sharpe", "pass", "No period beyond ±10."))
    if policy.holdout != "off":
        reqs.append(_holdout(train, test, policy))

    state = _overall(reqs)
    # Pending steps only make sense while nothing refuses it.
    out = Standing(
        state,
        reqs,
        list(dict.fromkeys(steps)) if state != "refused" else [],
        self_corr.maximum if self_corr else None,
        prod_corr.maximum if prod_corr else None,
    )
    return out


def _fig(value: float | None, limit: float | None) -> str:
    if value is None:
        return ""
    return f"{value:g} against {limit:g}." if limit is not None else f"{value:g}."


def _holdout(train: float | None, test: float | None, policy: Policy) -> Requirement:
    label = "Held up in the test years"
    if test is None:
        state: State = "fail" if policy.holdout == "require" else "warn"
        return Requirement(
            "holdout", label, state, "Simulated with no test period, so it was never validated."
        )
    if test <= 0 or (train is not None and train > 0 and test < policy.holdout_keep * train):
        return Requirement(
            "holdout",
            label,
            "fail",
            f"Test Sharpe {test:.2f} against train {train if train is not None else float('nan'):.2f}"
            f": it kept under {policy.holdout_keep:.0%} of its train-years Sharpe.",
            test,
            None if train is None else policy.holdout_keep * train,
        )
    return Requirement("holdout", label, "pass", f"Test Sharpe {test:.2f}.", test)


def _investability_sharpe(raw: Any) -> float | None:
    import json

    body = raw
    if isinstance(raw, str):
        try:
            body = json.loads(raw)
        except ValueError:
            return None
    block = (body or {}).get("investabilityConstrained") if isinstance(body, dict) else None
    return _num((block or {}).get("sharpe")) if isinstance(block, dict) else None


def _overall(reqs: list[Requirement]) -> Status:
    if any(r.state == "fail" for r in reqs):
        return "refused"
    if any(r.state == "pending" for r in reqs):
        return "screening"
    return "certified"


if __name__ == "__main__":
    import sys
    from datetime import timedelta

    NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    FRESH = NOW - timedelta(hours=1)

    def chk(
        name: str, result: str = "PASS", value: float | None = None, limit: float | None = None
    ) -> dict[str, Any]:
        return {"name": name, "result": result, "value": value, "limit": limit}

    good_checks = [
        chk("LOW_SHARPE", "PASS", 1.9, 1.58),
        chk("LOW_FITNESS", "PASS", 1.2, 1.0),
        chk("LOW_TURNOVER", "PASS", 0.12, 0.01),
        chk("HIGH_TURNOVER", "PASS", 0.12, 0.7),
        chk("CONCENTRATED_WEIGHT", "PASS"),
        chk("LOW_SUB_UNIVERSE_SHARPE", "PASS", 1.1, 0.8),
        chk("IS_LADDER_SHARPE", "PASS"),
        chk("SELF_CORRELATION", "PASS", 0.4, 0.7),
        chk("PROD_CORRELATION", "WARNING", 0.4, 0.7),
        chk("REGULAR_SUBMISSION", "FAIL"),
    ]
    base = {
        "sharpe": 1.9,
        "delay": 1,
        "region": "USA",
        "status": "UNSUBMITTED",
        "simulation_mode": "FULL",
        "train_sharpe": 2.0,
        "test_sharpe": 1.6,
    }
    low = Correlation(0.35, -0.1, (), None, FRESH)

    def run(alpha=None, checks=None, s=low, p=low, at=FRESH, policy=None):  # noqa: ANN001
        return evaluate(
            {**base, **(alpha or {})},
            good_checks if checks is None else checks,
            self_corr=s,
            prod_corr=p,
            checked_at=at,
            policy=policy,
            now=NOW,
        )

    def by(st: Standing, rid: str) -> Requirement:
        return next(r for r in st.requirements if r.id == rid)

    sibling = parse_correlation(
        {
            "schema": {"properties": [{"name": "id"}, {"name": "correlation"}, {"name": "sharpe"}]},
            "records": [["A1", 0.81, 1.5], ["A2", 0.2, 3.0]],
            "max": 0.81,
            "min": 0.2,
        },
        fetched_at=FRESH,
    )
    weaker = parse_correlation(
        {
            "schema": {"properties": [{"name": "id"}, {"name": "correlation"}, {"name": "sharpe"}]},
            "records": [["A1", 0.81, 1.9]],
            "max": 0.81,
        },
        fetched_at=FRESH,
    )
    histogram = parse_correlation(
        {
            "schema": {"properties": [{"name": "min"}, {"name": "max"}, {"name": "alphas"}]},
            "records": [[0.6, 0.7, 4], [0.7, 0.8, 2], [0.8, 0.9, 1]],
            "max": 0.84,
        },
        fetched_at=FRESH,
    )
    cases = {
        "everything measured and passing is certified": run().certified,
        "a Quick alpha is screening, with a Full run owed": (
            run({"simulation_mode": "QUICK"}).status == "screening"
            and "full_simulation" in run({"simulation_mode": "QUICK"}).steps
        ),
        "never checked: screening, check owed": (
            run(at=None).status == "screening" and "submission_check" in run(at=None).steps
        ),
        "pending correlation checks keep it screening": (
            run(
                checks=[
                    *good_checks[:-4],
                    chk("SELF_CORRELATION", "PENDING"),
                    chk("IS_LADDER_SHARPE", "PENDING"),
                ]
            ).status
            == "screening"
        ),
        "no self-correlation measured: screening": (
            run(s=None).status == "screening" and "self_correlation" in run(s=None).steps
        ),
        "no prod-correlation measured: screening": (
            run(p=None).status == "screening" and "prod_correlation" in run(p=None).steps
        ),
        "a stale correlation is measured again": (
            run(s=Correlation(0.2, 0.0, (), None, NOW - timedelta(hours=48))).status == "screening"
        ),
        "self-correlation over 0.7 refuses": run(s=Correlation(0.9, 0.0, (), None, FRESH)).status
        == "refused",
        "over 0.7 but Sharpe beats the sibling by 10%: passes": by(
            run(s=sibling), "self_correlation"
        ).state
        == "pass",
        "over 0.7 with a similar Sharpe: refused": by(run(s=weaker), "self_correlation").state
        == "fail",
        "production over 0.7 with only bins cannot escape": by(
            run(p=histogram), "prod_correlation"
        ).state
        == "fail",
        "advisory production only warns": (
            by(run(p=histogram, policy=Policy(prod="advisory")), "prod_correlation").state == "warn"
            and run(p=histogram, policy=Policy(prod="advisory")).certified
        ),
        "a core FAIL refuses": run(
            checks=[chk("LOW_SHARPE", "FAIL", 1.0, 1.58), *good_checks[1:]]
        ).status
        == "refused",
        "a WARNING on a core check is not a pass": (
            run(
                checks=[chk("LOW_FITNESS", "WARNING", 0.9, 1.0), *good_checks[:1], *good_checks[2:]]
            ).status
            == "refused"
        ),
        "PASS with a figure on the wrong side is caught": (
            by(
                run(checks=[chk("LOW_SHARPE", "PASS", 1.2, 1.58), *good_checks[1:]]), "low_sharpe"
            ).state
            == "fail"
        ),
        "turnover ceiling is read the right way round": (
            by(
                run(
                    checks=[
                        chk("HIGH_TURNOVER", "PASS", 0.9, 0.7),
                        *good_checks[:3],
                        *good_checks[4:],
                    ]
                ),
                "high_turnover",
            ).state
            == "fail"
        ),
        "an unknown extra check that FAILs refuses": run(
            checks=[*good_checks, chk("LOW_ROBUST_UNIVERSE_SHARPE", "FAIL")]
        ).status
        == "refused",
        "a quota FAIL means nothing about the alpha": run().certified,
        "a collapsed test Sharpe refuses": run({"test_sharpe": 0.3}).status == "refused",
        "no test period only warns by default": (
            run({"test_sharpe": None}).certified
            and run({"test_sharpe": None}, policy=Policy(holdout="require")).status == "refused"
        ),
        "an implausible Sharpe refuses": run({"sharpe": 14.0, "train_sharpe": 15.0}).status
        == "refused",
        "already submitted is never certified": run({"status": "ACTIVE"}).status == "submitted",
        "ATOM skips a failed ladder": (
            run(
                {"classifications": [{"id": SINGLE_DATASET_CLASS}]},
                [*good_checks[:6], chk("IS_LADDER_SHARPE", "FAIL"), *good_checks[7:]],
            ).certified
        ),
        "Max Trade off in ASI needs the constrained Sharpe": (
            run({"region": "ASI"}).status == "screening"
            and run({"region": "ASI", "max_trade": "ON"}).certified
        ),
        "a refused alpha lists no steps": run(s=Correlation(0.9, 0, (), None, FRESH), at=None).steps
        == [],
    }
    if failed := [name for name, ok in cases.items() if not ok]:
        raise SystemExit(f"gate self-check failed: {'; '.join(failed)}")
    sys.stdout.write(f"{len(cases)} cases as expected\n")

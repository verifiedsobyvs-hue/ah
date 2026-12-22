"""What the consultant chooses for the Intelligence autopilot, kept in ``harness.db``.

One row in the preference table under :data:`KEY`. Every field has a default, so an install
that never opens the screen runs in the safest mode: it proposes, and waits to be told.
"""

from typing import TYPE_CHECKING, Literal

from pydantic import Field
from sqlalchemy import select

from ..db.models import Preference
from ..schemas import Out
from .gate import Policy

if TYPE_CHECKING:
    from ..db.sqlite import Database

KEY = "intel_settings"

#: ``approve``: every task waits for a click. ``assist``: tasks that spend no simulations
#: (screening, analysis) run by themselves, the rest wait. ``auto``: everything runs, inside
#: the budget and the guardrails below.
Mode = Literal["approve", "assist", "auto"]


class PolicySettings(Out):
    """The gate's strictness. The defaults are the consultant criteria in BRAIN's own docs."""

    self_ceiling: float = Field(default=0.7, ge=0.3, le=0.95)
    prod_ceiling: float = Field(default=0.7, ge=0.3, le=0.95)
    sharpe_escape: float = Field(default=1.1, ge=1.0, le=2.0)
    prod: Literal["enforce", "advisory"] = "enforce"
    holdout: Literal["require", "if_available", "off"] = "if_available"
    holdout_keep: float = Field(default=0.5, ge=0.0, le=1.0)
    max_correlation_age_hours: float = Field(default=24.0, ge=1.0, le=240.0)
    max_check_age_hours: float = Field(default=72.0, ge=1.0, le=720.0)

    def policy(self) -> Policy:
        return Policy.from_dict(self.model_dump())


class AqpSettings(Out):
    """Alpha Quality Project pre-checks. The scoring is BRAIN's; these only set this app's own
    checks before anything is written. Defaults follow the reference design."""

    tag_prefix: str = Field(default="AQP", pattern=r"^[A-Za-z]{1,8}$")
    region: str = "USA"
    max_picks: int = Field(default=3, ge=1, le=10)
    min_description_chars: int = Field(default=700, ge=100, le=5000)
    #: Each AI-judge score (match, uniqueness, hypothesis), out of 10.
    min_grade: int = Field(default=7, ge=1, le=10)
    max_rounds: int = Field(default=2, ge=0, le=5)
    #: The picked alphas' descriptions must be at least this different from each other.
    max_similarity: float = Field(default=0.55, ge=0.1, le=1.0)
    #: Off by default. On, with the planner in ``auto`` mode: descriptions that passed every check
    #: are written to BRAIN and tagged without a confirmation click. Each can be undone.
    auto_apply: bool = False


class SpcSettings(Out):
    """Systematic Predictions Challenge. BRAIN's form and endpoint are not public: whatever
    here concerns them is yours to set from the form you submit by hand once."""

    #: Picks asked of the model, and the least and most the form takes (0 = no maximum).
    n_picks: int = Field(default=20, ge=1, le=500)
    min_picks: int = Field(default=1, ge=1, le=500)
    max_picks: int = Field(default=0, ge=0, le=1000)
    #: The form's prompt limit, in characters.
    max_chars: int = Field(default=10_000, ge=500, le=100_000)
    menu_size: int = Field(default=60, ge=10, le=300)
    #: Runs of the prompt for the stability gate, and rewrites after a failed gate.
    runs: int = Field(default=3, ge=2, le=6)
    max_rounds: int = Field(default=2, ge=0, le=4)
    #: Mean overlap (Jaccard) between runs' picks that still counts as stable.
    min_overlap: float = Field(default=0.5, ge=0.0, le=1.0)
    #: Form fields kept with the entry and sent as placeholders.
    model: str = "gpt"
    version: str = ""
    frequency: str = "Daily"
    weight: str = ""
    submit_path: str = ""
    submit_method: Literal["POST", "PUT", "PATCH"] = "POST"
    submit_body: str = '{"prompt": "{prompt}", "name": "{name}"}'
    max_submits_per_day: int = Field(default=1, ge=1, le=20)
    #: ``isin``: the model picks from a menu of verified ISIN|MIC instruments (BRAIN's article on
    #: invented identifiers). ``ticker``: it names companies and tickers freely, as the reference
    #: app does, and every ticker is checked for prices on Yahoo Finance.
    mode: Literal["isin", "ticker"] = "isin"
    check_prices: bool = True
    #: Share of the tickers that must have Yahoo prices (ticker mode).
    min_priced: float = Field(default=0.9, ge=0.0, le=1.0)
    #: Off by default. On: an entry that passed every gate is submitted at once, without the
    #: confirmation click (still capped per day, and never twice).
    auto_submit: bool = False


class OsmosisSettings(Out):
    """Weekly Osmosis points. The weekly lock and the least and most points per alpha are
    inferred from a reference app, not published by BRAIN: check them on BRAIN and edit here."""

    total_points: int = Field(default=100_000, ge=1000, le=1_000_000)
    min_points: int = Field(default=1_000, ge=1, le=100_000)
    max_points: int = Field(default=15_000, ge=1, le=100_000)
    min_alphas: int = Field(default=10, ge=1, le=100)
    max_alphas: int = Field(default=30, ge=1, le=100)
    #: Left out: last-two-year Sharpe below this, or turnover above the next.
    leave_out_sharpe: float = Field(default=0.5, ge=0.0, le=3.0)
    leave_out_turnover: float = Field(default=0.5, ge=0.05, le=3.0)
    method: Literal["equal_risk", "quality", "half_kelly", "inverse_corr", "equal_points"] = (
        "equal_risk"
    )
    #: Sunday 23:59 New York, as the reference app has it.
    lock_weekday: int = Field(default=6, ge=0, le=6)
    lock_hour: int = Field(default=23, ge=0, le=23)
    lock_minute: int = Field(default=59, ge=0, le=59)


class IntelSettings(Out):
    mode: Mode = "approve"
    #: The loop that studies the vault and proposes tasks on its own. Off, it only does so when
    #: asked on the screen.
    autopilot: bool = False
    #: Screen an Alpha with BRAIN's checks and correlations as soon as one lands clean. Costs
    #: no simulation, only BRAIN reads, which the certifier paces.
    auto_certify: bool = True
    #: The most simulations autopilot may queue in a platform day, whatever the allowance.
    daily_simulation_budget: int = Field(default=1500, ge=0, le=5000)
    #: Simulations left unspent for work done by hand.
    reserve: int = Field(default=500, ge=0, le=5000)
    max_open_tasks: int = Field(default=3, ge=1, le=10)
    #: Most simulations in one proposed task.
    task_size: int = Field(default=120, ge=10, le=2000)
    interval_minutes: int = Field(default=20, ge=5, le=720)
    #: Markets the planner may spend on; empty means every market that is downloaded.
    regions: list[str] = Field(default_factory=list[str], max_length=20)
    #: Stop autopilot proposing a kind of work whose last tasks certified nothing.
    stop_after_dry_tasks: int = Field(default=3, ge=1, le=20)
    policy_settings: PolicySettings = Field(default_factory=PolicySettings, alias="policy")
    aqp: AqpSettings = Field(default_factory=AqpSettings)
    spc: SpcSettings = Field(default_factory=SpcSettings)
    #: Genius level thresholds as signals, pyramids, combined performance. Community-reported,
    #: not published by BRAIN: edit when BRAIN announces new ones.
    genius_thresholds: dict[str, list[float]] = Field(
        default_factory=lambda: {
            "EXPERT": [20, 10, 0.5],
            "MASTER": [120, 30, 1.0],
            "GRANDMASTER": [220, 60, 2.0],
        }
    )
    osmosis: OsmosisSettings = Field(default_factory=OsmosisSettings)
    #: The most variants of one idea (same fields, same operators) the planner will add to a
    #: market before it stops proposing more. 0 turns the check off.
    family_cap: int = Field(default=4, ge=0, le=50)
    #: Let pyramids you have not yet lit steer what the planner explores.
    pyramid_aware: bool = True


async def load(db: Database) -> IntelSettings:
    async with db.session() as session:
        row = await session.scalar(select(Preference).where(Preference.key == KEY))
    try:
        return IntelSettings.model_validate(row.value if row else {})
    except ValueError:
        # A value an older or newer build wrote: the defaults are safer than a failed screen.
        return IntelSettings()


async def save(db: Database, settings: IntelSettings) -> None:
    async with db.session() as session:
        await session.merge(
            Preference(key=KEY, value=settings.model_dump(mode="json", by_alias=True))
        )

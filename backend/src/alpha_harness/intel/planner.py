"""The planner: turns what the analysis found into tasks, and runs the ones you allow.

Three modes, chosen on the Intelligence screen (default ``approve``):

* ``approve``: every task waits for a click.
* ``assist``: tasks that spend no simulations run by themselves, the rest wait.
* ``auto``: everything runs, inside the daily simulation budget, the reserve left for work
  done by hand, the cap on open tasks, and the stop rule for kinds that keep certifying nothing.

Nothing here submits an Alpha. Submission is irreversible and stays a click on BRAIN.

A proposed task stores exactly what it will simulate (``params.items``), so approving it runs
what was shown, not whatever the vault holds a day later.
"""

import asyncio
import re
import contextlib
from datetime import UTC, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import select

from ..brain.platform import MULTI_SIMULATION_SIZE
from ..db.models import IntelEvent, IntelTask, Study, StudyStatus, Trial, utcnow
from . import analysis, families, genius, kv, templates, themes
from . import settings as intel_settings

if TYPE_CHECKING:
    from ..state import AppState

log = structlog.get_logger(__name__)

#: Kind -> (label, prior share of simulations that end certified, spends simulations).
#: The priors are rough starting beliefs; they are blended with what your own finished
#: tasks of that kind actually produced, so the ranking learns from this account.
KINDS: dict[str, tuple[str, float, bool]] = {
    "certify_candidates": ("Screen candidates with BRAIN", 0.0, False),
    "repair_near_misses": ("Repair near misses", 0.04, True),
    "full_rerun_quick": ("Re-run promising Quick alphas in Full", 0.10, True),
    "theme_alphas": ("Theme alphas", 0.01, True),
    "explore_fields": ("Explore unused, uncrowded fields", 0.006, True),
    "light_pyramids": ("Light new pyramids", 0.012, True),
    "classic_library": ("Classic price-volume library", 0.03, True),
    "aqp_prepare": ("Prepare this month's AQP picks", 0.0, False),
    "spc_draft": ("Draft an SPC entry", 0.0, False),
}
#: Observed evidence counts as this many simulations of the prior.
PRIOR_WEIGHT = 200
ADOPTED_WEIGHT = 50
#: How long a finished task's alphas get to be screened before it counts for or against its kind.
MATURE = timedelta(hours=24)
OPEN = ("proposed", "approved", "running")


class Planner:
    def __init__(self, state: AppState) -> None:
        self.state = state
        self._loop: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.last_run: str | None = None
        #: Rates adopted from your own record (see ``backtest.adopt``), by kind.
        self.priors: dict[str, float] = {}
        #: Settings that have worked best for you, by market (see ``analysis.learned_settings``).
        self.learned: dict[str, dict[str, Any]] = {}

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        if self._loop is None:
            self._loop = asyncio.create_task(self._run(), name="intel-planner")

    async def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None

    async def _run(self) -> None:
        await asyncio.sleep(30)  # the vault and catalog open first
        while True:
            cfg = await intel_settings.load(self.state.db)
            try:
                if cfg.auto_certify and self.state.client.connection.open:
                    await self.state.certifier.sweep()
                if cfg.autopilot and self.state.client.connection.open:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.log("error", "planner", f"Autopilot round failed: {exc}"[:300])
                log.exception("intel.tick_failed")
            await asyncio.sleep(max(300, cfg.interval_minutes * 60 if cfg.autopilot else 600))

    # -- log -------------------------------------------------------------

    async def log(
        self, level: str, area: str, message: str, data: dict[str, Any] | None = None
    ) -> None:
        async with self.state.db.session() as session:
            session.add(IntelEvent(level=level, area=area, message=message, data=data or {}))

    # -- what has been learned from finished tasks ----------------------

    async def track_record(self) -> dict[str, dict[str, float]]:
        async with self.state.db.session() as session:
            rows = (
                await session.scalars(
                    select(IntelTask)
                    .where(IntelTask.state == "done")
                    .order_by(IntelTask.finished_at)
                )
            ).all()
        out: dict[str, dict[str, float]] = {}
        for t in rows:
            # Its alphas are screened over hours after it finishes: before then "nothing
            # certified" would only mean "not screened yet", and would stop a good kind of work.
            if (
                t.finished_at
                and utcnow() - _aware(t.finished_at) < MATURE
                and (t.result or {}).get("alphaIds")
            ):
                continue
            r = out.setdefault(t.kind, {"tasks": 0, "cost": 0, "certified": 0, "dry": 0})
            r["tasks"] += 1
            r["cost"] += (t.result or {}).get("simulated") or t.cost or 0
            got = (t.result or {}).get("certified") or 0
            r["certified"] += got
            r["dry"] = 0 if got else r["dry"] + 1  # consecutive, oldest first
        return out

    def expected(self, kind: str, record: dict[str, dict[str, float]]) -> float:
        adopted = getattr(self, "priors", {}).get(kind)
        prior = KINDS[kind][1] if adopted is None else adopted
        # An adopted prior already is your own record, so it is held more loosely.
        weight = PRIOR_WEIGHT if adopted is None else ADOPTED_WEIGHT
        r = record.get(kind)
        if not r:
            return prior
        return (r["certified"] + prior * weight) / (r["cost"] + weight)

    # -- proposing -------------------------------------------------------

    async def _scopes(self, cfg: intel_settings.IntelSettings) -> list[dict[str, Any]]:
        """Markets to explore: ones you already have alphas in first, then the rest with data."""
        rows = await self.state.catalog.query(
            "SELECT region, delay, universe, count(*) AS fields FROM data_field GROUP BY 1, 2, 3"
        )
        mine = {
            (r["region"], r["delay"], r["universe"]): r["n"]
            for r in await self.state.catalog.query(
                "SELECT region, delay, universe, count(*) AS n FROM alpha GROUP BY 1, 2, 3"
            )
        }
        scopes = [
            {
                "region": r["region"],
                "delay": r["delay"],
                "universe": r["universe"],
                "fields": r["fields"],
                "mine": mine.get((r["region"], r["delay"], r["universe"]), 0),
            }
            for r in rows
            if not cfg.regions or r["region"] in cfg.regions
        ]
        # Markets where a pyramid is still unlit come first, by how much they are worth; then the
        # markets you already know. With no pyramid data this is the old order.
        value: dict[tuple[str, int], float] = {}
        if cfg.pyramid_aware:
            for r in await genius.ranked(self.state):
                if r["action"] != "lit":
                    k = (r["region"], r["delay"])
                    value[k] = value.get(k, 0.0) + r["weight"]
        for s in scopes:
            s["pyramidValue"] = round(value.get((s["region"], s["delay"]), 0.0), 3)
        scopes.sort(key=lambda s: (-s["pyramidValue"], -s["mine"], -s["fields"]))
        return scopes

    def _base(self, region: str) -> dict[str, Any]:
        """Default settings, replaced by what has worked best for you in this market."""
        return {**templates.DEFAULT_SETTINGS, **getattr(self, "learned", {}).get(region, {})}

    async def propose(self) -> list[IntelTask]:
        """Run the analysis and store every new proposal. Returns the ones just created."""
        async with self._lock:
            cfg = await intel_settings.load(self.state.db)
            self.priors = await kv.get(self.state.db, "intel:priors", {})
            try:
                self.learned = await analysis.learned_settings(self.state)
            except Exception:  # noqa: BLE001 - learning is an extra; defaults still work
                self.learned = {}
            record = await self.track_record()
            known = await analysis.known_keys(self.state)
            proposals: list[dict[str, Any]] = []

            cands = await self.state.certifier.candidates(60)
            if cands:
                proposals.append(
                    self._p(
                        "certify_candidates",
                        f"Screen {len(cands)} candidate alpha(s) with BRAIN",
                        "Nothing refuses these, but BRAIN's submission check and self/production "
                        "correlation have not been read, so they cannot be called submittable yet. "
                        "Costs no simulations.",
                        {"alphaIds": [str(r["alpha_id"]) for r in cands]},
                        0,
                        "planner",
                        record,
                        key="certify",
                    )
                )

            quick = await analysis.quick_unverified(self.state, cfg.task_size)
            if quick:
                items = [
                    (q["expression"], q["settings"], f"Quick Sharpe {q['sharpe']:.2f}")
                    for q in quick
                ]
                proposals.append(
                    self._p(
                        "full_rerun_quick",
                        f"Re-run {len(items)} promising Quick alpha(s) in Full mode",
                        "Quick mode shows the figures but BRAIN never checks or accepts a Quick alpha. "
                        "These have Sharpe and Fitness worth a Full simulation.",
                        {"items": _pack(items)},
                        len(items),
                        "planner",
                        record,
                        key="quick:" + ",".join(sorted(q["alphaId"] for q in quick))[:150],
                    )
                )

            repairs: list[tuple[str, dict[str, Any], str]] = []
            sources = []
            for nm in await analysis.near_misses(self.state, 40):
                for e, s, why in nm["tries"][:3]:
                    if analysis.key_of(e, s) not in known and len(repairs) < cfg.task_size:
                        repairs.append((e, s, f"{nm['alphaId']}: {why}"))
                sources.append(nm["alphaId"])
            if repairs:
                proposals.append(
                    self._p(
                        "repair_near_misses",
                        f"Repair {len(sources)} near-miss alpha(s): {len(repairs)} variants",
                        "Each fails one or two fixable checks (turnover, fitness, concentration, "
                        "sub-universe Sharpe, a close self-correlation) or has the wrong sign. Moves are "
                        "settings and standard horizons only: no noise terms.",
                        {"items": _pack(repairs)},
                        len(repairs),
                        "planner",
                        record,
                        key="repair:" + ",".join(sorted(sources))[:150],
                    )
                )

            scopes = await self._scopes(cfg)
            for scope in scopes[:1]:
                classics = await self._classics(scope)
                if classics:
                    proposals.append(
                        self._p(
                            "classic_library",
                            f"Test {len(classics)} classic price-volume ideas in {scope["region"]} "
                            f"D{scope['delay']} {scope['universe']}",
                            "Reversal, momentum, VWAP gap, range position, volatility and liquidity ideas "
                            "you have not run. Crowded, so self-correlation decides them; each is a base "
                            "to repair or diversify.",
                            {"items": _pack(classics), "scope": scope},
                            len(classics),
                            "planner",
                            record,
                            key=f"classic:{scope["region"]}{scope['delay']}{scope['universe']}:"
                            + str(len(classics)),
                        )
                    )
            if cfg.pyramid_aware:
                lit = await self._light_pyramids(scopes, cfg.task_size)
                if lit:
                    items, picked = lit
                    names = ", ".join(
                        f"{p['region']} D{p['delay']} {p['categoryId']}" for p in picked
                    )
                    proposals.append(
                        self._p(
                            "light_pyramids",
                            f"Light {len(picked)} pyramid(s): {names}",
                            "Pyramids with fewer than three submitted Alphas this quarter, ranked by "
                            "multiplier and how close each is to counting. Fresh, uncrowded fields in "
                            "each, so a submission also moves your Genius pyramid count.",
                            {"items": _pack(items), "pyramids": picked},
                            len(items),
                            "planner",
                            record,
                            key="pyramids:"
                            + ",".join(
                                f"{p['categoryId']}{p['region']}{p['delay']}" for p in picked
                            ),
                        )
                    )
            for scope in scopes[:2]:
                found = await self._explore(scope, cfg.task_size, cfg)
                if found:
                    items, fields = found
                    proposals.append(
                        self._p(
                            "explore_fields",
                            f"Explore {len(fields)} unused field(s) in {scope["region"]} "
                            f"D{scope['delay']} {scope['universe']}",
                            "Fields none of your alphas read, ranked by pyramid multiplier and how few "
                            "consultants have used them: new data is what breaks self-correlation.",
                            {"items": _pack(items), "scope": scope},
                            len(items),
                            "planner",
                            record,
                            key=f"explore:{scope["region"]}{scope['delay']}{scope['universe']}:"
                            + ",".join(fields)[:120],
                        )
                    )

            scanned = await themes.scan(self.state)
            for theme in scanned[:6]:
                if theme["coverage"] >= 0.5 or len(proposals) > 14:
                    continue
                built = await themes.theme_alphas(
                    self.state,
                    theme["theme"],
                    region=theme["region"],
                    delay=theme["delay"],
                    universe=theme["universe"],
                    limit=min(cfg.task_size, 60),
                    learned=self.learned.get(theme["region"]),
                )
                items = [(e, s, f"{why['field']} / {why['template']}") for e, s, why in built]
                if items:
                    proposals.append(
                        self._p(
                            "theme_alphas",
                            f"Theme '{theme['theme']}' in {theme['region']} D{theme['delay']}: "
                            f"{len(items)} alphas",
                            f"You read {theme['used']} of {theme['fields']} fields in this "
                            f"theme ({theme['coverage']:.0%}). Multiplier {theme['multiplier'] or 'n/a'}.",
                            {"items": _pack(items), "theme": theme["theme"]},
                            len(items),
                            "theme",
                            record,
                            key=f"theme:{theme['theme']}:{theme['region']}{theme['delay']}{theme['universe']}",
                        )
                    )

            from . import aqp

            cycle = aqp.current_cycle()
            if await aqp.needs_picks(self.state, cycle):
                proposals.append(
                    self._p(
                        "aqp_prepare",
                        f"Prepare the {cycle} AQP picks",
                        "You can tag up to 3 USA alphas this month and none is picked. The AQP score weighs "
                        "the description most, so this writes and pre-checks them. Nothing is tagged until "
                        "you confirm on the AQP screen.",
                        {"cycle": cycle},
                        0,
                        "aqp",
                        record,
                        key=f"aqp:{cycle}",
                    )
                )

            from . import spc

            if scanned and not await spc.has_recent(self.state):
                top = scanned[0]
                proposals.append(
                    self._p(
                        "spc_draft",
                        f"Draft an SPC entry on '{top['theme']}'",
                        "No SPC entry was started in the last two weeks. The assistant writes a thesis on "
                        "your strongest open theme, tests it, and gates it. It is only submitted if you "
                        "confirm on the SPC screen (or switched on automatic submission there).",
                        {"theme": top["theme"]},
                        0,
                        "spc",
                        record,
                        key=f"spc:{top['theme']}",
                    )
                )

            proposals = await self._spare_families(proposals, cfg.family_cap)
            created = await self._store(proposals)
            await self.log(
                "info",
                "planner",
                f"Analysis proposed {len(created)} new task(s).",
                {"considered": len(proposals), "candidates": len(cands)},
            )
            self.last_run = utcnow().isoformat()
            return created

    async def _spare_families(
        self, proposals: list[dict[str, Any]], cap: int
    ) -> list[dict[str, Any]]:
        """Drop expressions whose family you already hold, and say how many in each task.

        ``covered``: a submitted or certified alpha of the same idea exists. ``crowded``: ``cap``
        or more variants were already simulated. A task left with nothing is not proposed.
        """
        if not cap:
            return proposals
        existing = await families.existing(self.state)
        kept: list[dict[str, Any]] = []
        for p in proposals:
            items = p["params"].get("items")
            if not items:
                kept.append(p)
                continue
            scoped = [
                {"expression": i["e"], "region": i["s"].get("region"), "delay": i["s"].get("delay")}
                for i in items
            ]
            verdicts = families.check(scoped, existing, cap)
            keep = [i for i, v in zip(items, verdicts, strict=True) if v["action"] == "ok"]
            dropped = len(items) - len(keep)
            if not keep:
                continue
            if dropped:
                p["params"] = {**p["params"], "items": keep, "droppedFamilies": dropped}
                p["cost"] = len(keep) if p["cost"] else 0
                p["rationale"] += (
                    f" {dropped} idea(s) left out because their family is already covered or crowded."
                )
            kept.append(p)
        return kept

    def _p(
        self,
        kind: str,
        title: str,
        why: str,
        params: dict[str, Any],
        cost: int,
        origin: str,
        record: dict[str, dict[str, float]],
        *,
        key: str,
    ) -> dict[str, Any]:
        e = self.expected(kind, record)
        # Zero-cost work first, then yield per simulation.
        priority = 1000.0 if cost == 0 else round(e * 1000 + min(cost, 200) / 1000, 4)
        return {
            "kind": kind,
            "title": title,
            "rationale": why,
            "params": params,
            "cost": cost,
            "expected_yield": round(e, 4),
            "priority": priority,
            "origin": origin,
            "dedupe_key": f"{kind}|{key}",
        }

    async def _store(self, proposals: list[dict[str, Any]]) -> list[IntelTask]:
        created: list[IntelTask] = []
        async with self.state.db.session() as session:
            open_keys = set(
                (
                    await session.scalars(
                        select(IntelTask.dedupe_key).where(IntelTask.state.in_(OPEN))
                    )
                ).all()
            )
            # A rejected or finished proposal is not offered again for a week.
            recent = set(
                (
                    await session.scalars(
                        select(IntelTask.dedupe_key).where(
                            IntelTask.state.in_(("rejected", "done", "failed")),
                            IntelTask.created_at > utcnow() - timedelta(days=7),
                        )
                    )
                ).all()
            )
            for p in proposals:
                if p["dedupe_key"] in open_keys or p["dedupe_key"] in recent:
                    continue
                row = IntelTask(state="proposed", **p)
                session.add(row)
                created.append(row)
            await session.flush()
        return created

    async def _light_pyramids(
        self, scopes: list[dict[str, Any]], size: int
    ) -> tuple[list[tuple[str, dict[str, Any], str]], list[dict[str, Any]]] | None:
        """Fields for the best unlit pyramids that you can research and have no certified Alpha
        waiting for: the ones where more research is the missing piece."""
        targets = [r for r in await genius.ranked(self.state) if r["action"] == "research"][:3]
        if not targets:
            return None
        used = await themes.expression_fields(self.state)
        shapes = ("level", "change", "peer")
        per = max(1, size // (len(targets) * len(shapes)))
        items: list[tuple[str, dict[str, Any], str]] = []
        picked: list[dict[str, Any]] = []
        for t in targets:
            universe = next(
                (
                    s["universe"]
                    for s in sorted(scopes, key=lambda s: -s["fields"])
                    if s["region"] == t["region"] and s["delay"] == t["delay"]
                ),
                None,
            )
            if universe is None:
                continue
            rows = await self.state.catalog.query(
                "SELECT field_id, field_type, alpha_count, pyramid_multiplier FROM data_field "
                "WHERE region = ? AND delay = ? AND universe = ? AND category_id = ? "
                "AND field_type IN ('MATRIX', 'VECTOR') AND coalesce(coverage, 1) >= 0.5",
                [t["region"], t["delay"], universe, t["categoryId"]],
            )
            fresh = sorted(
                (r for r in rows if used[r["field_id"]] == 0), key=lambda r: r["alpha_count"] or 0
            )[:per]
            if not fresh:
                continue
            base = {
                "region": t["region"],
                "delay": t["delay"],
                "universe": universe,
                **self._base(t["region"]),
            }
            picked.append(t)
            for r in fresh:
                for name, expr in templates.for_field(r["field_id"], r["field_type"], only=shapes):
                    items.append(
                        (expr, base, f"pyramid {t['categoryId']} / {r['field_id']} / {name}")
                    )
        return (items, picked) if items else None

    async def _explore(
        self, scope: dict[str, Any], size: int, cfg: intel_settings.IntelSettings | None = None
    ) -> tuple[list[tuple[str, dict[str, Any], str]], list[str]] | None:
        rows = await self.state.catalog.query(
            "SELECT field_id, field_type, alpha_count, user_count, pyramid_multiplier, category_id "
            "FROM data_field "
            "WHERE region = ? AND delay = ? AND universe = ? AND field_type IN ('MATRIX', 'VECTOR') "
            "AND coalesce(coverage, 1) >= 0.5",
            [scope["region"], scope["delay"], scope["universe"]],
        )
        used = await themes.expression_fields(self.state)
        fresh = [r for r in rows if used[r["field_id"]] == 0]
        # Multiplier up, crowding down, and a pyramid still to light counts for more.
        weights = (
            genius.weights_of(await genius.ranked(self.state))
            if cfg is None or cfg.pyramid_aware
            else {}
        )

        def score(r: dict[str, Any]) -> float:
            base = (r["pyramid_multiplier"] or 1.0) / (1.0 + (r["alpha_count"] or 0) / 100.0)
            if not weights:
                return base
            key = (r["category_id"], scope["region"], int(scope["delay"]))
            return base * genius.field_factor(weights, key)

        fresh.sort(key=lambda r: -score(r))
        base = {
            "region": scope["region"],
            "delay": scope["delay"],
            "universe": scope["universe"],
            **self._base(scope["region"]),
        }
        # Six different shapes per field: level, change, peer-relative, reversion, trend, surprise.
        shapes = ("level", "change", "peer", "reversion", "trend", "surprise")
        n_templates = len(shapes)
        picked = fresh[: max(1, size // n_templates)]
        items = [
            (expr, base, f"{r['field_id']} / {name}")
            for r in picked
            for name, expr in templates.for_field(r["field_id"], r["field_type"], only=shapes)
        ]
        return (items, [r["field_id"] for r in picked]) if items else None

    async def _classics(self, scope: dict[str, Any]) -> list[tuple[str, dict[str, Any], str]]:
        """Classic price-volume expressions not yet run, if this scope has the price fields."""
        have = {
            r["field_id"]
            for r in await self.state.catalog.query(
                "SELECT field_id FROM data_field WHERE region = ? AND delay = ? AND universe = ? "
                "AND field_id IN ('close', 'open', 'high', 'low', 'volume', 'vwap', 'returns')",
                [scope["region"], scope["delay"], scope["universe"]],
            )
        }
        base = {
            "region": scope["region"],
            "delay": scope["delay"],
            "universe": scope["universe"],
            **self._base(scope["region"]),
        }
        known = await analysis.known_keys(self.state)
        out = []
        for name, expr in templates.PRICE_VOLUME:
            needs = set(re.findall(r"\b(close|open|high|low|volume|vwap|returns)\b", expr))
            if needs <= have and analysis.key_of(expr, base) not in known:
                out.append((expr, base, f"classic / {name}"))
        return out[:12]

    # -- deciding and running -------------------------------------------

    async def spent_last_day(self) -> int:
        async with self.state.db.session() as session:
            rows = (
                await session.scalars(
                    select(IntelTask).where(
                        IntelTask.started_at > utcnow() - timedelta(hours=24),
                        IntelTask.state.in_(("running", "done")),
                    )
                )
            ).all()
        return sum(t.cost for t in rows)

    async def room(self, cfg: intel_settings.IntelSettings) -> int:
        """Simulations autopilot may still queue: inside its own budget and the platform's
        remainder less the reserve."""
        from ..api.today import simulations_today

        left = int((await simulations_today(self.state))["remaining"])
        return max(
            0, min(cfg.daily_simulation_budget - await self.spent_last_day(), left - cfg.reserve)
        )

    async def decide(self, task_id: int, approve: bool, *, by: str = "user") -> IntelTask:
        async with self.state.db.session() as session:
            task = await session.get(IntelTask, task_id)
            if task is None:
                raise LookupError(task_id)
            if task.state != "proposed":
                raise ValueError(f"Task is {task.state}, not waiting for a decision.")
            task.state = "approved" if approve else "rejected"
            task.decided_by = by
            task.decided_at = utcnow()
        await self.log(
            "info",
            "decision",
            f"{by} {'approved' if approve else 'rejected'} task {task_id}: {task.title}",
        )
        return task

    async def execute(self, task_id: int) -> dict[str, Any]:
        """Run an approved task. Spending tasks start a Paste Alphas task and return at once;
        the outcome is read later by :meth:`settle`."""
        async with self.state.db.session() as session:
            task = await session.get(IntelTask, task_id)
            if task is None or task.state != "approved":
                raise ValueError("Only an approved task can run.")
            task.state, task.started_at = "running", utcnow()
            kind, params = task.kind, dict(task.params or {})
        try:
            result = await self._do(kind, params)
        except Exception as exc:
            async with self.state.db.session() as session:
                row = await session.get(IntelTask, task_id)
                row.state, row.finished_at, row.result = (
                    "failed",
                    utcnow(),
                    {"error": str(exc)[:400]},
                )
            await self.log("error", "run", f"Task {task_id} failed: {exc}"[:300])
            raise
        async with self.state.db.session() as session:
            row = await session.get(IntelTask, task_id)
            row.study_id = result.get("studyId")
            row.result = result
            if result.get("studyId") is None:
                row.state, row.finished_at = "done", utcnow()
        await self.log("info", "run", f"Task {task_id} started: {row.title}", result)
        return result

    async def _do(self, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        if kind == "certify_candidates":
            added = self.state.certifier.enqueue([str(a) for a in params.get("alphaIds", [])])
            return {"queued": added, "certified": 0}
        if kind == "aqp_prepare":
            from . import aqp

            return await aqp.prepare(self.state, str(params["cycle"]))
        if kind == "spc_draft":
            from . import spc

            cfg_spc = (await intel_settings.load(self.state.db)).spc
            made = await spc.create_from_brief(
                self.state,
                spc.Brief(theme=str(params["theme"]), n_stocks=cfg_spc.n_picks),
                run_it=True,
            )
            return {"spcId": made["id"], "passed": bool((made["run"] or {}).get("passed"))}
        items = [(i["e"], i["s"]) for i in params.get("items", [])]
        return await self._simulate(items)

    async def _simulate(self, items: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        from ..api import tools
        from ..labs.launch import add_study
        from ..labs.params import PASTE_ALPHAS, PasteParams
        from ..tools import settings_sampler

        text = templates.paste_text(items)
        found = await tools._paste_plan(self.state, text)
        if found["problems"]:
            raise ValueError(found["problems"][0])
        requests = found["requests"]
        first = requests[0].settings
        cores = min(4, self.state.engine.slots)
        added = await add_study(
            self.state,
            now=utcnow(),
            sampler=PASTE_ALPHAS,
            params=PasteParams(
                region=first.region,
                delay=first.delay,
                markets=len({tools.markets_of(r) for r in requests}),
                cores=cores,
            ),
            simulations=len(requests),
            batch_size=(cores + 1) * MULTI_SIMULATION_SIZE,
            template_source=text,
            template_name=f"Intelligence · {len(requests)} alphas",
            run=True,
            seeds=settings_sampler.seed_trials(requests),
        )
        skipped = len(items) - len(requests)
        return {
            "studyId": added.id,
            "studyName": added.name,
            "simulated": len(requests),
            "skipped": skipped,
            "certified": 0,
        }

    async def settle(self) -> int:
        """Close tasks whose study has finished: queue their alphas for screening and record how
        many ended certified (read again later by ``recount``)."""
        async with self.state.db.session() as session:
            running = (
                await session.scalars(
                    select(IntelTask).where(
                        IntelTask.state == "running", IntelTask.study_id.is_not(None)
                    )
                )
            ).all()
        closed = 0
        for t in running:
            async with self.state.db.session() as session:
                study = await session.get(Study, t.study_id)
                done = study is None or study.status in (StudyStatus.COMPLETE, StudyStatus.FAILED)
                ids = (
                    []
                    if not done
                    else [
                        a
                        for a in (
                            await session.scalars(
                                select(Trial.alpha_id).where(
                                    Trial.study_id == t.study_id, Trial.alpha_id.is_not(None)
                                )
                            )
                        ).all()
                        if a
                    ]
                )
            if not done:
                continue
            if self.state.certifier:
                self.state.certifier.enqueue([str(a) for a in ids])
            async with self.state.db.session() as session:
                row = await session.get(IntelTask, t.id)
                row.state, row.finished_at = "done", utcnow()
                row.result = {**(row.result or {}), "alphaIds": [str(a) for a in ids]}
            await self.log(
                "info", "outcome", f"Task {t.id} finished: {len(ids)} alpha(s) sent to screening."
            )
            closed += 1
        return closed

    async def recount(self) -> None:
        """Fill in how many of each finished task's alphas ended certified (screening takes a while)."""
        async with self.state.db.session() as session:
            rows = (await session.scalars(select(IntelTask).where(IntelTask.state == "done"))).all()
        for t in rows:
            ids = (t.result or {}).get("alphaIds")
            if not ids:
                continue
            got = len(await self.state.certifier.certified_ids(ids))
            if got != (t.result or {}).get("certified"):
                async with self.state.db.session() as session:
                    row = await session.get(IntelTask, t.id)
                    row.result = {**(row.result or {}), "certified": got}

    async def tick(self) -> dict[str, Any]:
        """One autopilot round: settle, propose, then run what the mode and the budget allow."""
        cfg = await intel_settings.load(self.state.db)
        await self.settle()
        await self.recount()
        await self.propose()
        record = await self.track_record()
        async with self.state.db.session() as session:
            tasks = (
                await session.scalars(
                    select(IntelTask)
                    .where(IntelTask.state == "proposed")
                    .order_by(IntelTask.priority.desc())
                )
            ).all()
            running = len(
                (
                    await session.scalars(select(IntelTask.id).where(IntelTask.state == "running"))
                ).all()
            )
        room, started, skipped = await self.room(cfg), [], []
        for t in tasks:
            spends = KINDS[t.kind][2]
            if cfg.mode == "approve" or (cfg.mode == "assist" and spends):
                continue
            if record.get(t.kind, {}).get("dry", 0) >= cfg.stop_after_dry_tasks and spends:
                skipped.append((t.id, "its last tasks certified nothing"))
                continue
            if spends and (running >= cfg.max_open_tasks or t.cost > room):
                skipped.append((t.id, "no room in the budget or open-task cap"))
                continue
            await self.decide(t.id, True, by="autopilot")
            try:
                await self.execute(t.id)
            except Exception:  # noqa: BLE001 - logged in execute; the round goes on
                continue
            started.append(t.id)
            if spends:
                running += 1
                room -= t.cost
        for tid, why in skipped:
            await self.log("info", "guardrail", f"Task {tid} not started: {why}.")
        finished = await self.finish(cfg) if cfg.mode == "auto" else []
        return {"started": started, "skipped": [s[0] for s in skipped], "finished": finished}

    async def finish(self, cfg: intel_settings.IntelSettings) -> list[str]:
        """The last step of the work that needs no simulations, in full autopilot: tag the AQP
        descriptions that passed every check and submit the SPC entries that passed every gate.
        Each is a separate switch that is off until you turn it on. An alpha is never submitted."""
        from . import aqp, spc

        done: list[str] = []
        if cfg.aqp.auto_apply:
            cycle = aqp.current_cycle(cfg.aqp.tag_prefix)
            try:
                kept = await kv.get(self.state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
                tagged = {a["alphaId"] for a in kept["applied"]}
                room = cfg.aqp.max_picks - len(tagged)
                ready = [k for k, d in kept["drafts"].items() if d["ok"] and k not in tagged][:room]
                if ready:
                    errors = await aqp.validate(self.state, cycle, ready)
                    if errors:
                        await self.log("warn", "aqp", "Not tagged: " + " ".join(errors[:3])[:280])
                    else:
                        res = await aqp.apply(self.state, cycle, ready)
                        done.append(f"aqp:{','.join(res['applied'])}")
                        await self.log("info", "aqp", f"Tagged {len(ready)} alpha(s) with {cycle}.")
            except Exception as exc:  # noqa: BLE001 - one step failing never stops the round
                await self.log("error", "aqp", f"Automatic AQP step failed: {exc}"[:300])
        if cfg.spc.auto_submit:
            try:
                from sqlalchemy import select as _select

                from ..db.models import SpcRun

                async with self.state.db.session() as session:
                    ids = list(
                        await session.scalars(_select(SpcRun.id).where(SpcRun.status == "ready"))
                    )
                for spc_id in ids:
                    check = await spc.preview(self.state, spc_id)
                    if not check["canSubmit"]:
                        break  # the daily cap, or the endpoint is not set up
                    await spc.submit(self.state, spc_id, confirm=True)
                    done.append(f"spc:{spc_id}")
                    await self.log("info", "spc", f"Submitted SPC entry {spc_id}.")
            except Exception as exc:  # noqa: BLE001
                await self.log("error", "spc", f"Automatic SPC submit failed: {exc}"[:300])
        return done


def _aware(value: Any) -> Any:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _pack(items: list[tuple[str, dict[str, Any], str]]) -> list[dict[str, Any]]:
    return [{"e": e, "s": s, "why": why} for e, s, why in items]


if __name__ == "__main__":
    p = Planner.__new__(Planner)
    rec = {"repair_near_misses": {"tasks": 3, "cost": 600, "certified": 30, "dry": 0}}
    assert abs(p.expected("repair_near_misses", rec) - (30 + 0.04 * 200) / 800) < 1e-9
    assert p.expected("theme_alphas", rec) == 0.01
    task = p._p("repair_near_misses", "t", "w", {}, 50, "planner", rec, key="k")
    assert task["dedupe_key"] == "repair_near_misses|k" and task["priority"] > 47
    free = p._p("certify_candidates", "t", "w", {}, 0, "planner", rec, key="c")
    assert free["priority"] == 1000.0
    assert _pack([("rank(x)", {"region": "USA"}, "why")]) == [
        {"e": "rank(x)", "s": {"region": "USA"}, "why": "why"}
    ]
    print("planner: all cases as expected")

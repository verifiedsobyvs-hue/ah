"""The Certifier: screens Alphas with BRAIN until they can honestly be called submittable.

The gate (:mod:`.gate`) only judges what it is given. This service gets it the evidence:
for one Alpha it runs whichever of BRAIN's submission check, self-correlation and
production-correlation reads are missing or stale, keeps each answer where the Alpha page
already looks for it (``check:{id}``, ``correlation:self:{id}``, ``correlation:prod:{id}``),
then records the verdict as an :class:`AlphaCertificate`.

None of it spends a simulation. It does spend BRAIN reads, so they are paced, stop while
the connection is closed, and back off when BRAIN says to.
"""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import select

from ..brain.errors import BrainError, BrainRateLimited
from ..db.models import AlphaCertificate, BrainCache, utcnow
from ..vault.yields import CLEAN, SUBMITTED, checks_of, verdict
from . import settings as intel_settings
from .gate import Correlation, Policy, Standing, evaluate, parse_correlation

if TYPE_CHECKING:
    from ..state import AppState

log = structlog.get_logger(__name__)

#: Seconds between two screenings: three BRAIN reads each, two of them Retry-After jobs.
PACE_SECONDS = 4.0
#: A certificate this close to going stale is screened again, so a listed Alpha is never
#: one that is about to lose its standing.
REFRESH_MARGIN_HOURS = 4.0
#: A refused Alpha is not asked about again for this long unless it changes.
REFUSED_COOLDOWN_HOURS = 12.0
MAX_ATTEMPTS = 6


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class Certifier:
    def __init__(self, state: AppState) -> None:
        self.state = state
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._queued: set[str] = set()
        self._worker: asyncio.Task[None] | None = None
        self._blocked_until = 0.0
        self.last_error: str | None = None

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._run(), name="intel-certifier")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None

    def enqueue(self, alpha_ids: list[str]) -> int:
        added = 0
        for alpha_id in alpha_ids:
            if alpha_id not in self._queued:
                self._queued.add(alpha_id)
                self._queue.put_nowait(alpha_id)
                added += 1
        return added

    @property
    def waiting(self) -> int:
        return len(self._queued)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            alpha_id = await self._queue.get()
            try:
                while not self.state.client.connection.open or loop.time() < self._blocked_until:
                    await asyncio.sleep(5)
                await self.screen(alpha_id)
            except asyncio.CancelledError:
                raise
            except BrainRateLimited as exc:
                self._blocked_until = loop.time() + (exc.retry_after or 60.0)
                self._queue.put_nowait(alpha_id)  # still queued: it is retried, not dropped
                continue
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.warning("certifier.failed", alpha_id=alpha_id, error=str(exc))
            self._queued.discard(alpha_id)
            await asyncio.sleep(PACE_SECONDS)

    # -- evidence --------------------------------------------------------

    async def _cached(self, key: str) -> BrainCache | None:
        async with self.state.db.session() as session:
            return await session.get(BrainCache, key)

    async def _keep(self, key: str, body: dict[str, Any]) -> datetime:
        now = utcnow()
        async with self.state.db.session() as session:
            await session.merge(BrainCache(key=key, body=body, fetched_at=now))
        return now

    async def policy(self) -> Policy:
        return (await intel_settings.load(self.state.db)).policy_settings.policy()

    async def standing(self, alpha_id: str, *, policy: Policy | None = None) -> Standing | None:
        """The verdict from what is stored, asking BRAIN nothing."""
        policy = policy or await self.policy()
        row = (await self.state.alphas.by_ids([alpha_id])).get(alpha_id)
        if row is None:
            return None
        check_row = await self._cached(f"check:{alpha_id}")
        # A check kept before the Alpha last changed is older than the Alpha; the stored
        # checks (refreshed by every backfill) are then the better copy.
        checks = (
            [
                c
                for c in ((check_row.body.get("is") or {}).get("checks") or [])
                if isinstance(c, dict)
            ]
            if check_row
            else checks_of(row.get("checks"))
        )
        corr: dict[str, Correlation | None] = {}
        for kind in ("self", "prod"):
            kept = await self._cached(f"correlation:{kind}:{alpha_id}")
            corr[kind] = (
                parse_correlation(
                    kept.body,
                    ceiling=policy.self_ceiling if kind == "self" else policy.prod_ceiling,
                    fetched_at=_aware(kept.fetched_at),
                )
                if kept
                else None
            )
        return evaluate(
            row,
            checks,
            self_corr=corr["self"],
            prod_corr=corr["prod"],
            checked_at=_aware(check_row.fetched_at) if check_row else None,
            policy=policy,
        )

    async def record(
        self,
        alpha_id: str,
        standing: Standing,
        *,
        error: str | None = None,
        attempted: bool = False,
    ) -> None:
        now = utcnow()
        async with self.state.db.session() as session:
            row = await session.get(AlphaCertificate, alpha_id)
            if row is None:
                row = AlphaCertificate(alpha_id=alpha_id, attempts=0)
                session.add(row)
            was = row.status
            row.status = "certified" if standing.certified else standing.status
            row.requirements = [r for r in standing.to_dict()["requirements"]]
            row.steps = list(standing.steps)
            row.self_correlation = standing.self_correlation
            row.prod_correlation = standing.prod_correlation
            row.evaluated_at = now
            if standing.certified and was != "certified":
                row.certified_at = now
            elif not standing.certified:
                row.certified_at = None
            row.attempts = (row.attempts or 0) + (1 if attempted else 0)
            row.last_error = error

    # -- screening -------------------------------------------------------

    async def screen(self, alpha_id: str, *, force: bool = False) -> Standing:
        """Run what is missing, then judge. Safe to call twice: finished steps are not repeated."""
        policy = await self.policy()
        standing = await self.standing(alpha_id, policy=policy)
        if standing is None:
            raise LookupError(f"{alpha_id} is not in the vault")
        if standing.status in ("submitted", "refused") and not force:
            await self.record(alpha_id, standing)
            return standing
        steps = set(standing.steps)
        if "full_simulation" in steps and not force:
            # Only a new simulation fixes that; nothing to ask BRAIN.
            await self.record(alpha_id, standing)
            return standing
        error: str | None = None
        try:
            if force or "submission_check" in steps:
                body = await self.state.endpoints.check_alpha(alpha_id)
                checks = ((body.get("is") or {}).get("checks")) or []
                if checks:
                    await self.state.alphas.save_checks(alpha_id, checks)
                    await self._keep(f"check:{alpha_id}", body)
            # Correlations only mean something once the checks are in: a refused Alpha is
            # not worth two Retry-After jobs.
            standing = await self.standing(alpha_id, policy=policy) or standing
            if standing.status != "refused" or force:
                standing_steps = set(standing.steps)
                for kind in ("self", "prod"):
                    if force or f"{kind}_correlation" in standing_steps:
                        corr = await self.state.endpoints.correlations(alpha_id, kind)
                        await self._keep(f"correlation:{kind}:{alpha_id}", corr)
        except BrainRateLimited:
            raise
        except BrainError as exc:
            error = exc.message
        standing = await self.standing(alpha_id, policy=policy) or standing
        await self.record(alpha_id, standing, error=error, attempted=True)
        return standing

    # -- reading what is certified --------------------------------------

    async def certified_ids(self, alpha_ids: list[str] | None = None) -> set[str]:
        """Alphas whose certificate is certified *and* still fresh under the current policy."""
        policy = await self.policy()
        horizon = utcnow() - timedelta(
            hours=min(policy.max_correlation_age_hours, policy.max_check_age_hours)
        )
        query = select(AlphaCertificate).where(AlphaCertificate.status == "certified")
        if alpha_ids is not None:
            query = query.where(AlphaCertificate.alpha_id.in_(alpha_ids))
        async with self.state.db.session() as session:
            rows = (await session.scalars(query)).all()
        return {r.alpha_id for r in rows if (_aware(r.evaluated_at) or horizon) >= _aware(horizon)}

    async def candidates(self, limit: int = 40) -> list[dict[str, Any]]:
        """Unsubmitted Full-mode Alphas that nothing refuses and that are not certified yet,
        best Sharpe first. These are what a screening pass works through."""
        rows = await self.state.catalog.query(
            f"SELECT alpha_id, sharpe, checks, simulation_mode FROM alpha a "  # noqa: S608
            f"WHERE NOT {SUBMITTED} AND a.checks IS NOT NULL AND a.sharpe IS NOT NULL "
            "ORDER BY a.sharpe DESC NULLS LAST LIMIT ?",
            [limit * 6],
        )
        clean = [
            r for r in rows if verdict(checks_of(r["checks"]), r.get("simulation_mode")) in CLEAN
        ]
        ids = [str(r["alpha_id"]) for r in clean]
        fresh = await self.certified_ids(ids)
        horizon = utcnow() - timedelta(hours=REFUSED_COOLDOWN_HOURS)
        async with self.state.db.session() as session:
            certs = {
                c.alpha_id: c
                for c in (
                    await session.scalars(
                        select(AlphaCertificate).where(AlphaCertificate.alpha_id.in_(ids))
                    )
                ).all()
            }
        out: list[dict[str, Any]] = []
        for r in clean:
            alpha_id = str(r["alpha_id"])
            cert = certs.get(alpha_id)
            if alpha_id in fresh:
                continue
            if (
                cert
                and cert.status == "refused"
                and (_aware(cert.evaluated_at) or horizon) > _aware(horizon)
            ):
                continue
            if cert and (cert.attempts or 0) >= MAX_ATTEMPTS and cert.status != "certified":
                continue
            out.append(r)
            if len(out) >= limit:
                break
        return out

    async def renewals(self, limit: int = 20) -> list[str]:
        """Certified Alphas whose standing is about to lapse: measured again before they do."""
        policy = await self.policy()
        life = min(policy.max_correlation_age_hours, policy.max_check_age_hours)
        cutoff = utcnow() - timedelta(hours=max(1.0, life - REFRESH_MARGIN_HOURS))
        async with self.state.db.session() as session:
            rows = (
                await session.scalars(
                    select(AlphaCertificate.alpha_id)
                    .where(
                        AlphaCertificate.status == "certified",
                        AlphaCertificate.evaluated_at < cutoff,
                    )
                    .limit(limit)
                )
            ).all()
        return [str(r) for r in rows]

    async def sweep(self, limit: int = 40) -> int:
        """Queue every Alpha that needs screening or renewing. Returns how many were added."""
        ids = [str(r["alpha_id"]) for r in await self.candidates(limit)] + await self.renewals()
        return self.enqueue(ids)

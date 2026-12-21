"""Intelligence tools: Osmosis, quality, families, Power Pool, calendar, planner record, live test."""

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import Field

from ..intel import (
    aqp,
    backtest,
    families,
    genius,
    osmosis,
    pool,
    quality,
    schedule,
    smoke,
    themes,
)
from ..intel import settings as intel_settings
from ..schemas import Out
from .deps import State, refuse

router = APIRouter(prefix="/api/intel", tags=["intelligence"])


@router.get("/osmosis")
async def osmosis_plan(
    state: State,
    max_alphas: int | None = Query(None, alias="maxAlphas", ge=1, le=100),
    method: str | None = None,
) -> dict[str, Any]:
    """This week's points plan per scope. Computed from stored daily PnL; nothing is sent to BRAIN."""
    if method is not None and method not in osmosis.METHODS:
        raise refuse(422, "bad_method", f"Method must be one of {', '.join(osmosis.METHODS)}.")
    return await osmosis.plan(state, max_alphas=max_alphas, method=method)


@router.get("/osmosis.csv", response_class=PlainTextResponse)
async def osmosis_csv(
    state: State,
    max_alphas: int | None = Query(None, alias="maxAlphas", ge=1, le=100),
    method: str | None = None,
) -> PlainTextResponse:
    result = await osmosis.plan(state, max_alphas=max_alphas, method=method)
    return PlainTextResponse(
        osmosis.to_csv(result),
        headers={"Content-Disposition": 'attachment; filename="osmosis-plan.csv"'},
    )


@router.get("/quality")
async def quality_scores(state: State, limit: int = Query(60, ge=1, le=300)) -> dict[str, Any]:
    """Quality of every certified alpha and every candidate awaiting screening."""
    certified = await state.certifier.certified_ids()
    waiting = [str(c["alpha_id"]) for c in await state.certifier.candidates(limit)]
    ids = list(dict.fromkeys([*certified, *waiting]))[:limit]
    rows = await quality.scores(state, ids)
    return {
        "alphas": rows,
        "weights": quality.WEIGHTS,
        "note": "Score is 0 to 100 over the parts that have data; a part with no data is left out, not scored as zero.",
    }


@router.get("/families")
async def family_list(
    state: State, min_size: int = Query(2, alias="minSize", ge=1, le=20)
) -> dict[str, Any]:
    cfg = await intel_settings.load(state.db)
    found = await families.families(state, min_size=min_size)
    return {"families": found[:100], "total": len(found), "cap": cfg.family_cap}


class FamilyItem(Out):
    expression: str = Field(min_length=1, max_length=4000)
    region: str = "USA"
    delay: int = 1


class FamilyCheck(Out):
    items: list[FamilyItem] = Field(min_length=1, max_length=200)


@router.post("/families/check")
async def family_check(body: FamilyCheck, state: State) -> dict[str, Any]:
    """Before you simulate: which of these ideas a family of yours already holds."""
    cfg = await intel_settings.load(state.db)
    cap = cfg.family_cap
    got = families.check([i.model_dump() for i in body.items], await families.existing(state), cap)
    return {"results": got, "cap": cap}


@router.get("/power-pool")
async def power_pool(state: State) -> dict[str, Any]:
    return await pool.tracker(state)


@router.get("/calendar")
async def calendar(state: State) -> dict[str, Any]:
    cfg = await intel_settings.load(state.db)
    thresholds = {k: (v[0], v[1], v[2]) for k, v in cfg.genius_thresholds.items() if len(v) == 3}
    status = await genius.live(state, thresholds)
    nxt = status.get("next")
    now = datetime.now(UTC)
    return schedule.build(
        now.date(),
        signals_gap=(nxt["signals"]["gap"] if nxt else None),
        pyramids_gap=(nxt["pyramids"]["gap"] if nxt else None),
        next_level=(nxt["level"] if nxt else None),
        osmosis_lock=osmosis.next_lock(
            now, cfg.osmosis.lock_weekday, cfg.osmosis.lock_hour, cfg.osmosis.lock_minute
        ),
        windows=themes.known_windows(now.date()),
        aqp_cycle=aqp.current_cycle(cfg.aqp.tag_prefix, now.date()),
    ) | {"genius": {"level": status["current"], "reachable": status["reachable"]}}


@router.get("/backtest")
async def planner_record(state: State) -> dict[str, Any]:
    return await backtest.report(state)


@router.post("/backtest/adopt")
async def adopt_priors(state: State) -> dict[str, Any]:
    try:
        chosen = await backtest.adopt(state)
    except ValueError as exc:
        raise refuse(409, "too_early", str(exc)) from exc
    return {"adopted": chosen}


@router.post("/backtest/reset")
async def reset_priors(state: State) -> dict[str, Any]:
    await backtest.reset(state)
    return {"adopted": {}}


class SmokeRequest(Out):
    alpha_id: str | None = None
    aqp_alpha_id: str | None = None
    confirm_writes: bool = False
    simulate: bool = False


@router.get("/smoke")
async def smoke_last(state: State) -> dict[str, Any]:
    return {"last": await smoke.last(state), "scratchTag": smoke.SCRATCH_TAG}


@router.post("/smoke")
async def smoke_run(body: SmokeRequest, state: State) -> dict[str, Any]:
    """Check the BRAIN paths this app has not been run against. Writes only when confirmed."""
    if not state.client.connection.open:
        raise refuse(409, "not_connected", "Sign in to BRAIN first.")
    if (body.aqp_alpha_id or body.simulate) and not body.confirm_writes:
        raise refuse(
            409,
            "confirm_required",
            "Confirm the write steps: one edits an alpha's description and tags and puts them back, "
            "the other spends a simulation.",
        )
    return await asyncio.wait_for(
        smoke.run(
            state,
            alpha_id=body.alpha_id,
            aqp_alpha_id=body.aqp_alpha_id,
            confirm_writes=body.confirm_writes,
            simulate=body.simulate,
        ),
        timeout=600,
    )

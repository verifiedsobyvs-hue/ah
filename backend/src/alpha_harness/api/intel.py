"""Intelligence: the certified-submittable gate, the planner's tasks, themes, SPC and AQP."""

import asyncio
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..brain.errors import BrainError
from ..db.models import AlphaCertificate, IntelEvent, IntelTask, SpcRun
from ..intel import analysis, aqp, genius, kv, spc, themes
from ..intel import planner as planning
from ..intel import settings as intel_settings
from ..intel.ask import NoModel
from ..intel.settings import IntelSettings
from ..schemas import Out
from .deps import State, refuse

router = APIRouter(prefix="/api/intel", tags=["intelligence"])


def _task(t: IntelTask) -> dict[str, Any]:
    p = dict(t.params or {})
    items = p.pop("items", [])
    return {
        "id": t.id,
        "kind": t.kind,
        "label": planning.KINDS.get(t.kind, (t.kind,))[0],
        "title": t.title,
        "rationale": t.rationale,
        "cost": t.cost,
        "expectedYield": t.expected_yield,
        "priority": t.priority,
        "state": t.state,
        "origin": t.origin,
        "decidedBy": t.decided_by,
        "studyId": t.study_id,
        "result": t.result or {},
        "createdAt": t.created_at.isoformat() if t.created_at else None,
        "items": len(items),
        "preview": items[:5],
        "params": p,
    }


# -- settings ---------------------------------------------------------------


@router.get("/settings")
async def get_settings(state: State) -> IntelSettings:
    return await intel_settings.load(state.db)


@router.put("/settings")
async def put_settings(body: IntelSettings, state: State) -> IntelSettings:
    await intel_settings.save(state.db, body)
    return body


# -- certification ----------------------------------------------------------


@router.get("/certification")
async def certification(state: State) -> dict[str, Any]:
    async with state.db.session() as session:
        rows = (
            await session.scalars(
                select(AlphaCertificate).order_by(AlphaCertificate.evaluated_at.desc()).limit(200)
            )
        ).all()
    fresh = await state.certifier.certified_ids()
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return {
        "certified": len(fresh),
        "waiting": state.certifier.waiting,
        "counts": counts,
        "lastError": state.certifier.last_error,
        "rows": [
            {
                "alphaId": r.alpha_id,
                "status": r.status,
                "fresh": r.alpha_id in fresh,
                "selfCorrelation": r.self_correlation,
                "prodCorrelation": r.prod_correlation,
                "steps": r.steps,
                "requirements": r.requirements,
                "evaluatedAt": r.evaluated_at.isoformat() if r.evaluated_at else None,
                "lastError": r.last_error,
            }
            for r in rows[:100]
        ],
    }


class ScreenRequest(BaseModel):
    alpha_ids: list[str] = Field(default_factory=list, alias="alphaIds")
    sweep: bool = False

    model_config = {"populate_by_name": True}


@router.post("/certification/screen")
async def screen(body: ScreenRequest, state: State) -> dict[str, Any]:
    """Queue alphas (or every candidate) for BRAIN screening: the submission check and both correlations."""
    if not state.client.connection.open:
        raise refuse(
            409,
            "not_connected",
            "Sign in to BRAIN first: screening reads its checks and correlations.",
        )
    queued = state.certifier.enqueue(body.alpha_ids) if body.alpha_ids else 0
    if body.sweep:
        queued += await state.certifier.sweep()
    return {"queued": queued, "waiting": state.certifier.waiting}


@router.get("/certification/{alpha_id}")
async def standing(alpha_id: str, state: State) -> dict[str, Any]:
    s = await state.certifier.standing(alpha_id)
    if s is None:
        raise refuse(404, "not_found", "That alpha is not in the vault.")
    return s.to_dict()


# -- insights and tasks -------------------------------------------------------


@router.get("/insights")
async def insights(state: State) -> dict[str, Any]:
    from .today import simulations_today

    cands = await state.certifier.candidates(200)
    nm = await analysis.near_misses(state, 200)
    return {
        "funnel": {
            **await analysis.funnel(state),
            "candidates": len(cands),
            "certified": len(await state.certifier.certified_ids()),
        },
        "failures": await analysis.failure_histogram(state),
        "settings": await analysis.setting_effectiveness(state),
        "certification": await analysis.certification_funnel(state),
        "learned": await analysis.learned_settings(state),
        "nearMisses": len(nm),
        "quickUnverified": len(await analysis.quick_unverified(state, 200)),
        "themes": (await themes.scan(state))[:20],
        "themeWindows": themes.known_windows(),
        "trackRecord": await state.planner.track_record(),
        "quota": await simulations_today(state),
        "lastPlan": state.planner.last_run,
    }


@router.get("/genius")
async def genius_status(state: State) -> dict[str, Any]:
    """Genius level and pyramid targets, live from BRAIN. Reads only; spends no simulations."""
    cfg = await intel_settings.load(state.db)
    thresholds = {k: (v[0], v[1], v[2]) for k, v in cfg.genius_thresholds.items() if len(v) == 3}
    # Two independent sets of BRAIN reads: together they take as long as the slower one.
    status, ranked = await asyncio.gather(genius.live(state, thresholds), genius.ranked(state))
    return {
        **status,
        "pyramidAware": cfg.pyramid_aware,
        "targets": ranked[:40],
        "lit": sum(1 for r in ranked if r["action"] == "lit"),
        "researchable": len(ranked),
        "readyToLight": [r for r in ranked if r["action"] == "submit"][:10],
    }


@router.get("/tasks")
async def tasks(state: State, include_closed: bool = False) -> list[dict[str, Any]]:
    q = select(IntelTask).order_by(IntelTask.priority.desc(), IntelTask.id.desc()).limit(200)
    if not include_closed:
        q = q.where(IntelTask.state.in_(planning.OPEN))
    async with state.db.session() as session:
        return [_task(t) for t in (await session.scalars(q)).all()]


@router.post("/plan")
async def plan(state: State) -> dict[str, Any]:
    created = await state.planner.propose()
    return {"created": len(created)}


class Decision(BaseModel):
    approve: bool
    run: bool = True


@router.post("/tasks/{task_id}/decide")
async def decide(task_id: int, body: Decision, state: State) -> dict[str, Any]:
    try:
        await state.planner.decide(task_id, body.approve)
        if body.approve and body.run:
            if not state.client.connection.open:
                raise refuse(409, "not_connected", "Sign in to BRAIN before running tasks.")
            await state.planner.execute(task_id)
    except LookupError:
        raise refuse(404, "not_found", "No such task.") from None
    except ValueError as exc:
        raise refuse(409, "cannot_run", str(exc)) from exc
    async with state.db.session() as session:
        return _task(await session.get(IntelTask, task_id))


@router.post("/tick")
async def tick(state: State) -> dict[str, Any]:
    """One autopilot round now, whatever the switch says; the mode still decides what runs."""
    return await state.planner.tick()


@router.get("/events")
async def events(state: State, limit: int = 100) -> list[dict[str, Any]]:
    async with state.db.session() as session:
        rows = (
            await session.scalars(
                select(IntelEvent).order_by(IntelEvent.id.desc()).limit(min(limit, 500))
            )
        ).all()
    return [
        {"id": e.id, "at": e.at.isoformat(), "level": e.level, "area": e.area, "message": e.message}
        for e in rows
    ]


@router.get("/themes")
async def theme_list(state: State) -> dict[str, Any]:
    return {"themes": await themes.scan(state), "windows": themes.known_windows()}


# -- AQP --------------------------------------------------------------------


@router.get("/aqp")
async def aqp_state(state: State) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).aqp
    return await aqp.state_of(state, aqp.current_cycle(cfg.tag_prefix))


class AqpPrepare(BaseModel):
    alpha_ids: list[str] = Field(default_factory=list, alias="alphaIds")
    refresh: bool = True

    model_config = {"populate_by_name": True}


@router.post("/aqp/fetch")
async def aqp_fetch(state: State) -> dict[str, Any]:
    """Read your submitted alphas of the AQP region from BRAIN (read-only)."""
    try:
        return await aqp.fetch(state)
    except BrainError as exc:
        raise refuse(502, "brain", exc.message) from exc


@router.post("/aqp/prepare")
async def aqp_prepare(body: AqpPrepare, state: State) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).aqp
    try:
        return await aqp.prepare(
            state, aqp.current_cycle(cfg.tag_prefix), body.alpha_ids or None, refresh=body.refresh
        )
    except NoModel as exc:
        raise refuse(409, "no_model", str(exc)) from exc
    except ValueError as exc:
        raise refuse(409, "cannot_prepare", str(exc)) from exc


class AqpEdit(BaseModel):
    alpha_id: str = Field(alias="alphaId")
    text: str

    model_config = {"populate_by_name": True}


@router.post("/aqp/edit")
async def aqp_edit(body: AqpEdit, state: State) -> dict[str, Any]:
    """Check text you edited by hand against the same pre-checks (no assistant call)."""
    cfg = (await intel_settings.load(state.db)).aqp
    try:
        return await aqp.edit(state, aqp.current_cycle(cfg.tag_prefix), body.alpha_id, body.text)
    except ValueError as exc:
        raise refuse(409, "cannot_edit", str(exc)) from exc


class AqpApply(BaseModel):
    alpha_ids: list[str] = Field(alias="alphaIds")
    confirm: bool = False
    restore: bool = False

    model_config = {"populate_by_name": True}


@router.post("/aqp/check")
async def aqp_check(body: AqpApply, state: State) -> dict[str, Any]:
    """Every reason the batch could not be applied, judged on BRAIN's current copy. Writes nothing."""
    cfg = (await intel_settings.load(state.db)).aqp
    try:
        errors = await aqp.validate(state, aqp.current_cycle(cfg.tag_prefix), body.alpha_ids)
    except BrainError as exc:
        raise refuse(502, "brain", exc.message) from exc
    return {"ok": not errors, "errors": errors}


@router.post("/aqp/apply")
async def aqp_apply(body: AqpApply, state: State) -> dict[str, Any]:
    if not body.confirm:
        raise refuse(
            422, "confirm", "Applying tags and descriptions on BRAIN needs your confirmation."
        )
    cfg = (await intel_settings.load(state.db)).aqp
    try:
        return await aqp.apply(state, aqp.current_cycle(cfg.tag_prefix), body.alpha_ids)
    except ValueError as exc:
        raise refuse(409, "cannot_apply", str(exc)) from exc
    except BrainError as exc:
        raise refuse(502, "brain", exc.message) from exc


@router.post("/aqp/untag")
async def aqp_untag(body: AqpApply, state: State) -> dict[str, Any]:
    if not body.confirm:
        raise refuse(422, "confirm", "Removing the tag on BRAIN needs your confirmation.")
    cfg = (await intel_settings.load(state.db)).aqp
    try:
        return await aqp.untag(
            state, aqp.current_cycle(cfg.tag_prefix), body.alpha_ids, restore=body.restore
        )
    except BrainError as exc:
        raise refuse(502, "brain", exc.message) from exc


# -- SPC --------------------------------------------------------------------


def _spc(r: SpcRun, full: bool = False) -> dict[str, Any]:
    out = {
        "id": r.id,
        "name": r.name,
        "thesis": r.thesis,
        "status": r.status,
        "config": r.config or {},
        "picks": len(r.predictions or []),
        "chars": len(r.prompt or ""),
        "submission": r.submission or {},
        "updatedAt": r.updated_at.isoformat() if r.updated_at else None,
    }
    if full:
        out |= {
            "menu": r.menu,
            "prompt": r.prompt,
            "predictions": r.predictions,
            "rejected": r.rejected[:50],
        }
    return out


@router.get("/spc")
async def spc_list(state: State) -> dict[str, Any]:
    async with state.db.session() as session:
        rows = (await session.scalars(select(SpcRun).order_by(SpcRun.id.desc()).limit(50))).all()
    uni = spc.read_universe(spc.universe_path(state))
    cfg = (await intel_settings.load(state.db)).spc
    today = [
        d
        for d in await kv.get(state.db, "spc:submits", [])
        if d[:10] == spc.datetime.now(spc.UTC).date().isoformat()
    ]
    return {
        "runs": [_spc(r) for r in rows],
        "universe": len(uni),
        "universeSources": sorted({u["source"] for u in uni}),
        "submitConfigured": cfg.submit_path.startswith("/"),
        "submittedToday": len(today),
        "dailyLimit": cfg.max_submits_per_day,
    }


class SpcNew(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    thesis: str = Field(min_length=20)
    n_picks: int | None = Field(default=None, alias="nPicks")

    model_config = {"populate_by_name": True}


@router.post("/spc")
async def spc_new(body: SpcNew, state: State) -> dict[str, Any]:
    async with state.db.session() as session:
        row = SpcRun(
            name=body.name,
            thesis=body.thesis,
            status="draft",
            config={"nPicks": body.n_picks} if body.n_picks else {},
        )
        session.add(row)
        await session.flush()
        return _spc(row)


class SpcThemes(BaseModel):
    count: int = Field(default=5, ge=1, le=10)
    hint: str = ""


@router.post("/spc/themes")
async def spc_themes(body: SpcThemes, state: State) -> dict[str, Any]:
    """Theme ideas from the assistant. Nothing is filed."""
    try:
        return {"ideas": await spc.suggest_themes(state, body.count, body.hint)}
    except NoModel as exc:
        raise refuse(409, "no_model", str(exc)) from exc


class SpcDraft(BaseModel):
    theme: str = ""
    n_stocks: int = Field(default=20, ge=1, le=500, alias="nStocks")
    style: str = "long"
    notes: str = ""
    run: bool = False

    model_config = {"populate_by_name": True}


@router.post("/spc/draft")
async def spc_draft(body: SpcDraft, state: State) -> dict[str, Any]:
    """The assistant writes the title and thesis from a short brief and files the entry. With
    ``run`` it also builds, tests and gates it in the same call."""
    try:
        made = await spc.create_from_brief(
            state,
            spc.Brief(theme=body.theme, n_stocks=body.n_stocks, style=body.style, notes=body.notes),
            run_it=body.run,
        )
    except NoModel as exc:
        raise refuse(409, "no_model", str(exc)) from exc
    except ValueError as exc:
        raise refuse(409, "cannot_draft", str(exc)) from exc
    async with state.db.session() as session:
        return {**_spc(await session.get(SpcRun, made["id"])), "run": made["run"]}


@router.get("/spc/{spc_id}")
async def spc_get(spc_id: int, state: State) -> dict[str, Any]:
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
        if row is None:
            raise refuse(404, "not_found", "No such entry.")
        return _spc(row, full=True)


@router.post("/spc/{spc_id}/run")
async def spc_run(spc_id: int, state: State) -> dict[str, Any]:
    try:
        return await spc.run(state, spc_id)
    except NoModel as exc:
        raise refuse(409, "no_model", str(exc)) from exc
    except ValueError as exc:
        raise refuse(409, "cannot_run", str(exc)) from exc


@router.get("/spc/{spc_id}/package")
async def spc_package(spc_id: int, state: State) -> dict[str, str]:
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
    if row is None or row.status not in ("ready", "submitted"):
        raise refuse(409, "not_ready", "Only an entry that passed every gate has a package.")
    return spc.package(row)


class SpcSubmit(BaseModel):
    confirm: bool = False


@router.post("/spc/{spc_id}/submit")
async def spc_submit(spc_id: int, body: SpcSubmit, state: State) -> dict[str, Any]:
    try:
        return await spc.submit(state, spc_id, confirm=body.confirm)
    except ValueError as exc:
        raise refuse(409, "cannot_submit", str(exc)) from exc
    except BrainError as exc:
        raise refuse(502, "brain", exc.message) from exc


@router.get("/spc/{spc_id}/preview")
async def spc_preview(spc_id: int, state: State) -> dict[str, Any]:
    """The exact request a submit would send, and what would stop it. Sends nothing."""
    return await spc.preview(state, spc_id)


class SpcMark(BaseModel):
    status: str = Field(pattern="^(submitted|scored)$")
    note: str = ""


@router.post("/spc/{spc_id}/mark")
async def spc_mark(spc_id: int, body: SpcMark, state: State) -> dict[str, Any]:
    """Record that you filed it on BRAIN yourself (and, later, how it scored)."""
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
        if row is None:
            raise refuse(404, "not_found", "No such entry.")
        row.status = body.status
        row.submission = {**(row.submission or {}), "note": body.note, "manual": True}
        return _spc(row)


class UniverseCsv(BaseModel):
    csv: str


@router.post("/spc/universe/import")
async def universe_import(body: UniverseCsv, state: State) -> dict[str, int]:
    try:
        return spc.import_csv(state, body.csv)
    except ValueError as exc:
        raise refuse(422, "bad_csv", str(exc)) from exc


@router.post("/spc/universe/fetch")
async def universe_fetch(state: State) -> dict[str, int]:
    try:
        return await spc.fetch_universe(state)
    except Exception as exc:
        raise refuse(502, "fetch_failed", f"Could not fetch the universe: {exc}"[:300]) from exc


__all__ = ["Out", "router"]

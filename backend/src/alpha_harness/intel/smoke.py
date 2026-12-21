"""Live test: confirm the BRAIN paths this app has not been run against, one step at a time.

Read-only steps run on a click. Steps that change something on BRAIN (an alpha's description and
tags, one simulation) run only when you confirm them and name the alpha, and the AQP step puts
everything back: it writes a marked description and a scratch tag, reads both back, then restores
the original description and tags and reads those back too. Nothing here submits an alpha, and
this application has no way to.
"""

import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from ..brain.errors import BrainError
from . import kv

if TYPE_CHECKING:
    from ..state import AppState

SCRATCH_TAG = "ZZ_HARNESS_TEST"
MARK = "[Alpha Harness live test - safe to ignore]"
KEY = "smoke:last"
#: One cheap, well-known expression for the optional simulation step.
TEST_EXPRESSION = "rank(-ts_delta(close, 5))"


def step(id_: str, label: str, state: str, detail: str, ms: int = 0) -> dict[str, Any]:
    return {"id": id_, "label": label, "state": state, "detail": detail, "ms": ms}


async def _timed(
    id_: str, label: str, fn: Callable[[], Awaitable[tuple[str, str]]]
) -> dict[str, Any]:
    t = time.monotonic()
    try:
        state, detail = await fn()
    except BrainError as exc:
        state, detail = "fail", f"BRAIN said: {exc.message}"[:300]
    except Exception as exc:
        state, detail = "fail", f"{type(exc).__name__}: {exc}"[:300]
    return step(id_, label, state, detail, int((time.monotonic() - t) * 1000))


def verdict(steps: list[dict[str, Any]]) -> str:
    states = {s["state"] for s in steps}
    if "fail" in states:
        return "fail"
    return "pass" if "pass" in states else "skipped"


async def run(
    state: AppState,
    *,
    alpha_id: str | None = None,
    aqp_alpha_id: str | None = None,
    confirm_writes: bool = False,
    simulate: bool = False,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []

    async def session() -> tuple[str, str]:
        body = await state.endpoints.consultant_summary()
        return (
            ("pass", "Signed in; the consultant summary came back.")
            if body
            else (
                "fail",
                "BRAIN answered with nothing. Sign in, then run this again.",
            )
        )

    steps.append(await _timed("session", "BRAIN session", session))
    if steps[0]["state"] != "pass":
        for sid, label in (
            ("screen", "Screen one alpha"),
            ("aqp", "AQP write and restore"),
            ("sim", "One simulation"),
        ):
            steps.append(step(sid, label, "skip", "Needs a BRAIN session."))
        return await _finish(state, steps)

    async def catalog() -> tuple[str, str]:
        a = (await state.catalog.query("SELECT count(*) AS n FROM alpha"))[0]["n"]
        f = (await state.catalog.query("SELECT count(*) AS n FROM data_field"))[0]["n"]
        return ("pass" if a and f else "fail", f"{a:,} alphas and {f:,} fields in the vault.")

    steps.append(await _timed("catalog", "Vault and catalog", catalog))

    async def screen() -> tuple[str, str]:
        aid = alpha_id
        if not aid:
            cands = await state.certifier.candidates(1)
            aid = str(cands[0]["alpha_id"]) if cands else None
        if not aid:
            return (
                "skip",
                "No candidate to screen: name an alpha, or simulate one in Full mode first.",
            )
        s = await state.certifier.screen(aid, force=True)
        got = {r.id: r.state for r in s.requirements}
        need = [
            k
            for k in ("self_correlation", "prod_correlation")
            if got.get(k) in (None, "pending")
            or s.self_correlation is None
            and k == "self_correlation"
            or s.prod_correlation is None
            and k == "prod_correlation"
        ]
        if need:
            return "fail", f"{aid}: BRAIN did not return {', '.join(need)}. Status {s.status}."
        return "pass", f"{aid}: BRAIN's check and both correlations came back; status {s.status}."

    steps.append(await _timed("screen", "Screen one alpha (checks + both correlations)", screen))

    async def aqp() -> tuple[str, str]:
        if not aqp_alpha_id:
            return "skip", "Name an alpha to write to."
        if not confirm_writes:
            return (
                "skip",
                "Tick the confirmation: this temporarily edits that alpha's description and tags.",
            )
        body = await state.endpoints.alpha_body(aqp_alpha_id)
        if body.get("status") not in ("UNSUBMITTED", "ACTIVE"):
            return (
                "fail",
                f"{aqp_alpha_id} is {body.get('status')}; use an unsubmitted or active alpha.",
            )
        old_desc = (body.get("regular") or {}).get("description")
        old_tags = [t for t in body.get("tags") or [] if isinstance(t, str)]
        problem = None
        try:
            await state.endpoints.update_alpha(
                aqp_alpha_id, {"regular": {"description": f"{MARK} {old_desc or ''}".strip()}}
            )
            await state.endpoints.update_alpha(aqp_alpha_id, {"tags": [*old_tags, SCRATCH_TAG]})
            back = await state.endpoints.alpha_body(aqp_alpha_id)
            if MARK not in str((back.get("regular") or {}).get("description")):
                problem = "the description did not read back"
            elif SCRATCH_TAG not in (back.get("tags") or []):
                problem = "the scratch tag did not read back"
        finally:  # always put it back, even when a read failed
            await state.endpoints.update_alpha(
                aqp_alpha_id, {"regular": {"description": old_desc or ""}}
            )
            await state.endpoints.update_alpha(aqp_alpha_id, {"tags": old_tags})
        after = await state.endpoints.alpha_body(aqp_alpha_id)
        restored = (after.get("regular") or {}).get("description") in (
            old_desc,
            old_desc or None,
            "" if old_desc is None else old_desc,
        ) and SCRATCH_TAG not in (after.get("tags") or [])
        if problem:
            return (
                "fail",
                f"{aqp_alpha_id}: {problem}. Original restored: {'yes' if restored else 'CHECK ON BRAIN'}.",
            )
        if not restored:
            return (
                "fail",
                f"{aqp_alpha_id}: written and read back, but restoring could not be confirmed. Check its description and tags on BRAIN.",
            )
        return "pass", f"{aqp_alpha_id}: description and tag written, read back, and restored."

    steps.append(await _timed("aqp", "AQP write, read back, restore", aqp))

    async def sim() -> tuple[str, str]:
        if not simulate:
            return "skip", "Not requested."
        if not confirm_writes:
            return "skip", "Tick the confirmation: this spends one simulation."
        from .planner import Planner  # the planner owns the paste path

        scope = (
            await state.catalog.query(
                "SELECT region, delay, universe FROM data_field WHERE field_id = 'close' LIMIT 1"
            )
        ) or []
        if not scope:
            return "fail", "No market with a `close` field is downloaded."
        r = scope[0]
        from . import templates

        res = await Planner(state)._simulate(
            [
                (
                    TEST_EXPRESSION,
                    {
                        "region": r["region"],
                        "delay": r["delay"],
                        "universe": r["universe"],
                        **templates.DEFAULT_SETTINGS,
                    },
                )
            ]
        )
        return (
            "pass",
            f"Queued {res['simulated']} simulation as study {res['studyName']}; check the Tasks screen for its result.",
        )

    steps.append(await _timed("sim", "One simulation through the pasted-alpha path", sim))
    return await _finish(state, steps)


async def _finish(state: AppState, steps: list[dict[str, Any]]) -> dict[str, Any]:
    from ..db.models import utcnow

    out = {"verdict": verdict(steps), "steps": steps, "ranAt": utcnow().isoformat()}
    await kv.put(state.db, KEY, out)
    return out


async def last(state: AppState) -> dict[str, Any] | None:
    return await kv.get(state.db, KEY, None)


if __name__ == "__main__":
    import asyncio

    assert verdict([step("a", "A", "pass", ""), step("b", "B", "skip", "")]) == "pass"
    assert verdict([step("a", "A", "pass", ""), step("b", "B", "fail", "")]) == "fail"
    assert verdict([step("a", "A", "skip", "")]) == "skipped"

    class Boom(BrainError):
        def __init__(self) -> None:
            self.message = "no"

    async def good() -> tuple[str, str]:
        return "pass", "ok"

    async def bad() -> tuple[str, str]:
        raise ValueError("x")

    async def main() -> None:
        r = await _timed("g", "G", good)
        assert r["state"] == "pass" and r["detail"] == "ok"
        r = await _timed("b", "B", bad)
        assert r["state"] == "fail" and "ValueError" in r["detail"]

    asyncio.run(main())
    print("smoke: all cases as expected")

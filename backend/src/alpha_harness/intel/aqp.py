"""Alpha Quality Project: choose, describe and tag this month's best USA alphas.

Follows the reference design: a cycle tag ``AQP<YYYYMM>`` (never reused), at most three alphas
per cycle, picks ranked by how describable and how robust out of sample they are, a written
description whose every field and operator is named literally, an AI judge, and an all-or-
nothing apply that you confirm. BRAIN's scoring is its own; this only prepares and checks.

Apply order matters: the description is saved first and the tag last, because the tag is the
step that enrols the alpha and cannot be taken back cleanly.
"""

import re
from datetime import date
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from ..brain.errors import BrainError
from . import ask, kv, templates
from . import settings as intel_settings

if TYPE_CHECKING:
    from ..state import AppState

_OPERATOR = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_WORD = re.compile(r"[a-z0-9_]+")

WRITER = (
    "You write the idea description for a WorldQuant BRAIN alpha. Explain the economic hypothesis "
    "(why the signal should predict returns), what each data field measures, how the operators "
    "transform it, and what makes it different from common signals. Name EVERY data field and EVERY "
    "operator of the expression exactly as written. Plain prose, no markdown, no invented results."
)
JUDGE = (
    "You grade a BRAIN alpha description against its expression. Score 1-10 each: match (does it "
    "describe what the expression actually computes), uniqueness (is the idea specific rather than "
    "generic), hypothesis (is there a credible economic reason). List concrete issues."
)


class Written(BaseModel):
    description: str


class Grade(BaseModel):
    match: int = Field(ge=1, le=10)
    uniqueness: int = Field(ge=1, le=10)
    hypothesis: int = Field(ge=1, le=10)
    issues: list[str] = Field(default_factory=list)


def current_cycle(prefix: str = "AQP", today: date | None = None) -> str:
    today = today or date.today()
    return f"{prefix}{today:%Y%m}"


def operators_in(expression: str) -> list[str]:
    return sorted({m.group(1) for m in _OPERATOR.finditer(expression)})


def missing_terms(description: str, expression: str, fields: set[str] | None = None) -> list[str]:
    """Fields and operators of the expression the description never names, literally."""
    text = description.casefold()
    terms = sorted(
        (fields if fields is not None else templates.fields_in(expression))
        | set(operators_in(expression))
    )
    return [t for t in terms if t.casefold() not in text]


def similarity(a: str, b: str) -> float:
    """Jaccard of word trigrams: how alike two descriptions read."""

    def grams(s: str) -> set[tuple[str, ...]]:
        w = _WORD.findall(s.casefold())
        return {tuple(w[i : i + 3]) for i in range(max(0, len(w) - 2))}

    x, y = grams(a), grams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def rank_score(row: dict[str, Any]) -> tuple[float, str]:
    """``(score, basis)``: describable (few fields and operators) and robust out of sample."""
    expr = str(row.get("expression") or "")
    ops, fields = len(operators_in(expr)), len(templates.fields_in(expr))
    describable = 1.0 / (1.0 + ops / 6.0 + max(0, fields - 1) / 3.0)
    test, sharpe = row.get("test_sharpe"), row.get("sharpe") or 0.0
    # The vault holds no live out-of-sample Sharpe; the held-out test years are the nearest
    # honest stand-in, and a plain fraction of in-sample is labelled as the guess it is.
    oos, basis = (test, "test") if isinstance(test, int | float) else (sharpe * 0.5, "estimated")
    return round(0.4 * describable + 0.6 * max(0.0, min(oos / 2.0, 1.0)), 4), basis


async def candidates(state: AppState, cycle: str, limit: int = 12) -> list[dict[str, Any]]:
    cfg = (await intel_settings.load(state.db)).aqp
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, sharpe, test_sharpe, fitness, tags, region, status FROM alpha "
        "WHERE status = 'ACTIVE' AND region = ? AND expression IS NOT NULL",
        [cfg.region],
    )
    out = []
    for r in rows:
        tags = r.get("tags") or "[]"
        if cycle in str(tags):
            continue
        score, basis = rank_score(r)
        out.append(
            {
                "alphaId": str(r["alpha_id"]),
                "expression": r["expression"],
                "sharpe": r["sharpe"],
                "testSharpe": r["test_sharpe"],
                "score": score,
                "basis": basis,
                "operators": len(operators_in(r["expression"])),
                "fields": len(templates.fields_in(r["expression"])),
            }
        )
    out.sort(key=lambda c: -c["score"])
    return out[:limit]


async def state_of(state: AppState, cycle: str) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    return {
        "cycle": cycle,
        "maxPicks": cfg.max_picks,
        "drafts": kept["drafts"],
        "applied": kept["applied"],
        "candidates": await candidates(state, cycle),
    }


async def needs_picks(state: AppState, cycle: str) -> bool:
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    cfg = (await intel_settings.load(state.db)).aqp
    return (
        len(kept["applied"]) < cfg.max_picks
        and not kept["drafts"]
        and bool(await candidates(state, cycle, 1))
    )


async def describe(state: AppState, alpha_id: str, *, extra: str = "") -> dict[str, Any]:
    """Write, check and grade one alpha's description, rewriting up to ``max_rounds`` times."""
    cfg = (await intel_settings.load(state.db)).aqp
    row = (await state.alphas.by_ids([alpha_id])).get(alpha_id)
    if row is None:
        raise LookupError(alpha_id)
    expr = str(row["expression"])
    fields = templates.fields_in(expr)
    known = await state.queries.described(sorted(fields), str(row.get("region")))
    facts = "\n".join(
        f"- {f}: {(known.get(f) or {}).get('description') or 'no description'}"
        for f in sorted(fields)
    )
    base = (
        f"Expression: {expr}\nOperators: {', '.join(operators_in(expr))}\nFields:\n{facts}\n"
        f"Write at least {cfg.min_description_chars} characters.{extra}"
    )
    tokens, problems, text, grade = 0, [], "", None
    for rnd in range(cfg.max_rounds + 1):
        user = base + (
            f"\n\nFix these problems from your last attempt: {'; '.join(problems)}\n\nLast attempt:\n{text}"
            if problems
            else ""
        )
        written, t = await ask.ask_json(
            state.llm, Written, system=WRITER, user=user, temperature=0.4
        )
        tokens, text = tokens + t, written.description.strip()
        problems = []
        if len(text) < cfg.min_description_chars:
            problems.append(f"only {len(text)} characters, need {cfg.min_description_chars}")
        if gone := missing_terms(text, expr, fields):
            problems.append("never names: " + ", ".join(gone))
        grade, t = await ask.ask_json(
            state.llm,
            Grade,
            system=JUDGE,
            user=f"Expression: {expr}\n\nDescription:\n{text}",
            temperature=0.0,
        )
        tokens += t
        low = {k: v for k, v in grade.model_dump().items() if k != "issues" and v < cfg.min_grade}
        if low:
            problems.append(f"judge scored {low}; issues: {'; '.join(grade.issues[:4])}")
        if not problems:
            break
    return {
        "alphaId": alpha_id,
        "expression": expr,
        "description": text,
        "chars": len(text),
        "grade": grade.model_dump() if grade else None,
        "problems": problems,
        "rounds": rnd + 1,
        "ok": not problems,
        "tokens": tokens,
    }


async def prepare(
    state: AppState, cycle: str, alpha_ids: list[str] | None = None
) -> dict[str, Any]:
    """Draft descriptions for the best picks (or the given ones), most distinct first. Saves
    drafts only; nothing is written to BRAIN."""
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    ids = alpha_ids or [c["alphaId"] for c in await candidates(state, cycle, cfg.max_picks * 2)]
    done: list[dict[str, Any]] = []
    for alpha_id in ids:
        if (
            len(kept["applied"]) + sum(1 for d in kept["drafts"].values() if d["ok"])
            >= cfg.max_picks
        ):
            break
        d = await describe(state, alpha_id)
        clash = max(
            (
                similarity(d["description"], o["description"])
                for o in kept["drafts"].values()
                if o["ok"]
            ),
            default=0.0,
        )
        if d["ok"] and clash > cfg.max_similarity:
            d["ok"], d["problems"] = False, [f"reads {clash:.0%} like another pick"]
        kept["drafts"][alpha_id] = d
        done.append(d)
    await kv.put(state.db, f"aqp:{cycle}", kept)
    return {
        "cycle": cycle,
        "drafted": len(done),
        "ready": sum(1 for d in done if d["ok"]),
        "certified": 0,
    }


async def apply(state: AppState, cycle: str, alpha_ids: list[str]) -> dict[str, Any]:
    """Tag and describe the chosen alphas. All-or-nothing in the checks, then one at a time."""
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    if len(kept["applied"]) + len(alpha_ids) > cfg.max_picks:
        raise ValueError(
            f"At most {cfg.max_picks} alphas per cycle; {len(kept['applied'])} already done."
        )
    bodies: dict[str, dict[str, Any]] = {}
    for a in alpha_ids:  # every precondition first, on BRAIN's current copy
        d = kept["drafts"].get(a)
        if not d or not d["ok"]:
            raise ValueError(f"{a} has no passing draft.")
        body = await state.endpoints.alpha_body(a)
        if body.get("status") != "ACTIVE":
            raise ValueError(f"{a} is {body.get('status')}, not ACTIVE.")
        if (body.get("settings") or {}).get("region") != cfg.region:
            raise ValueError(f"{a} is not a {cfg.region} alpha.")
        if cycle in (body.get("tags") or []):
            raise ValueError(f"{a} already carries {cycle}.")
        bodies[a] = body
    done: list[str] = []
    try:
        for a in alpha_ids:
            had = [t for t in bodies[a].get("tags") or [] if isinstance(t, str)]
            await state.endpoints.update_alpha(
                a, {"regular": {"description": kept["drafts"][a]["description"]}}
            )
            await state.endpoints.update_alpha(a, {"tags": [*had, cycle]})
            done.append(a)
            kept["applied"].append(
                {
                    "alphaId": a,
                    "backupDescription": ((bodies[a].get("regular") or {}).get("description")),
                }
            )
    except BrainError as exc:
        await kv.put(state.db, f"aqp:{cycle}", kept)
        raise ValueError(f"Stopped after {len(done)} of {len(alpha_ids)}: {exc.message}") from exc
    await kv.put(state.db, f"aqp:{cycle}", kept)
    return {"applied": done, "cycle": cycle}


if __name__ == "__main__":
    assert current_cycle("AQP", date(2026, 12, 19)) == "AQP202612"
    assert operators_in("rank(ts_delta(vec_avg(f1), 20))") == ["rank", "ts_delta", "vec_avg"]
    d = "We rank the ts_delta of f1 over 20 days."
    assert missing_terms(d, "rank(ts_delta(f1, 20))") == []
    assert missing_terms("We rank f1.", "rank(ts_delta(f1, 20))") == ["ts_delta"]
    assert (
        similarity("a b c d e f", "a b c d e f") == 1.0 and similarity("a b c d", "w x y z") == 0.0
    )
    simple = rank_score({"expression": "rank(f1)", "test_sharpe": 1.5, "sharpe": 1.6})[0]
    busy = rank_score(
        {"expression": "rank(ts_delta(group_rank(f1, f2), f3))", "test_sharpe": 1.5, "sharpe": 1.6}
    )[0]
    assert simple > busy and rank_score({"expression": "rank(f1)", "sharpe": 1.0})[1] == "estimated"
    print("aqp: all cases as expected")

"""Alpha Quality Project: fetch your submitted alphas, choose the best three, write each one's
description with the assistant, check it, and tag it on BRAIN.

Follows the reference design: a cycle tag ``AQP<YYYYMM>`` (an alpha is never tagged twice), at
most three alphas per cycle from different idea families, ranked 80% by how well they can be
explained and 20% by out-of-sample Sharpe, a five-part description that names every field,
operator and window of the expression, a literal coverage check plus an AI judge, and an
all-or-nothing apply that you confirm. BRAIN's own scoring is its own; this prepares and checks.

Apply order matters: the description is saved first and the tag last, because the tag is the
step that enrols the alpha and cannot be taken back cleanly. The old description and tags are
kept so one click can put them back.
"""

import re
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from ..brain.errors import BrainError
from ..brain.filters import AlphaQuery, Filter
from ..brain.schemas import Alpha
from . import ask, families, kv, templates
from . import settings as intel_settings

if TYPE_CHECKING:
    from ..state import AppState

_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"(?<![A-Za-z_\.])\d+(?:\.\d+)?")
_WORDS = re.compile(r"[a-z]{4,}")
_RESERVED = {"true", "false", "nan", "inf", "if", "else", "and", "or", "not", "in"}
PAGE = 100
POOL_KEY = "aqp:pool"
LEDGER_KEY = "aqp:ledger"

WRITER = (
    "You write the description of a WorldQuant BRAIN alpha for the Alpha Quality Project. Reviewers "
    "score it on: (1) MATCH - every field, operator, window, group and setting of the expression is "
    "explained, and the text says what the expression really computes, in evaluation order; "
    "(2) UNIQUENESS - it says what differs from the textbook version of this idea and from the other "
    "alphas listed; (3) HYPOTHESIS - a specific, testable economic or behavioural mechanism: who is "
    "wrong or paid, why the effect persists, in which regimes it fails, which sign and horizon to "
    "expect. Be concrete and accurate. Never claim anything the expression does not do. Do not invent "
    "facts about the data: use the field descriptions given. No marketing language, no performance "
    "numbers. Use the literal name of every field and every operator, and state every window length."
)
JUDGE = (
    "You are a strict reviewer of BRAIN alpha descriptions. Score each out of 10: match (it says "
    "exactly what the expression computes, field by field, operator by operator), uniqueness (it says "
    "what differs from the standard version and from the other alphas), hypothesis (specific, "
    "plausible, testable mechanism that names failure regimes). Be harsh: 7 is good, 9 is rare. List "
    "concrete gaps, most important first."
)


class Description(BaseModel):
    idea: str = Field(
        description="The hypothesis: mechanism, who is wrong or paid, expected sign and horizon (4 to 7 sentences)"
    )
    rationale_data: str = Field(
        description="One short paragraph per field: what it measures and why it is informative here"
    )
    rationale_operators: str = Field(
        description="The expression walked through in evaluation order, every operator and window explained"
    )
    different: str = Field(
        description="What differs from the textbook version of this idea and from the other alphas listed"
    )
    risks: str = Field(
        description="When it should fail, and what to expect in those regimes"
    )

    def render(self) -> str:
        return (
            f"Idea: {self.idea.strip()}\n\n"
            f"Rationale for data used: {self.rationale_data.strip()}\n\n"
            f"Rationale for operators used: {self.rationale_operators.strip()}\n\n"
            f"What makes it different: {self.different.strip()}\n\n"
            f"Expected behaviour and risks: {self.risks.strip()}"
        )


class Grade(BaseModel):
    match: int = Field(ge=0, le=10)
    uniqueness: int = Field(ge=0, le=10)
    hypothesis: int = Field(ge=0, le=10)
    gaps: list[str] = Field(default_factory=list)


# -- cycle, eligibility ---------------------------------------------------


def current_cycle(prefix: str = "AQP", today: date | None = None) -> str:
    return f"{prefix}{(today or date.today()):%Y%m}"


def is_cycle_tag(tag: str, prefix: str = "AQP") -> bool:
    return bool(re.fullmatch(rf"{re.escape(prefix)}\d{{6}}", tag or ""))


def eligibility(
    row: dict[str, Any], cycle: str, prefix: str, ledger: list[dict[str, Any]]
) -> tuple[str, str]:
    """``(state, reason)``: selected, eligible, used or excluded."""
    tags = [t for t in row.get("tags") or [] if isinstance(t, str)]
    if (row.get("type") or "REGULAR") != "REGULAR":
        return "excluded", "Only regular alphas can be described this way."
    if row.get("status") != "ACTIVE":
        return "excluded", "Not submitted yet, so it has no out-of-sample performance."
    if cycle in tags:
        return "selected", f"Tagged {cycle}."
    earlier = [t for t in tags if is_cycle_tag(t, prefix)] + [
        e["cycle"]
        for e in ledger
        if e.get("alphaId") == row["alphaId"] and e.get("cycle") != cycle
    ]
    if earlier:
        return "used", f"Already used in {sorted(set(earlier))[0]}: it cannot be tagged again."
    return "eligible", ""


# -- the literal "does it match the expression" check ---------------------


def expression_terms(code: str) -> tuple[list[str], list[str], list[str]]:
    """``(operators, fields and groups, numbers)`` a description has to cover. Assigned names and
    keyword arguments are not terms."""
    ops: list[str] = []
    names: list[str] = []
    assigned: set[str] = set()
    text = code or ""
    for m in _TOKEN.finditer(text):
        word, rest = m.group(0), text[m.end() :].lstrip()
        if rest.startswith("("):
            ops.append(word)
        elif rest.startswith("=") and not rest.startswith("=="):
            assigned.add(word)
        elif word.lower() not in _RESERVED:
            names.append(word)
    numbers = [n for n in _NUMBER.findall(text) if n not in ("0", "1")]
    return (
        list(dict.fromkeys(ops)),
        list(dict.fromkeys(n for n in names if n not in assigned)),
        list(dict.fromkeys(numbers)),
    )


def _mentions(text: str, term: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", text, re.I))


def coverage(description: str, code: str) -> dict[str, Any]:
    ops, names, numbers = expression_terms(code)
    terms = ops + names
    missing = [t for t in terms if not _mentions(description, t)]
    return {
        "terms": len(terms),
        "missing": missing,
        "missingNumbers": [n for n in numbers if not _mentions(description, n)],
        "share": 1.0 if not terms else round(1 - len(missing) / len(terms), 3),
    }


def missing_terms(description: str, expression: str, fields: set[str] | None = None) -> list[str]:
    """Fields and operators of the expression the description never names, literally."""
    return coverage(description, expression)["missing"]


def similarity(a: str, b: str) -> float:
    """Share of distinctive words two descriptions have in common."""
    x, y = set(_WORDS.findall(a.lower())), set(_WORDS.findall(b.lower()))
    return len(x & y) / len(x | y) if x | y else 0.0


def check_description(text: str, code: str, min_chars: int) -> dict[str, Any]:
    """The pre-checks that need no assistant: length and literal coverage of the expression."""
    cov = coverage(text, code)
    problems = []
    if len(text) < min_chars:
        problems.append(f"{len(text)} characters; at least {min_chars} are needed to explain every field and operator.")
    if cov["missing"]:
        problems.append("Does not name: " + ", ".join(cov["missing"]) + ".")
    if cov["missingNumbers"]:
        problems.append("Does not state the window lengths or constants: " + ", ".join(cov["missingNumbers"]) + ".")
    return {"ok": not problems, "problems": problems, "chars": len(text), **cov}


# -- ranking (a heuristic, not BRAIN's score) -----------------------------


def describability(row: dict[str, Any]) -> tuple[float, list[str]]:
    """0 to 1: how well this alpha can be explained accurately and distinctively."""
    score, why = 1.0, []
    ops, fields = row.get("operators") or 0, row.get("fields") or 0
    if ops > 12:
        score -= 0.35
        why.append(f"{ops} operators: hard to explain step by step")
    elif ops > 8:
        score -= 0.15
        why.append(f"{ops} operators")
    if fields > 3:
        score -= 0.15
        why.append(f"{fields} fields")
    sc = row.get("selfCorr")
    if isinstance(sc, int | float) and sc > 0.6:
        score -= 0.20
        why.append(f"close to another of your alphas ({sc:.2f})")
    return max(0.0, score), why


def performance(row: dict[str, Any]) -> tuple[float, float | None, str]:
    """0 to 1 from BRAIN's out-of-sample Sharpe when there is one, else a haircut estimate."""
    oos = row.get("osSharpe")
    if isinstance(oos, int | float):
        return max(0.0, min(1.0, oos / 2.0)), oos, "OS"
    test, ins = row.get("testSharpe"), row.get("sharpe")
    if isinstance(test, int | float):
        return max(0.0, min(1.0, test / 2.0)), test, "test"
    if isinstance(ins, int | float):
        return max(0.0, min(1.0, ins * 0.5 / 2.0)), ins * 0.5, "est."
    return 0.0, None, "none"


def score_row(row: dict[str, Any]) -> dict[str, Any]:
    d, why = describability(row)
    perf, sharpe, basis = performance(row)
    return {
        "describability": round(d, 3),
        "perf": round(perf, 3),
        "oos": sharpe,
        "basis": basis,
        "score": round(0.8 * d + 0.2 * perf, 4),
        "notes": "; ".join(why),
    }


def pick_best(rows: list[dict[str, Any]], n: int) -> list[str]:
    """The best ``n`` eligible alphas, from different idea families where there are enough."""
    pool = sorted(
        (r for r in rows if r["state"] in ("eligible", "selected")), key=lambda r: -r["score"]
    )
    picked: list[dict[str, Any]] = []
    for r in pool:
        if len(picked) < n and r["family"] not in {p["family"] for p in picked}:
            picked.append(r)
    for r in pool:  # too few families: fill with the next best
        if len(picked) < n and r not in picked:
            picked.append(r)
    return [r["alphaId"] for r in picked]


# -- fetching from BRAIN ---------------------------------------------------


def _row(a: Alpha) -> dict[str, Any] | None:
    expr = a.expression
    if not expr:
        return None
    s = a.settings
    oos = a.os.sharpe if a.os else None
    ins = a.in_sample
    selfc = None
    for block in (a.os, ins):
        if block and block.self_correlation is not None:
            selfc = block.self_correlation
            break
    return {
        "alphaId": a.id,
        "expression": expr,
        "description": (a.regular.description if a.regular else None) or "",
        "tags": [t for t in a.tags if isinstance(t, str)],
        "type": a.type.value if a.type else "REGULAR",
        "status": a.status,
        "region": s.region if s else None,
        "delay": s.delay if s else None,
        "settings": {
            k: getattr(s, k, None)
            for k in ("region", "universe", "delay", "neutralization", "decay", "truncation")
        }
        if s
        else {},
        "sharpe": ins.sharpe if ins else None,
        "osSharpe": oos,
        "testSharpe": a.test.sharpe if a.test else None,
        "selfCorr": selfc,
        "operators": len(templates.operators_in(expr)),
        "fields": len(templates.fields_in(expr)),
        "dateSubmitted": a.date_submitted.isoformat() if a.date_submitted else None,
    }


async def fetch(state: AppState, *, limit: int = 600) -> dict[str, Any]:
    """Read your submitted alphas of the AQP region straight from BRAIN and keep the snapshot."""
    cfg = (await intel_settings.load(state.db)).aqp
    rows: list[dict[str, Any]] = []
    offset = 0
    while offset < limit:
        page = await state.endpoints.list_alphas(
            AlphaQuery(
                limit=PAGE,
                offset=offset,
                order="-dateSubmitted",
                filters=[
                    Filter("status", "=", "ACTIVE"),
                    Filter("settings.region", "=", cfg.region),
                ],
                hidden=None,
            )
        )
        results = page.get("results") or []
        for raw in results:
            row = _row(Alpha.model_validate(raw))
            if row:
                rows.append(row)
        if len(results) < PAGE:
            break
        offset += PAGE
    snapshot = {"at": datetime.now(UTC).isoformat(), "region": cfg.region, "rows": rows}
    await kv.put(state.db, POOL_KEY, snapshot)
    return {"fetched": len(rows), "at": snapshot["at"], "region": cfg.region}


async def _pool(state: AppState) -> list[dict[str, Any]]:
    snap = await kv.get(state.db, POOL_KEY, None)
    if snap and snap.get("rows"):
        return list(snap["rows"])
    # Nothing fetched yet: fall back to what the local store already knows.
    cfg = (await intel_settings.load(state.db)).aqp
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, sharpe, test_sharpe, tags, region, delay, status FROM alpha "
        "WHERE status = 'ACTIVE' AND region = ? AND expression IS NOT NULL",
        [cfg.region],
    )
    out = []
    for r in rows:
        tags = r.get("tags") or "[]"
        tag_list = re.findall(r"[A-Za-z0-9_]+", str(tags))
        out.append(
            {
                "alphaId": str(r["alpha_id"]),
                "expression": r["expression"],
                "description": "",
                "tags": tag_list,
                "type": "REGULAR",
                "status": r["status"],
                "region": r["region"],
                "delay": r.get("delay"),
                "settings": {},
                "sharpe": r["sharpe"],
                "osSharpe": None,
                "testSharpe": r["test_sharpe"],
                "selfCorr": None,
                "operators": len(templates.operators_in(r["expression"])),
                "fields": len(templates.fields_in(r["expression"])),
            }
        )
    return out


async def candidates(state: AppState, cycle: str, limit: int = 12) -> list[dict[str, Any]]:
    cfg = (await intel_settings.load(state.db)).aqp
    ledger = await kv.get(state.db, LEDGER_KEY, [])
    drafts = (await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}}))["drafts"]
    rows = [r for r in await _pool(state) if r.get("region") == cfg.region]
    groups = families.group(
        [
            {
                "alphaId": r["alphaId"],
                "expression": r["expression"],
                "region": r.get("region"),
                "delay": r.get("delay"),
            }
            for r in rows
        ]
    )
    family_of = {i: g_i for g_i, g in enumerate(groups) for i in g}
    out = []
    for i, r in enumerate(rows):
        st, reason = eligibility(r, cycle, cfg.tag_prefix, ledger)
        d = drafts.get(r["alphaId"])
        out.append(
            {
                **{k: r[k] for k in ("alphaId", "expression", "sharpe", "osSharpe", "testSharpe", "selfCorr")},
                "operators": r["operators"],
                "fields": r["fields"],
                "state": st,
                "reason": reason,
                "family": family_of.get(i, i),
                "hasDraft": bool(d),
                "draftOk": bool(d and d.get("ok")),
                "descriptionChars": len(r.get("description") or ""),
                **score_row(r),
            }
        )
    order = {"selected": 0, "eligible": 1, "used": 2, "excluded": 3}
    out.sort(key=lambda c: (order[c["state"]], -c["score"]))
    return out[:limit] if limit else out


async def state_of(state: AppState, cycle: str) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    snap = await kv.get(state.db, POOL_KEY, None)
    rows = await candidates(state, cycle, 0)
    return {
        "cycle": cycle,
        "maxPicks": cfg.max_picks,
        "region": cfg.region,
        "fetchedAt": snap["at"] if snap else None,
        "drafts": kept["drafts"],
        "applied": kept["applied"],
        "suggested": pick_best(rows, cfg.max_picks),
        "candidates": rows[:20],
        "eligible": sum(1 for r in rows if r["state"] == "eligible"),
        "used": sum(1 for r in rows if r["state"] == "used"),
    }


async def needs_picks(state: AppState, cycle: str) -> bool:
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    cfg = (await intel_settings.load(state.db)).aqp
    return (
        len(kept["applied"]) < cfg.max_picks
        and not kept["drafts"]
        and bool(await candidates(state, cycle, 1))
    )


# -- writing the description ----------------------------------------------


async def describe(
    state: AppState, alpha_id: str, *, others: list[str] | None = None, extra: str = ""
) -> dict[str, Any]:
    """Write, pre-check and judge one alpha's description, rewriting on failure up to
    ``max_rounds`` times, each time with the measured gaps and the previous attempt."""
    cfg = (await intel_settings.load(state.db)).aqp
    pool = {r["alphaId"]: r for r in await _pool(state)}
    row = pool.get(alpha_id)
    if row is None:
        got = (await state.alphas.by_ids([alpha_id])).get(alpha_id)
        if got is None:
            raise LookupError(alpha_id)
        row = {
            "alphaId": alpha_id,
            "expression": got["expression"],
            "settings": {},
            "region": got.get("region"),
        }
    expr = str(row["expression"])
    fields = sorted(templates.fields_in(expr))
    known = await state.queries.described(fields, str(row.get("region")))
    facts = "\n".join(
        f"- {f}: {(known.get(f) or {}).get('description') or 'no description synced'}" for f in fields
    )
    peers = "\n".join(
        f"- {pool[o]['expression']}" for o in (others or []) if o != alpha_id and o in pool
    ) or "(none)"
    cfg_text = ", ".join(f"{k}={v}" for k, v in (row.get("settings") or {}).items() if v is not None)
    base = (
        f"Expression: {expr}\nSettings: {cfg_text or 'defaults'}\nFields:\n{facts}\n"
        f"Other alphas described this cycle (this one must be clearly different):\n{peers}\n"
        f"Write at least {cfg.min_description_chars} characters in total.{extra}"
    )
    tokens, text, gaps = 0, "", []
    result: dict[str, Any] = {}
    for rnd in range(1, cfg.max_rounds + 2):
        user = base + (
            "\n\nYOUR PREVIOUS ATTEMPT:\n" + text + "\n\nWHAT MUST CHANGE (measured; fix exactly "
            "these, keep what already works):\n" + "\n".join(f"- {g}" for g in gaps)
            if gaps
            else ""
        )
        written, t = await ask.ask_json(state.llm, Description, system=WRITER, user=user, temperature=0.4)
        text = written.render()
        check = check_description(text, expr, cfg.min_description_chars)
        grade, t2 = await ask.ask_json(
            state.llm,
            Grade,
            system=JUDGE,
            user=f"Expression: {expr}\nSettings: {cfg_text or 'defaults'}\nOther alphas this cycle:\n{peers}\n\nDESCRIPTION:\n{text}",
            temperature=0.0,
        )
        tokens += t + t2
        low = [
            n
            for n, v in (("match", grade.match), ("uniqueness", grade.uniqueness), ("hypothesis", grade.hypothesis))
            if v < cfg.min_grade
        ]
        gaps = list(check["problems"])
        if low:
            gaps.append(f"Judge scores below {cfg.min_grade}/10: {', '.join(low)}.")
        if low or check["problems"]:
            gaps += grade.gaps[:4]
        ok = check["ok"] and not low
        result = {
            "alphaId": alpha_id,
            "expression": expr,
            "description": text,
            "chars": len(text),
            "checks": check,
            "grade": {
                "match": grade.match,
                "uniqueness": grade.uniqueness,
                "hypothesis": grade.hypothesis,
                "gaps": grade.gaps[:4],
            },
            "problems": [] if ok else gaps,
            "rounds": rnd,
            "ok": ok,
            "tokens": tokens,
        }
        if ok:
            break
    return result


def recheck(text: str, expression: str, prior: dict[str, Any] | None, cfg: Any) -> dict[str, Any]:
    """The no-assistant pre-checks for text you edited. The judge's scores are kept but stale."""
    check = check_description(text, expression, cfg.min_description_chars)
    grade = (prior or {}).get("grade")
    ok = check["ok"] and bool(grade) and min(grade["match"], grade["uniqueness"], grade["hypothesis"]) >= cfg.min_grade
    return {
        **(prior or {}),
        "description": text,
        "chars": len(text),
        "checks": check,
        "ok": ok,
        "edited": True,
        "problems": check["problems"],
    }


async def edit(state: AppState, cycle: str, alpha_id: str, text: str) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    prior = kept["drafts"].get(alpha_id)
    if not prior:
        raise ValueError(f"{alpha_id} has no draft to edit. Prepare it first.")
    kept["drafts"][alpha_id] = recheck(text, prior["expression"], prior, cfg)
    await kv.put(state.db, f"aqp:{cycle}", kept)
    return kept["drafts"][alpha_id]


async def prepare(
    state: AppState, cycle: str, alpha_ids: list[str] | None = None, *, refresh: bool = True
) -> dict[str, Any]:
    """Fetch from BRAIN, choose the best picks (or take the given ones) and draft their
    descriptions. Saves drafts only; nothing is written to BRAIN."""
    cfg = (await intel_settings.load(state.db)).aqp
    fetched = None
    if refresh:
        try:
            fetched = await fetch(state)
        except BrainError as exc:
            fetched = {"error": exc.message}  # work from the last snapshot instead
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    slots = cfg.max_picks - len(kept["applied"])
    if slots <= 0:
        raise ValueError(f"{cycle} already has {cfg.max_picks} alphas applied.")
    rows = await candidates(state, cycle, 0)
    ids = alpha_ids or pick_best(rows, cfg.max_picks)
    ids = [i for i in ids if i not in {a["alphaId"] for a in kept["applied"]}][: slots + 2]
    done: list[dict[str, Any]] = []
    for alpha_id in ids:
        if sum(1 for d in kept["drafts"].values() if d["ok"]) + len(kept["applied"]) >= cfg.max_picks:
            break
        d = await describe(state, alpha_id, others=ids)
        clash = max(
            (
                similarity(d["description"], o["description"])
                for k, o in kept["drafts"].items()
                if o["ok"] and k != alpha_id
            ),
            default=0.0,
        )
        if d["ok"] and clash > cfg.max_similarity:
            d["ok"], d["problems"] = False, [f"reads {clash:.0%} like another pick"]
        d["similarity"] = round(clash, 3)
        kept["drafts"][alpha_id] = d
        done.append(d)
    await kv.put(state.db, f"aqp:{cycle}", kept)
    return {
        "cycle": cycle,
        "fetched": fetched,
        "picked": ids,
        "drafted": len(done),
        "ready": sum(1 for d in done if d["ok"]),
        "tokens": sum(d.get("tokens", 0) for d in done),
    }


# -- applying (description + tag, confirmed only) ---------------------------


async def validate(state: AppState, cycle: str, alpha_ids: list[str]) -> list[str]:
    """Every reason the batch cannot be applied, judged on BRAIN's own current copy. Nothing is
    written while this is not empty."""
    cfg = (await intel_settings.load(state.db)).aqp
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    ledger = await kv.get(state.db, LEDGER_KEY, [])
    errors: list[str] = []
    if not is_cycle_tag(cycle, cfg.tag_prefix):
        return [f"The cycle tag must look like {cfg.tag_prefix}YYYYMM (got {cycle!r})."]
    if not alpha_ids:
        return ["Pick at least one alpha."]
    if len(set(alpha_ids)) != len(alpha_ids):
        errors.append("The same alpha was picked twice.")
    if len(kept["applied"]) + len(set(alpha_ids)) > cfg.max_picks:
        errors.append(
            f"{cycle} allows {cfg.max_picks} alphas; {len(kept['applied'])} already done plus {len(set(alpha_ids))} new."
        )
    texts: dict[str, str] = {}
    for a in alpha_ids:
        d = kept["drafts"].get(a)
        if not d or not d["ok"]:
            errors.append(f"{a}: no passing draft.")
            continue
        texts[a] = d["description"]
        body = await state.endpoints.alpha_body(a)
        row = _row(Alpha.model_validate(body))
        if row is None:
            errors.append(f"{a}: BRAIN returned no expression.")
            continue
        if row["region"] != cfg.region:
            errors.append(f"{a}: not a {cfg.region} alpha.")
        st, reason = eligibility(row, cycle, cfg.tag_prefix, ledger)
        if st not in ("eligible",):
            errors.append(f"{a}: {reason or st}")
        chk = check_description(d["description"], row["expression"], cfg.min_description_chars)
        errors += [f"{a}: {p}" for p in chk["problems"]]
    ids = list(texts)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            sim = similarity(texts[ids[i]], texts[ids[j]])
            if sim > cfg.max_similarity:
                errors.append(
                    f"{ids[i]} and {ids[j]}: descriptions overlap {sim:.0%} (at most {cfg.max_similarity:.0%})."
                )
    return errors


async def apply(state: AppState, cycle: str, alpha_ids: list[str]) -> dict[str, Any]:
    """Describe and tag the chosen alphas on BRAIN: all checks first, then one at a time."""
    errors = await validate(state, cycle, alpha_ids)
    if errors:
        raise ValueError("Nothing was written. " + " ".join(errors[:6]))
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    ledger = await kv.get(state.db, LEDGER_KEY, [])
    done: list[str] = []
    try:
        for a in alpha_ids:
            body = await state.endpoints.alpha_body(a)
            had = [t for t in body.get("tags") or [] if isinstance(t, str)]
            backup = (body.get("regular") or {}).get("description")
            await state.endpoints.update_alpha(
                a, {"regular": {"description": kept["drafts"][a]["description"]}}
            )
            await state.endpoints.update_alpha(a, {"tags": [*had, cycle]})
            done.append(a)
            kept["applied"].append(
                {
                    "alphaId": a,
                    "backupDescription": backup,
                    "backupTags": had,
                    "at": datetime.now(UTC).isoformat(),
                }
            )
            ledger.append({"cycle": cycle, "alphaId": a, "at": datetime.now(UTC).isoformat()})
    except BrainError as exc:
        await kv.put(state.db, f"aqp:{cycle}", kept)
        await kv.put(state.db, LEDGER_KEY, ledger)
        raise ValueError(f"Stopped after {len(done)} of {len(alpha_ids)}: {exc.message}") from exc
    await kv.put(state.db, f"aqp:{cycle}", kept)
    await kv.put(state.db, LEDGER_KEY, ledger)
    return {"applied": done, "cycle": cycle}


async def untag(state: AppState, cycle: str, alpha_ids: list[str], *, restore: bool = False) -> dict[str, Any]:
    """Remove this cycle's tag (only that tag), and with ``restore`` put the old description back."""
    kept = await kv.get(state.db, f"aqp:{cycle}", {"drafts": {}, "applied": []})
    ledger = await kv.get(state.db, LEDGER_KEY, [])
    for a in alpha_ids:
        body = await state.endpoints.alpha_body(a)
        tags = [t for t in body.get("tags") or [] if isinstance(t, str) and t != cycle]
        props: dict[str, Any] = {"tags": tags}
        if restore:
            old = next((x for x in kept["applied"] if x["alphaId"] == a), None)
            if old:  # a description that was empty before is put back empty
                props["regular"] = {"description": old.get("backupDescription") or ""}
        await state.endpoints.update_alpha(a, props)
    kept["applied"] = [x for x in kept["applied"] if x["alphaId"] not in alpha_ids]
    ledger = [e for e in ledger if not (e.get("cycle") == cycle and e.get("alphaId") in alpha_ids)]
    await kv.put(state.db, f"aqp:{cycle}", kept)
    await kv.put(state.db, LEDGER_KEY, ledger)
    return {"removed": alpha_ids, "cycle": cycle, "restored": restore}


if __name__ == "__main__":
    assert current_cycle("AQP", date(2026, 12, 19)) == "AQP202612"
    assert is_cycle_tag("AQP202612") and not is_cycle_tag("AQP2026") and not is_cycle_tag("XAQP202612")
    assert templates.operators_in("rank(ts_delta(vec_avg(f1), 20))") == ["rank", "ts_delta", "vec_avg"]
    ops, names, nums = expression_terms("x = ts_mean(f1, 20); rank(x / f2) * 3")
    assert ops == ["ts_mean", "rank"], ops
    assert "x" not in names and set(names) == {"f1", "f2"} and nums == ["20", "3"], (names, nums)
    d = "We rank the ts_delta of f1 over 20 days."
    assert coverage(d, "rank(ts_delta(f1, 20))")["missing"] == []
    assert coverage("We rank f1.", "rank(ts_delta(f1, 20))")["missing"] == ["ts_delta"]
    assert coverage("rank ts_delta f1", "rank(ts_delta(f1, 20))")["missingNumbers"] == ["20"]
    assert similarity("alpha beta gamma delta", "alpha beta gamma delta") == 1.0
    assert similarity("alpha beta gamma delta", "other words entirely different") == 0.0
    chk = check_description("short", "rank(f1)", 700)
    assert not chk["ok"] and "characters" in chk["problems"][0]
    simple = score_row({"operators": 2, "fields": 1, "osSharpe": 1.5})
    busy = score_row({"operators": 14, "fields": 5, "osSharpe": 1.5, "selfCorr": 0.7})
    assert simple["score"] > busy["score"] and simple["basis"] == "OS"
    assert score_row({"operators": 2, "fields": 1, "sharpe": 1.0})["basis"] == "est."
    rows = [
        {"alphaId": "a", "state": "eligible", "family": 0, "score": 0.9},
        {"alphaId": "b", "state": "eligible", "family": 0, "score": 0.85},
        {"alphaId": "c", "state": "eligible", "family": 1, "score": 0.5},
        {"alphaId": "d", "state": "eligible", "family": 2, "score": 0.4},
        {"alphaId": "e", "state": "used", "family": 3, "score": 1.0},
    ]
    assert pick_best(rows, 3) == ["a", "c", "d"], pick_best(rows, 3)  # one per family, never "used"
    assert pick_best(rows[:3], 3) == ["a", "c", "b"]  # too few families: fill with next best
    led = [{"cycle": "AQP202611", "alphaId": "z"}]
    base = {"alphaId": "z", "type": "REGULAR", "status": "ACTIVE", "tags": []}
    assert eligibility(base, "AQP202612", "AQP", led)[0] == "used"
    assert eligibility({**base, "tags": ["AQP202612"]}, "AQP202612", "AQP", [])[0] == "selected"
    assert eligibility({**base, "status": "UNSUBMITTED"}, "AQP202612", "AQP", [])[0] == "excluded"
    assert eligibility({**base, "tags": ["AQP202601"]}, "AQP202612", "AQP", [])[0] == "used"
    print("aqp: all cases as expected")

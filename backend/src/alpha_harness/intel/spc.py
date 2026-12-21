"""Systematic Predictions Challenge: a thesis in, a tested prompt and a verified pick list out.

BRAIN's own article names the failure this is built around: a model asked for ISIN|MIC pairs
from memory invents about half of them. So the prompt carries a menu of real instruments, and
whatever the model answers is checked against that menu, never trusted on its own.

Pipeline (the reference design's gates, with ISIN|MIC as the output):
thesis -> menu (universe scored by theme fit, ISINs check-digit validated) -> prompt that fits
the form's limit -> several test runs on your assistant model -> gates (format, count, in the
menu, no duplicates, stable between runs) -> rewrite the thesis when a gate fails -> package.

Limits, stated plainly: the menu is only as good as the universe file (import a CSV, or fetch
Wikidata's listing); a check digit proves an ISIN is well formed, not that it exists, so every
menu row keeps its source and the time it was loaded; BRAIN's submission endpoint is not public,
so submitting is a configured call you confirm, and the package can always be pasted by hand.
"""

import asyncio
import csv
import io
import json
import math
import re
import urllib.parse
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from ..db.models import SpcRun, utcnow
from . import ask, kv
from . import settings as intel_settings

if TYPE_CHECKING:
    from ..state import AppState

_ISIN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_MIC = re.compile(r"^[A-Z0-9]{4}$")
_WORD = re.compile(r"[a-z][a-z0-9&-]{2,}")
_BOILER = re.compile(
    r"\b(inc|corp|corporation|ltd|limited|plc|co|company|holdings?|group|sa|ag|nv|se|the|class [a-c])\b\.?",
    re.IGNORECASE,
)
_STOP = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "over",
        "under",
        "stocks",
        "stock",
        "companies",
        "company",
        "best",
        "long",
        "short",
        "thesis",
        "invest",
        "investing",
        "sector",
        "market",
        "markets",
        "will",
        "are",
        "our",
        "their",
        "its",
        "has",
        "have",
        "using",
        "based",
        "more",
        "less",
        "than",
    ]
)
COLUMNS = (
    "name",
    "isin",
    "mic",
    "country",
    "industry",
    "sector",
    "market_cap",
    "symbol",
    "source",
    "loaded_at",
)


def isin_valid(isin: str) -> bool:
    """ISO 6166: letters become two digits, then the Luhn check over the whole string. Format
    only: a passing code can still be unissued."""
    if not _ISIN.match(isin or ""):
        return False
    digits = "".join(str(int(c, 36)) for c in isin)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            n = n - 9 if n > 9 else n
        total += n
    return total % 10 == 0


def mic_valid(mic: str) -> bool:
    return bool(_MIC.match(mic or ""))


def pair(isin: str, mic: str) -> str:
    return f"{isin.strip().upper()}|{mic.strip().upper()}"


# -- universe -------------------------------------------------------------


def universe_path(state: AppState) -> Path:
    return state.settings.data_dir / "spc_universe.csv"


def read_universe(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def clean_rows(rows: list[dict[str, Any]], source: str) -> tuple[list[dict[str, str]], int]:
    """Rows with a check-digit-valid ISIN and a well-formed MIC, de-duplicated by pair.
    Returns ``(kept, dropped)``."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    seen: set[str] = set()
    kept: list[dict[str, str]] = []
    for r in rows:
        isin, mic = (
            str(r.get("isin") or "").strip().upper(),
            str(r.get("mic") or "").strip().upper(),
        )
        if not isin_valid(isin) or not mic_valid(mic) or pair(isin, mic) in seen:
            continue
        seen.add(pair(isin, mic))
        kept.append(
            {
                **{c: str(r.get(c) or "").strip() for c in COLUMNS},
                "isin": isin,
                "mic": mic,
                "source": str(r.get("source") or source),
                "loaded_at": str(r.get("loaded_at") or now),
            }
        )
    return kept, len(rows) - len(kept)


def write_universe(path: Path, rows: list[dict[str, str]]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS)
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


def import_csv(state: AppState, text: str) -> dict[str, int]:
    """Replace the universe with a CSV that has at least ``name``, ``isin`` and ``mic`` columns."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or not {"name", "isin", "mic"} <= set(rows[0]):
        raise ValueError(
            "The CSV needs name, isin and mic columns (country, industry, sector, symbol optional)."
        )
    kept, dropped = clean_rows(rows, "import")
    write_universe(universe_path(state), kept)
    return {"kept": len(kept), "dropped": dropped}


SPARQL = """
SELECT ?name ?isin ?mic ?countryLabel ?industryLabel ?ticker WHERE {
  ?co wdt:P946 ?isin; wdt:P414 ?ex; rdfs:label ?name .
  FILTER(LANG(?name) = "en")
  ?ex wdt:P2283 ?mic .
  OPTIONAL { ?co wdt:P17 ?country } OPTIONAL { ?co wdt:P452 ?industry } OPTIONAL { ?co wdt:P249 ?ticker }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
} LIMIT 20000
"""


def _fetch_wikidata() -> list[dict[str, str]]:
    url = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode(
        {"query": SPARQL, "format": "json"}
    )
    req = urllib.request.Request(
        url, headers={"User-Agent": "alpha-harness/1.0 (SPC universe; contact: local user)"}
    )
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - fixed https URL
        data = json.load(r)
    out = []
    for b in data["results"]["bindings"]:
        g = lambda k, b=b: b.get(k, {}).get("value", "")  # noqa: E731
        out.append(
            {
                "name": g("name"),
                "isin": g("isin"),
                "mic": g("mic"),
                "country": g("countryLabel"),
                "industry": g("industryLabel"),
                "symbol": g("ticker"),
            }
        )
    return out


async def fetch_universe(state: AppState) -> dict[str, int]:
    """Download listed companies with ISIN and exchange MIC from Wikidata (public, keyless).
    Needs internet from this machine; the result is cached to the universe file."""
    rows = await asyncio.to_thread(_fetch_wikidata)
    kept, dropped = clean_rows(rows, "wikidata")
    if not kept:
        raise ValueError("Wikidata returned nothing usable.")
    write_universe(universe_path(state), kept)
    return {"kept": len(kept), "dropped": dropped}


# -- menu -----------------------------------------------------------------


def terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(_BOILER.sub(" ", text.casefold())) if w not in _STOP]


def build_menu(thesis: str, universe: list[dict[str, str]], size: int) -> list[dict[str, Any]]:
    """The ``size`` instruments whose name, sector and industry read most like the thesis
    (TF-IDF cosine). One row per ISIN, home listing first."""
    docs = [terms(" ".join((r["name"], r["industry"], r["sector"]))) for r in universe]
    df: Counter[str] = Counter(w for d in docs for w in set(d))
    n = max(1, len(docs))
    idf = {w: math.log((1 + n) / (1 + c)) + 1.0 for w, c in df.items()}

    def vec(ws: list[str]) -> dict[str, float]:
        tf = Counter(ws)
        return {w: c * idf.get(w, math.log(1 + n) + 1.0) for w, c in tf.items()}

    q = vec(terms(thesis))
    qn = math.sqrt(sum(v * v for v in q.values())) or 1.0
    scored = []
    for r, d in zip(universe, docs, strict=True):
        v = vec(d)
        dot = sum(q[w] * v[w] for w in q.keys() & v.keys())
        if dot <= 0:
            continue
        score = dot / (qn * (math.sqrt(sum(x * x for x in v.values())) or 1.0))
        # The ISIN's country code against the listing's country: a home listing wins ties.
        scored.append(
            (score + (0.01 if r["country"] and r["isin"][:2] in _home(r["country"]) else 0.0), r)
        )
    scored.sort(key=lambda x: -x[0])
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for score, r in scored:
        if r["isin"] in seen:
            continue
        seen.add(r["isin"])
        out.append(
            {
                "name": r["name"],
                "isin": r["isin"],
                "mic": r["mic"],
                "country": r["isin"][:2],
                "industry": r["industry"] or r["sector"],
                "score": round(score, 4),
                "source": r["source"],
                "loadedAt": r["loaded_at"],
            }
        )
        if len(out) >= size:
            break
    return out


def _home(country: str) -> set[str]:
    c = country.casefold()
    codes = {
        "united states": "US",
        "united kingdom": "GB",
        "japan": "JP",
        "germany": "DE",
        "france": "FR",
        "canada": "CA",
        "switzerland": "CH",
        "china": "CN",
        "south korea": "KR",
        "india": "IN",
        "netherlands": "NL",
        "taiwan": "TW",
        "australia": "AU",
        "sweden": "SE",
        "denmark": "DK",
    }
    return {codes[c]} if c in codes else set()


def menu_block(menu: list[dict[str, Any]]) -> str:
    lines = [f"=== CANDIDATE COMPANIES ({len(menu)} total, ISINs structurally validated) ==="]
    lines += [
        f"{i}. {m['name']} | {m['isin']}|{m['mic']} | {m['country']} | {m['industry']}"
        for i, m in enumerate(menu, 1)
    ]
    return "\n".join(lines)


FORMAT = (
    'Answer with JSON only: {"predictions": [{"isin": "...", "mic": "...", "name": "...", '
    '"reason": "..."}]}. Choose ONLY from the candidate list above, copying its ISIN and MIC '
    "exactly. Do not add any instrument that is not in the list."
)


def compose(
    thesis: str, menu: list[dict[str, Any]], n_picks: int, max_chars: int
) -> tuple[str, list[dict[str, Any]]]:
    """The prompt, with the menu cut from the bottom until it fits the form's limit."""
    kept = list(menu)
    while True:
        text = (
            f"{thesis.strip()}\n\nScan this list of companies to generate the final response. "
            f"Pick {n_picks}.\n\n{menu_block(kept)}\n\n{FORMAT}"
        )
        if len(text) <= max_chars or len(kept) <= 1:
            return text, kept
        kept.pop()


# -- running and gating ---------------------------------------------------


class Pick(BaseModel):
    isin: str
    mic: str
    name: str = ""
    reason: str = ""


class Answer(BaseModel):
    predictions: list[Pick] = Field(default_factory=list)


def check_run(
    picks: list[Pick], menu: list[dict[str, Any]], *, min_picks: int, max_picks: int
) -> dict[str, Any]:
    """Judge one run: which picks survive, and what is wrong with the run as a whole."""
    allowed = {pair(m["isin"], m["mic"]) for m in menu}
    by_isin = {m["isin"]: m for m in menu}
    good, rejected, seen = [], [], set()
    for p in picks:
        key = pair(p.isin, p.mic)
        if not isin_valid(p.isin.strip().upper()):
            why = "ISIN fails its check digit"
        elif not mic_valid(p.mic.strip().upper()):
            why = "MIC is not four letters/digits"
        elif key in seen:
            why = "duplicate"
        elif key not in allowed:
            why = (
                "not in the menu"
                if p.isin.strip().upper() not in by_isin
                else "right ISIN, MIC not the menu's"
            )
        else:
            seen.add(key)
            good.append(
                {
                    "isin": p.isin.strip().upper(),
                    "mic": p.mic.strip().upper(),
                    "pair": key,
                    "name": by_isin[p.isin.strip().upper()]["name"],
                    "reason": p.reason,
                }
            )
            continue
        rejected.append({"pair": key, "name": p.name, "why": why})
    problems = []
    if len(good) < min_picks:
        problems.append(f"only {len(good)} valid pick(s), need {min_picks}")
    if max_picks and len(good) > max_picks:
        problems.append(f"{len(good)} picks, at most {max_picks}")
    if picks and len(rejected) / len(picks) > 0.2:
        problems.append(
            f"{len(rejected)} of {len(picks)} picks were refused ({', '.join(sorted({r['why'] for r in rejected}))})"
        )
    return {"picks": good, "rejected": rejected, "problems": problems}


def overlap(runs: list[list[str]]) -> float:
    """Mean Jaccard between every two runs' pick sets (1.0 when there is only one run)."""
    sets = [set(r) for r in runs if r]
    if len(sets) < 2:
        return 1.0 if sets else 0.0
    return sum(len(a & b) / len(a | b) for a, b in combinations(sets, 2)) / math.comb(len(sets), 2)


REWRITE = (
    "You improve a stock-selection prompt for an LLM competition. Keep the investment idea. Make the "
    "instructions clearer so the model picks consistently and only from the supplied candidate list. "
    'Return JSON {"thesis": "..."} with the rewritten thesis only (no candidate list).'
)


class Thesis(BaseModel):
    thesis: str


async def run(state: AppState, spc_id: int) -> dict[str, Any]:
    """Build the menu, test the prompt, gate it, and rewrite the thesis while a gate fails."""
    cfg = (await intel_settings.load(state.db)).spc
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
        thesis, n_picks = row.thesis, int((row.config or {}).get("nPicks") or cfg.n_picks)
    universe = read_universe(universe_path(state))
    if not universe:
        raise ValueError("The universe is empty. Import a CSV or fetch it from Wikidata first.")
    tokens, rounds = 0, []
    for rnd in range(cfg.max_rounds + 1):
        menu = build_menu(thesis, universe, cfg.menu_size)
        if len(menu) < max(cfg.min_picks, 3):
            raise ValueError(
                "The thesis matches too few instruments. Use business terms (sectors, products)."
            )
        prompt, kept = compose(thesis, menu, n_picks, cfg.max_chars)
        runs, problems = [], []
        for _ in range(cfg.runs):
            ans, t = await ask.ask_json(
                state.llm,
                Answer,
                system="You are a disciplined equity analyst.",
                user=prompt,
                temperature=0.7,
            )
            tokens += t
            runs.append(
                check_run(ans.predictions, kept, min_picks=cfg.min_picks, max_picks=cfg.max_picks)
            )
        for i, r in enumerate(runs, 1):
            problems += [f"run {i}: {p}" for p in r["problems"]]
        stab = overlap([[p["pair"] for p in r["picks"]] for r in runs])
        if stab < cfg.min_overlap:
            problems.append(
                f"unstable: runs agree on {stab:.0%} of picks, need {cfg.min_overlap:.0%}"
            )
        rounds.append(
            {"round": rnd + 1, "problems": problems, "stability": round(stab, 3), "menu": len(kept)}
        )
        if not problems or rnd == cfg.max_rounds:
            break
        new, t = await ask.ask_json(
            state.llm,
            Thesis,
            system=REWRITE,
            user=f"Thesis:\n{thesis}\n\nProblems seen:\n" + "\n".join(problems[:8]),
        )
        tokens, thesis = tokens + t, new.thesis.strip()
    # The final picks: what most runs chose (a pair in at least half), best-supported first.
    votes = Counter(p["pair"] for r in runs for p in r["picks"])
    byp = {p["pair"]: p for r in runs for p in r["picks"]}
    final = [byp[k] for k, v in votes.most_common() if v * 2 >= len(runs)][
        : (cfg.max_picks or n_picks)
    ]
    passed = not problems and len(final) >= cfg.min_picks
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
        row.thesis, row.menu, row.prompt = thesis, kept, prompt
        row.answer = json.dumps([r["picks"] for r in runs])[:200_000]
        row.predictions = final
        row.rejected = [x for r in runs for x in r["rejected"]]
        row.config = {
            **(row.config or {}),
            "rounds": rounds,
            "stability": rounds[-1]["stability"],
            "tokens": tokens,
            "chars": len(prompt),
            "passed": passed,
        }
        row.status = "ready" if passed else "draft"
        row.updated_at = utcnow()
    return {
        "passed": passed,
        "rounds": rounds,
        "picks": len(final),
        "chars": len(prompt),
        "tokens": tokens,
    }


# -- package and submit -----------------------------------------------------


def package(row: SpcRun) -> dict[str, str]:
    """What to paste or upload: the prompt, the picks as ISIN|MIC lines and as CSV."""
    lines = [p["pair"] for p in row.predictions]
    csv_text = "isin,mic,name\n" + "\n".join(
        f'{p["isin"]},{p["mic"]},"{p["name"]}"' for p in row.predictions
    )
    return {"prompt": row.prompt, "pairs": "\n".join(lines), "csv": csv_text}


def fill(template: str, values: dict[str, str]) -> Any:
    """The configured body with ``{placeholders}`` replaced by JSON-escaped values."""
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", json.dumps(v)[1:-1])
    return json.loads(out)


async def submit(state: AppState, spc_id: int, *, confirm: bool) -> dict[str, Any]:
    cfg = (await intel_settings.load(state.db)).spc
    if not confirm:
        raise ValueError("Submitting needs your confirmation.")
    if not cfg.submit_path.startswith("/"):
        raise ValueError(
            "No submit endpoint is configured. Download the package and submit it on BRAIN."
        )
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
    if row.status != "ready":
        raise ValueError("Only an entry that passed every gate can be submitted.")
    log = await kv.get(state.db, "spc:submits", [])
    today = datetime.now(UTC).date().isoformat()
    if sum(1 for d in log if d[:10] == today) >= cfg.max_submits_per_day:
        raise ValueError(f"The daily limit of {cfg.max_submits_per_day} submission(s) is reached.")
    body = fill(
        cfg.submit_body,
        {
            "prompt": row.prompt,
            "name": row.name,
            "model": cfg.model,
            "version": cfg.version,
            "frequency": cfg.frequency,
            "weight": cfg.weight,
        },
    )
    # Logged before the call: a request that times out may still have been accepted, and a
    # blind retry could file the entry twice.
    await kv.put(state.db, "spc:submits", [*log, utcnow().isoformat()])
    resp = await state.client.request(cfg.submit_method, cfg.submit_path, json_body=body)
    async with state.db.session() as session:
        row = await session.get(SpcRun, spc_id)
        row.status = "submitted"
        row.submission = {
            "at": utcnow().isoformat(),
            "response": resp.body if isinstance(resp.body, dict | list) else str(resp.body)[:500],
        }
    return {"submitted": True}


if __name__ == "__main__":
    assert isin_valid("US0378331005") and isin_valid("JP3633400001") and isin_valid("GB0002634946")
    assert not isin_valid("US0378331006") and not isin_valid("XX") and not isin_valid("")
    uni = [
        {
            "name": "Fanuc Corp",
            "isin": "JP3802400006",
            "mic": "XTKS",
            "country": "Japan",
            "industry": "industrial robots automation",
            "sector": "",
            "source": "t",
            "loaded_at": "",
        },
        {
            "name": "Acme Bakery",
            "isin": "US0378331005",
            "mic": "XNAS",
            "country": "United States",
            "industry": "bread",
            "sector": "",
            "source": "t",
            "loaded_at": "",
        },
        {
            "name": "Robo Systems",
            "isin": "GB0002634946",
            "mic": "XLON",
            "country": "United Kingdom",
            "industry": "factory automation robotics",
            "sector": "",
            "source": "t",
            "loaded_at": "",
        },
    ]
    kept, dropped = clean_rows([*uni, {"name": "Bad", "isin": "US0378331006", "mic": "XNAS"}], "t")
    assert len(kept) == 3 and dropped == 1  # JP3802400006 must itself be valid
    menu = build_menu("long factory automation and robotics makers", kept, 5)
    assert [m["name"] for m in menu][:2] in (
        ["Fanuc Corp", "Robo Systems"],
        ["Robo Systems", "Fanuc Corp"],
    ) and len(menu) == 2
    prompt, shown = compose("Thesis.", menu, 2, 10_000)
    assert "JP3802400006|XTKS" in prompt and len(shown) == 2
    assert len(compose("Thesis.", menu, 2, 200)[1]) == 1
    r = check_run(
        [
            Pick(isin="JP3802400006", mic="XTKS"),
            Pick(isin="JP3802400006", mic="XTKS"),
            Pick(isin="US0378331005", mic="XNAS"),
            Pick(isin="GB0002634946", mic="XNYS"),
        ],
        menu,
        min_picks=1,
        max_picks=0,
    )
    assert [p["pair"] for p in r["picks"]] == ["JP3802400006|XTKS"]
    assert {x["why"] for x in r["rejected"]} == {
        "duplicate",
        "not in the menu",
        "right ISIN, MIC not the menu's",
    }
    assert r["problems"] and "refused" in r["problems"][0]
    assert overlap([["a", "b"], ["a", "b"]]) == 1.0 and overlap([["a"], ["b"]]) == 0.0
    assert fill('{"p": "{prompt}"}', {"prompt": 'say "hi"\nnow'}) == {"p": 'say "hi"\nnow'}
    print("spc: all cases as expected")

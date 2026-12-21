"""Power Pool tracker: this month's slots per scope, the daily limit now, and each alpha's fit.

The rules are from BRAIN's Power Pool Alphas page (quota update of 22 September 2026): pure Power
Pool alphas are limited by the time since your first Power Pool submission (4 a day in weeks 1-2,
2 in weeks 3-4, 1 in weeks 5-6) and then to 1 a day and 10 per calendar month per scope, and must
match an active Power Pool theme. A Power Pool alpha that also meets Regular or ATOM criteria is
exempt from those limits. The shape rule is at most 8 operators (``ts_backfill`` and
``group_backfill`` not counted) and at most 3 data fields (grouping fields not counted), Sharpe 1.0.

BRAIN states the grandfathering for first submissions made before the update only in words, so a
first submission older than 90 days before it is shown as ``standard quotas`` and the rest as
``graduated``, with the date adjustment BRAIN describes left for you to read on its page.
"""

import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..brain.platform import (
    GROUPING_FIELDS,
    POWER_POOL_CLASS,
    POWER_POOL_MAX_FIELDS,
    POWER_POOL_MAX_OPERATORS,
    POWER_POOL_MIN_SHARPE,
    UNCOUNTED_OPERATORS,
)
from . import templates

if TYPE_CHECKING:
    from ..state import AppState

MONTHLY_LIMIT = 10
OTHER_REGIONS = frozenset({"JPN", "CHN", "HKG", "TWN", "KOR", "AMR", "IND"})
QUOTA_UPDATE = date(2026, 9, 22)
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def scope_of(region: str, delay: int) -> str:
    if region in OTHER_REGIONS:
        return "OTHER"
    return region  # USA, EUR, ASI, GLB are scopes of their own


def count_operators(expression: str, stored: int | None = None) -> int:
    """BRAIN's operator count, repetitions included, backfills excluded. BRAIN's own stored count
    includes the backfills, so they are taken off it; without one the expression is counted."""
    calls = [m.group(1) for m in _CALL.finditer(expression)]
    skipped = sum(1 for c in calls if c in UNCOUNTED_OPERATORS)
    return (stored if stored is not None else len(calls)) - skipped


def count_fields(expression: str) -> int:
    return len(templates.fields_in(expression) - set(GROUPING_FIELDS))


def fit(expression: str, sharpe: float | None, stored_ops: int | None = None) -> dict[str, Any]:
    ops, fields = count_operators(expression, stored_ops), count_fields(expression)
    why = []
    if ops > POWER_POOL_MAX_OPERATORS:
        why.append(f"{ops} operators, at most {POWER_POOL_MAX_OPERATORS}")
    if fields > POWER_POOL_MAX_FIELDS:
        why.append(f"{fields} data fields, at most {POWER_POOL_MAX_FIELDS}")
    if sharpe is None or sharpe < POWER_POOL_MIN_SHARPE:
        why.append(f"Sharpe below {POWER_POOL_MIN_SHARPE}")
    return {"operators": ops, "fields": fields, "fits": not why, "why": why}


def daily_limit(first: date | None, today: date) -> dict[str, Any]:
    if first is None:
        return {
            "phase": "none yet",
            "perDay": 4,
            "monthly": False,
            "note": "No Power Pool submission yet.",
        }
    if first < QUOTA_UPDATE - timedelta(days=90):
        return {
            "phase": "standard quotas",
            "perDay": 1,
            "monthly": True,
            "note": "First submission long before the update: 1 a day, 10 a month per scope.",
        }
    weeks = (today - first).days // 7 + 1
    if weeks <= 2:
        return {
            "phase": "weeks 1-2",
            "perDay": 4,
            "monthly": False,
            "note": "No monthly quota yet.",
        }
    if weeks <= 4:
        return {
            "phase": "weeks 3-4",
            "perDay": 2,
            "monthly": False,
            "note": "No monthly quota yet.",
        }
    if weeks <= 6:
        return {
            "phase": "weeks 5-6",
            "perDay": 1,
            "monthly": False,
            "note": "No monthly quota yet.",
        }
    return {
        "phase": "after 6 weeks",
        "perDay": 1,
        "monthly": True,
        "note": "Must match an active Power Pool theme; 10 a month per scope.",
    }


def is_pure(classes: list[str]) -> bool:
    low = [c.lower() for c in classes]
    return any(POWER_POOL_CLASS.lower() in c for c in low) and not any(
        "regular" in c or "atom" in c for c in low
    )


def _list(v: Any) -> list[str]:
    try:
        x = json.loads(v) if isinstance(v, str) else v
    except ValueError:
        return []
    return [str(i) for i in x] if isinstance(x, list) else []


def tally(rows: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """Slots used this calendar month per scope, from submitted Power Pool alphas."""
    used: dict[str, int] = {}
    hybrid: dict[str, int] = {}
    first: date | None = None
    today_n = 0
    for r in rows:
        classes = _list(r["classifications"])
        if not any(POWER_POOL_CLASS.lower() in c.lower() for c in classes):
            continue
        sub = r["date_submitted"]
        sub = sub.date() if isinstance(sub, datetime) else sub
        if sub is None:
            continue
        first = sub if first is None or sub < first else first
        scope = scope_of(r["region"], int(r["delay"] or 0))
        if (sub.year, sub.month) == (today.year, today.month):
            bucket = used if is_pure(classes) else hybrid
            bucket[scope] = bucket.get(scope, 0) + 1
        if sub == today and is_pure(classes):
            today_n += 1
    return {"used": used, "hybrid": hybrid, "first": first, "todayPure": today_n}


async def tracker(state: AppState, today: date | None = None) -> dict[str, Any]:
    today = today or datetime.now(UTC).date()
    rows = await state.catalog.query(
        "SELECT alpha_id, expression, region, delay, sharpe, status, operator_count, "
        "classifications, date_submitted FROM alpha WHERE expression IS NOT NULL"
    )
    submitted = [r for r in rows if r["status"] and r["status"] != "UNSUBMITTED"]
    t = tally(submitted, today)
    limit = daily_limit(t["first"], today)
    cert = await state.certifier.certified_ids()
    candidates = []
    for r in rows:
        if r["status"] and r["status"] != "UNSUBMITTED":
            continue
        f = fit(r["expression"], r["sharpe"], r["operator_count"])
        if not f["fits"]:
            continue
        scope = scope_of(r["region"], int(r["delay"] or 0))
        hybrid = r["alpha_id"] in cert
        candidates.append(
            {
                "alphaId": r["alpha_id"],
                "expression": r["expression"],
                "scope": scope,
                "sharpe": r["sharpe"],
                **f,
                "kind": "hybrid" if hybrid else "pure",
                "note": "Certified, so it also meets Regular criteria: [Power Pool + Regular] is exempt "
                "from the Power Pool limits."
                if hybrid
                else "Pure Power Pool: uses a monthly slot and must match an active theme.",
            }
        )
    candidates.sort(key=lambda c: (c["kind"] != "hybrid", -(c["sharpe"] or 0)))
    scopes = sorted({*t["used"], *t["hybrid"], *(c["scope"] for c in candidates)})
    slots = [
        {
            "scope": s,
            "used": t["used"].get(s, 0),
            "hybridSubmitted": t["hybrid"].get(s, 0),
            "limit": MONTHLY_LIMIT if limit["monthly"] else None,
            "remaining": max(0, MONTHLY_LIMIT - t["used"].get(s, 0)) if limit["monthly"] else None,
        }
        for s in scopes
    ]
    return {
        "month": f"{today.year}-{today.month:02d}",
        "firstSubmission": t["first"].isoformat() if t["first"] else None,
        "limit": limit,
        "todayPure": t["todayPure"],
        "slots": slots,
        "candidates": candidates[:50],
        "rules": f"At most {POWER_POOL_MAX_OPERATORS} operators, {POWER_POOL_MAX_FIELDS} data fields, "
        f"Sharpe at least {POWER_POOL_MIN_SHARPE}. Source: BRAIN's Power Pool Alphas page.",
    }


if __name__ == "__main__":
    assert (
        scope_of("KOR", 1) == "OTHER"
        and scope_of("USA", 0) == "USA"
        and scope_of("ASI", 1) == "ASI"
    )
    # repetitions count; backfills do not
    assert count_operators("rank(ts_delta(ts_backfill(f1, 60), 5))") == 2
    assert count_operators("rank(rank(f1))") == 2
    assert (
        count_operators("rank(ts_backfill(f1, 60))", stored=2) == 1
    )  # BRAIN's stored count includes it
    assert (
        count_fields("rank(ts_delta(f1, 5)) * group_rank(f2, industry)") == 2
    )  # industry is not data
    assert fit("rank(ts_delta(f1, 5))", 1.4)["fits"]
    assert not fit("rank(f1)", 0.8)["fits"] and "Sharpe" in fit("rank(f1)", 0.8)["why"][0]
    busy = "rank(f1 + f2 + f3 + f4)"
    assert any("fields" in w for w in fit(busy, 1.5)["why"])
    ops9 = "rank(" * 9 + "f1" + ")" * 9
    assert any("operators" in w for w in fit(ops9, 1.5)["why"])
    # the graduated schedule
    first = date(2026, 11, 2)
    assert daily_limit(first, date(2026, 11, 9))["perDay"] == 4
    assert daily_limit(first, date(2026, 11, 20))["perDay"] == 2
    assert (
        daily_limit(first, date(2026, 12, 7))["perDay"] == 1
        and not daily_limit(first, date(2026, 12, 7))["monthly"]
    )
    assert daily_limit(first, date(2027, 1, 20))["monthly"]
    assert daily_limit(date(2026, 3, 1), date(2026, 12, 20))["phase"] == "standard quotas"
    assert daily_limit(None, date(2026, 12, 20))["phase"] == "none yet"
    assert is_pure(["Power Pool Alpha"]) and not is_pure(["Power Pool Alpha", "Regular Alpha"])
    rows = [
        {
            "classifications": '["Power Pool Alpha"]',
            "region": "USA",
            "delay": 1,
            "date_submitted": datetime(2026, 12, 3, tzinfo=UTC),
        },
        {
            "classifications": '["Power Pool Alpha", "Regular Alpha"]',
            "region": "USA",
            "delay": 1,
            "date_submitted": datetime(2026, 12, 4, tzinfo=UTC),
        },
        {
            "classifications": '["Power Pool Alpha"]',
            "region": "KOR",
            "delay": 1,
            "date_submitted": datetime(2026, 11, 29, tzinfo=UTC),
        },
        {
            "classifications": '["Regular Alpha"]',
            "region": "USA",
            "delay": 1,
            "date_submitted": datetime(2026, 12, 5, tzinfo=UTC),
        },
    ]
    t = tally(rows, date(2026, 12, 20))
    assert (
        t["used"] == {"USA": 1} and t["hybrid"] == {"USA": 1} and t["first"] == date(2026, 11, 29)
    )
    print("pool: all cases as expected")

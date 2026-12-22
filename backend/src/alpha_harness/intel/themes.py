"""Thematic alphas: which catalog themes exist, how much of each you already cover, and what
to simulate to cover more.

Themes come from the catalog's own ``themes`` column (what BRAIN reports per dataset and
field), so they are as current as the last sync. ``KNOWN`` adds only what BRAIN's own docs
say about dated Power Pool themes; dates and multipliers must still be checked on BRAIN.
"""

import json
from collections import Counter, defaultdict
from datetime import date
from typing import TYPE_CHECKING, Any

from ..brain.schemas import QUICK_MODE
from . import templates

if TYPE_CHECKING:
    from ..state import AppState

#: From BRAIN's article "ASI/D1 Power Pool Dec'26": a theme with a news and sentiment focus,
#: running 23 November to 20 December 2026 at 1X for regular Power Pool alphas.
KNOWN: tuple[dict[str, Any], ...] = (
    {
        "id": "ASI_D1_POWER_POOL_DEC26",
        "name": "ASI/D1 Power Pool Dec'26 (news & sentiment)",
        "region": "ASI",
        "delay": 1,
        "start": date(2026, 11, 23),
        "end": date(2026, 12, 20),
        "focus": ("news", "sentiment", "social", "media"),
        "multiplier": 1.0,
        "kind": "power_pool",
        "source": "BRAIN article, ASI/D1 Power Pool Dec'26",
    },
)


def parse_themes(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return [str(raw)]
    if isinstance(value, dict):
        value = (
            list(value.values()) if all(isinstance(v, str) for v in value.values()) else list(value)
        )
    out: list[str] = []
    for item in value if isinstance(value, list) else [value]:
        name = item.get("name") or item.get("id") if isinstance(item, dict) else item
        if name:
            out.append(str(name))
    return out


def known_windows(today: date | None = None) -> list[dict[str, Any]]:
    today = today or date.today()
    out = []
    for k in KNOWN:
        left = (k["end"] - today).days
        out.append(
            {
                **{key: v for key, v in k.items() if key not in ("start", "end")},
                "start": k["start"].isoformat(),
                "end": k["end"].isoformat(),
                "daysLeft": left,
                "open": k["start"] <= today <= k["end"],
                # A simulation, its checks and a submission take hours: with a day left it is
                # too late to start something new.
                "tooLate": left <= 1,
            }
        )
    return out


async def scan(state: AppState) -> list[dict[str, Any]]:
    """Every theme in the catalog with its fields, datasets, and what you already hold."""
    rows = await state.catalog.query(
        "SELECT field_id, dataset_id, field_type, region, delay, universe, themes, "
        "pyramid_multiplier, alpha_count, user_count, coverage FROM data_field "
        "WHERE themes IS NOT NULL AND themes <> '' AND themes <> '[]' AND themes <> 'null'"
    )
    used = await expression_fields(state)
    by: dict[tuple[str, str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        for t in parse_themes(r["themes"]):
            by[(t, r["region"], r["delay"], r["universe"])].append(r)
    out = []
    for (theme, region, delay, universe), fields in by.items():
        mine = sum(1 for f in fields if used[f["field_id"]] > 0)
        mult = [f["pyramid_multiplier"] for f in fields if f.get("pyramid_multiplier")]
        out.append(
            {
                "theme": theme,
                "region": region,
                "delay": delay,
                "universe": universe,
                "fields": len(fields),
                "datasets": len({f["dataset_id"] for f in fields}),
                "used": mine,
                "coverage": round(mine / len(fields), 3),
                "multiplier": max(mult) if mult else None,
                "crowding": round(sum(f.get("alpha_count") or 0 for f in fields) / len(fields), 1),
            }
        )
    out.sort(key=lambda t: (-(t["multiplier"] or 1.0), t["coverage"], t["crowding"]))
    return out


async def expression_fields(state: AppState) -> Counter[str]:
    """How many of your Alphas read each name (a field or anything else that is not an operator)."""
    rows = await state.catalog.query("SELECT expression FROM alpha WHERE expression IS NOT NULL")
    used: Counter[str] = Counter()
    for r in rows:
        used.update(templates.fields_in(str(r["expression"])))
    return used


async def theme_alphas(
    state: AppState,
    theme: str,
    *,
    region: str,
    delay: int,
    universe: str,
    limit: int = 120,
    learned: dict[str, Any] | None = None,
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """``(expression, settings, why)`` for fields in a theme you have not yet used, least
    crowded first. Each field gets each template once: different mechanisms, not variants."""
    rows = await state.catalog.query(
        "SELECT field_id, field_type, alpha_count, user_count, pyramid_multiplier, themes FROM data_field "
        "WHERE region = ? AND delay = ? AND universe = ? AND field_type IN ('MATRIX', 'VECTOR') "
        "AND coalesce(coverage, 1) >= 0.5",
        [region, delay, universe],
    )
    used = await expression_fields(state)
    fields = [r for r in rows if theme in parse_themes(r["themes"]) and used[r["field_id"]] == 0]
    fields.sort(key=lambda r: ((r["alpha_count"] or 0), (r["user_count"] or 0)))
    base = {
        "region": region,
        "delay": delay,
        "universe": universe,
        **templates.DEFAULT_SETTINGS,
        **(learned or {}),
    }
    out: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for r in fields:
        for name, expr in templates.for_field(r["field_id"], r["field_type"]):
            out.append((expr, base, {"field": r["field_id"], "template": name, "theme": theme}))
            if len(out) >= limit:
                return out
    return out


__all__ = ["KNOWN", "QUICK_MODE", "known_windows", "parse_themes", "scan", "theme_alphas"]

if __name__ == "__main__":
    assert parse_themes('["A", "B"]') == ["A", "B"]
    assert parse_themes('[{"id": "X", "name": "Y"}]') == ["Y"]
    assert parse_themes(None) == [] and parse_themes("[]") == []
    w = known_windows(date(2026, 12, 19))[0]
    assert w["open"] and w["daysLeft"] == 1 and w["tooLate"]
    assert not known_windows(date(2026, 12, 1))[0]["tooLate"]
    print("themes: all cases as expected")

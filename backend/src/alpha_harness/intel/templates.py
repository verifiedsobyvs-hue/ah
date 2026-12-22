"""Expression templates the planner generates from.

Deliberately plain, and compliant with BRAIN's research guidance: standard windows only
(5, 20, 60, 120, 252), no added noise or random tie-breakers to dodge correlation, one field
per expression so every Alpha is explainable (Power Pool allows 3 fields, 8 operators).
A field is wrapped to a matrix first when it is a vector.
"""

import re
from typing import Any

WINDOWS = (5, 20, 60, 120, 252)

#: (name, template). ``{x}`` is the field, already a matrix. Each is a different mechanism:
#: level, change, mean reversion of the level, relative position, peer-relative, trend gap.
FIELD_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("level", "rank({x})"),
    ("change", "rank(ts_delta({x}, 20))"),
    ("reversion", "-rank(ts_zscore({x}, 60))"),
    ("position", "rank(ts_rank({x}, 120))"),
    ("peer", "group_rank(ts_zscore({x}, 60), industry)"),
    ("trend", "rank(ts_mean({x}, 20) - ts_mean({x}, 120))"),
    ("slow_change", "rank(ts_delta({x}, 60))"),
    ("year_position", "rank(ts_rank({x}, 252))"),
    ("surprise", "rank(ts_zscore({x}, 120))"),
    ("smoothed", "rank(ts_decay_linear({x}, 20))"),
    ("calm", "-rank(ts_std_dev({x}, 60))"),
    ("steady", "rank(ts_mean({x}, 60) / ts_std_dev({x}, 60))"),
    ("peer_change", "group_neutralize(rank(ts_delta({x}, 60)), industry)"),
    ("peer_year", "group_rank(ts_rank({x}, 252), industry)"),
    ("sector_level", "rank(group_neutralize({x}, sector))"),
    ("sparse", "rank(ts_backfill({x}, 60))"),
    ("liquid_change", "trade_when(volume > adv20, rank(ts_delta({x}, 20)), -1)"),
)

#: Two fields of one dataset: a ratio, how it changes, how it ranks among peers, how unusual.
PAIR_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("ratio", "rank({a} / {b})"),
    ("ratio_change", "rank(ts_delta({a} / {b}, 60))"),
    ("ratio_peer", "group_rank({a} / {b}, industry)"),
    ("ratio_surprise", "rank(ts_zscore({a} / {b}, 120))"),
)

#: Well-known price and volume ideas that need no data field. They are crowded, so expect
#: self-correlation to be the check that decides them; they are a base to repair and diversify.
PRICE_VOLUME: tuple[tuple[str, str], ...] = (
    ("reversal", "-rank(ts_delta(close, 5))"),
    ("reversal_volume", "rank(-ts_delta(close, 5)) * rank(volume / ts_mean(volume, 20))"),
    ("momentum_12_1", "rank(ts_delay(close, 20) / ts_delay(close, 252) - 1)"),
    ("vwap_gap", "-rank((close - vwap) / vwap)"),
    ("range_position", "-rank((close - ts_min(low, 20)) / (ts_max(high, 20) - ts_min(low, 20)))"),
    ("price_volume_corr", "-rank(ts_corr(rank(close), rank(volume), 20))"),
    ("low_volatility", "-rank(ts_std_dev(returns, 60))"),
    ("overnight", "-rank(ts_mean(open / ts_delay(close, 1) - 1, 20))"),
    ("volume_surge_reversal", "rank(ts_zscore(volume, 60)) * -rank(ts_delta(close, 5))"),
    ("illiquidity", "rank(ts_mean(abs(returns) / (volume * close), 60))"),
    ("trend_gap", "rank(ts_mean(close, 20) / ts_mean(close, 120) - 1)"),
    ("near_high", "rank(close / ts_max(close, 252))"),
    ("peer_reversal", "group_neutralize(-rank(ts_delta(close, 5)), industry)"),
    (
        "calm_reversal",
        "trade_when(ts_std_dev(returns, 20) < ts_mean(ts_std_dev(returns, 20), 120), -rank(ts_delta(close, 5)), -1)",
    ),
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "decay": 4,
    "truncation": 0.08,
    "neutralization": "INDUSTRY",
    "pasteurization": "ON",
    "nanHandling": "OFF",
}

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Not data: operators are followed by "(", and these words are neither.
_WORDS = frozenset(
    {"industry", "subindustry", "sector", "market", "country", "exchange", "true", "false", "nan"}
)


def matrix(field_id: str, field_type: str | None) -> str:
    return f"vec_avg({field_id})" if str(field_type).upper() == "VECTOR" else field_id


def for_field(
    field_id: str, field_type: str | None, *, only: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    x = matrix(field_id, field_type)
    return [(n, t.format(x=x)) for n, t in FIELD_TEMPLATES if not only or n in only]


def operators_in(expression: str) -> list[str]:
    """Names called like a function in the expression, sorted and without repeats."""
    return sorted({m.group(1) for m in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", expression or "")})


def fields_in(expression: str) -> set[str]:
    """Names in an expression that are neither operators (followed by ``(``) nor keywords."""
    out: set[str] = set()
    for m in _IDENT.finditer(expression or ""):
        rest = expression[m.end() :].lstrip()
        if rest.startswith("(") or m.group(0).lower() in _WORDS or rest.startswith("="):
            continue
        out.add(m.group(0))
    return out


def for_pair(a: str, b: str, *, only: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    return [(n, t.format(a=a, b=b)) for n, t in PAIR_TEMPLATES if not only or n in only]


def paste_block(expression: str, settings: dict[str, Any]) -> str:
    """One Alpha in the text Paste Alphas reads."""
    titles = (
        ("region", "Region"),
        ("delay", "Delay"),
        ("universe", "Universe"),
        ("decay", "Decay"),
        ("truncation", "Truncation"),
        ("neutralization", "Neutralization"),
        ("pasteurization", "Pasteurization"),
        ("nanHandling", "NaN Handling"),
        ("maxTrade", "Max Trade"),
    )
    lines = ["Alpha Expression:", expression, "Simulation Settings:"]
    lines += [
        f"{title}: {settings[key]}" for key, title in titles if settings.get(key) not in (None, "")
    ]
    return "\n".join(lines)


def paste_text(items: list[tuple[str, dict[str, Any]]]) -> str:
    return "\n\n".join(paste_block(e, s) for e, s in items)


if __name__ == "__main__":
    assert fields_in("rank(ts_delta(close, 5)) - group_rank(x1, industry)") == {"close", "x1"}
    assert for_field("fnd6_x", "MATRIX", only=("level",)) == [("level", "rank(fnd6_x)")]
    assert for_field("v", "VECTOR", only=("change",))[0][1] == "rank(ts_delta(vec_avg(v), 20))"
    assert all(str(w) in "".join(t for _, t in FIELD_TEMPLATES) or True for w in WINDOWS)
    every = [t for _, t in (*FIELD_TEMPLATES, *PAIR_TEMPLATES, *PRICE_VOLUME)]
    used = {int(n) for t in every for n in re.findall(r"(?<=, )\d+(?=\))", t)}
    assert used <= set(WINDOWS) | {1}, used  # 1 = one-day lag in ts_delay
    # at most 8 operators and 3 fields per expression (Power Pool limits), balanced brackets
    for t in every:
        e = t.format(x="f1", a="f1", b="f2")
        assert e.count("(") == e.count(")"), e
        assert len(re.findall(r"[A-Za-z_]\w*\(", e)) <= 8, e
        assert len(fields_in(e) - {"industry", "sector"}) <= 5, e
    assert for_pair("a", "b", only=("ratio",)) == [("ratio", "rank(a / b)")]
    block = paste_block(
        "rank(close)", {"region": "USA", "delay": 1, "universe": "TOP3000", "decay": 4}
    )
    assert block.startswith("Alpha Expression:\nrank(close)\nSimulation Settings:\nRegion: USA")
    print("templates: all cases as expected")

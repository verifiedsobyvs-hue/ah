"""The submission calendar: what the quarter, the month and the week still allow.

BRAIN's Genius page says combined performance is refreshed every 4 to 6 weeks and that alphas
submitted in the last month of a quarter may not count toward the combined performance used for
that quarter's level, though they still count toward signals and pyramids and carry into the next
quarter. This module turns that into dates, and into what the gap to the next level asks of each
remaining day. The daily cap is a setting-like constant, not read from BRAIN.
"""

import math
from datetime import date, datetime, timedelta
from typing import Any

#: Alphas a consultant may submit a day, from BRAIN's Genius FAQ ("4 Alphas and 1 SuperAlpha").
DAILY_ALPHA_CAP = 4


def quarter(today: date) -> tuple[date, date]:
    """First and last day of the quarter holding ``today``."""
    start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    nxt = date(start.year + (start.month == 10), (start.month + 3 - 1) % 12 + 1, 1)
    return start, nxt - timedelta(days=1)


def month_end(today: date) -> date:
    nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def build(
    today: date,
    *,
    signals_gap: int | None = None,
    pyramids_gap: int | None = None,
    next_level: str | None = None,
    osmosis_lock: datetime | None = None,
    windows: list[dict[str, Any]] | None = None,
    aqp_cycle: str | None = None,
) -> dict[str, Any]:
    start, end = quarter(today)
    cutoff = date(end.year, end.month, 1)  # first day of the quarter's last month
    left = (end - today).days + 1
    to_cutoff = (cutoff - today).days
    phase = "before_cutoff" if today < cutoff else "last_month"
    advice: list[str] = []
    if phase == "last_month":
        advice.append(
            "You are in the quarter's last month. Alphas submitted now still count toward signals "
            "and pyramids, but may not count toward the combined performance used for this "
            "quarter's level: the metric takes weeks to compute."
        )
    else:
        advice.append(
            f"{to_cutoff} day(s) remain before the last month starts on {cutoff.isoformat()}: "
            "submit the alphas you want to count toward combined performance before then."
        )
    need: dict[str, Any] = {
        "daysLeft": left,
        "dailyCap": DAILY_ALPHA_CAP,
        "capacity": left * DAILY_ALPHA_CAP,
    }
    if signals_gap is not None:
        per_day = math.ceil(signals_gap / left) if left else None
        reachable = signals_gap <= left * DAILY_ALPHA_CAP
        need |= {
            "signalsGap": signals_gap,
            "signalsPerDay": per_day,
            "signalsReachable": reachable,
            "nextLevel": next_level,
        }
        if signals_gap and not reachable:
            advice.append(
                f"{signals_gap} more signals are needed for {next_level} but only "
                f"{left * DAILY_ALPHA_CAP} can still be submitted at {DAILY_ALPHA_CAP} a day."
            )
        elif signals_gap:
            advice.append(
                f"About {per_day} signal(s) a day for {left} day(s) reaches {next_level} on signals."
            )
    if pyramids_gap:
        need["pyramidsGap"] = pyramids_gap
        advice.append(f"{pyramids_gap} more pyramid(s) to light, three submitted alphas each.")
    events: list[dict[str, Any]] = [
        {
            "date": cutoff.isoformat(),
            "kind": "cutoff",
            "title": "Last month of the quarter starts",
            "note": "Later submissions may miss this quarter's combined performance.",
        },
        {
            "date": end.isoformat(),
            "kind": "quarter_end",
            "title": "Quarter ends",
            "note": "Signals and pyramids count to this day.",
        },
        {
            "date": (end + timedelta(days=8)).isoformat(),
            "kind": "levels",
            "title": "New Genius levels take effect",
            "note": "Within the first week of the new quarter, per BRAIN.",
        },
        {
            "date": month_end(today).isoformat(),
            "kind": "month_end",
            "title": "Month ends",
            "note": "Power Pool monthly slots reset"
            + (f"; AQP cycle {aqp_cycle} closes" if aqp_cycle else "")
            + ".",
        },
    ]
    if osmosis_lock:
        events.append(
            {
                "date": osmosis_lock.date().isoformat(),
                "at": osmosis_lock.isoformat(),
                "kind": "osmosis",
                "title": "Weekly Osmosis lock",
                "note": "Enter your points before this.",
            }
        )
    for w in windows or []:
        if w.get("open") or (w.get("daysLeft") or -1) >= 0:
            events.append(
                {
                    "date": w["end"],
                    "kind": "theme",
                    "title": f"{w['name']} ends",
                    "note": "Theme window." if not w.get("tooLate") else "Too late for new work.",
                }
            )
    events = sorted((e for e in events if e["date"] >= today.isoformat()), key=lambda e: e["date"])
    for e in events:
        e["inDays"] = (date.fromisoformat(e["date"]) - today).days
    return {
        "today": today.isoformat(),
        "quarter": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "daysLeft": left,
            "cutoff": cutoff.isoformat(),
            "phase": phase,
        },
        "need": need,
        "advice": advice,
        "events": events,
    }


if __name__ == "__main__":
    assert quarter(date(2026, 12, 21)) == (date(2026, 10, 1), date(2026, 12, 31))
    assert quarter(date(2027, 1, 1)) == (date(2027, 1, 1), date(2027, 3, 31))
    assert quarter(date(2026, 5, 31))[1] == date(2026, 6, 30)
    assert month_end(date(2026, 12, 21)) == date(2026, 12, 31) and month_end(
        date(2026, 2, 3)
    ) == date(2026, 2, 28)
    c = build(date(2026, 12, 21), signals_gap=95, pyramids_gap=4, next_level="MASTER")
    assert c["quarter"]["phase"] == "last_month" and c["quarter"]["cutoff"] == "2026-12-01"
    assert (
        c["quarter"]["daysLeft"] == 11
        and c["need"]["signalsPerDay"] == 9
        and c["need"]["signalsReachable"] is False
    )
    assert "may not count" in c["advice"][0] and "only 44" in c["advice"][1]
    early = build(date(2026, 11, 3), signals_gap=20, next_level="EXPERT")
    assert early["quarter"]["phase"] == "before_cutoff" and "28 day(s)" in early["advice"][0]
    assert early["need"]["signalsReachable"] is True
    kinds = {e["kind"] for e in c["events"]}
    assert (
        "cutoff" not in kinds and {"quarter_end", "month_end", "levels"} <= kinds
    )  # past dates drop out
    assert c["events"][0]["inDays"] == 10 and [e["inDays"] for e in c["events"]] == sorted(
        e["inDays"] for e in c["events"]
    )
    print("schedule: all cases as expected")

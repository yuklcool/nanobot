"""Daily and hourly summaries shared by the Hezhou and demonstration canvases."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from nanobot.smartlight.electrical import reading


def _mean(rows: list[dict[str, Any]], key: str) -> float | None:
    values = [v for row in rows if (v := reading(row.get(key))) is not None]
    return round(sum(values) / len(values), 2) if values else None


def city_trends(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fields = ("open_pct", "online_pct", "kwh", "missing", "invalid")
    days = [{"day": row["day"], **{k: reading(row.get(k)) for k in fields}} for row in rows]
    changes: dict[str, float | None] = {}
    for key in fields:
        before, after = _mean(days[:-7], key), _mean(days[-7:], key)
        changes[key] = round(after - before, 2) if before is not None and after is not None else None
    return {"days": days, "week_change": changes}


def cabinet_history(
    rows: list[dict[str, Any]], patrol: list[dict[str, Any]], end: datetime,
) -> dict[str, Any]:
    state = rows[0].get("cabinet_state")
    prior = rows[-8:-1]
    baseline = _mean(prior, "kwh")
    days: list[dict[str, Any]] = []
    notes: list[str] = []
    for index in range(max(0, len(rows) - 7), len(rows)):
        day = rows[index]
        history = rows[max(0, index - 7):index]
        avg = _mean(history, "kwh")
        kwh = reading(day.get("kwh"))
        days.append({"day": day["day"], "kwh": kwh, "invalid": day.get("invalid", 0)})
        if (state != "disabled" and kwh is not None and avg is not None and avg >= 5
                and sum((reading(r.get("kwh")) or 0) > 0 for r in history) >= 4):
            if kwh <= avg * 0.5 or kwh >= avg * 1.5:
                pct = round(100 * (kwh / avg - 1), 1)
                notes.append(f"{day['day'][5:]} 用电{'骤降' if pct < 0 else '上升'} {abs(pct):g}%")
    by_hour = {r["hour"]: r for r in patrol}
    hours: list[dict[str, Any]] = []
    for i in range(48, 0, -1):
        stamp = (end - timedelta(hours=i)).strftime("%Y-%m-%d %H:00")
        sample = by_hour.get(stamp, {})
        hours.append({
            "hour": stamp, **{k: reading(sample.get(k)) for k in ("a", "b", "c", "total", "outgoing", "leak_ma")},
            "feedback_mismatch": sample.get("feedback_mismatch") is True,
            "over_limit": sample.get("over_limit") is True,
        })
    for key, label in (("a", "A 相"), ("b", "B 相"), ("c", "C 相"), ("total", "进线"), ("outgoing", "出线"), ("leak_ma", "漏电")):
        peak = max((h for h in hours if h[key] is not None), key=lambda h: h[key], default=None)
        if peak and peak[key] > 0:
            notes.append(f"{label}峰值 {peak[key]:g} {'mA' if key == 'leak_ma' else 'A'}（{peak['hour'][5:]}）")
    mismatches = sum(hour["feedback_mismatch"] for hour in hours)
    skewed_hours = sum(
        not hour["feedback_mismatch"]
        and (hour["outgoing"] or 0) > 1
        and 0 < (hour["total"] or 0) < (hour["outgoing"] or 0) * 0.25
        for hour in hours
    )
    if skewed_hours:
        notes.insert(0, f"{skewed_hours} 个小时支路出线电流远大于进线总电流，疑似进线采集未接全，请以出线电流为准。")
    if mismatches:
        notes.insert(0, f"{mismatches} 个小时曾同时测到进线 0 A、支路出线有电流。请检查进线采集模块，不能仅凭此判断停电。")
    exceeded = [h for h in hours if h["over_limit"]]
    if exceeded:
        notes.insert(0, f"有 {len(exceeded)} 个时段漏电超限，最近一次 {exceeded[-1]['hour']}")
    return {
        "name": rows[0]["name"], "rtu_code": rows[0]["rtu_code"], "days": days, "cabinet_state": state,
        "baseline_kwh": baseline, "baseline_days": sum(r.get("kwh") is not None for r in prior),
        "hours": hours, "notes": notes,
    }

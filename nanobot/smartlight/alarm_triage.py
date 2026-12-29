"""Evidence gates for the local alarm review queue. No field control or upstream writes."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any

from nanobot.smartlight.alarm_evidence import cabinet_description
from nanobot.smartlight.electrical import reading

RULES = ("under05", "rating", "timing")
Row = dict[str, Any]
_BEIJING = timezone(timedelta(hours=8))


def _stamp(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp.astimezone(_BEIJING).replace(tzinfo=None) if stamp.tzinfo else stamp


def _lamp(row: Row, start: datetime, now: datetime) -> tuple[str, str] | None:
    sample = _stamp(row.get("sample_at"))
    volts = reading(row.get("voltage"))
    watts = reading(row.get("active_power"))
    amps = reading(row.get("lamp_isp"))
    rated = reading(row.get("rated_w"))
    # Low nameplate power alone cannot prove that a lamp was on.
    if (not sample or not start <= sample <= now or not volts or not 100 < volts < 300
            or not amps or not 0 < amps < 0.5 or not watts or watts <= 5
            or (reading(row.get("is_switch_on")) or 0) <= 0):
        return None
    label = f"额定 {rated:g}W，" if rated and rated > 0 else ""
    age = "记录已超过36小时，请复核新巡测。" if now - sample > timedelta(hours=36) else ""
    return "under05", (
        f"{label}末次巡测 {sample:%Y-%m-%d %H:%M:%S}，{volts:g}V、{watts:g}W、{amps:g}A。"
        f"当时有功率，电流低于 0.5A。{age}"
    )


def _box(row: Row, start: datetime, loads: list[Row]) -> tuple[str, str] | None:
    name = row["hitch_name"]
    if name not in {"相欠电流", "回路欠电流"}:
        return None
    clock = start.time()
    try:
        sunset = time.fromisoformat(str(row.get("sunset")))
        evening = abs(start - datetime.combine(start.date(), sunset)) <= timedelta(minutes=10)
    except ValueError:
        evening = False
    transition = time(6, 53) <= clock < time(7, 11) or evening
    if not transition and (name != "回路欠电流" or time(6, 53) <= clock < time(20)):
        return None

    # Reject the entire record if even one addressed circuit has contradictory evidence.
    intro = str(row.get("hitch_intro") or "").replace("（", "(").replace("）", ")")
    if not intro.startswith(name + "(") or not intro.endswith(")"):
        return None
    lit_majority = True
    for part in re.split("[,，]", intro[len(name) + 1:-1]):
        match = re.fullmatch(r"\s*(\d+-[ABC]-\d+|[ABC])\s*\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*", part)
        if not match or not 0 < float(match[2]) < float(match[3]):
            return None
        addr = match[1]
        if (len(addr) == 1) != (name == "相欠电流"):
            return None
        linked = [r for r in loads if r["address"] == addr or f"-{addr}-" in r["address"]]
        if any(r["lost"] for r in linked):
            return None
        if not linked or any(r["lit"] * 2 <= r["heads"] for r in linked):
            lit_majority = False
    _, detail = cabinet_description(row)
    if transition:
        window = "日落前后10分钟" if evening else "清晨关灯窗口"
        return "timing", f"{detail}发生在{window}，请核对单灯与箱体开关时序。"
    if row.get("timed_rating") is False or lit_majority:
        reason = "该箱未配分时段额定电流" if row.get("timed_rating") is False else "各告警回路均有过半灯具在告警后带电亮灯"
        return "rating", f"{detail}{reason}，请核对调光档位与告警基准。"
    return None


def separate_plan_alarms(
    rows: list[Row], *, cabinet: bool, periodic: bool, snapshot_at: Any, loads: dict[str, list[Row]],
    archived: set[str], outages: dict[str, list[Row]], matches: list[Row],
) -> list[Row]:
    """Partition before correlation so independent fault counts exclude threshold matches."""
    now = _stamp(snapshot_at)
    remaining: list[Row] = []
    for row in rows:
        aid = str(row["alarm_id"])
        start = _stamp(row.get("occur_date" if cabinet else "occur_time"))
        code = str(row.get("rtu_code") or "")
        name = row.get("hitch_name")
        if (not now or not start or start > now or row.get("disabled") or not code
                or aid in archived or (periodic and (f"REC-{aid}" in archived or now - start > timedelta(hours=36)))):
            remaining.append(row)
            continue
        # A later daytime outage cannot explain an earlier, already inactive night record.
        end = max(start, _stamp(row.get("last_seen_time") or row.get("last_date")) or start) if periodic else now
        if any((_stamp(c.get("occur_date")) or start) <= end for c in outages.get(code, [])):
            remaining.append(row)
            continue
        if cabinet:
            hit = _box(row, start, loads.get(aid, []))
        elif name == "欠流报警" and (not periodic or start.hour >= 17 or start.hour < 8):
            hit = _lamp(row, start, now)
        else:
            hit = None
        if not hit:
            remaining.append(row)
            continue
        key, evidence = hit
        road = row.get("valid_street_name") or row.get("street_name") or ""
        pole = row.get("lamp_post_code") or ""
        device = (row.get("control_cabinet_name") or "配电箱") if cabinet else (
            f"{pole or '杆号待核'} {row.get('lamp_effect_name') or ''}".strip()
        )
        matches.append({
            "event_id": f"PLAN-{aid}", "kind": "plan_false", "rule_key": key, "periodic": periodic,
            "title": f"{device}（{code}） / {name}", "device_code": pole or code, "rtu_code": code,
            "has_pole": bool(pole), "sample_poles": [pole] if pole else [], "road": road, "focus_road": road,
            "evidence": f"首次告警 {start:%Y-%m-%d %H:%M:%S}。{evidence}",
            "raw_count": 1, "disposed": False, "recovered": False,
        })
    return remaining

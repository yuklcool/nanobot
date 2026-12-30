"""Join pole measurements to their own arm and preserve the distinction between trigger and refresh."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from nanobot.smartlight.electrical import (
    parse_elecparam_point,
    parse_undercurrent_params,
    reading,
    undercurrent_threshold,
)

Row = dict[str, Any]
_RADIUS = timedelta(minutes=30)
_BEIJING = timezone(timedelta(hours=8))


def cluster_alarms(data: Row, pole_code: str) -> list[Row]:
    return [
        {"alarm_id": a["event_id"], "event_id": a["event_id"], "hitch_name": a["title"].split("·")[-1].strip()}
        for a in data["clusters"] if a["kind"] == "lamp" and not a["disposed"] and a["device_code"] == pole_code
    ]


def _time(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp.astimezone(_BEIJING).replace(tzinfo=None) if stamp.tzinfo else stamp


def patrol_windows(start: datetime, end: datetime, alarms: list[Row]) -> list[tuple[datetime, datetime]]:
    windows = {(start, end)}
    for row in alarms:
        if row.get("historical"):
            continue
        for key in ("occur_time", "last_seen_time"):
            when = _time(row.get(key))
            if when and when < start:
                windows.add((when - _RADIUS, min(when + _RADIUS, end)))
    merged: list[tuple[datetime, datetime]] = []
    for left, right in sorted(windows):
        if merged and left <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(right, merged[-1][1])
        else:
            merged.append((left, right))
    return merged


def _lit(point: Row) -> bool:
    return bool(point.get("switch_on") and (point.get("voltage_v") or 0) > 100 and (point.get("active_w") or 0) > 0)


def _nearest(points: dict[datetime, Row], when: datetime) -> Row | None:
    if not points:
        return None
    stamp = min(points, key=lambda t: abs(t - when))
    return points[stamp] if abs(stamp - when) <= _RADIUS else None


def _snapshot(point: Row | None) -> str:
    if not point:
        return "前后30分钟无同臂巡测"
    values = [str(point["cop_date"])[5:]]
    for key, unit in (("voltage_v", "V"), ("current_a", "A"), ("active_w", "W"), ("dimming", "%")):
        if point.get(key) is not None:
            values.append(("调光 " if key == "dimming" else "") + f"{point[key]:g}{unit}")
    return " / ".join(values) if len(values) > 1 else values[0] + " 电参缺失"


def _assess(
    name: str,
    trigger: Row | None,
    refresh: Row | None,
    last: datetime | None,
    *,
    clear: Row | None = None,
    cleared: datetime | None = None,
    rated_w: float | None = None,
    threshold_a: float = 0.15,
    non_current: bool = False,
) -> tuple[str, str]:
    if "漏电" in name or "过流" in name or "接地" in name:
        return "安全隐患", "即使有亮灯记录，仍需现场复核线路安全。"
    if name == "欠流报警" and trigger and _lit(trigger) and (trigger.get("current_a") or 0) > 0:
        amps = float(trigger["current_a"])
        watts = trigger.get("active_w")
        dim = trigger.get("dimming")
        arm_spec = f"额定 {rated_w:g}W，" if rated_w and rated_w > 0 else ""
        power_note = f"（仍有 {watts:g}W 功率）" if watts else "（仍有功率）"
        clear_note = ""
        pending_note = "当前转为非当前状态（尚未解除），" if non_current else ""
        if cleared and clear and (clear.get("current_a") or 0) > threshold_a:
            clear_dim = clear.get("dimming")
            if clear_dim is not None:
                clear_note = (
                    f"{str(cleared)[11:16]} 调光至 {clear_dim:g}% 后电流回升至 "
                    f"{clear['current_a']:g}A（高于阈值 {threshold_a:g}A），已自动消警。"
                )
            else:
                clear_note = (
                    f"{str(cleared)[11:16]} 电流回升至 {clear['current_a']:g}A"
                    f"（高于阈值 {threshold_a:g}A），已自动消警。"
                )
        if amps <= threshold_a:
            if dim is not None and 0 < dim < 100:
                return "调光低流", (
                    f"{arm_spec}调光 {dim:g}% 时实测 {amps:g}A，触发现行欠流阈值 {threshold_a:g}A{power_note}。"
                    f"{clear_note or (pending_note + '请核对调光档位与欠流阈值。')}"
                )
            return "带电低流", (
                f"{arm_spec}巡测实测 {amps:g}A{power_note}，触发现行欠流阈值 {threshold_a:g}A。"
                f"{clear_note or (pending_note + '请核对灯具额定功率与欠流阈值。')}"
            )
        if dim is not None and 0 < dim < 100:
            return "调光低流", (
                f"{arm_spec}调光 {dim:g}% 时实测 {amps:g}A{power_note}，已高于现行欠流阈值 {threshold_a:g}A。"
                f"{clear_note or (pending_note + '请结合欠流参数变更复核。')}"
            )
        return "带电低流", (
            f"{arm_spec}巡测实测 {amps:g}A{power_note}，已高于现行欠流阈值 {threshold_a:g}A。"
            f"{clear_note or (pending_note + '请结合欠流参数变更复核。')}"
        )
    if trigger and (trigger.get("voltage_v") or 0) > 100 and trigger.get("active_w") == 0 and trigger.get("current_a") == 0:
        return "有电无流", "触发附近有电压、无电流和功率，请核对关灯指令、驱动与光源。"
    if "无电" in name and last and 6 <= last.hour < 8 and refresh and _lit(refresh):
        sample = _time(refresh["cop_date"])
        if sample and timedelta() <= last - sample <= timedelta(minutes=10):
            return "清晨刷新待核", "刷新前仍亮灯，可能与清晨关灯有关。缺少分闸反馈，不能认定为误报。"
    if not trigger:
        return "待现场复核", "触发附近缺少同臂记录，不能用后续亮灯反推当时状态。"
    return "待现场复核", "巡测与告警时间可能不同，请核对供电、灯具和现场记录。"


def _verdict(arms: list[Row], events: list[Row]) -> tuple[str, str]:
    summaries: list[str] = []
    tone = "warn" if any(not e["historical"] for e in events) else "ok"
    for arm in arms:
        points = arm["points"]
        label = arm["effect"]
        if not points:
            summaries.append(f"{label}缺少巡测，亮灭待核。")
            if tone == "ok":
                tone = "warn"
            continue
        lit = sum(_lit(p) for p in points)
        runs: list[list[Row]] = []
        for p in points:
            if not runs or (datetime.fromisoformat(p["cop_date"]) -
                            datetime.fromisoformat(runs[-1][-1]["cop_date"])) > _RADIUS:
                runs.append([])
            runs[-1].append(p)
        # Never describe daytime gaps between two nights as continuous lighting.
        longest = max(runs, key=len)
        steps: list[str] = []
        for p in longest:
            if p["dimming"] is not None and _lit(p):
                dim = f"{p['dimming']:g}%"
                if not steps or dim != steps[-1]:
                    steps.append(dim)
        summary = f"{label}共 {len(points)} 次巡测，其中 {lit} 次有亮灯记录"
        if lit == len(points):
            span = f"{longest[0]['cop_date'][5:16]} 至 {longest[-1]['cop_date'][5:16]}"
            summary = f"{label} {span}，{len(longest)} 次巡测均有亮灯记录"
            if len(runs) > 1:
                summary += f"（另有 {len(points) - len(longest)} 次亮灯记录）"
        if lit != len(points) and tone == "ok":
            tone = "warn"
        if any(p["switch_on"] and p["active_w"] == 0 and (p["voltage_v"] or 0) > 100 for p in points):
            tone = "err"
            summary += "，曾开灯有电压但功率为零"
        if steps and lit == len(points):
            summary += "，调光 " + (" → ".join(steps) if len(steps) <= 6 else f"末档 {steps[-1]}")
        summaries.append(summary + "。")
    if any(a["tag"] == "安全隐患" for a in events):
        tone = "err"
        summaries.append("存在安全告警，请先现场排查。")
    for event in events:
        if event["tag"] in {"调光低流", "清晨刷新待核"}:
            field = "first_at" if event["tag"] == "调光低流" else "last_at"
            stamp_txt = event[field][5:16] if len(event[field]) >= 16 else event[field][11:16]
            prefix = "已解除历史" if event["historical"] else ("非当前未解除" if event.get("non_current") else "")
            summaries.append(stamp_txt + " " + prefix + event["name"] + "，" + event["reason"])
    if not summaries:
        return "warn", "暂无分臂巡测，亮灭待核。"
    return tone, "".join(dict.fromkeys(summaries))


def assemble_patrol(
    pole: Row,
    raw_arms: list[Row],
    alarms: list[Row],
    samples: list[Row],
    start: datetime,
    end: datetime,
    undercurrent_params: Any = None,
) -> Row:
    params = parse_undercurrent_params(undercurrent_params)
    arms: list[Row] = []
    events: list[Row] = []
    series: dict[str, dict[datetime, Row]] = {}
    for raw in raw_arms:
        key = str(raw["alone_lamp_id"])
        effect = raw.get("lamp_effect_name") or "未分类"
        rated_w = reading(raw.get("rated_w"))
        lamp_type = raw.get("lamp_type_name")
        points: dict[datetime, Row] = {}
        series[key] = points
        previous: Row | None = None
        for sample in samples:
            stamp = _time(sample.get("cop_date"))
            if not stamp or sample.get("alone_lamp_id") != key:
                continue
            point: Row = {k: reading(sample.get(k)) for k in ("voltage_v", "current_a", "active_w", "power_factor", "dimming")}
            point.update(cop_date=str(stamp), switch_on=sample.get("switch_on"), event_kind="normal", event_tag="")
            if previous and start <= stamp <= end:
                if point["switch_on"] is not None and previous["switch_on"] is not None and point["switch_on"] != previous["switch_on"]:
                    point.update(event_kind="switch", event_tag="开关切换")
                elif point["dimming"] is not None and previous["dimming"] is not None and point["dimming"] != previous["dimming"]:
                    point.update(event_kind="switch", event_tag=f"调光至 {point['dimming']:g}%")
            points[stamp] = point
            if start <= stamp <= end:
                previous = point
        arms.append({
            "alone_lamp_id": key,
            "effect": effect,
            "rated_w": rated_w,
            "lamp_type_name": lamp_type,
            "undercurrent_a": undercurrent_threshold(lamp_type, rated_w, params),
            "points": [p for t, p in points.items() if start <= t <= end],
        })

    for row in alarms:
        first, last = _time(row.get("occur_time")), _time(row.get("last_seen_time"))
        cleared = _time(row.get("cleared_time"))
        historical = bool(row.get("historical"))
        non_current = bool(row.get("non_current")) and not historical
        if historical and (not first or not (
            start <= first <= end
            or (cleared and start <= cleared <= end)
            or (last and start <= last <= end)
        )):
            continue
        effect = row.get("lamp_effect_name")
        key = row.get("alone_lamp_id")
        if not key:
            candidates = [a["alone_lamp_id"] for a in arms if not effect or a["effect"] == effect]
            key = candidates[0] if len(candidates) == 1 else None
        arm_meta = next((a for a in arms if a["alone_lamp_id"] == key), None)
        rated_w = arm_meta["rated_w"] if arm_meta and arm_meta["rated_w"] is not None else reading(row.get("rated_w"))
        lamp_type = (arm_meta.get("lamp_type_name") if arm_meta else None) or row.get("lamp_type_name")
        threshold_a = undercurrent_threshold(lamp_type, rated_w, params)
        points = series.get(key or "", {})
        name = re.sub(r"htch\d+|sl\.\w+", "", str(row.get("hitch_name") or ""), flags=re.I).strip() or "单灯告警"
        nearby: list[Row | None] = []
        for when, label, snap_key in (
            (first, "触发", "add_elecparam"),
            (last, "刷新", "last_elecparam"),
        ):
            hit = _nearest(points, when) if when else None
            if hit and (label == "触发" or first != last):
                hit["event_kind"] = "alarm"
                hit["event_tag"] = "、".join(filter(None, [hit["event_tag"], name + label]))
            nearby.append(hit or parse_elecparam_point(row.get(snap_key), when))
        trigger, refresh = nearby
        clear_hit = _nearest(points, cleared) if historical and cleared else None
        if clear_hit:
            if clear_hit["event_kind"] == "normal":
                clear_hit["event_kind"] = "switch"
            clear_hit["event_tag"] = "、".join(filter(None, [clear_hit["event_tag"], name + "解除"]))
        clear = clear_hit or (parse_elecparam_point(row.get("conduct_elecparam"), cleared) if historical else None)
        tag, reason = _assess(
            name, trigger, refresh, last,
            clear=clear, cleared=cleared, rated_w=rated_w, threshold_a=threshold_a, non_current=non_current,
        )
        selected = trigger if first and start <= first <= end else refresh
        if not selected or not start <= datetime.fromisoformat(selected["cop_date"]) <= end:
            selected = trigger if first and first < start else None
        events.append({
            "alarm_id": row["alarm_id"], "event_id": row.get("event_id"), "archivable": bool(row.get("archivable")),
            "alone_lamp_id": key, "name": name, "historical": historical, "non_current": non_current,
            "effect": effect or (arm_meta["effect"] if arm_meta else "灯臂待核"),
            "first_at": str(first) if first else "", "last_at": str(last) if last else "",
            "cleared_at": str(cleared) if historical and cleared else "",
            "pending_days": max(0, (end - first).days) if first and not historical else None,
            "trigger_snapshot": _snapshot(trigger), "refresh_snapshot": _snapshot(refresh),
            "clear_snapshot": _snapshot(clear) if historical and cleared else "",
            "threshold_a": threshold_a if name == "欠流报警" else None,
            "nearest_point_ts": selected["cop_date"] if selected else None, "tag": tag, "reason": reason,
            "trigger_points": [p for t, p in points.items() if first and first < start and abs(t - first) <= _RADIUS],
        })
    tone, verdict = _verdict(arms, events)
    return {**pole, "arms": arms, "alarms": [e for e in events if not e["historical"]],
            "past_alarms": [e for e in events if e["historical"]], "verdict_tone": tone, "verdict_text": verdict,
            "hours": int((end - start).total_seconds() / 3600)}


def patrol_report(data: Row) -> Row:
    return {
        "summary": f"{data['pole_code']}近{data['hours']}小时巡测核验：{data['verdict_text']}",
        "道路": data.get("road"), "配电箱": data.get("cabinet_name"), "终端号": data.get("rtu_code"),
        "分臂巡测": [
            {"灯臂": a["effect"], "采样次数": len(a["points"]), "亮灯记录": sum(_lit(p) for p in a["points"]),
             "末次巡测": _snapshot(a["points"][-1]) if a["points"] else "缺测，亮灭待核"}
            for a in data["arms"]
        ],
        "未消告警数": len(data["alarms"]),
        "records": [
            {
                "状态": "已解除历史记录" if e["historical"] else ("非当前（未解除）" if e.get("non_current") else "未消告警"),
                "告警": e["name"], "灯臂": e["effect"],
                "首次发生": e["first_at"], "首次附近巡测": e["trigger_snapshot"],
                "末次刷新": e["last_at"], "刷新附近巡测": e["refresh_snapshot"],
                **({"解除时间": e["cleared_at"], "解除附近巡测": e["clear_snapshot"]} if e.get("cleared_at") else {}),
                "研判": e["tag"], "说明": e["reason"],
            }
            for e in data["alarms"] + data["past_alarms"]
        ],
    }

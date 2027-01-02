"""Conservative, per-incident attribution for the Hezhou alarm snapshot."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, time, timedelta, timezone
from typing import Any

from nanobot.smartlight.electrical import (
    numbered_readings,
    phase_readings,
    reading,
    relay_current,
    relay_position,
)

Row = dict[str, Any]
# Explicit allowlist. In particular, overcurrent, leakage, light-source and mixed voltage faults stay independent.
_SUPPLY = {"进缆无电故障", "进线无电", "失电", "单灯欠压", "欠流报警"}
_OUTAGE = {"回路断路", "电源停电", "缺相"}
_WINDOW = timedelta(minutes=30)
_LOCAL = timezone(timedelta(hours=8))
_RECOVERED = "该告警已退出实时列表，仍未归档。退出实时告警不代表已修好。"
_SAFETY = "涉漏电隐患仍建议现场复核安全。"


def raw_alarm_breakdown(lamps: Iterable[object], cabinets: Iterable[object]) -> Row:
    """Group names before any recovery, noise, linkage or archive filtering."""
    def types(names: Iterable[object], fallback: str) -> list[Row]:
        counts: Counter[str] = Counter()
        for value in names:
            name = re.sub(r"htch\d+|sl\.[a-z0-9_]+|[a-z]+_[a-z0-9_]+", "", str(value or ""), flags=re.I)
            name = re.sub(r"（\s*）|\(\s*\)|\[\s*\]|【\s*】", "", name).strip(" :：-/")
            counts[name or fallback] += 1
        return [{"name": name, "count": count}
                for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]

    lamp_types = types(lamps, "单灯告警")
    cabinet_types = types(cabinets, "配电箱告警")
    return {
        "lamp_total": sum(row["count"] for row in lamp_types), "lamp_types": lamp_types,
        "cabinet_total": sum(row["count"] for row in cabinet_types), "cabinet_types": cabinet_types,
    }


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def alarm_stamp(value: Any) -> datetime | None:
    stamp = _time(value)
    return stamp.astimezone(_LOCAL).replace(tzinfo=None) if stamp and stamp.tzinfo else stamp


def duration(span: timedelta) -> str:
    minutes = int(span.total_seconds() // 60)
    if minutes < 1:
        return "不足 1 分钟"
    if minutes < 60:
        return f"{minutes} 分钟"
    if minutes < 1440:
        return f"{minutes // 60} 小时"
    return f"{span.days} 天"


def _timeline(row: Row, now: datetime | None, recovered: bool) -> str:
    first = alarm_stamp(row.get("occur_time") or row.get("occur_date"))
    last = alarm_stamp(row.get("last_seen_time") or row.get("last_date"))
    parts = [f"首次告警 {first:%Y-%m-%d %H:%M:%S}" if first else "首次告警时间待核"]
    if last and (recovered or not first or last - first >= timedelta(minutes=1)):
        label = "状态变更或末次刷新" if recovered else "最近刷新"
        parts.append(f"{label} {last:%Y-%m-%d %H:%M:%S}")
    if not recovered:
        hours = reading(row.get("elapsed_hours"))
        span = now - first if now and first else timedelta(hours=hours) if hours is not None else None
        if span is not None and span >= timedelta():
            label = "已持续离线" if row.get("hitch_name") in {"不在线", "不在线（连续）"} else "已持续"
            parts.append(f"{label} {duration(span)}")
    return " / ".join(parts)


def _evidence(timeline: str, telemetry: str, verdict: str, advice: str) -> Row:
    detail = dict(timeline=timeline, telemetry=telemetry, verdict=verdict, advice=advice)
    return {"evidence_detail": detail, "evidence": "。".join(s.rstrip("。") for s in detail.values()) + "。"}


def parse_clock(value: Any) -> time | None:
    raw = str(value or "").strip()
    try:
        return time.fromisoformat("0" + raw if raw[1:2] == ":" else raw).replace(tzinfo=None)
    except ValueError:
        return None


def _alarm_time_label(row: Row, at: datetime) -> str:
    first = alarm_stamp(row.get("occur_time"))
    return f"末次刷新于 {at:%H:%M}" if first and at > first else f"告警于 {at:%H:%M}"


def night_lighting_label(row: Row) -> str | None:
    """Use the event day's solar schedule, never today's dimming schedule."""
    at = alarm_stamp(row.get("last_seen_time") or row.get("occur_time"))
    sunrise, sunset = parse_clock(row.get("alarm_sunrise")), parse_clock(row.get("alarm_sunset"))
    if not at or not sunrise or not sunset:
        return None
    dawn = datetime.combine(at.date(), sunrise) - timedelta(minutes=15)
    if dawn <= at < datetime.combine(at.date(), sunset):
        return None
    return f"{_alarm_time_label(row, at)}（夜间亮灯时段，日落 {sunset:%H:%M} 至日出 {sunrise:%H:%M}）"


def clock_distance(row: Row, *, sunrise_only: bool = False) -> tuple[str, float | None]:
    """Compare the refresh with the references for that same date, never a different day's sunrise."""
    at = alarm_stamp(row.get("last_seen_time") or row.get("occur_time"))
    if not at:
        return "告警时刻待核", None
    refs: list[tuple[float, str]] = []
    ref_fields = (
        (("alarm_sunrise", "日出"),)
        if sunrise_only
        else (("alarm_sunrise", "日出"), ("planned_off", "计划关灯"), ("alarm_sunset", "日落"))
    )
    for key, label in ref_fields:
        clock = parse_clock(row.get(key))
        if not clock:
            continue
        delta = (at - datetime.combine(at.date(), clock)).total_seconds() / 60
        refs.append((delta, f"{label} {clock:%H:%M}"))
    prefix = _alarm_time_label(row, at)
    if not refs:
        return prefix + "，日出时刻待核", None
    delta, ref = min(refs, key=lambda pair: abs(pair[0]))
    minutes = round(abs(delta), 1)
    if minutes < 60:
        offset = f"{minutes:g} 分钟"
    else:
        hrs, mins = divmod(round(abs(delta)), 60)
        offset = f"{hrs} 小时" if mins == 0 else f"{hrs} 小时 {mins} 分钟"
    direction = "早于" if delta < 0 else "晚于"
    return (f"{prefix}，{direction}{ref} 约 {offset}" if delta else f"{prefix}，与{ref}一致"), delta


def lamp_extras(row: Row) -> list[str]:
    extras: list[str] = []
    pf, dim = reading(row.get("power_factor")), reading(row.get("dimming_value"))
    if pf is not None and 0 <= pf <= 1:
        extras.append(f"功率因数 {pf:g}")
    if dim is not None and 0 <= dim <= 100:
        extras.append(f"调光 {dim:g}%")
    return extras


def _lamp_verdict(row: Row, v: float | None, w: float | None, rated: float | None,
                  stale: bool, recovered: bool) -> tuple[str, str]:
    name = str(row.get("hitch_name") or "")
    safety = "漏电" in name or "接地" in name
    if recovered:
        state = "末次巡测未能确认复亮"
        if w is not None and w > 0:
            state = (
                "末次巡测带载亮灯"
                if (v is None or v >= 85) and w >= 5 and (reading(row.get("is_switch_on")) or 0) > 0
                else "末次巡测有负载"
            )
        return _RECOVERED + state + "。", _SAFETY if safety else "核对告警变更后的亮灭曲线，确认是否复发。"
    if safety:
        risk = "末次带电存在触电安全风险" if (v or 0) > 50 or (w or 0) > 0 else "不能排除漏电或接地风险"
        return risk + "。", "立即优先断电隔离，由持证电工检测灯杆接地与绝缘阻值。"
    if name in {"灯源异常灭灯", "灯源故障"}:
        if v is not None and v > 100 and w == 0:
            symptom = "本臂带电但零功率" if row.get("arm_dark") else "末次有电压但零功率"
            return (f"{symptom}（{v:g}V），疑似灯具驱动电源、光源损坏或单控输出故障。",
                    "优先检修灯头驱动与光源模组。")
        if v is not None and v <= 10 and w == 0:
            symptom = "实测零电压零功率" if v == 0 else f"末次仅 {v:g}V 且功率为零"
            return (f"{symptom}，疑似杆底进线断电、保险熔断或上游支路失电。",
                    "先核查配电箱出线回路与杆底进线电源。")
        if v is not None and 0 < v < 85:
            detail = f"仅 {v:g}V，残余功率 {w:g}W" if w and w > 0 else f"仅 {v:g}V"
            return (
                f"末次电压严重偏低（{detail}），低于灯具驱动启动门槛，高度疑似缺相、零线漂移或进线严重虚接导致灭灯。",
                "优先排查配电箱三相零线、出线回路压降及杆底进线端子。",
            )
        if w is not None and w >= 5:
            return (f"同臂末次实测带载（{w:g}W），与灭灯告警不一致，疑似间歇故障或旧单未自动解除。",
                    "点击「查看监测记录」核对近期亮灭曲线。")
        hint = "暂无同臂有效巡测" if v is None and w is None else "同臂亮灯证据不足"
        return hint + "，无法区分失电或光源损坏。", "现场核查单控供电与灯具亮灭。"
    if name in {"进缆无电故障", "进线无电"}:
        if stale:
            cause = "巡测长期停更，需先确认单控通信和供电，旧读数无法确认当前失电。"
        elif row.get("batch_evidence"):
            cause = "多灯同时上报，优先核对箱体停电或集中拉闸。"
        elif (v or 0) > 100 or (w or 0) >= 5:
            cause = "末次仍有供电迹象，核对是否间歇断电。"
        else:
            cause = "需排查单灯进线断线或保险故障。"
        return str(row.get("batch_evidence") or "") + cause, "核查配电箱对应支路及灯杆进线端子。"
    if name == "过流报警":
        amps = reading(row.get("lamp_isp"))
        est_a = (rated / 220) if rated and rated > 0 else None
        if v is not None and 0 < v < 85 and amps is not None and (est_a is None or amps > est_a * 1.3):
            cause = f"末次电压严重偏低（仅 {v:g}V）但电流达 {amps:g}A，高度疑似负载侧短路、绝缘击穿或线路严重虚接引起过流。"
        elif rated and rated > 0 and w is not None and w > rated * 1.25:
            cause = f"实测负载显著高于额定台账（{w:g}W 对比额定 {rated:g}W），疑似线路过载或一控多灯台账偏小。"
        elif est_a and amps is not None and amps > est_a * 1.5:
            cause = f"末次电流 {amps:g}A 明显高于估算额定电流 {est_a:.2f}A，疑似驱动电源异常、功率因数恶化或一控多灯。"
        else:
            cause = "末次读数不足以排除瞬时过流，需核对告警时负载。"
        return cause, "优先排查短路或过载风险并核对灯具额定瓦数。"
    if name in {"超欠压故障", "单灯欠压", "单灯过压"} or "过压" in name:
        if v is not None and v >= 300:
            return (
                f"末次电压 {v:g}V（相对 220V 偏高 {v - 220:+g}V，接近 380V 线电压），高度疑似零线断线或错接双火线。",
                "立即排查零线断线、中性点漂移或相线错接，防止烧毁单灯电源。",
            )
        if "过压" in name or (v is not None and v >= 245):
            if v is None:
                return "缺少有效电压读数，无法复核过压幅度。", "现场测量灯杆进线电压并核对接线。"
            if v >= 245:
                return f"末次电压 {v:g}V，相对 220V 偏高 {v - 220:+g}V。", "核查配电箱出线端三相电压平衡及变压器分接头档位。"
            return (
                f"末次电压 {v:g}V（相对 220V 偏差 {v - 220:+g}V），当前读数已回落常规区间，疑似短时过压波动。",
                "点击「查看监测记录」复核过压触发时刻及零线接触状况。",
            )
        deviation = f"末次电压 {v:g}V，相对 220V 偏差 {v - 220:+g}V" if v is not None else "缺少有效电压"
        return deviation + "。", "排查线路压降、零线接触不良或供电电压异常。"
    if name == "灯源异常亮灯":
        if night := night_lighting_label(row):
            observation = "实测亮灯但" if w is not None and w > 0 else "仍上报异常亮灯，"
            return (f"{night}，{observation}与原系统控灯计划或配电箱状态冲突。",
                    "核对原系统控灯计划、单控时钟及所属配电箱通信与继电器状态。")
        text, delta = clock_distance(row, sunrise_only=True)
        cause = "非清晨关灯回传延迟" if delta is not None and not -10 <= delta <= 25 else "未确认是清晨回传延迟"
        return f"{text}，{cause}，疑似计划偏差或触点粘连。", "核对控灯计划、单控时钟与继电器触点。"
    if name in {"不在线", "不在线（连续）"}:
        eligible = "符合" if row.get("maintenance_eligible") else "暂不符合"
        return f"{eligible}长期离线单独跟进条件（离线满 7 天且同杆无其他故障）。", "优先排查单控供电、通信卡欠费或失效及天线信号。"
    if name == "欠流报警":
        return "电流偏低，尚未确认是调光引起。", "核对调光档位、灯具负载与供电回路。"
    return "仅凭末次巡测无法确认故障原因。", "现场复核设备运行状态和接线。"


def lamp_evidence(row: Row, now: datetime | None, *, recovered: bool) -> Row:
    at = alarm_stamp(row.get("sample_at"))
    values = [reading(row.get(key)) for key in ("voltage", "lamp_isp", "active_power")]
    v, _, w = values
    rated = reading(row.get("rated_w"))
    measurements = [f"{value:g}{unit}" for value, unit in zip(values, "VAW", strict=True) if value is not None]
    stale = bool(now and at and now - at >= timedelta(hours=48))
    if measurements:
        label = f"同臂 {at:%Y-%m-%d %H:%M:%S}" if at else "同臂（时间待核）"
        telemetry = label + " 实测 " + " / ".join(measurements + lamp_extras(row))
    else:
        telemetry = "暂无同臂有效巡测记录" + (f"，末次回传 {at:%Y-%m-%d %H:%M:%S}" if at else "")
    if stale and now and at:
        telemetry += f"（巡测已停更 {(now - at).days} 天）"
    if rated and rated > 0:
        telemetry += f"（额定 {rated:g}W）"
        if row.get("hitch_name") == "过流报警":
            telemetry += f"，按 220V 估算额定电流 {rated / 220:.2f}A"
    telemetry += f" / 配电箱 {row.get('rtu_code') or '待核实'}"
    verdict, advice = _lamp_verdict(row, v, w, rated, stale, recovered)
    if v is not None and v >= 300 and "380V" not in verdict:
        verdict += f"注意：同臂末次实测电压高达 {v:g}V（接近 380V 线电压），需优先排查零线断线或双火线错接。"
    if row.get("arm_dark") and (recovered or row.get("hitch_name") not in {"灯源异常灭灯", "灯源故障"}):
        verdict += "本臂带电但零功率。"
    elif row.get("dark_arm") and not row.get("arm_dark") and w is not None and w > 0:
        verdict += "同杆另一灯臂带电但功率为零，建议现场一并核查。"
    if not row.get("lamp_post_code") or row.get("has_pole") is False:
        verdict += "杆号未匹配台账。"
    return _evidence(_timeline(row, now, recovered), telemetry, verdict, advice)


def _circuit(row: Row) -> str:
    return f"第{row['branch']}支路{row['phase']}相第{row['circuit']}回路"


def circuit_location(address: str) -> str:
    parts = address.split("-")
    if len(parts) == 3:
        return f"第{parts[0]}支路{parts[1]}相第{parts[2]}回路"
    return f"{address}相" if address in ("A", "B", "C") else f"第{address}支路"


_location = circuit_location


def cabinet_description(cab: Row) -> tuple[str, str]:
    """Keep the recorded baseline separate from the latest patrol."""
    raw = str(cab.get("hitch_intro") or cab.get("hitch_name") or "箱体告警")
    name, _, body = raw.replace("（", "(").replace("）", ")").partition("(")
    if not body:
        return name, ""
    items: list[str] = []
    for part in re.split("[,，]", body.rstrip(")")):
        match = re.fullmatch(r"\s*(\d+-[ABC]-\d+|[ABC]|\d+)\s*(?:\|\s*([\d.]+)\s*/\s*([\d.]+))?\s*", part)
        if not match:
            return raw, ""
        label = _location(match[1])
        if match[2]:
            unit = "A" if "电流" in name else ("mA" if "漏电" in name else "")
            label += f" 告警时{match[2]}{unit}，基准{match[3]}{unit}"
        items.append(label)
    return name.strip(), "；".join(dict.fromkeys(items)) + "。"


def _patrol(cab: Row) -> tuple[bool, str]:
    if not cab.get("relay_patrol_fresh") or not cab.get("patrol_at"):
        return False, "近期无箱体巡测。" if cab.get("patrol_at") else ""
    status = phase_readings(cab, set())["status"]
    warnings = [status] if "为零" in status or "待核" in status else []
    branches = sorted(set(re.findall(r"(\d+)-[ABC]-\d+", str(cab.get("hitch_intro") or ""))))
    for branch in branches:
        amps = relay_current(cab, branch)
        if relay_position(cab, branch) == "分闸" and amps is not None and amps > 0:
            warnings.append(f"支路{branch}反馈分闸，仍有{amps:g}A")
    if not warnings:
        return False, ""
    return True, f"巡测 {str(cab['patrol_at'])[5:19].replace('T', ' ')}：{'；'.join(warnings)}，请核对采样和开关反馈。"


def _cabinet_evidence(cab: Row, now: datetime | None, recovered: bool, notes: str, independent: int) -> Row:
    code = cab.get("rtu_code")
    name = str(cab.get("hitch_name") or cab.get("hitch_intro") or "")
    at = alarm_stamp(cab.get("patrol_at"))
    first = alarm_stamp(cab.get("occur_date"))
    telemetry = f"配电箱 {code}" if code else "无关联终端与巡测记录"
    if code and at:
        telemetry += f" / 末次箱体巡测 {at:%Y-%m-%d %H:%M:%S}"
        if now and not cab.get("relay_patrol_fresh") and now - at >= timedelta(hours=2):
            telemetry += f"（已停更 {duration(now - at)}）"
        if cab.get("relay_patrol_fresh"):
            for key, label in (("incoming_a", "进线"), ("outgoing_a", "出线")):
                amps = reading(cab.get(key))
                if amps is not None and amps >= 0:
                    telemetry += f" / {label} {amps:g}A"
    elif code:
        telemetry += " / 暂无有效箱体巡测记录"
    if recovered:
        verdict = _RECOVERED
        advice = "建议查看配电箱历史曲线，确认是否在夜间反复出现。"
        if "漏电" in name:
            advice += _SAFETY
    elif "通信失败" in name:
        if not code:
            verdict = "告警未关联在用配电箱或终端台账，疑似设备已拆除或台账漏登。"
            advice = "核实原系统终端档案并清理无效告警。"
        else:
            verdict = "通信中断，时长待核。"
            if first and now and first <= now:
                verdict = "长期失联。" if now - first >= timedelta(days=1) else "断联未满 24 小时。"
            if cab.get("pole_count") is not None:
                verdict += f"下辖 {cab['pole_count']} 杆。"
            advice = "排查配电箱总电源、终端供电与通信卡信号。"
    elif "漏电" in name:
        verdict, advice = "支路存在触电风险。", "立即隔离故障支路，由持证电工检测接地和绝缘。"
    elif name in _OUTAGE:
        verdict = f"{name}，需核实供电范围。"
        advice = {"缺相": "核对三相进线电压和各相熔断器。", "电源停电": "核实上级供电和总开关状态。",
                  "回路断路": "核对断路器、接触器反馈与回路末端供电。"}[name]
    elif "过电流" in name:
        verdict, advice = "回路存在过载风险。", "优先排查短路和过载，再核对互感器与额定电流。"
    elif "欠电流" in name:
        verdict, advice = "负载偏低原因待核。", "核查下游灯具亮灭、分时调光基准和回路接线。"
    else:
        verdict, advice = "箱体运行状态待核。", "核对终端供电、开关反馈和现场接线。"
    verdict += notes
    if independent or (not recovered and code and "通信失败" in name):
        verdict += f"同箱另有{independent}条独立单灯待办。"
    return _evidence(_timeline(cab, now, recovered), telemetry, verdict, advice)


def correlate(
    cabinets: list[Row], lamps: list[Row], observations: list[Row], disposed: set[str],
    *, now: datetime | None = None, recovered: bool = False,
) -> tuple[list[Row], list[Row]]:
    """Each source event has one owner. Never merge into or out of an archived event."""
    by_alarm: dict[str, list[Row]] = defaultdict(list)
    by_head: dict[str, list[Row]] = defaultdict(list)
    for row in observations:
        by_alarm[row["alarm_id"]].append(row)
    for lamp in lamps:
        if lamp.get("alone_lamp_id") and lamp["alarm_id"] not in disposed:
            by_head[lamp["alone_lamp_id"]].append(lamp)

    patrols = {c["alarm_id"]: _patrol(c) for c in cabinets}
    possible: dict[str, list[tuple[str, Row]]] = defaultdict(list)
    for cab in cabinets:
        aid = cab["alarm_id"]
        started = _time(cab.get("occur_date"))
        rows = by_alarm[aid]
        if not started or aid in disposed or cab.get("hitch_name") not in _OUTAGE or not cab.get("rtu_id"):
            continue
        contradicted = {r["rturoad_id"] for r in rows if r.get("energized") or r.get("powered")}
        if cab.get("relay_patrol_fresh"):
            currents = numbered_readings(cab.get("road_ids"), cab.get("road_isps"))
            for obs in rows:
                amps = currents.get(str(obs["circuit"]))
                if amps is not None and amps > 0:
                    contradicted.add(obs["rturoad_id"])
            if patrols[aid][0]:
                continue
        for row in rows:
            loss = _time(row.get("loss_at"))
            if not row.get("rturoad_id") or row["rturoad_id"] in contradicted or not row.get("before_on") or not loss:
                continue
            if not started <= loss <= started + _WINDOW:
                continue
            for lamp in by_head.get(row["alone_lamp_id"], []):
                when = _time(lamp.get("occur_time"))
                if (lamp.get("rtu_id") == cab["rtu_id"] and lamp.get("hitch_name") in _SUPPLY
                        and lamp.get("lamp_post_code") and when and started <= when <= started + _WINDOW):
                    possible[lamp["alarm_id"]].append((aid, row))

    groups: dict[str, list[Row]] = defaultdict(list)
    single: list[Row] = []
    for lamp in lamps:
        hits = possible.get(lamp["alarm_id"], [])
        if len(hits) == 1:
            aid, row = hits[0]
            groups[aid].append({**lamp, "line": _circuit(row), "loss_at": row["loss_at"]})
        else:
            single.append(lamp)
    counts = Counter(entry["rtu_id"] for entry in single if entry.get("rtu_id") and entry["alarm_id"] not in disposed)
    result: list[Row] = []
    for cab in cabinets:
        aid = cab["alarm_id"]
        matched = groups[aid]
        lines: dict[str, list[Row]] = defaultdict(list)
        for obs in by_alarm[aid]:
            lines[_circuit(obs)].append(obs)
        name, detail = cabinet_description(cab)
        notes: list[str] = []
        if detail:
            extra_parts = [part for part in detail.rstrip("。").split("；") if part and part not in lines]
            with_vals = [part for part in extra_parts if "告警时" in part]
            bare_locs = [part for part in extra_parts if "告警时" not in part]
            notes.extend(part + "。" for part in with_vals)
            if len(bare_locs) > 3:
                notes.append(f"涉及{'、'.join(bare_locs[:3])}等 {len(bare_locs)} 条回路。")
            elif len(bare_locs) > 1:
                notes.append(f"涉及{'、'.join(bare_locs)}。")
            elif len(bare_locs) == 1:
                notes.append(f"涉及{bare_locs[0]}。")
        inactive = recovered or cab.get("conduct_statue") == 1
        if not inactive:
            notes.append(patrols[aid][1])
        currents = numbered_readings(cab.get("road_ids"), cab.get("road_isps"))
        for line, samples in sorted(lines.items()):
            amps = currents.get(str(samples[0]["circuit"]))
            if cab.get("relay_patrol_fresh") and amps is not None and amps >= 0:
                stamp = str(cab["patrol_at"])[5:19].replace("T", " ")
                notes.append(f"{line}巡测 {stamp} 为{amps:g}A。")
                location = "该回路"
            else:
                location = line
            powered = sum(bool(r.get("powered")) for r in samples)
            linked = [m for m in matched if m["line"] == line]
            if powered:
                notes.append(f"{location}告警后30分钟内有{powered}盏灯仍有电压和功率读数，请核对互感器、阈值及回路绑定。")
            elif not any(r.get("alone_lamp_id") for r in samples):
                notes.append(f"{location}未登记灯具。")
            elif any(r.get("energized") for r in samples):
                notes.append(f"{location}告警后仍有电压或功率记录。")
            elif linked:
                first = min(str(m["loss_at"])[:19].replace("T", " ") for m in linked)
                poles = len({m["lamp_post_code"] for m in linked})
                names = "、".join(sorted({m["hitch_name"] for m in linked}))
                notes.append(
                    f"{location}有{poles}根灯杆在配电箱告警前有电压和功率读数，告警后30分钟内报{names}，"
                    f"最早于{first}在线回报零电压、零功率。按失电迹象关联{len(linked)}条，原因待现场确认。"
                )
            else:
                notes.append(f"{location}缺少一致的失电证据。")
        independent = counts[cab.get("rtu_id")]
        result.append({**cab, "alarm_name": name, "linked": matched,
                       **_cabinet_evidence(cab, now, inactive, "".join(notes), independent)})
    return result, single

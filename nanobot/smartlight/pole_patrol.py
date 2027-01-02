"""Join pole measurements to their own arm and preserve the distinction between trigger and refresh."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from nanobot.smartlight.electrical import (
    configured_current,
    lamp_family,
    parse_alarm_params,
    parse_elecparam_point,
    parse_undercurrent_params,
    reading,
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
    local = stamp.astimezone(_BEIJING).replace(tzinfo=None) if stamp.tzinfo else stamp
    return local.replace(microsecond=0)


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
    for key, unit in (("voltage_v", "V"), ("current_a", "A"), ("active_w", "W")):
        if point.get(key) is not None:
            values.append(f"{point[key]:g}{unit}")
    if point.get("power_factor") is not None:
        values.append(f"功率因数 {point['power_factor']:.2f}")
    if point.get("dimming") is not None:
        values.append(f"调光 {point['dimming']:g}%")
    return " / ".join(values) if len(values) > 1 else values[0] + " 未获取到电压、电流等读数"


_CODES = {
    "过流报警": "htch002", "欠流报警": "htch003", "灯源异常亮灯": "htch006",
    "灯源异常灭灯": "htch007", "灯源故障": "htch019", "单灯过压": "htch041",
    "单灯欠压": "htch042", "单灯过载": "htch054", "单灯欠载": "htch055",
}


def _lighting_rule(
    family: str, label: str, watts: float | None, params: dict[str, float], point: Row, off: bool,
) -> tuple[str | None, bool]:
    kind = family + "Lamp" if family in {"ledHid", "sodium"} else family
    prefix = f"htch006-{kind}-"
    suffix = ""
    split = params.get(prefix + "lampPower-1") or params.get(prefix + "lampPower-2")
    if family == "ledHid" and split:
        if not watts or watts < 0:
            return None, False
        suffix = "-1" if watts <= split else "-2"
    v = params.get(prefix + "voltage" + suffix)
    a = params.get(prefix + "lampIsp" + suffix)
    pf = params.get(prefix + "powerFactor" + suffix)
    if v is None or a is None or pf is None:
        return None, False
    rule = f"{label}亮灯判定要求电压 > {v:g}V、电流 ≥ {a:g}A、功率因数 ≥ {pf:.2f}"
    factor = point.get("power_factor")
    power = point.get("active_w")
    current = point.get("current_a")
    if (off and factor is not None and factor < pf and power is not None and power > 0
            and (point.get("voltage_v") or 0) > v and current is not None and current >= a and current > 0):
        comparison = f"告警时附近实测功率因数 {factor:.2f} 低于 {pf:.2f}"
        if point.get("switch_on") == 0:
            return f"{rule}，{comparison}，系统判为关灯（实测仍有 {power:g}W）。", True
        return f"{rule}，{comparison}，实测仍有 {power:g}W。", point.get("switch_on") is None
    return rule + "。", False


def _source_fault_rule(family: str, params: dict[str, float], point: Row) -> str | None:
    # Sodium lamps have distinct current conditions for each PF interval.
    sodium = family == "sodium"
    prefix = "htch019-sodiumLamp-" if sodium else f"htch019-{family}-"
    factor = point.get("power_factor")
    current = point.get("current_a")
    volts = point.get("voltage_v")
    rules: list[str] = []
    for suffix in (("-1", "-2", "-3") if sodium else ("",)):
        voltage = params.get(prefix + "voltage" + suffix)
        upper = params.get(prefix + "maxLampIsp", params.get(prefix + "lampIsp" + suffix))
        if voltage is None or upper is None:
            continue
        inclusive = suffix in {"-2", "-3"}
        voltage_text = f"电压 {'≥' if inclusive else '>'} {voltage:g}V"
        voltage_hit = volts is not None and (volts >= voltage if inclusive else volts > voltage)
        if suffix == "-3":
            exact = params.get(prefix + "powerFactor-3")
            if exact is None:
                continue
            pf_text = f"功率因数 = {exact:.2f}"
            pf_hit = factor == exact
        else:
            low = params.get(prefix + "minPowerFactor" + suffix)
            high = params.get(prefix + "maxPowerFactor" + suffix)
            if low is None or high is None or high <= low:
                continue
            include_low = family == "cosmoPolis"
            pf_text = f"{low:.2f} {'≤' if include_low else '<'} 功率因数 {'≤' if sodium else '<'} {high:.2f}"
            pf_hit = (factor is not None and (factor >= low if include_low else factor > low)
                      and (factor <= high if sodium else factor < high))
        if sodium and factor is not None and not pf_hit:
            continue
        minimum = params.get(prefix + "minLampIsp")
        if minimum is not None:
            amps = f"{minimum:g}A ≤ 电流 < {upper:g}A"
            current_hit = current is not None and minimum <= current < upper
        elif suffix == "-1":
            amps = f"电流 ≥ {upper:g}A"
            current_hit = current is not None and current >= upper
        elif suffix == "-3":
            amps = f"电流 > {upper:g}A"
            current_hit = current is not None and current > upper
        else:
            amps = f"电流 {'≤' if inclusive else '<'} {upper:g}A"
            current_hit = current is not None and (current <= upper if inclusive else current < upper)
        rule = f"{voltage_text}、{amps}、{pf_text}"
        if not sodium or factor is not None:
            hits: list[str] = []
            if current_hit:
                hits.append("电流符合" if suffix in {"-1", "-3"} else "电流偏低")
            if pf_hit:
                hits.append("功率因数符合" if suffix == "-2" else "功率因数偏低")
            if hits:
                rule += "，告警时附近" + "、".join(hits)
            if not (current_hit and pf_hit and voltage_hit):
                rule += "，未确认同时满足全部条件"
        rules.append(rule)
    return " 或 ".join(rules) or None


def _trigger_rule(
    code: str, lamp_type: str, watts: float | None, params: dict[str, float], point: Row,
) -> tuple[str | None, bool]:
    """Compare only the triggering arm's sample against current software settings."""
    family = lamp_family(lamp_type)
    label = {"ledHid": "LED" if "LED" in lamp_type.upper() else "氙灯",
             "sodium": "钠灯", "cosmoPolis": "白钠灯", "other": "其他灯源"}.get(family, "")

    def compare(rule: str, field: str, unit: str) -> str:
        value = point.get(field)
        return rule + (f"，告警时附近实测 {value:g}{unit}。" if value is not None else "，告警时附近没有监测数据。")

    if code in {"htch041", "htch042"}:
        op, key = (">", "maxVoltage") if code == "htch041" else ("<", "minVoltage")
        voltage = params.get(f"{code}-{key}")
        if voltage:
            return compare(f"电压 {op} {voltage:g}V", "voltage_v", "V"), False
    if not family:
        return None, False
    if code in {"htch006", "htch007"}:
        return _lighting_rule(family, label, watts, params, point, code == "htch007")
    if code == "htch019":
        return _source_fault_rule(family, params, point), False
    rated = f" {watts:g}W" if watts and watts > 0 else ""
    if code in {"htch002", "htch003"}:
        amps = configured_current(code, family, watts, params)
        if amps:
            op = "≥" if code == "htch002" else "≤"
            return compare(f"{label}{rated} 电流 {op} {amps:g}A", "current_a", "A"), False
    if code in {"htch054", "htch055"} and watts and watts > 0:
        op, key = ("≥", "overLoadRate") if code == "htch054" else ("≤", "lowLoadRate")
        kind = "ledHidCosmoPolis" if family in {"ledHid", "cosmoPolis"} else family
        rate = params.get(f"{code}-{key}-{kind}")
        if rate:
            rule = f"{label}{rated} 功率 {op} 额定 × {rate:g}（{watts * rate:g}W）"
            return compare(rule, "active_w", "W"), False
    return None, False


def _assess(
    name: str,
    code: str,
    trigger: Row | None,
    refresh: Row | None,
    last: datetime | None,
    *,
    first: datetime | None = None,
    clear: Row | None = None,
    cleared: datetime | None = None,
    rated_w: float | None = None,
    threshold_a: float | None = None,
    max_voltage_v: float | None = None,
    min_voltage_v: float | None = None,
    low_pf: bool = False,
    non_current: bool = False,
) -> tuple[str, str]:
    v_trig = (trigger or {}).get("voltage_v")
    v_ref = (refresh or {}).get("voltage_v")
    peak_v = max((float(v) for v in (v_trig, v_ref) if v is not None), default=None)
    line_voltage_note = (
        f"注意：同臂实测电压高达 {peak_v:g}V（接近 380V 线电压），需优先现场排查零线断线或双火线错接。"
        if peak_v is not None and peak_v >= 300
        else ""
    )

    def with_line_warn(tag: str, msg: str) -> tuple[str, str]:
        if line_voltage_note and "380V" not in msg:
            return tag, f"{msg}{line_voltage_note}"
        return tag, msg

    if code == "htch002" or "漏电" in name or "过流" in name or "接地" in name:
        if "过流" in name and v_trig is not None and 0 < float(v_trig) < 85:
            return with_line_warn(
                "安全隐患",
                f"告警附近电压严重偏低（仅 {float(v_trig):g}V）且伴随过流，高度疑似负载短路、绝缘击穿或严重虚接，请立即断电并现场复核线路安全。",
            )
        if (trigger and _lit(trigger)) or (refresh and _lit(refresh)):
            return with_line_warn("安全隐患", "即使有亮灯记录，仍需现场复核线路安全。")
        return with_line_warn("安全隐患", "当前未见正常亮灯记录，请优先断电并现场复核漏电、过流或接地安全隐患。")
    if code == "htch041" or "过压" in name:
        if peak_v is not None and peak_v >= 300:
            return "安全隐患", (
                f"实测电压高达 {peak_v:g}V（接近 380V 线电压），高度疑似零线断线或错接双火线，"
                "存在烧毁驱动电源风险，请立即现场复核供电安全。"
            )
        upper = max_voltage_v if max_voltage_v and max_voltage_v > 0 else 245.0
        if v_trig is not None and v_trig > upper:
            if v_ref is not None and v_ref <= upper and refresh is not trigger:
                return "电压波动已回落", (
                    f"告警附近实测 {v_trig:g}V，末次刷新已回落至 {v_ref:g}V（≤ {upper:g}V），"
                    "建议结合夜间负荷低谷观察电网电压波动。"
                )
            return "供电电压偏高", f"告警附近实测 {v_trig:g}V，请核对配电箱本相母线电压及过压告警上限设置。"
        if v_trig is not None:
            return "电压波动已回落", f"告警附近巡测 {v_trig:g}V 已处于正常区间，疑似瞬时过压波动后未自动消警。"
    if code == "htch042" or "欠压" in name:
        lower = min_voltage_v if min_voltage_v and min_voltage_v > 0 else 195.0
        if v_trig is not None and v_trig < lower:
            gap = round(lower - float(v_trig), 2)
            if v_ref is not None and v_ref >= lower and refresh is not trigger:
                return "电压已回升", f"告警附近实测 {v_trig:g}V，末次刷新已回升至 {v_ref:g}V（≥ {lower:g}V），疑似用电高峰期短时压降。"
            if float(v_trig) < 85:
                return "供电严重欠压", (
                    f"告警附近电压跌至 {float(v_trig):g}V（远低于正常供电区间），"
                    "高度疑似缺相、零线断线漂移或接头严重虚接。"
                )
            if 0 < gap <= 3 and _lit(trigger or {}):
                return "压线触发欠压", (
                    f"告警附近实测 {v_trig:g}V，紧贴欠压下限 {lower:g}V（仅低 {gap:g}V，仍带载亮灯），"
                    "请结合供电半径压降复核末端线路阻抗或欠压阈值。"
                )
            return "供电电压偏低", f"告警附近实测 {v_trig:g}V，请重点排查线路末端压降过大、接头氧化虚接或配电箱本相电压偏低。"
        if v_trig is not None:
            return with_line_warn("电压已回升", f"告警附近巡测 {v_trig:g}V 已高于欠压下限，疑似短时压降恢复后未自动消警。")
    if low_pf:
        return with_line_warn("功率因数偏低", "请核对调光后的功率因数和现场亮灯情况。")
    if code == "htch003" and threshold_a is not None and trigger and _lit(trigger) and (trigger.get("current_a") or 0) > 0:
        amps = float(trigger["current_a"])
        watts = trigger.get("active_w")
        dim = trigger.get("dimming")
        arm_spec = f"额定 {rated_w:g}W，" if rated_w and rated_w > 0 else ""
        power_note = f"（仍有 {watts:g}W 功率）" if watts else "（仍有功率）"
        clear_note = ""
        pending_note = "当前无新上报（仍未解除），" if non_current else ""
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
                return with_line_warn("调光引起低电流", (
                    f"{arm_spec}调光 {dim:g}% 时实测 {amps:g}A，触发现行欠流阈值 {threshold_a:g}A{power_note}。"
                    f"{clear_note or (pending_note + '请核对调光档位与欠流阈值。')}"
                ))
            return with_line_warn("有电但电流偏低", (
                f"{arm_spec}实测 {amps:g}A{power_note}，触发现行欠流阈值 {threshold_a:g}A。"
                f"{clear_note or (pending_note + '请核对灯具额定功率与欠流阈值。')}"
            ))
        if dim is not None and 0 < dim < 100:
            return with_line_warn("调光引起低电流", (
                f"{arm_spec}调光 {dim:g}% 时实测 {amps:g}A{power_note}，已高于现行欠流阈值 {threshold_a:g}A。"
                f"{clear_note or (pending_note + '请结合欠流参数变更复核。')}"
            ))
        return with_line_warn("有电但电流偏低", (
            f"{arm_spec}实测 {amps:g}A{power_note}，已高于现行欠流阈值 {threshold_a:g}A。"
            f"{clear_note or (pending_note + '请结合欠流参数变更复核。')}"
        ))
    if trigger and (trigger.get("voltage_v") or 0) > 100 and trigger.get("active_w") == 0 and trigger.get("current_a") == 0:
        if trigger.get("switch_on") == 0 or trigger.get("dimming") == 0:
            return with_line_warn("有电但处于关灯状态", "告警时附近有电压，但单控显示已关灯或调光 0%，请先核对是否按计划半夜关灯或隔杆亮灯，再排查驱动与光源。")
        return with_line_warn("有电但无电流", "告警时附近有电压、无电流和功率，请核对关灯指令、驱动与光源。")
    if ("灭灯" in name or "灯源故障" in name) and trigger and v_trig is not None:
        if float(v_trig) <= 10 and (trigger.get("active_w") or 0) == 0:
            return with_line_warn("失电导致灭灯", f"告警附近实测 {float(v_trig):g}V 且无功率，疑似杆底进线失电、保险熔断或支路断电。")
        if 0 < float(v_trig) < 85:
            return with_line_warn(
                "供电严重欠压",
                f"告警附近电压仅 {float(v_trig):g}V（低于灯具驱动启动门槛），高度疑似缺相、零线漂移或进线严重虚接导致灭灯。",
            )
    if ((code == "htch006" or "异常亮灯" in name) and first and (first.hour >= 18 or first.hour < 6)
            and trigger and _lit(trigger)):
        sample = _time(trigger.get("cop_date"))
        if sample and abs(sample - first) <= timedelta(minutes=10):
            dim = trigger.get("dimming")
            dim_note = f"，调光 {dim:g}%" if dim is not None else ""
            return "夜间计划待核", (
                f"触发时刻处于夜间亮灯时段，该灯臂显示开灯，实测功率正常（{trigger['active_w']:g}W{dim_note}），"
                "请重点核对原系统控灯方案是否已过期或存在半夜关灯、隔杆计划偏差。"
            )
    if "无电" in name and last and 6 <= last.hour < 8 and refresh and _lit(refresh):
        sample = _time(refresh["cop_date"])
        if sample and timedelta() <= last - sample <= timedelta(minutes=20):
            return "清晨刷新待核", "刷新前仍亮灯，可能与清晨关灯有关。缺少分闸反馈，不能认定为误报。"
    if not trigger:
        return "待现场复核", "告警时附近缺少同臂记录，不能用后续亮灯反推当时状态。"
    return with_line_warn("待现场复核", "巡测与告警时间可能不同，请核对供电、灯具和现场记录。")


def _run_summary(run: list[Row]) -> str:
    first, last = run[0]["cop_date"], run[-1]["cop_date"]
    span = f"{first[5:16]}~{last[11:16]}" if first[:10] == last[:10] else f"{first[5:16]} 至 {last[5:16]}"
    return f"{span} {len(run)} 次"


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
        steps: list[str] = []
        summary = f"{label}共 {len(points)} 次巡测，其中 {lit} 次有亮灯记录"
        if lit == len(points):
            if len(runs) == 1:
                span = f"{points[0]['cop_date'][5:16]} 至 {points[-1]['cop_date'][5:16]}"
                summary = f"{label} {span}，{len(points)} 次巡测均有亮灯记录"
            else:
                prefix = f"分 {len(runs)} 段" if len(runs) <= 3 else f"共 {len(runs)} 段，最近两段"
                segments = "；".join(_run_summary(run) for run in (runs if len(runs) <= 3 else runs[-2:]))
                summary = f"{label}共 {len(points)} 次巡测均有亮灯记录（{prefix}：{segments}）"
            dim_run = runs[-1] if any(p.get("dimming") is not None for p in runs[-1]) else max(runs, key=len)
            for p in dim_run:
                if p.get("dimming") is not None:
                    dim = f"{p['dimming']:g}%"
                    if not steps or dim != steps[-1]:
                        steps.append(dim)
        if lit != len(points) and tone == "ok":
            tone = "warn"
        if lit < len(points):
            off_powered = [
                p for p in points
                if not _lit(p) and (p.get("voltage_v") or 0) > 100 and (p.get("active_w") or 0) >= 5 and (p.get("current_a") or 0) > 0
            ]
            if off_powered:
                peak_w = max(float(p["active_w"]) for p in off_powered)
                summary += f"（另有 {len(off_powered)} 次开关位为关但实测带载最高 {peak_w:g}W）"
        if any(p["switch_on"] and p["active_w"] == 0 and (p["voltage_v"] or 0) > 100 for p in points):
            tone = "err"
            summary += "，曾开灯有电压但功率为零"
        if steps:
            summary += "，调光 " + (" → ".join(steps) if len(steps) <= 6 else f"末档 {steps[-1]}")
        summaries.append(summary + "。")
    peak_pole_v = max(
        (float(p["voltage_v"]) for arm in arms for p in arm["points"] if p.get("voltage_v") is not None),
        default=0.0,
    )
    has_safety_event = any(a["tag"] == "安全隐患" for a in events)
    if has_safety_event:
        tone = "err"
        summaries.append("存在安全告警，请先现场排查。")
    elif peak_pole_v >= 300:
        tone = "err"
        summaries.append(
            f"实测最高电压达 {peak_pole_v:g}V（接近 380V 线电压），高度疑似零线断线或错接双火线，请立即现场排查供电安全。"
        )
    for event in events:
        if event["tag"] in {"调光引起低电流", "清晨刷新待核"}:
            field = "first_at" if event["tag"] == "调光引起低电流" else "last_at"
            stamp_txt = event[field][5:16] if len(event[field]) >= 16 else event[field][11:16]
            prefix = "已解除历史" if event["historical"] else ("历史未解除" if event.get("non_current") else "")
            summaries.append(stamp_txt + " " + prefix + event["name"] + "，" + event["reason"])
    if not summaries:
        return "warn", "暂无分臂巡测，亮灭待核。"
    return tone, "".join(dict.fromkeys(summaries))


def _alarm_name(row: Row) -> str:
    return re.sub(r"htch\d+|sl\.\w+", "", str(row.get("hitch_name") or ""), flags=re.I).strip() or "单灯告警"


def _arm_id(row: Row, arms: list[Row]) -> str | None:
    if row.get("alone_lamp_id"):
        return str(row["alone_lamp_id"])
    effect = row.get("lamp_effect_name")
    candidates = [str(a["alone_lamp_id"]) for a in arms if not effect or a.get("lamp_effect_name") == effect]
    return candidates[0] if len(candidates) == 1 else None


def merge_patrol_alarms(arms: list[Row], alarms: list[Row]) -> list[Row]:
    """Reconcile the two clocks before selecting history windows, without mutating the shared snapshot."""
    by_id: dict[tuple[str, str], Row] = {}
    separate: list[Row] = []
    for row in alarms:
        origin = row.get("origin_tbl")
        if row.get("historical") or row.get("source_mode") or origin not in ("live", "report"):
            separate.append(row)
            continue
        identity = (origin, str(row["alarm_id"]))
        # The fresh pole query supplies the live clock, the snapshot supplies local ownership.
        by_id[identity] = {**by_id.get(identity, {}), **row}

    groups: dict[tuple[str, str], list[Row]] = {}
    for item in by_id.values():
        arm = _arm_id(item, arms)
        name = _alarm_name(item)
        fault = item.get("hitch_dic_id") or _CODES.get(name) or name
        arm_key = arm or item.get("lamp_effect_name") or str(item["alarm_id"])
        groups.setdefault((arm_key, fault), []).append({**item, "alone_lamp_id": arm})

    merged: list[Row] = []
    for rows in groups.values():
        report = min((r for r in rows if r["origin_tbl"] == "report"),
                     key=lambda r: _time(r.get("occur_time")) or datetime.max, default=None)
        live = max((r for r in rows if r["origin_tbl"] == "live"),
                   key=lambda r: _time(r.get("occur_time")) or datetime.min, default=None)
        last = max(rows, key=lambda r: _time(r.get("last_seen_time")) or datetime.min)
        owner = report or live or rows[0]
        event = dict(owner)
        event.update(source_mode="report_only", live_state=None, non_current=False,
                     last_seen_time=last.get("last_seen_time"), last_elecparam=last.get("last_elecparam"))
        if live:
            state = live.get("live_alarm_state", live.get("alarm_state"))
            non_current = str(state) == "1" if state is not None else bool(live.get("non_current"))
            event.update(source_mode="both" if report else "live_only",
                         live_state="non_current" if non_current else "active",
                         non_current=non_current and not report, live_event_id=live.get("event_id"))
            first = _time(live.get("occur_time"))
            if first:
                event.update(occur_time=first, add_elecparam=live.get("add_elecparam"))
                earlier = _time(report.get("occur_time")) if report else None
                if earlier and first - earlier >= timedelta(minutes=1):
                    event["report_first_at"] = str(earlier)
        merged.append(event)
    return merged + separate


def assemble_patrol(
    pole: Row,
    raw_arms: list[Row],
    alarms: list[Row],
    samples: list[Row],
    start: datetime,
    end: datetime,
    undercurrent_params: Any = None,
    *,
    alarm_params: Any = None,
) -> Row:
    params = parse_alarm_params(alarm_params)
    if not any(k.startswith("htch003-") for k in params):
        params.update(parse_undercurrent_params(undercurrent_params))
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
        previous_no_telemetry = False
        last_valid_switch: Any = None
        for sample in samples:
            stamp = _time(sample.get("cop_date"))
            if not stamp or sample.get("alone_lamp_id") != key:
                continue
            point: Row = {
                k: (None if (v := reading(sample.get(k))) is not None and v < 0 else v)
                for k in ("voltage_v", "current_a", "active_w", "power_factor", "dimming")
            }
            no_telemetry = all(point[k] is None for k in ("voltage_v", "current_a", "active_w", "power_factor", "dimming"))
            raw_switch = None if no_telemetry else sample.get("switch_on")
            point.update(cop_date=str(stamp), switch_on=raw_switch, event_kind="normal", event_tag="")
            if previous and start <= stamp <= end:
                if no_telemetry and not previous_no_telemetry:
                    point.update(event_kind="switch", event_tag="巡测无响应")
                elif not no_telemetry and previous_no_telemetry:
                    if raw_switch is not None and last_valid_switch is not None and raw_switch != last_valid_switch:
                        point.update(event_kind="switch", event_tag="开关切换")
                    else:
                        point.update(event_kind="switch", event_tag="恢复回传")
                elif point["switch_on"] is not None and previous["switch_on"] is not None and point["switch_on"] != previous["switch_on"]:
                    point.update(event_kind="switch", event_tag="开关切换")
                elif point["dimming"] is not None and previous["dimming"] is not None and point["dimming"] != previous["dimming"]:
                    point.update(event_kind="switch", event_tag=f"调光至 {point['dimming']:g}%")
            points[stamp] = point
            if start <= stamp <= end:
                previous = point
                previous_no_telemetry = no_telemetry
                if not no_telemetry and raw_switch is not None:
                    last_valid_switch = raw_switch
        arms.append({
            "alone_lamp_id": key,
            "effect": effect,
            "rated_w": rated_w,
            "lamp_type_name": lamp_type,
            "undercurrent_a": configured_current("htch003", lamp_family(lamp_type), rated_w, params),
            "points": [p for t, p in points.items() if start <= t <= end],
        })

    for row in merge_patrol_alarms(raw_arms, alarms):
        report_first = _time(row.get("report_first_at"))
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
        key = _arm_id(row, raw_arms)
        arm_meta = next((a for a in arms if a["alone_lamp_id"] == key), None)
        rated_w = arm_meta["rated_w"] if arm_meta and arm_meta["rated_w"] is not None else reading(row.get("rated_w"))
        lamp_type = (arm_meta.get("lamp_type_name") if arm_meta else None) or row.get("lamp_type_name")
        threshold_a = configured_current("htch003", lamp_family(lamp_type), rated_w, params)
        points = series.get(key or "", {})
        name = _alarm_name(row)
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
        code = row.get("hitch_dic_id") or _CODES.get(name, "")
        rule, low_pf = _trigger_rule(code, str(lamp_type or ""), rated_w, params, trigger or {})
        tag, reason = _assess(
            name, code, trigger, refresh, last, first=first, clear=clear, cleared=cleared, rated_w=rated_w,
            threshold_a=threshold_a,
            max_voltage_v=params.get("htch041-maxVoltage"),
            min_voltage_v=params.get("htch042-minVoltage"),
            low_pf=low_pf, non_current=non_current,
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
            "report_first_at": row.get("report_first_at"),
            "report_pending_days": max(0, (end - report_first).days) if report_first else None,
            "source_mode": row.get("source_mode"), "live_state": row.get("live_state"),
            "live_event_id": row.get("live_event_id"),
            "trigger_snapshot": _snapshot(trigger), "refresh_snapshot": _snapshot(refresh),
            "clear_snapshot": _snapshot(clear) if historical and cleared else "",
            "trigger_rule": rule, "threshold_a": threshold_a if code == "htch003" else None,
            "nearest_point_ts": selected["cop_date"] if selected else None, "tag": tag, "reason": reason,
            "trigger_points": [p for t, p in points.items() if first and first < start and abs(t - first) <= _RADIUS],
        })
    tone, verdict = _verdict(arms, events)
    unresolved = [e for e in events if not e["historical"]]
    unresolved.sort(key=lambda e: e["last_at"] or e["first_at"], reverse=True)
    unresolved.sort(key=lambda e: 0 if e["tag"] == "安全隐患" else 2 if e["non_current"] else 1)
    return {**pole, "arms": arms, "alarms": unresolved,
            "past_alarms": [e for e in events if e["historical"]], "verdict_tone": tone, "verdict_text": verdict,
            "hours": int((end - start).total_seconds() / 3600)}


def patrol_report(data: Row) -> Row:
    return {
        "summary": f"{data['pole_code']}近{data['hours']}小时监测核查：{data['verdict_text']}",
        "道路": data.get("road"), "配电箱": data.get("cabinet_name"), "终端号": data.get("rtu_code"),
        "分臂巡测": [
            {"灯臂": a["effect"], "采样次数": len(a["points"]), "亮灯记录": sum(_lit(p) for p in a["points"]),
             "末次巡测": _snapshot(a["points"][-1]) if a["points"] else "无监测数据，亮灭待确认"}
            for a in data["arms"]
        ],
        "未消告警数": len(data["alarms"]),
        "records": [
            {
                "状态": "已解除历史记录" if e["historical"] else ("当前无新上报（仍未解除）" if e.get("non_current") else "未消告警"),
                "告警": e["name"], "灯臂": e["effect"],
                "首次发生": e["first_at"], "首次附近巡测": e["trigger_snapshot"],
                "末次刷新": e["last_at"], "刷新附近巡测": e["refresh_snapshot"],
                **({"解除时间": e["cleared_at"], "解除附近巡测": e["clear_snapshot"]} if e.get("cleared_at") else {}),
                "研判": e["tag"], "说明": e["reason"],
            }
            for e in data["alarms"] + data["past_alarms"]
        ],
    }

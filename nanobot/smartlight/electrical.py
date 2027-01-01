"""Electrical readings for the topology canvas. Missing telemetry is not a zero reading."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, cast

_BEIJING = timezone(timedelta(hours=8))


def reading(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _local_stamp(value: Any) -> str:
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return ""
    # Naive Hezhou patrol times are already local, irrespective of the container's time zone.
    return (dt.astimezone(_BEIJING) if dt.tzinfo else dt).strftime("%Y-%m-%d %H:%M:%S")


def arm_readings(
    *,
    rated: Any,
    power: Any,
    voltage: Any,
    current: Any,
    factor: Any,
    last_at: Any,
    alarms: str,
    last_lit_at: Any = None,
    legacy_at: Any = None,
    legacy_v: Any = None,
    legacy_a: Any = None,
    legacy_pf: Any = None,
) -> dict[str, Any]:
    watts, actual, volts = reading(rated), reading(power), reading(voltage)
    amps = reading(current)
    deviation = round((actual / watts - 1) * 100, 1) if watts and watts > 0 and actual is not None else None
    stamp = _local_stamp(last_at)
    lit_stamp = _local_stamp(last_lit_at)
    if not lit_stamp and stamp and volts is not None and volts > 80 and amps is not None and amps >= 0.05:
        lit_stamp = stamp
    legacy_stamp = _local_stamp(legacy_at)
    legacy = (
        {
            "at": legacy_stamp,
            "voltage_v": reading(legacy_v),
            "current_a": reading(legacy_a),
            "power_factor": reading(legacy_pf),
        }
        if legacy_stamp
        else None
    )
    return {
        "voltage_v": volts, "current_a": amps, "power_factor": reading(factor),
        "power_deviation_pct": deviation, "has_power_reading": actual is not None,
        "energized": volts > 0 if volts is not None else None,
        "last_energized_at": stamp,
        **({"last_lit_at": lit_stamp} if lit_stamp else {}),
        **({"legacy_elecparam": legacy} if legacy else {}),
        "alarm_names": alarms,
    }


def phase_readings(cab: dict[str, Any], used_phases: set[str]) -> dict[str, Any]:
    phases = [{
        "name": key.upper(), "voltage_v": reading(cab.get(f"u_{key}")),
        "current_a": reading(cab.get(f"i_{key}")), "power_factor": reading(cab.get(f"{key}_power_factor")),
    } for key in "abc"]
    currents = [v for p in phases if (v := reading(p["current_a"])) is not None]
    volts = [v for p in phases if (v := reading(p["voltage_v"])) is not None]
    # A spare circuit is not evidence of a connected phase. Prefer the patrol's load
    # and rating vectors over the mere presence of an A/B/C terminal in the ledger.
    assigned = _csv(cab.get("road_power_types"))
    rated = _csv(cab.get("road_rating_isps"))
    measured = _csv(cab.get("road_isps"))
    outputs: set[str] = set()
    relays = _csv(cab.get("road_realy_ids"))
    if len(assigned) == len(rated) == len(measured) and set(assigned) <= {"A", "B", "C"}:
        used_phases = set()
        for i, (phase, rated_a, actual) in enumerate(zip(assigned, rated, measured, strict=True)):
            amps = reading(actual)
            if amps is not None and amps > 0:
                outputs.add(phase)
                used_phases.add(phase)
            elif (reading(rated_a) or 0) > 0:
                # Keep an unexpectedly idle live phase in the comparison. Only an
                # unambiguous open contact with measured zero can exclude it.
                opened = len(relays) == len(assigned) and relay_position(cab, relays[i]) == "分闸"
                if not opened or amps != 0:
                    used_phases.add(phase)
    inputs = {str(p["name"]) for p in phases if (reading(p["current_a"]) or 0) > 0}
    powered = {str(p["name"]) for p in phases if (reading(p["voltage_v"]) or 0) > 0}
    used_phases = used_phases | inputs
    outgoing = reading(cab.get("outgoing_a"))
    imbalance = None
    if cab.get("online_state") in {"offline", "disabled"}:
        status = "非实时"
    elif len(volts) < 3 or min(volts + currents) < 0:
        status = "数据不足"
    elif (inputs | outputs) - powered:
        affected = "/".join(sorted((inputs | outputs) - powered))
        status = f"{affected} 相电压为零，电流待核"
    elif not powered:
        status = "未带电"
    elif len(currents) < 3 and not (powered == used_phases and len(powered) < 3):
        status = "数据不足"
    # The same 0.5 A load threshold as the supply check. Never substitute
    # branch totals for missing or contradictory incoming phase samples.
    elif outputs - inputs or (not inputs and (outgoing or 0) > 0) or (sum(currents) <= 0.5 < (outgoing or 0)):
        if not inputs:
            status = "进线为零，支路出线有电流"
        elif outputs - inputs:
            affected = "/".join(sorted(outputs - inputs))
            status = f"{affected} 相进线为零，支路出线有电流"
        else:
            status = "进出电流待核"
    elif used_phases - powered:
        status = "疑似缺相"
    elif len(powered) < 3:
        status = "单相供电" if len(powered) == 1 else "两相供电"
    elif not inputs:
        status = "空载"
    elif len(used_phases) < 3:
        status = "单相负载" if len(used_phases) == 1 else "两相负载"
    else:
        mean = sum(currents) / 3
        imbalance = round(max(abs(v - mean) for v in currents) / mean * 100, 1)
        status = "偏高" if imbalance > 15 else "正常"
    return {"phases": phases, "imbalance_pct": imbalance, "status": status, "outgoing_a": outgoing}


def _csv(value: Any) -> list[str]:
    return [part.strip() for part in str(value or "").split(",")]


def numbered_readings(keys: Any, measurements: Any) -> dict[str, float | None]:
    ids, values = _csv(keys), _csv(measurements)
    if len(ids) != len(values):
        return {}
    result: dict[str, float | None] = {}
    for key, raw in zip(ids, values, strict=True):
        if key:
            value = reading(raw)
            result[key] = value if key not in result or result[key] == value else None
    return result


def _rating_time(kind: int, value: str) -> str:
    if kind == 1 and re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value):
        return value.zfill(5)
    if kind in (2, 3) and value.isdecimal():
        label = "开灯" if kind == 2 else "关灯"
        return label if int(value) == 0 else label + ("后" if kind == 2 else "前") + value + "分"
    return "时间待核"


def _rating_periods(periods: list[dict[str, Any]], snapshot: dict[str, float | None]) -> list[dict[str, Any]]:
    """Match the entire returned vector, including zeroes, not a guessed switching time."""
    result: list[dict[str, Any]] = []
    for p in periods:
        start = _rating_time(p["start_type"], str(p["start"]))
        end = _rating_time(p["end_type"], str(p["end"]))
        try:
            roads = json.loads(p["roads"] or "[]")
            values = {str(r["roadNumber"]): reading(r["roadIps"]) for r in roads}
            if len(values) != len(roads) or any(v is None or v < 0 for v in values.values()):
                values = {}
        except (ValueError, KeyError, TypeError):
            values = {}
        result.append({"label": f"{start} 至 {end}", "ratings": values, "matched": bool(values) and values == snapshot})
    return result


def relay_current(cab: dict[str, Any], number: str) -> float | None:
    return numbered_readings(cab.get("relay_ids"), cab.get("relay_isps")).get(number)


def relay_position(cab: dict[str, Any], number: str) -> str:
    """Accept a position only when a recent patrol names the relay on exactly one side."""
    if cab.get("relay_patrol_fresh") is not True or not number:
        return "未知"
    on = number in _csv(cab.get("on_relay_ids"))
    off = number in _csv(cab.get("off_relay_ids"))
    return "未知" if on == off else ("合闸" if on else "分闸")


def relay_label(number: int, name: Any) -> str:
    label = f"支路{number}"
    text = str(name or "").strip()
    text = re.sub(rf"^支路\s*0*{number}(?!\d)", "", text).strip(" ：:()-（）")
    return label if not text or re.fullmatch(r"(?:支路\s*)?\d+", text) else f"{label}（{text}）"


def _wiring_alarms(details: str) -> tuple[dict[tuple[str, str, str], list[str]], dict[str, list[str]]]:
    """Each alarm can list several separate relay-phase-circuit addresses and readings."""
    circuits: dict[tuple[str, str, str], list[str]] = {}
    relays: dict[str, list[str]] = {}
    for entry in re.split(r"[;；]", details):
        name, _, body = entry.strip().replace("（", "(").partition("(")
        name = name.strip()
        for item in re.split(r"[,，]", (body or entry).rstrip(")）")):
            address, _, values = item.partition("|")
            address = address.strip()
            if name.startswith("支路") and address.isdecimal():
                labels = relays.setdefault(address, [])
                if name not in labels:
                    labels.append(name)
                continue
            match = re.fullmatch(r"(\d+)\s*-\s*([ABC])\s*-\s*(\d+)", address, re.I)
            if not match:
                continue
            key = (match[1], match[2].upper(), match[3])
            label = name if re.fullmatch(r"回路[\u4e00-\u9fff]+", name) else "回路告警"
            pair = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*", values)
            if pair and "电流" in label:
                kind = {"回路欠电流": "欠流", "回路过电流": "过流"}.get(label, label)
                label = f"{kind}（告警时 {pair[1]}A / 基准 {pair[2]}A）"
            labels = circuits.setdefault(key, [])
            if label not in labels:
                labels.append(label)
    return circuits, relays


def cabinet_wiring(cab: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    currents = numbered_readings(cab.get("road_ids"), cab.get("road_isps"))
    ratings = numbered_readings(cab.get("road_ids"), cab.get("road_rating_isps"))
    timed = bool(cab.get("time_based_rating"))
    faults, relay_faults = _wiring_alarms(str(cab.get("alarm_details") or ""))
    relays: dict[str, dict[str, Any]] = {}
    phases: set[str] = set()
    for row in rows:
        key = str(row["relay_no"])
        if key not in relays:
            relays[key] = {
                "relay_no": key, "name": row.get("relay_name") or key,
                "state": relay_position(cab, key), "road_switch_ids": [],
                "enabled": row.get("is_enabled") != 0, "protected_24h": row.get("external_power_flag") == 1,
                "current_a": relay_current(cab, key), "leak_ma": None, "circuits": [],
                "alarm": bool(relay_faults.get(key)), "alarm_labels": relay_faults.get(key, []),
            }
        relay = relays[key]
        switch_id = str(row.get("road_switch_id") or "").strip()
        if switch_id and switch_id not in relay["road_switch_ids"]:
            relay["road_switch_ids"].append(switch_id)
        if row.get("circuit_no") is None:
            continue
        number = str(row["circuit_no"])
        phase = str(row.get("phase") or "")
        if phase in {"A", "B", "C"}:
            phases.add(phase)
        codes = sorted(set(row.get("pole_codes") or []))
        pole_lamps: dict[str, int] = {}
        for pair in row.get("lamp_poles") or ():
            pcode, sep, _ = str(pair).partition(":")
            if sep and pcode:
                pole_lamps[pcode] = pole_lamps.get(pcode, 0) + 1
        labels = faults.get((key, phase, number), [])
        # A relay's leakage reading is repeated on its phases. Never sum those samples.
        leak = reading(row.get("leak_ma"))
        if leak is not None:
            relay["leak_ma"] = max(leak, relay["leak_ma"] or 0)
        circuit_item: dict[str, Any] = {
            "rturoad_id": str(row.get("rturoad_id") or ""), "lamp_count": row.get("lamp_count"),
            "circuit_no": number, "name": row.get("circuit_name") or number, "relay_no": key,
            "phase": phase, "current_a": currents.get(number, reading(row.get("current_a"))),
            "peak_a": reading(row.get("peak_a")),
            "rated_a": ratings.get(number) if timed else reading(row.get("rated_a")),
            "alarm": bool(labels), "alarm_labels": labels, "pole_codes": codes, "pole_count": len(codes),
            "has_lamps": bool(row.get("has_lamps", codes)), "road_switch_id": switch_id,
        }
        if pole_lamps:
            circuit_item["pole_lamps"] = pole_lamps
        relay["circuits"].append(circuit_item)
    return {
        **phase_readings(cab, phases), "relays": list(relays.values()),
        "time_based_rating": timed, "rating_periods": _rating_periods(cab.get("rating_periods") or [], ratings),
    }


def parse_alarm_params(raw: Any) -> dict[str, float]:
    """Zero is a valid lower bound in the lamp fault dictionary."""
    payload = raw
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return {}
    pairs: list[tuple[Any, Any]] = []
    if isinstance(payload, dict):
        pairs = list(cast(dict[str, Any], payload).items())
    elif isinstance(payload, list):
        for item in cast(list[Any], payload):
            if isinstance(item, dict):
                rec = cast(dict[str, Any], item)
                pairs.append((rec.get("param_code"), rec.get("param_value")))
    out: dict[str, float] = {}
    for code, value in pairs:
        num = reading(value)
        if code and num is not None and num >= 0:
            out[str(code).strip()] = num
    return out


def parse_undercurrent_params(raw: Any) -> dict[str, float]:
    return {key: value for key, value in parse_alarm_params(raw).items()
            if key.startswith("htch003-") and (value <= 100 if key.endswith("-current-pct") else value > 0)}


def lamp_family(name: Any) -> str:
    kind = str(name or "").strip()
    if "白钠" in kind:
        return "cosmoPolis"
    if "钠" in kind:
        return "sodium"
    if "LED" in kind.upper() or "氙" in kind or "HID" in kind.upper():
        return "ledHid"
    return "other" if kind else ""


def _sodium_upper(prefix: str, params: dict[str, float]) -> float | None:
    # Some dictionaries reverse the names of the two middle band endpoints.
    return max((params[prefix + suffix] for suffix in (
        "-2-minLampPower", "-2-maxLampPower", "-3-lampPower",
    ) if prefix + suffix in params), default=None)


def _configured_band(
    code: str, family: str, watts: float | None, params: dict[str, float],
) -> str | None:
    prefix = f"{code}-{family}"
    if family in {"ledHid", "sodium"}:
        split = params.get(prefix + "-1-lampPower")
        if split is None and family == "ledHid":
            split = params.get(prefix + "-2-lampPower")
        if not watts or watts < 0 or not split:
            return None
        band = 1 if watts <= split else 2
        if family == "sodium" and band == 2:
            upper = _sodium_upper(prefix, params)
            if upper is None or upper <= split:
                return None
            band = 2 if watts <= upper else 3
        return f"{family}-{band}"
    return family or None


def configured_current(
    code: str, family: str, watts: float | None, params: dict[str, float],
) -> float | None:
    """Select the configured absolute current band, never a percentage or a guessed wattage."""
    key = _configured_band(code, family, watts, params)
    return (params.get(f"{code}-{key}-current") or None) if key else None


def resolve_undercurrent_band(lamp_type_name: Any, rated_w: Any, raw_params: Any) -> str:
    watts = reading(rated_w)
    if watts is None or watts <= 0:
        return "unmapped"
    params = parse_undercurrent_params(raw_params)
    return _configured_band("htch003", lamp_family(lamp_type_name), watts, params) or "unmapped"


def undercurrent_param_bands(raw_params: Any) -> dict[str, dict[str, Any]]:
    """Expose missing settings explicitly, independently of the legacy threshold fallback."""
    params = parse_undercurrent_params(raw_params)
    split = params.get("htch003-ledHid-1-lampPower") or params.get("htch003-ledHid-2-lampPower")
    low = params.get("htch003-sodium-1-lampPower")
    high = _sodium_upper("htch003-sodium", params)
    if low and high and high <= low:
        high = None
    labels = {
        "ledHid-1": f"LED ≤{split:g}W" if split else "LED 档位 1",
        "ledHid-2": f"LED >{split:g}W" if split else "LED 档位 2",
        "sodium-1": f"钠灯 ≤{low:g}W" if low else "钠灯 档位 1",
        "sodium-2": f"钠灯 {low:g}~{high:g}W" if low and high else "钠灯 档位 2",
        "sodium-3": f"钠灯 >{high:g}W" if high else "钠灯 档位 3",
        "cosmoPolis": "白钠灯", "other": "其他灯种",
    }
    return {key: {
        "band_key": key, "label": label, "family": key.split("-")[0],
        "threshold_a": params.get(f"htch003-{key}-current"),
        "reserve_pct": params.get(f"htch003-{key}-current-pct"),
    } for key, label in labels.items()}


def undercurrent_threshold(
    lamp_type_name: Any = None, rated_w: Any = None, params: dict[str, float] | None = None,
) -> float:
    """Resolve the active single-lamp undercurrent threshold from dynamic parameters."""
    p = params or {}
    kind = str(lamp_type_name or "").strip()
    watts = reading(rated_w) or 0.0
    if "白钠" in kind:
        return p.get("htch003-cosmoPolis-current", 0.05)
    if "钠" in kind:
        p1 = p.get("htch003-sodium-1-lampPower", 250.0)
        p2 = _sodium_upper("htch003-sodium", p) or 300.0
        if watts <= p1:
            return p.get("htch003-sodium-1-current", 0.2)
        if watts <= p2:
            return p.get("htch003-sodium-2-current", 0.4)
        return p.get("htch003-sodium-3-current", 0.6)
    if not kind or "LED" in kind.upper() or "氙" in kind:
        split_w = p.get("htch003-ledHid-1-lampPower", p.get("htch003-ledHid-2-lampPower", 100.0))
        if watts <= split_w:
            return p.get("htch003-ledHid-1-current", 0.15)
        return p.get("htch003-ledHid-2-current", 0.2)
    return p.get("htch003-other-current", 0.2)


def undercurrent_rule_note(params: dict[str, float] | None = None) -> str:
    """Summarize live configured undercurrent parameters without internal table names."""
    if not params:
        return ""
    notes: list[str] = []
    for band in undercurrent_param_bands(params).values():
        if band["threshold_a"] is None:
            continue
        label = band["label"]
        if label.startswith("LED >") and notes and notes[-1].startswith("LED ≤"):
            label = label.removeprefix("LED ")
        notes.append(f"{label} 为 {band['threshold_a']:g}A")
    return "当前欠流告警阈值：" + "、".join(notes) + "。" if notes else ""


def parse_elecparam_point(raw: Any, stamp: datetime | None) -> dict[str, Any] | None:
    """Convert an alarm snapshot JSON string into a patrol measurement point."""
    if not raw or not stamp:
        return None
    obj = raw
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except ValueError:
            return None
    if not isinstance(obj, dict):
        return None
    record = cast(dict[str, Any], obj)

    def _clean(key: str) -> float | None:
        val = reading(record.get(key))
        return None if val is None or val == -1 else val

    sw = _clean("isSwitchOn")
    dim = _clean("dimmingValue")
    point = {
        "cop_date": str(stamp),
        "voltage_v": _clean("voltage"),
        "current_a": _clean("lampIsp"),
        "active_w": _clean("activePower"),
        "power_factor": _clean("powerFactor"),
        "dimming": dim if dim is not None and 0 <= dim <= 100 else None,
        "switch_on": (sw > 0) if sw is not None else None,
    }
    if all(point[k] is None for k in ("voltage_v", "current_a", "active_w", "dimming")):
        return None
    return point

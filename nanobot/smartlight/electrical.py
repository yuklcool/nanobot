"""Electrical readings for the topology canvas. Missing telemetry is not a zero reading."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

_BEIJING = timezone(timedelta(hours=8))


def reading(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def arm_readings(
    *, rated: Any, power: Any, voltage: Any, current: Any, factor: Any, last_at: Any, alarms: str,
) -> dict[str, Any]:
    watts, actual, volts = reading(rated), reading(power), reading(voltage)
    deviation = round((actual / watts - 1) * 100, 1) if watts and watts > 0 and actual is not None else None
    stamp = ""
    if last_at:
        try:
            dt = datetime.fromisoformat(str(last_at))
        except ValueError:
            dt = None
        if dt:
            # Naive Hezhou patrol times are already local, irrespective of the container's time zone.
            stamp = (dt.astimezone(_BEIJING) if dt.tzinfo else dt).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "voltage_v": volts, "current_a": reading(current), "power_factor": reading(factor),
        "power_deviation_pct": deviation, "has_power_reading": actual is not None,
        "energized": volts > 0 if volts is not None else None,
        "last_energized_at": stamp, "alarm_names": alarms,
    }


def phase_readings(cab: dict[str, Any], used_phases: set[str]) -> dict[str, Any]:
    phases = [{
        "name": key.upper(), "voltage_v": reading(cab.get(f"u_{key}")),
        "current_a": reading(cab.get(f"i_{key}")), "power_factor": reading(cab.get(f"{key}_power_factor")),
    } for key in "abc"]
    currents = [v for p in phases if (v := reading(p["current_a"])) is not None]
    volts = [v for p in phases if (v := reading(p["voltage_v"])) is not None]
    imbalance = None
    if cab.get("online_state") in {"offline", "disabled"}:
        status = "非实时"
    elif len(volts) < 3:
        status = "数据不足"
    elif max(volts) <= 0:
        status = "未带电"
    elif len(used_phases) == 1 and {p["name"] for p in phases if p["voltage_v"]} == used_phases:
        status = "单相供电"
    elif min(volts) <= 0:
        status = "缺相"
    elif len(currents) < 3:
        status = "数据不足"
    elif sum(currents) <= 0:
        status = "空载"
    else:
        mean = sum(currents) / 3
        imbalance = round(max(abs(v - mean) for v in currents) / mean * 100, 1)
        status = "偏高" if imbalance > 15 else "正常"
    return {"phases": phases, "imbalance_pct": imbalance, "status": status}


def _csv(value: Any) -> list[str]:
    return [part.strip() for part in str(value or "").split(",")]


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
    loads = dict(zip(_csv(cab.get("relay_ids")), _csv(cab.get("relay_isps")), strict=False))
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
                "current_a": reading(loads.get(key)), "leak_ma": None, "circuits": [],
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
        labels = faults.get((key, phase, number), [])
        # A relay's leakage reading is repeated on its phases. Never sum those samples.
        leak = reading(row.get("leak_ma"))
        if leak is not None:
            relay["leak_ma"] = max(leak, relay["leak_ma"] or 0)
        relay["circuits"].append({
            "circuit_no": number, "name": row.get("circuit_name") or number, "relay_no": key,
            "phase": phase, "current_a": reading(row.get("current_a")), "rated_a": reading(row.get("rated_a")),
            "alarm": bool(labels), "alarm_labels": labels, "pole_codes": codes, "pole_count": len(codes),
            "has_lamps": bool(row.get("has_lamps", codes)), "road_switch_id": switch_id,
        })
    return {
        **phase_readings(cab, phases), "relays": list(relays.values()),
        "time_based_rating": bool(cab.get("time_based_rating")),
    }

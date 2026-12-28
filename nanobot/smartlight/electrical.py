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


def cabinet_wiring(cab: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    loads = dict(zip(_csv(cab.get("relay_ids")), _csv(cab.get("relay_isps")), strict=False))
    # Only attribute an alarm when the patrol identifies a specific relay, phase and road.
    faults = set(re.findall(r"(?a)\b(\d+)-[ABC]-(\d+)\b", str(cab.get("alarm_details") or "")))
    relays: dict[str, dict[str, Any]] = {}
    phases: set[str] = set()
    for row in rows:
        key = str(row["relay_no"])
        if key not in relays:
            relays[key] = {
                "relay_no": key, "name": row.get("relay_name") or key,
                "state": relay_position(cab, key),
                "enabled": row.get("is_enabled") != 0, "protected_24h": row.get("external_power_flag") == 1,
                "current_a": reading(loads.get(key)), "leak_ma": None, "alarm": False, "circuits": [],
            }
        relay = relays[key]
        if row.get("circuit_no") is None:
            continue
        number = str(row["circuit_no"])
        phase = str(row.get("phase") or "")
        if phase in {"A", "B", "C"}:
            phases.add(phase)
        codes = sorted(set(row.get("pole_codes") or []))
        alarm = (key, number) in faults
        relay["alarm"] |= alarm
        # A relay's leakage reading is repeated on its phases. Never sum those samples.
        leak = reading(row.get("leak_ma"))
        if leak is not None:
            relay["leak_ma"] = max(leak, relay["leak_ma"] or 0)
        relay["circuits"].append({
            "circuit_no": number, "name": row.get("circuit_name") or number, "relay_no": key,
            "phase": phase, "current_a": reading(row.get("current_a")), "rated_a": reading(row.get("rated_a")),
            "alarm": alarm, "pole_codes": codes, "pole_count": len(codes),
        })
    return {**phase_readings(cab, phases), "relays": list(relays.values())}

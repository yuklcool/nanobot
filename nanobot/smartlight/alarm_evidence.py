"""Conservative, per-incident attribution for the Hezhou alarm snapshot."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from nanobot.smartlight.electrical import (
    numbered_readings,
    phase_readings,
    relay_current,
    relay_position,
)

Row = dict[str, Any]
# Explicit allowlist. In particular, overcurrent, leakage, light-source and mixed voltage faults stay independent.
_SUPPLY = {"进缆无电故障", "进线无电", "失电", "单灯欠压", "欠流报警"}
_OUTAGE = {"回路断路", "电源停电", "缺相"}
_WINDOW = timedelta(minutes=30)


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


def _circuit(row: Row) -> str:
    return f"第{row['branch']}支路{row['phase']}相第{row['circuit']}回路"


def _location(address: str) -> str:
    parts = address.split("-")
    if len(parts) == 3:
        return f"第{parts[0]}支路{parts[1]}相第{parts[2]}回路"
    return f"{address}相" if address in ("A", "B", "C") else f"第{address}支路"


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
            unit = "A" if "电流" in name else ""
            label += f" 告警时{match[2]}{unit}，基准{match[3]}{unit}"
        items.append(label)
    return name.strip(), "；".join(dict.fromkeys(items)) + "。"


def _patrol(cab: Row) -> tuple[bool, str]:
    if not cab.get("relay_patrol_fresh"):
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


def correlate(
    cabinets: list[Row], lamps: list[Row], observations: list[Row], disposed: set[str],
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
        when_text = str(cab.get("occur_date") or "时间待核")[:19].replace("T", " ")
        name, detail = cabinet_description(cab)
        notes = [f"首次告警 {when_text}。"]
        if detail:
            notes.extend(part + "。" for part in detail.rstrip("。").split("；") if part not in lines)
        if cab.get("conduct_statue") != 1:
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
                notes.append(f"{location}告警后30分钟内有{powered}盏带电有功，请核对互感器、阈值及回路绑定。")
            elif not any(r.get("alone_lamp_id") for r in samples):
                notes.append(f"{location}未登记灯具。")
            elif any(r.get("energized") for r in samples):
                notes.append(f"{location}告警后仍有电压或功率记录。")
            elif linked:
                first = min(str(m["loss_at"])[:19].replace("T", " ") for m in linked)
                poles = len({m["lamp_post_code"] for m in linked})
                names = "、".join(sorted({m["hitch_name"] for m in linked}))
                notes.append(
                    f"{location}有{poles}杆在箱体告警前带电有功，告警后30分钟内报{names}，"
                    f"最早于{first}在线回报零电压、零功率。按失电迹象关联{len(linked)}条，原因待现场确认。"
                )
            else:
                notes.append(f"{location}缺少一致的失电证据。")
        independent = counts[cab.get("rtu_id")]
        if independent:
            notes.append(f"同箱另有{independent}条独立单灯待办。")
        result.append({**cab, "alarm_name": name, "linked": matched, "evidence": "".join(notes)})
    return result, single

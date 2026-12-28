"""Conservative, per-incident attribution for the Hezhou alarm snapshot."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

Row = dict[str, Any]
# Explicit allowlist. In particular, overcurrent, leakage, light-source and mixed voltage faults stay independent.
_SUPPLY = {"进缆无电故障", "进线无电", "失电", "单灯欠压", "欠流报警"}
_OUTAGE = {"回路断路", "电源停电", "缺相"}
_WINDOW = timedelta(minutes=30)


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _circuit(row: Row) -> str:
    return f"第{row['branch']}支路{row['phase']}相第{row['circuit']}回路"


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

    possible: dict[str, list[tuple[str, Row]]] = defaultdict(list)
    for cab in cabinets:
        aid = cab["alarm_id"]
        started = _time(cab.get("occur_date"))
        rows = by_alarm[aid]
        if not started or aid in disposed or cab.get("hitch_name") not in _OUTAGE or not cab.get("rtu_id"):
            continue
        contradicted = {r["rturoad_id"] for r in rows if r.get("energized") or r.get("powered")}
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
        notes = [f"箱体首次告警 {when_text}。"]
        for line, samples in sorted(lines.items()):
            powered = sum(bool(r.get("powered")) for r in samples)
            linked = [m for m in matched if m["line"] == line]
            if powered:
                notes.append(
                    f"{line}报{cab['hitch_name']}后30分钟内，{powered}盏登记灯具有电压且有功功率大于零。"
                    "请核查互感器采样、小电流阈值和回路绑定。"
                )
            elif linked:
                first = min(str(m["loss_at"])[:19].replace("T", " ") for m in linked)
                poles = len({m["lamp_post_code"] for m in linked})
                names = "、".join(sorted({m["hitch_name"] for m in linked}))
                notes.append(
                    f"{line}有{poles}杆在箱体告警前带电有功，告警后30分钟内报{names}，"
                    f"最早于{first}在线回报零电压、零功率。按失电迹象关联{len(linked)}条，原因待现场确认。"
                )
            else:
                notes.append(f"{line}缺少一致的失电证据。")
        if not matched:
            notes.append("未归并单灯告警。")
        independent = counts[cab.get("rtu_id")]
        if independent:
            notes.append(f"同箱另有{independent}条独立单灯待办，单独处置。")
        result.append({**cab, "linked": matched, "evidence": "".join(notes)})
    return result, single

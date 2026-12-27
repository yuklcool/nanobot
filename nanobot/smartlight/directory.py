"""Operator-facing search results and cabinet health counts."""

from __future__ import annotations

from typing import Any

from nanobot.smartlight.electrical import phase_readings, reading


def cabinet_state(online: str, alarms: int, faults: int) -> str:
    if online in {"disabled", "offline"}:
        return online
    return "alarm" if alarms else "downstream_warn" if faults else "healthy"


def cabinet_row(row: dict[str, Any]) -> dict[str, Any]:
    source: list[str] = row.get("roads") or []
    roads = sorted({s for s in source if s})
    alarms = int(row.get("alarm_count") or 0)
    faults = int(row.get("downstream_faults") or 0)
    phases = {p.strip() for p in str(row.get("road_power_types") or "").split(",") if p.strip() in {"A", "B", "C"}}
    health = phase_readings(row, phases)
    return {
        **{key: str(row.get(key) or "") for key in ("rtu_code", "cabinet_code", "name", "registered_road", "cop_date")},
        "roads": roads, "road_count": len(roads), "alarm_count": alarms, "downstream_faults": faults,
        "downstream_poles": int(row.get("downstream_poles") or 0),
        "status": cabinet_state(str(row.get("online_state")), alarms, faults),
        "imbalance_status": health["status"], "imbalance_pct": health["imbalance_pct"],
        **{key: reading(row.get(key)) for key in ("u_a", "u_b", "u_c", "total_current_a")},
    }


def cabinet_matrix(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cabinets = [cabinet_row(r) for r in rows]
    counts = dict.fromkeys(("healthy", "downstream_warn", "alarm", "offline", "disabled"), 0)
    for cab in cabinets:
        counts[cab["status"]] += 1
    return {"cabinets": cabinets, "summary": {"total": len(cabinets), **counts}}


def search_results(
    query: str, limit: int, streets: list[dict[str, Any]], cabinets: list[dict[str, Any]],
    poles: list[dict[str, Any]], clusters: list[dict[str, Any]],
) -> dict[str, Any]:
    term = query.strip().casefold()

    def matches(*values: Any) -> bool:
        return any(term in str(v or "").casefold() for v in values)

    def order(c: dict[str, Any]) -> int:
        return 0 if term in {str(c.get(k)).casefold() for k in ("cabinet_code", "rtu_code", "name")} else 1

    alarms: list[dict[str, Any]] = []
    for event in clusters:
        if event.get("disposed") or event.get("recovered") or event.get("kind") == "recovered":
            continue
        title = str(event["title"])
        evidence = str(event.get("evidence") or "")
        if matches(title, event.get("road"), event.get("device_code"), event.get("rtu_code"), evidence,
                   (title + evidence).replace("欠电流", "欠流"), *(event.get("related_poles") or [])):
            hit = {k: event.get(k) for k in ("event_id", "title", "device_code", "road", "raw_count")}
            if not matches(title) and matches(evidence):
                hit["detail"] = evidence
            alarms.append(hit)
            if len(alarms) >= limit:
                break
    return {
        "streets": streets[:limit], "cabinets": [cabinet_row(r) for r in sorted(cabinets, key=order)[:limit]],
        "poles": poles[:limit], "alarms": alarms,
    }

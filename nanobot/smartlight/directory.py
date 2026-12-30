"""Operator-facing search results and cabinet health counts."""

from __future__ import annotations

from typing import Any

from nanobot.smartlight.electrical import phase_readings, reading


def valid_hezhou_coord(lng: float, lat: float) -> bool:
    return 110.4 <= lng <= 112.6 and 23.4 <= lat <= 25.6


def resolve_coord(row: dict[str, Any]) -> tuple[float, float]:
    """Use one complete GCJ-02 pair, never a mix of cabinet and RTU readings."""
    for prefix in ("gcj_", "rtu_gcj_"):
        lng, lat = reading(row.get(prefix + "lng")), reading(row.get(prefix + "lat"))
        if lng is not None and lat is not None and valid_hezhou_coord(lng, lat):
            return round(lng, 6), round(lat, 6)
    return 0.0, 0.0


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
    lng, lat = resolve_coord(row)
    return {
        "lng": lng or None, "lat": lat or None, "coord_valid": valid_hezhou_coord(lng, lat),
        **{key: str(row.get(key) or "") for key in ("rtu_code", "cabinet_code", "name", "registered_road", "cop_date")},
        "roads": roads, "road_count": len(roads), "alarm_count": alarms, "downstream_faults": faults,
        "downstream_poles": int(row.get("downstream_poles") or 0),
        "status": cabinet_state(str(row.get("online_state")), alarms, faults),
        "outgoing_a": health["outgoing_a"], "imbalance_status": health["status"], "imbalance_pct": health["imbalance_pct"],
        **{key: reading(row.get(key)) for key in ("u_a", "u_b", "u_c", "total_current_a")},
    }


def cabinet_matrix(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cabinets = [cabinet_row(r) for r in rows]
    counts = dict.fromkeys(("healthy", "downstream_warn", "alarm", "offline", "disabled"), 0)
    for cab in cabinets:
        counts[cab["status"]] += 1
    valid = sum(1 for cab in cabinets if cab["coord_valid"])
    return {
        "cabinets": cabinets, "summary": {"total": len(cabinets), **counts},
        "valid_coordinates": valid, "missing_coordinates": len(cabinets) - valid,
    }


def search_results(
    query: str, limit: int, streets: list[dict[str, Any]], cabinets: list[dict[str, Any]],
    poles: list[dict[str, Any]], clusters: list[dict[str, Any]],
) -> dict[str, Any]:
    term = query.strip().casefold()

    def matches(*values: Any) -> bool:
        return any(term in str(v or "").casefold() for v in values)

    def order(c: dict[str, Any]) -> int:
        return 0 if term in {str(c.get(k)).casefold() for k in ("cabinet_code", "rtu_code", "name")} else 1

    def alarm_tier(event: dict[str, Any]) -> int:
        kind = str(event.get("kind") or "lamp")
        if kind in {"cabinet", "lamp"} and not event.get("recovered"):
            return 0
        if kind == "plan_false" and not event.get("periodic"):
            return 1
        return 2

    matched_alarms: list[tuple[int, dict[str, Any]]] = []
    for event in clusters:
        if event.get("disposed"):
            continue
        title = str(event["title"])
        evidence = str(event.get("evidence") or "")
        if matches(title, event.get("road"), event.get("device_code"), event.get("rtu_code"), evidence,
                   (title + evidence).replace("欠电流", "欠流"), *(event.get("related_poles") or [])):
            kind = str(event.get("kind") or "lamp")
            periodic = bool(event.get("periodic"))
            recovered = bool(event.get("recovered") or kind == "recovered")
            hit: dict[str, Any] = {
                **{k: event.get(k) for k in ("event_id", "title", "device_code", "road", "raw_count")},
                "kind": kind,
                "periodic": periodic,
                "recovered": recovered,
            }
            if evidence and (
                kind in {"cabinet", "plan_false", "recovered"}
                or recovered
                or (not matches(title) and matches(evidence))
            ):
                hit["detail"] = evidence
            matched_alarms.append((alarm_tier(event), hit))
    matched_alarms.sort(key=lambda pair: pair[0])
    alarms = [hit for _, hit in matched_alarms[:limit]]
    return {
        "streets": streets[:limit], "cabinets": [cabinet_row(r) for r in sorted(cabinets, key=order)[:limit]],
        "poles": poles[:limit], "alarms": alarms,
    }

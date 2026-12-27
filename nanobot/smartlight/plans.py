"""Aggregate disjoint lighting groups for the nightly policy timeline."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from nanobot.smartlight.errors import SmartLightUnavailableError

Row = dict[str, Any]
GAP_MIN_KW = 10
TARIFF_CNY_PER_KWH = 0.78


def _minute(clock: str) -> int:
    hour, minute = map(int, clock.split(":")[:2])
    return (hour - 12) % 24 * 60 + minute  # Noon to noon, so midnight never breaks a night.


def _simulated_plan(
    plan: Row, steps: list[Row], by_street: dict[str, list[int]], data: Row, start: int, end: int,
) -> tuple[Row, set[int]]:
    groups: list[Row] = data["inventory"]
    levels: dict[int, float] = {}
    actions: list[Row] = []
    hits: list[set[int]] = []
    for step in sorted(steps, key=lambda s: _minute(s["clock"])):
        model = step["on_off_model"]
        pct, label = int(step["dimming_pct"]), step["action_label"]
        if model == 3:
            pct, label = 0, "关灯"
        elif model == 1 and label == "隔杆关灯":
            pct = 0
        elif model != 1 and (not step["power_model"] or pct >= 100):
            pct, label = 100, "开灯 100%"
        kind, offset = step["strat_time_type"], step["start_adjust_min"]
        relative = {1: "日落", 2: "日出"}.get(kind, "")
        if relative and offset:
            relative += f"{offset:+d}分钟"
        hit = {
            i for street in step["streets"] or () for i in by_street.get(street, [])
            if (not step["sides"] or groups[i]["side"] in step["sides"])
            and (not step["numbers"] or groups[i]["number"] in step["numbers"])
            and (not step["effects"] or groups[i]["effect_id"] in step["effects"])
        }
        if step.get("pole_group"):
            raise SmartLightUnavailableError("方案包含未核实的灯杆分组，暂无法计算覆盖范围。")
        actions.append({
            "time": step["clock"], "relative": relative, "action": label, "brightness": pct,
            "effects": sorted({groups[i]["effect"] or "其他" for i in hit}) or ["未匹配灯具"],
            "sides": [data["sides"][s] for s in step["sides"] or () if s in data["sides"]],
            "numbers": step["numbers"] or [],
            "roads": sorted({groups[i]["road"] for i in hit}), "lamps": sum(groups[i]["lamps"] for i in hit),
            "alternating": model == 1,
        })
        for i in hit:
            levels.setdefault(i, 100)
        hits.append(hit)

    # Integrate from sunset to sunrise. Before the first command use full brightness.
    watts = sum(groups[i]["watts"] or 0 for i in levels)
    rated = bool(watts) and all(groups[i]["rated"] for i in levels)
    segments: list[Row] = []
    saved_wh = 0.0
    cursor = start
    for index in range(len(actions) + 1):
        stop = min(end, _minute(actions[index]["time"])) if index < len(actions) else end
        if stop > cursor:
            used = sum((groups[i]["watts"] or 0) * level / 100 for i, level in levels.items())
            saved_wh += (watts - used) * (stop - cursor) / 60
            segments.append({"minutes": stop - cursor, "brightness": round(100 * used / watts) if rated else None})
            cursor = stop
        if cursor == end:
            break
        for i in hits[index]:
            value = actions[index]["brightness"]
            levels[i] = (levels[i] + value) / 2 if actions[index]["alternating"] else value

    kwh = round(saved_wh * 30 / 1000, 1) if rated else None
    return {
        **plan, "steps": actions, "segments": segments, "monthly_kwh": kwh,
        "monthly_cny": round(kwh * TARIFF_CNY_PER_KWH, 1) if kwh is not None else None,
        "effects": sorted({groups[i]["effect"] or "其他" for i in levels}),
        "roads": sorted({groups[i]["road"] for i in levels}),
        "poles": len({pole for i in levels for pole in groups[i]["poles"]}),
        "lamps": sum(groups[i]["lamps"] for i in levels),
    }, set(levels)


def plans_overview(data: Row, *, midnight_hours: float) -> Row:
    groups: list[Row] = data.get("inventory") or []
    start, end = _minute(data["sunset"]), _minute(data["sunrise"])
    if not groups or end <= start:
        raise SmartLightUnavailableError("夜间时段或灯具台账不完整，暂无法计算节能覆盖。")
    steps: dict[str, list[Row]] = defaultdict(list)
    for step in data.get("steps") or ():
        steps[step["plan_id"]].append(step)
    by_street: dict[str, list[int]] = defaultdict(list)
    for i, group in enumerate(groups):
        by_street[group["street_id"]].append(i)
    plans: list[Row] = []
    covered: set[int] = set()
    road_plans: dict[str, list[Row]] = defaultdict(list)
    configured: set[str] = set()
    for plan in data.get("plans") or ():
        item, hit = _simulated_plan(plan, steps[plan["plan_id"]], by_street, data, start, end)
        covered.update(hit)
        plans.append(item)
        item["overlap_roads"] = []
        requested = {s for step in steps[plan["plan_id"]] for s in step["streets"] or () if s in by_street}
        configured.update(requested)
        served = {groups[i]["street_id"] for i in hit}
        item["unmatched_roads"] = sorted(groups[by_street[s][0]]["road"] for s in requested - served)
        for street in served:
            road_plans[street].append(item)

    gaps: list[Row] = []
    for street, indices in sorted(by_street.items(), key=lambda pair: groups[pair[1][0]]["road"]):
        road = groups[indices[0]]["road"]
        if street in road_plans:
            if len(road_plans[street]) > 1:
                for item in road_plans[street]:
                    item["overlap_roads"].append(road)
            continue
        assets = [groups[i] for i in indices]
        kw = sum(g["watts"] or 0 for g in assets) / 1000
        aux = [g for g in assets if g["effect"] == "辅道灯"]
        if not aux and kw < GAP_MIN_KW:
            continue
        aux_kw = round(sum(g["watts"] or 0 for g in aux) / 1000, 2)
        kwh = round(round(aux_kw * 0.5 * midnight_hours, 2) * 30, 1) if all(g["rated"] for g in aux) else None
        gaps.append({
            "road": road, "poles": len({p for g in assets for p in g["poles"]}),
            "main_lamps": sum(g["lamps"] for g in assets if g["effect"] == "主道灯"),
            "aux_lamps": sum(g["lamps"] for g in aux), "kw": round(kw, 2) if all(g["rated"] for g in assets) else None,
            "monthly_kwh": kwh, "unmatched": street in configured,
        })
    gaps.sort(key=lambda r: (-(r["monthly_kwh"] or 0), -(r["kw"] or 0), r["road"]))
    return {
        "sunset": data["sunset"], "sunrise": data["sunrise"], "plans": plans, "gaps": gaps,
        "disabled": data["disabled"], "expired": data["expired"], "gap_min_kw": GAP_MIN_KW,
        "tariff": TARIFF_CNY_PER_KWH, "total_roads": len(by_street), "covered_roads": len(road_plans),
        "total_lamps": sum(g["lamps"] for g in groups), "covered_lamps": sum(groups[i]["lamps"] for i in covered),
        "potential_kwh": round(sum(r["monthly_kwh"] or 0 for r in gaps), 1),
    }

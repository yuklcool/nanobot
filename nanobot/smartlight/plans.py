"""Aggregate disjoint lighting groups for the nightly policy timeline."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from nanobot.smartlight.errors import SmartLightUnavailableError

Row = dict[str, Any]
TARIFF_CNY_PER_KWH = 0.78


def night_minute(clock: str) -> int:
    hour, minute = map(int, clock.split(":")[:2])
    return (hour - 12) % 24 * 60 + minute  # Noon to noon, so midnight never breaks a night.


def _level(step: Row) -> int:
    if step["on_off_model"] == 3:
        return 0
    return int(step["dimming_pct"]) if step["power_model"] else 100


def schedule_baseline(
    steps: list[Row], sunrise: str, main: bool, aux: bool, dim_start: str = "22:30",
) -> tuple[float, float] | None:
    """Rated kW saved vs full load, averaged over the selected night window."""
    start, end = night_minute(dim_start), night_minute(sunrise)
    if end <= start:
        return None
    schedules: dict[int, dict[int, tuple[int, int]]] = defaultdict(dict)
    lamps: dict[int, tuple[int, float]] = {}
    for step in steps:
        minute = night_minute(step["clock"])
        if minute >= end:
            continue
        for lamp, effect, watts in step.get("matched_lamps") or ():
            if not ((main and effect == "主道灯") or (aux and effect == "辅道灯")):
                continue
            level = (_level(step), {1: 2, 2: 3}.get(step["on_off_model"], 1))
            if schedules[lamp].setdefault(minute, level) != level:
                return None  # Conflicting commands have no defensible ordering.
            lamps[lamp] = (int(effect == "辅道灯"), float(watts or 0))
    if not lamps:
        return None
    saved = [0.0, 0.0]
    for lamp, (arm, watts) in lamps.items():
        stop = end
        for minute, (pct, interval) in sorted(schedules[lamp].items(), reverse=True):
            duration = stop - max(start, minute)
            saved[arm] += watts / 1000 * (1 - pct / interval / 100) * duration / (end - start)
            if minute <= start:
                break
            stop = minute
    return saved[0], saved[1]


def _verify(groups: list[Row], latest: dict[int, tuple[int, int | None]], overlap: set[int]) -> Row:
    same = different = uncertain = 0
    for i, (minute, level) in latest.items():
        if level is None or i in overlap:
            uncertain += groups[i]["lamps"]
            continue
        for clock, actual in groups[i].get("samples") or ():
            if actual is None or night_minute(clock) < minute:
                continue
            if actual == level:
                same += 1
            else:
                different += 1
    return {"same": same, "different": different, "uncertain": uncertain}


def _simulated_plan(
    plan: Row, steps: list[Row], by_street: dict[str, list[int]], data: Row, start: int, end: int,
) -> tuple[Row, set[int], dict[int, tuple[int, int | None]]]:
    groups: list[Row] = data["inventory"]
    levels: dict[int, float] = {}
    actions: list[Row] = []
    hits: list[set[int]] = []
    latest: dict[int, tuple[int, int | None]] = {}
    now = night_minute(data["as_of"][-5:]) if data.get("as_of") else -1
    unmatched: set[str] = set()
    conflicts = False
    commands: dict[tuple[int, int], tuple[int, int]] = {}
    for step in sorted(steps, key=lambda s: night_minute(s["clock"])):
        model = step["on_off_model"]
        pct, label = _level(step), step["action_label"]
        if model == 3:
            label = "关灯"
        elif model in (1, 2):
            label = ("隔一亮一" if model == 1 else "隔二亮一") + f" {pct}%"
        elif pct == 100:
            label = "开灯 100%"
        kind, offset = step["strat_time_type"], step["start_adjust_min"]
        relative = {1: "日落", 2: "日出"}.get(kind, "")
        if relative and offset:
            relative += f"{offset:+d}分钟"
        hit = {
            i for street in step["streets"] or () for i in by_street.get(street, [])
            if (not step["sides"] or groups[i]["side"] in step["sides"])
            and (not step["numbers"] or groups[i]["number"] in step["numbers"])
            and (not step["effects"] or groups[i]["effect_id"] in step["effects"])
            and (not plan.get("local_road") or groups[i].get("online"))
        }
        if step.get("pole_group"):
            raise SmartLightUnavailableError("方案包含未核实的灯杆分组，暂无法计算覆盖范围。")
        minute = night_minute(step["clock"])
        for i in hit:
            conflict = commands.setdefault((i, minute), (model, pct)) != (model, pct)
            conflicts |= conflict
            if conflict:
                commands[i, minute] = (-1, -1)
            if start <= now < end and minute <= now:
                latest[i] = (minute, None if conflict or model in (1, 2) else pct)
        for street in step["streets"] or ():
            if street not in by_street:
                continue
            found = {groups[i]["effect_id"] for i in hit if groups[i]["street_id"] == street}
            for effect in set(step["effects"] or ()) - found:
                name = data.get("effects", {}).get(effect, "未知用途")
                unmatched.add(groups[by_street[street][0]]["road"] + " " + name)
        actions.append({
            "time": step["clock"], "relative": relative, "action": label, "brightness": pct,
            "effects": sorted({groups[i]["effect"] or "其他" for i in hit}) or ["未匹配灯具"],
            "sides": [data["sides"][s] for s in step["sides"] or () if s in data["sides"]],
            "numbers": step["numbers"] or [],
            "roads": sorted({groups[i]["road"] for i in hit}), "lamps": sum(groups[i]["lamps"] for i in hit),
            "interval": {1: 2, 2: 3}.get(model, 1),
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
        stop = min(end, night_minute(actions[index]["time"])) if index < len(actions) else end
        if stop > cursor:
            used = sum((groups[i]["watts"] or 0) * level / 100 for i, level in levels.items())
            saved_wh += (watts - used) * (stop - cursor) / 60
            segments.append({"minutes": stop - cursor, "brightness": round(100 * used / watts) if rated else None})
            cursor = stop
        if cursor == end:
            break
        for i in hits[index]:
            value = actions[index]["brightness"]
            levels[i] = value / actions[index]["interval"]

    if conflicts:
        for segment in segments:
            segment["brightness"] = None
    kwh = round(saved_wh * 30 / 1000, 1) if rated and not conflicts else None
    return {
        **plan, "steps": actions, "segments": segments, "monthly_kwh": kwh,
        "monthly_cny": round(kwh * TARIFF_CNY_PER_KWH, 1) if kwh is not None else None,
        "effects": sorted({groups[i]["effect"] or "其他" for i in levels}),
        "roads": sorted({groups[i]["road"] for i in levels}) or ([plan["local_road"]] if plan.get("local_road") else []),
        "poles": len({pole for i in levels for pole in groups[i]["poles"]}),
        "lamps": sum(groups[i]["lamps"] for i in levels),
        "unmatched_effects": sorted(unmatched), "conflicts": conflicts,
    }, set(levels), latest


def plans_overview(data: Row) -> Row:
    groups: list[Row] = data.get("inventory") or []
    start, end = night_minute(data["sunset"]), night_minute(data["sunrise"])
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
    overlap: set[int] = set()
    readings: list[dict[int, tuple[int, int | None]]] = []
    road_plans: dict[str, list[Row]] = defaultdict(list)
    configured: set[str] = set()
    for plan in data.get("plans") or ():
        item, hit, latest = _simulated_plan(plan, steps[plan["plan_id"]], by_street, data, start, end)
        readings.append(latest)
        overlap.update(covered & hit)
        covered.update(hit)
        plans.append(item)
        item["overlap_roads"] = []
        requested = {s for step in steps[plan["plan_id"]] for s in step["streets"] or () if s in by_street}
        configured.update(requested)
        served = {groups[i]["street_id"] for i in hit}
        if plan.get("local_road"):
            served.update(requested)
        item["unmatched_roads"] = sorted(groups[by_street[s][0]]["road"] for s in requested - served)
        for street in served:
            road_plans[street].append(item)

    for item, latest in zip(plans, readings, strict=True):
        item["verification"] = _verify(groups, latest, overlap)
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
        online = [g for g in assets if g.get("online")]
        controllers = {c for g in assets for c in g.get("controllers", []) if c}
        live = {c for g in online for c in g.get("controllers", []) if c}
        eligible = bool(live) and street not in configured
        hours = (0.3 * (night_minute("00:00") - night_minute("22:00")) + 0.5 * (end - night_minute("00:00"))) / 60
        kwh = (round(sum(g["watts"] for g in online) / 1000 * hours * 30, 1)
               if eligible and all(g["rated"] for g in online) else None)
        gaps.append({
            "lamps": sum(g["lamps"] for g in assets), "controllers": len(controllers), "online": len(live),
            "online_lamps": sum(g["lamps"] for g in online), "eligible": eligible,
            "road": road, "poles": len({p for g in assets for p in g["poles"]}),
            "main_lamps": sum(g["lamps"] for g in assets if g["effect"] == "主道灯"),
            "aux_lamps": sum(g["lamps"] for g in aux), "kw": round(kw, 2) if all(g["rated"] for g in assets) else None,
            "monthly_kwh": kwh, "monthly_cny": round(kwh * TARIFF_CNY_PER_KWH, 1) if kwh is not None else None,
            "unmatched": street in configured,
        })
    gaps.sort(key=lambda r: (-(r["monthly_kwh"] or 0), -(r["kw"] or 0), r["road"]))
    return {
        "as_of": data.get("as_of"), "sunset": data["sunset"], "sunrise": data["sunrise"], "plans": plans, "gaps": gaps,
        "disabled": data["disabled"], "expired": data["expired"],
        "tariff": TARIFF_CNY_PER_KWH, "total_roads": len(by_street), "covered_roads": len(road_plans),
        "total_lamps": sum(g["lamps"] for g in groups), "covered_lamps": sum(groups[i]["lamps"] for i in covered),
        "potential_cny": round(sum(r["monthly_cny"] or 0 for r in gaps), 1),
        "potential_kwh": round(sum(r["monthly_kwh"] or 0 for r in gaps), 1),
    }

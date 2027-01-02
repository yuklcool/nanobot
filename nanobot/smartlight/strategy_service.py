"""Assemble the studio from Hezhou telemetry and reversible workbench plans."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from .errors import SmartLightError
from .lamp_power import power_expr
from .plan_governance import _renew_target, apply_steps, road_steps
from .plans import night_minute
from .strategy_engine import (
    Draft,
    Node,
    Row,
    StrategyRequest,
    Unit,
    clock,
    daily_curve,
    evaluate,
    minute,
    parse_intent,
)
from .strategy_sql import assets_sql, patrol_sql

if TYPE_CHECKING:
    from .hezhou_sql import HezhouSqlClient
    from .ops_ledger import SmartLightOpsLedger
    from .snapshot_cache import SnapshotCache


def _assets(raw: Row, configs: dict[str, Row], bindings: dict[str, Row]) -> list[Row]:
    lines: dict[str, Row] = {r["id"]: r for r in raw["circuits"]}
    boxes: dict[str, Row] = {r["cabinet"]: r for r in raw["circuits"]}
    ranks: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    arms: list[Row] = raw["arms"]
    for a in arms:
        group = ranks[a["road"], a["side"]]
        bind = bindings.get(a["id"], {})
        key = str(a["line"] or bind.get("rturoad_id") or "")
        line = lines.get(key, {})
        box = boxes.get(a["cabinet"], {})
        if line.get("cabinet") != a["cabinet"] or (not a["line"] and bind and (
            bind["pole_code"] != a["pole"] or bind["rtu_code"] != line.get("rtu")
            or bind["circuit_addr"] != line.get("addr")
        )):
            line = {}
        local = configs.get(key, {})
        valid = local and local["rtu_code"] == line.get("rtu") and local["circuit_addr"] == line.get("addr")
        a.update(rank=group.setdefault(a["pole"], len(group)+1), rtu=box.get("rtu"), box=box.get("box"), box_code=box.get("box_code"),
                 line=line.get("id"), addr=line.get("addr"),
                 amps=local["rated_a"] if valid else line.get("amps"),
                 locked=line.get("locked", True) or bool(valid and local["mode"] == "mute_empty"),
                 branch=f"{line['rtu']} 第{line['branch']}支路" if line.get("branch") else "")
    return arms


def _catalog(data: Row, saved: dict[str, Row], today: str) -> Row:
    roads: dict[str, Row] = {}
    for a in data["arms"]:
        r = roads.setdefault(a["road"], dict(road=a["road"], poles=set[str](), effects=set[str](), online=0,
                                              count=0, plans=[], unmatched=False))
        r["poles"].add(a["pole"])
        r["effects"].add(a["effect"])
        r["online"] += int(a["online"])
        r["count"] += 1
    for r in roads.values():
        r.update(poles=len(r["poles"]), effects=sorted(r["effects"]))
    for step in data["steps"]:
        for street in step.get("streets") or ():
            road = data["streets"].get(street)
            if road not in roads:
                continue
            r = roads[road]
            name = data["names"].get(step["plan_id"])
            if name and name not in r["plans"]:
                r["plans"].append(name)
            if any(data["effects"].get(e) not in r["effects"] for e in step["effects"] or ()):
                r["unmatched"] = True
    summaries: list[Row] = []
    for key, item in saved.items():
        spec = item["spec"]
        curve = daily_curve(item, today)
        active = spec["start"] <= today <= spec["end"] and bool(curve)
        for road in spec["roads"]:
            if active and road in roads:
                roads[road]["plans"].append(spec["name"])
        summaries.append(dict(id=key, active=active, name=spec["name"], roads=spec["roads"],
                              start=spec["start"], end=spec["end"], holiday=spec["holiday"],
                              curve=curve or item["curve"], close=clock(curve[0]["minute"]-2) if curve else item["close"],
                              open=clock(curve[-1]["minute"]+2) if curve else item["open"],
                              branches=len(item["branches"]), ratings=len(item["ratings"])))
    return dict(roads=list(roads.values()), solar=data["solar"], saved=summaries, today=today)


def _draft(req: StrategyRequest, data: Row, today: str, saved: dict[str, Row]) -> Row:
    if req.plan_id in saved:
        return dict(spec=saved[req.plan_id]["spec"], notes=[])
    arms: list[Row] = data["arms"]
    roads = list(req.roads)
    notes: list[str] = []
    name = data["names"].get(req.plan_id, "")
    steps: list[Row] = [s for s in data["steps"] if req.plan_id and s["plan_id"] == req.plan_id]
    if req.plan_id and not steps:
        raise SmartLightError("原方案已变化，请刷新现行控灯方案。")
    if steps:
        roads = sorted({data["streets"][k] for s in steps for k in s["streets"] or () if k in data["streets"]})
    if req.cabinet or req.pole:
        roads = sorted({a["road"] for a in arms if (a["pole"] == req.pole if req.pole else
                        req.cabinet in (a["cabinet"], a["rtu"], a["box"], a.get("box_code")))})
    text = req.intent
    found: list[str] = []
    remaining = text
    for road in sorted(set(data["streets"].values()), key=len, reverse=True):
        if road and road in remaining:
            found.append(road)
            remaining = remaining.replace(road, "")
    if found:
        roads = found
    selected = [a for a in arms if a["road"] in roads]
    if not selected:
        raise SmartLightError("请选择台账中的道路或输入完整道路名。")
    effects = {a["effect"] for a in selected if a.get("effect")}
    sides = {a["side"] for a in selected if a.get("side")}
    flags = next((x for x in data["flags"] if x["id"] == req.plan_id), Row())
    nodes: list[Node] = []
    if steps:
        grouped: dict[tuple[str, str, int], list[Unit]] = defaultdict(list)
        for step in sorted(steps, key=lambda x: night_minute(x["clock"])):
            if step.get("pole_group"):
                raise SmartLightError("原方案限定了灯杆分组，请先核对分组范围。")
            kind = {1: "sunset", 2: "sunrise"}.get(step["strat_time_type"], "fixed")
            mode = {1: "odd", 2: "third", 3: "off"}.get(step["on_off_model"], "all")
            for side in step["sides"] or [""]:
                for effect in step["effects"] or [""]:
                    u = Unit.model_validate(dict(side=data["sides"].get(side, side), effect=data["effects"].get(effect, effect),
                        mode=mode, pct=int(step["dimming_pct"]) if step["power_model"] and mode != "off" else 100,
                        roads=[data["streets"][k] for k in step["streets"] or () if k in data["streets"]],
                        numbers=step.get("numbers") or []))
                    grouped[kind, step["clock"], step["start_adjust_min"]].append(u)
        nodes = [Node.model_validate(dict(kind=k, clock=c, offset=o, units=us)) for (k, c, o), us in grouped.items()]
        if nodes and any(u.mode != "off" for u in nodes[-1].units):
            nodes.append(Node(kind="sunrise", units=[Unit(mode="off")]))
            notes.append("原方案末段未关灯，测算草案已补日出关灯，请核对接触器时间")
    else:
        nodes = parse_intent(remaining, list(data["effects"].values()))
    relay = "接触器" in text or (not steps and not any(a["online"] for a in selected))
    if relay:
        notes.append("接触器只支持整路开关。请核对半夜分闸范围，未指定的支路保持原状态。")
        if not re.search("分闸|合闸", text):
            nodes = parse_intent("日落合闸 00:00分闸", [])
    for node in nodes:
        for unit in node.units:
            if unit.side and sides and unit.side not in sides:
                if len(sides) == 1:
                    if any(other.side in sides or not other.side for other in node.units):
                        notes.append(f"{unit.side}未匹配，保留已有动作，请删除多余规则")
                    else:
                        only_side = next(iter(sides))
                        notes.append(f"{unit.side}未匹配，已改为{only_side}，请复核")
                        unit.side = only_side
                else:
                    notes.append(f"所选道路仅有{'、'.join(sorted(sides))}灯具，未找到{unit.side}，请核对路侧")
            if unit.effect and effects and unit.effect not in effects:
                if len(effects) == 1:
                    if any(other.effect in effects or not other.effect for other in node.units):
                        notes.append(f"{unit.effect}未匹配，保留已有动作，请删除多余规则")
                    else:
                        only_eff = next(iter(effects))
                        notes.append(f"{unit.effect}未匹配，已改为{only_eff}，请复核")
                        unit.effect = only_eff
                else:
                    notes.append(f"所选道路仅有{'、'.join(sorted(effects))}，未找到{unit.effect}，请核对灯具用途")
        node.units = [u for i, u in enumerate(node.units) if u not in node.units[:i]]
    holiday = bool(re.search("临时|迎检|节假|假期", text))
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", text)
    cycle = flags.get("cycle")
    spec = Draft.model_validate(dict(roads=roads, name=name or roads[0]+("等" if len(roads)>1 else "")+
                                     ("临时迎检" if holiday else "分时节能"), channel="relay" if relay else "lamp",
                                     holiday=holiday, start=dates[0] if dates else today,
                                     end=dates[-1] if dates else today if holiday else _renew_target(today),
                                     nodes=nodes, protect=flags.get("protect", 1) == 1 and "取消保护" not in text,
                                     stagger=flags.get("stagger", int("梅花" in text)) == 1,
                                     cycle=cycle if cycle in (1, 3, 7) else 3, pole=req.pole, cabinet=req.cabinet))
    return dict(spec=spec.model_dump(mode="json"), notes=list(dict.fromkeys(notes)))


def _clean_ts(val: object) -> str | None:
    if not val:
        return None
    text = str(val).strip()
    return text.split(".")[0] if text else None


async def _verify(sql: HezhouSqlClient, spec: Draft, preview: Row, solar: Row, now: datetime) -> list[Row]:
    day = now.date()
    start = datetime.fromisoformat(f"{day-timedelta(days=1)} {solar['yesterday']['sunset']}")
    end = min(now, datetime.fromisoformat(f"{day} {solar['today']['sunrise']}"))
    arms: list[Row] = preview["arms"]
    query = patrol_sql([a["id"] for a in arms], start, end)
    raw = await sql.query_one(query, request_id="studio-verify")
    samples = {r["id"]: r for r in cast(list[Row], raw["samples"] or [])}
    cmds = {r["imei"]: r for r in cast(list[Row], raw["cmds"] or [])}
    times = [minute(n, dict(solar["yesterday"], sunrise=solar["today"]["sunrise"])) for n in spec.nodes]
    results: list[Row] = []
    for a in arms:
        sample = samples.get(a["id"], {})
        cmd = cmds.get(a["controller"], {})
        stamp = _clean_ts(sample.get("stamp"))
        skipped = all(v is None for v in a["values"])
        index = max((i for i, t in enumerate(times) if stamp and t <= night_minute(stamp[11:16])), default=-1)
        target = a["values"][index] if index >= 0 else None
        watts = sample.get("watts")
        pct = 0 if sample.get("switched") == 0 and watts == 0 else sample.get("pct")
        if target is None or watts is None:
            state = "待核实"
        elif target == 0:
            state = "相符" if watts == 0 and pct in (None, 0) else "有差异"
        elif watts == 0:
            state = "有差异"
        elif pct is None:
            state = "待核实"
        else:
            state = "相符" if target == pct else "有差异"
        results.append(dict(pole=a["pole"], side=a["side"], effect=a["effect"], controller=a["controller"],
                            stamp=stamp, target=target, pct=pct, watts=watts, state=state, skipped=skipped,
                            sent=_clean_ts(cmd.get("sent")), received=_clean_ts(cmd.get("received"))))
    return results


async def strategy(req: StrategyRequest, now: datetime, ledger: SmartLightOpsLedger, sql: HezhouSqlClient,
                   snapshots: SnapshotCache, plan_data: Callable[[list[str]], Awaitable[Row]]) -> Row:
    today = now.date().isoformat()
    if req.action == "restore":
        saved = ledger.lighting_plans()
        if req.plan_id not in saved:
            raise SmartLightError("该方案已撤销，请刷新。")
        ledger.save_lighting(req.plan_id, None)
        return dict(restored=True)

    async def load() -> Row:
        raw = await sql.query_one(assets_sql(now, power_expr("a", ledger.lamp_power_configs())),
                                           request_id="studio-hardware")
        arms = _assets(raw, *ledger.circuit_records())
        overrides, local = ledger.plan_records()
        data = await plan_data([k for k, v in overrides.items() if v["renewed_end_date"]])
        streets = {g["street_id"]: g["road"] for g in data["inventory"]}
        names = {p["plan_id"]: p["name"] for p in data["plans"] or ()}
        steps = [item for s in data["steps"] or () for item in apply_steps([s], overrides.get(s["plan_id"], {}))]
        for key, name in streets.items():
            if name in local and local[name]["end_date"] >= today:
                names["road:"+name] = local[name]["plan_name"]
                steps.extend(dict(s, streets=[key], plan_id="road:"+name)
                             for s in road_steps(local[name], data["sunset"], data["sunrise"]))
        days = {r["day"]: dict(sunrise=r["sunrise"].zfill(5), sunset=r["sunset"].zfill(5)) for r in raw["solar"]}
        dates = dict(today=today, winter=today[:4]+"-12-22", summer=today[:4]+"-06-21",
                     yesterday=(now.date()-timedelta(days=1)).isoformat())
        if not all(day in days for day in dates.values()):
            raise SmartLightError("日出日落时间不完整，请先核对。")
        return dict(arms=arms, solar={k: days[d] for k, d in dates.items()}, flags=raw["flags"] or [],
                    streets=streets, names=names, steps=steps, effects=data["effects"], sides=data["sides"])

    data: Row = await snapshots.read("strategy", {"day": today}, load)
    saved = ledger.lighting_plans()
    if req.action == "draft":
        return _draft(req, data, today, saved)
    catalog = _catalog(data, saved, today)
    if req.action == "catalog":
        return catalog
    spec = req.spec
    if not spec:
        raise SmartLightError("请先生成方案草案。")
    solar = data["solar"]
    preview = evaluate(spec, data["arms"], solar[req.season if req.action == "preview" else "today"])
    conflicts = {name for r in catalog["roads"] if r["road"] in spec.roads for name in r["plans"]}
    conflicts.update(r["name"] for r in catalog["saved"] if set(spec.roads).intersection(r["roads"])
                     and r["start"] <= spec.end.isoformat() and r["end"] >= spec.start.isoformat())
    preview["conflicts"] = sorted(conflicts)
    if req.action == "preview":
        return preview
    key = uuid4().hex
    payload: Row = dict(spec=spec.model_dump(mode="json"), time=now.isoformat())
    if req.action in ("verify", "resend"):
        rows = await _verify(sql, spec, preview, solar, now)
        if req.action == "verify":
            return dict(rows=rows)
        targets = [r for r in rows if r["state"] == "有差异" and r["controller"]]
        if preview["errors"] or not targets or spec.channel != "lamp":
            raise SmartLightError("没有需要补发的灯具亮度差异。")
        payload["targets"] = targets
        ledger.save_lighting(key, payload, receipt=True)
        return dict(receipt=key[:8], count=len(targets))
    if preview["errors"]:
        raise SmartLightError("；".join(preview["errors"][:3]))
    if not req.confirmed:
        raise SmartLightError("请确认工作台预演范围。")
    if req.action == "simulate":
        tick = night_minute(now.strftime("%H:%M"))
        delay = {"next": min((p["minute"] - tick) % 1440 or 1440 for p in preview["curve"]),
                 "hour": 60, "sunrise": (night_minute(solar["today"]["sunrise"]) - tick) % 1440 or 1440}
        until = now + timedelta(minutes=delay[req.recovery])
        payload.update(recovery=req.recovery, until=until.isoformat(), curve=preview["curve"])
        ledger.save_lighting(key, payload, receipt=True)
        return dict(receipt=key[:8], until=until.strftime("%m-%d %H:%M"), count=len(preview["arms"])-preview["skipped"])
    if spec.end < now.date():
        raise SmartLightError("结束日期已经过去，请调整。")
    if any(n.kind != "fixed" for n in spec.nodes):
        days: list[Row] = []
        while True:
            offset = len(days)
            offset_sql = f" OFFSET {offset}" if offset else ""
            chunk = await sql.query(f"""SELECT sunrise_set_date::text AS day,sunrise_time sunrise,sunset_time sunset
            FROM sl.b_sunrise_set WHERE sunrise_set_date BETWEEN DATE '{spec.start}' AND DATE '{spec.end}'
            ORDER BY sunrise_set_date LIMIT 500{offset_sql}""", request_id="studio-calendar")
            days.extend(chunk)
            if len(chunk) < 500:
                break
        payload["calendar"] = {r["day"]: dict(sunrise=r["sunrise"], sunset=r["sunset"]) for r in days}
        if len(payload["calendar"]) != (spec.end - spec.start).days + 1:
            raise SmartLightError("生效期内的日出日落时间不完整，请缩短日期范围。")
    payload.update(curve=preview["curve"], close=preview["close"], open=preview["open"],
                   branches=preview["targets"] if spec.sync_relay or spec.channel == "relay" else [],
                   ratings=preview["ratings"] if spec.sync_rating else [])
    calendar: dict[str, Row] = payload.get("calendar", {})
    for sun in {(s["sunset"], s["sunrise"]) for s in calendar.values()}:
        ticks = [minute(n, dict(sunset=sun[0], sunrise=sun[1])) for n in spec.nodes]
        if ticks != sorted(set(ticks)):
            raise SmartLightError("生效期内的日出日落时间与固定时段冲突，请调整时段。")
    ledger.save_lighting(key, payload)
    return dict(saved=True, id=key)

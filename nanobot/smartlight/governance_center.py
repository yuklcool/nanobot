"""Local workbench configuration domains. Never dispatch device commands."""
from __future__ import annotations

import asyncio
from copy import copy
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nanobot.smartlight.alarm_evidence import circuit_location
from nanobot.smartlight.alarm_triage import OFFLINE_RULE, RULES
from nanobot.smartlight.circuit_governance import CircuitGovernance
from nanobot.smartlight.coord_governance import CoordinateGovernance
from nanobot.smartlight.errors import SmartLightConflictError, SmartLightUnavailableError
from nanobot.smartlight.ops_ledger import CONFIG_TABLES, ConfigRows, SmartLightOpsLedger
from nanobot.smartlight.plan_governance import END, PlanAction, PlanGovernance
from nanobot.smartlight.xlsx_export import Sheet, encode_workbook

Row = dict[str, Any]
BJ = timezone(timedelta(hours=8))
NAMES = {"alarms": "告警误报筛选规则", "coords": "灯杆坐标补录", "circuits": "空回路屏蔽与额定电流调整",
         "bindings": "单灯供电回路补绑", "plans": "方案续期、冲突与未配方案道路", "power": "单灯额定瓦数校准"}
RULE_NAMES = {
    "early_shutoff": "配电箱提前拉闸校时", "sunrise_daylit": "清晨异常亮灯延时", "orphan_ledger": "未绑灯杆的单控台账清理",
    OFFLINE_RULE: "长期离线单独跟进", "contactor_timing": "配电箱与单灯关灯时间缓冲",
    "under05": "单灯调光欠流", "rating": "配电箱回路欠流", "timing": "开关灯前后短时欠流",
    "lit_stale": "灯已恢复亮灯，旧告警未关闭", "overcurrent_mismatch": "实际用电稳定，但超过台账额定值", "empty_circuit": "空回路或接线对应异常",
}


class GovernanceAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["apply_all_recommended", "restore_all"]
    domain: Literal["alarms", "coords", "circuits", "bindings", "plans", "power"] | None = None
    alone_lamp_id: str | None = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_arm(self) -> GovernanceAction:
        if self.alone_lamp_id is not None and (self.domain != "power" or not self.alone_lamp_id.strip()):
            raise ValueError("请选择待校准灯臂。")
        return self


def _recent(saved: ConfigRows) -> list[Row]:
    changes: list[Row] = []
    for key, tables in CONFIG_TABLES.items():
        for table in tables:
            for row in saved[table]:
                if key == "alarms":
                    stamp = datetime.fromisoformat(row["calibrated_at"]).replace(tzinfo=timezone.utc)
                    label = RULE_NAMES[row["rule_key"]]
                else:
                    stamp = datetime.fromisoformat(row["updated_at"])
                    if key == "coords":
                        label = row["pole_code"] + (" 人工选点" if row["source"] == "map_picked" else " 推算补录")
                    elif key == "power":
                        label = f"{row['pole_code']} {row['effect']} 参考 {row['calibrated_w']:g}W"
                    elif key == "plans":
                        label = row["plan_name"]
                    else:
                        addr = str(row["circuit_addr"])
                        loc = circuit_location(addr) if "-" in addr else addr
                        label = f"{row.get('pole_code', row['rtu_code'])} {loc}"
                changes.append(dict(title=NAMES[key], label=label, time=stamp.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S")))
    return sorted(changes, key=lambda r: r["time"], reverse=True)[:12]


def _auto(c: Row) -> bool:
    # A nameplate-only approximation must be reviewed by an operator.
    return bool(c["mode"] and not c.get("saved") and c["peak_a"] is not None)


def _plan_actions(city: Row) -> tuple[list[Row], list[Row], list[Row]]:
    plans = city["plans"]
    renew = [p for p in plans if p["expiring"] and not p.get("local_road") and p["end_date"] < END]
    conflicts = [p for p in plans if p["conflicts"] and p.get("resolution_preview")]
    gaps = [g for g in city["gaps"] if g["eligible"] and city["as_of"][:10] <= END]
    return renew, conflicts, gaps


def _review_line(c: Row) -> bool:
    return bool(c["saved"] or c["mode"] or c["loaded_missing"] or (c["lamp_count"] and not c["rated_a"]))


def summarize(data: Row, saved: ConfigRows) -> Row:
    alarms, positions, lines, city = (data[k] for k in ("alarms", "coords", "circuits", "plans"))
    coords, lamps = positions["summary"], lines["summary"]
    rules = alarms.get("plan_rules", [])
    enabled = sum(bool(r["calibrated"]) for r in rules)
    funnel = alarms["funnel"]
    noise = funnel.get("plan_total", 0)
    remaining = noise - funnel.get("plan_calibrated", 0)
    faults = funnel.get("active_clusters", 0) + funnel.get("isolated_faults", 0)
    circuits = [c for b in lines["boxes"] for c in b["circuits"] if _review_line(c)]
    empty = sum(_auto(c) and c["mode"] == "mute_empty" for c in circuits)
    tune = sum(_auto(c) and c["mode"] == "tune_rating" for c in circuits)
    checks = city["plan_checks"]
    renew, conflicts, gaps = _plan_actions(city)
    resolved = sum(bool(p.get("resolution")) for p in city["plans"])
    clashes = sum(bool(p["conflicts"]) for p in city["plans"])
    plan_done = checks["configured"] + checks["renewed"] + resolved
    domains: list[Row] = []

    def add(key: str, original: int, auto: int, done: int, note: str) -> None:
        domains.append(dict(domain=key, title=NAMES[key], original=original, automatic=auto, applied=done,
                            manual=original-auto-done, saved=sum(len(saved[t]) for t in CONFIG_TABLES[key]), note=note))

    optional = int("maintenance_enabled" in funnel)
    moved = int(bool(funnel.get("maintenance_enabled")))
    add("alarms", len(rules)+optional, len(rules)-enabled, enabled+moved,
        f"误报 {noise} 条，待处理 {remaining} 条。真故障 {faults} 项。长期离线单独跟进需手动开启，"
        f"符合 {funnel.get('maintenance_eligible', 0)} 条，已转 {funnel.get('maintenance_count', 0)} 条")
    add("coords", coords["original"], coords["suggested"], coords["filled"], f"待地图选点 {coords['manual']} 杆")
    add("circuits", len(circuits), empty+tune, sum(bool(c["applied"]) for c in circuits),
        f"可屏蔽 {empty} 条，可调整额定电流 {tune} 条。未绑定灯杆但有负载 {lamps['loaded_missing']} 条，禁止清零")
    add("bindings", lamps["original"], lamps["automatic"], lamps["original"]-lamps["unbound"],
        f"有 {lamps['manual']} 盏灯需手动指定有负载的回路")
    add("plans", plan_done + len(renew) + clashes + len(city["gaps"]), len(renew)+len(conflicts)+len(gaps),
        plan_done, f"待续期 {len(renew)} 套，冲突 {clashes} 套，未配方案道路 {len(city['gaps'])} 条，可新配 {len(gaps)} 条"
        + (f"；另有已过期可续期 {len(city['expired_plans'])} 套" if city.get("expired_plans") else ""))
    power = data["power"]
    applied = sum(p["applied"] for p in power)
    add("power", len(power), len(power)-applied, applied, "按同一灯臂的三次稳定读数折算，校准仅影响工作台参考值和节电估算")
    health = data["health"]
    noise_rules = [
        {"规则": RULE_NAMES[r["rule_key"]], "当前活跃": r["active"], "周期记录": r["periodic"],
         "已启用": "是" if r["calibrated"] else "否"} for r in rules
    ]
    as_of_day = str(city.get("as_of") or "")[:10]
    native_expired = checks.get("expired", 0) + sum(
        bool(p.get("renewed") and (p.get("original_end") or "") < as_of_day) for p in city["plans"]
    )
    plan_cmp = (
        ("已到期方案", native_expired, checks.get("expired", 0))
        if not checks["native_expiring"] and not checks["expiring"] and native_expired > 0
        else ("即将到期方案", checks["native_expiring"], checks["expiring"])
    )
    return dict(domains=domains, noise_rules=noise_rules, power=power, recent=_recent(saved), pending_noise=remaining, actionable_faults=faults,
                totals={k: sum(d[k] for d in domains) for k in ("original", "automatic", "applied", "manual", "saved")},
                comparisons=[
                    dict(title=title, before=before, after=after) for title, before, after in (
                        ("待处理误报", noise, remaining), ("待定位灯杆", coords["original"], coords["remaining"]),
                        ("未绑灯具", lamps["original"], lamps["unbound"]),
                        plan_cmp,
                        ("同刻冲突", clashes+resolved, clashes), ("未配方案道路", checks["native_gaps"], checks["gaps"]),
                        ("健康分", health.get("original_score", health.get("score")), health.get("score")),
                    )
                ])


class GovernanceCenter(CoordinateGovernance, CircuitGovernance, PlanGovernance):
    _supports_alarm_rules = False

    async def _power_candidates(self, *, refresh: bool = False) -> list[Row]:
        return []

    async def _governance_checks(self) -> tuple[Row, Row]:
        raise SmartLightUnavailableError("当前数据源未提供完整的台账治理信息。")

    async def _governance_snapshot(self) -> Row:
        before = self._ledger.config_snapshot()
        coords, circuits, plans, (alarms, health), candidates = await asyncio.gather(
            self.get_canvas_coords_preview(), self.get_canvas_circuits_preview(),
            self.get_canvas_plans_overview(), self._governance_checks(), self._power_candidates(),
        )
        if before != self._ledger.config_snapshot():
            raise SmartLightConflictError("配置已更新，请刷新治理清单。")
        power = {r["alone_lamp_id"]: dict(r, applied=False) for r in candidates}
        for saved in before["local_lamp_power_configs"]:
            key = saved["alone_lamp_id"]
            power[key] = {**power.get(key, {}), **saved, "applied": True}
        data = dict(power=sorted(power.values(), key=lambda r: (r["pole_code"], r["effect"])), coords=coords, circuits=circuits, plans=plans, alarms=alarms, health=health)
        return dict(data, overview=summarize(data, before))

    async def get_canvas_governance_overview(self) -> Row:
        return (await self._governance_snapshot())["overview"]

    async def export_governance(self) -> Row:
        return await asyncio.to_thread(_workbook, await self._governance_snapshot())

    async def act_canvas_governance(self, req: GovernanceAction) -> Row:
        domains = [req.domain] if req.domain else list(CONFIG_TABLES)
        before = self._ledger.config_snapshot()
        if req.action == "restore_all":
            after = {**before, **{table: [] for k in domains for table in CONFIG_TABLES[k]}}
            if req.alone_lamp_id:
                after["local_lamp_power_configs"] = [
                    r for r in before["local_lamp_power_configs"] if r["alone_lamp_id"] != req.alone_lamp_id
                ]
        else:
            power = await self._power_candidates(refresh=True) if "power" in domains else []
            if req.alone_lamp_id:
                power = [r for r in power if r["alone_lamp_id"] == req.alone_lamp_id]
                if not power:
                    raise SmartLightConflictError("当前监测读数不够稳定，暂不能校准，请刷新后复核。")
            staged = copy(self)
            staged._ledger = SmartLightOpsLedger()
            try:
                staged._ledger.commit_configs(staged._ledger.config_snapshot(), before)
                staged._ledger.save_lamp_power(power)
                await staged._apply_recommended(domains)
                after = staged._ledger.config_snapshot()
            finally:
                staged._ledger.close()
        self._ledger.commit_configs(before, after)
        if before != after:
            self._circuits_changed()
        return {"changed": before != after}

    async def _apply_recommended(self, domains: list[str]) -> None:
        if "alarms" in domains and self._supports_alarm_rules:
            self._ledger.set_alarm_calibrations(RULES, restore=False)
        if "coords" in domains:
            rows = (await self.get_canvas_coords_preview())["items"]
            self._ledger.save_pole_coordinates([
                (r["pole_code"], r["suggested_lng"], r["suggested_lat"], "interpolated", r["basis"])
                for r in rows if not r["current_source"] and r["suggested_lng"] is not None
            ], [])
        if "plans" in domains:
            renew, conflicts, gaps = _plan_actions(await self.get_canvas_plans_overview())
            if renew:
                await self.act_canvas_plans(PlanAction(action="renew", scope="all_expiring"))
            for p in conflicts:
                await self.act_canvas_plans(PlanAction(action="resolve_conflict", plan_id=p["plan_id"]))
            if gaps:
                await self.act_canvas_plans(PlanAction(action="configure_road_plan", scope="all_online_gaps"))
        if "bindings" in domains or "circuits" in domains:
            configs: list[Row] = []
            bindings: list[Row] = []
            for box in await self._circuit_state(refresh=True):
                lines = {c["rturoad_id"]: c for c in box["circuits"]}
                if "circuits" in domains:
                    configs.extend(dict(c, warn_enabled=c["mode"] != "mute_empty" and bool(c["warn_enabled"]))
                                   for c in lines.values() if _auto(c))
                if "bindings" in domains:
                    for h in box["lamps"]:
                        dest = lines.get(h.get("suggested_id"))
                        if not h["rturoad_id"] and dest and dest["target"]:
                            bindings.append(dict(h, rturoad_id=dest["rturoad_id"], addr=dest["addr"]))
            self._ledger.save_circuit_records(configs=configs, bindings=bindings, remove_configs=[], remove_bindings=[])


def _workbook(data: Row) -> Row:
    overview = data["overview"]
    summary = [[d[k] for k in ("title", "original", "automatic", "applied", "manual", "note")] for d in overview["domains"]]
    summary.append(["指标", "原系统台账", "工作台", "", "", datetime.now(BJ).strftime("北京时间 %Y-%m-%d %H:%M")])
    summary.extend([c["title"], c["before"], c["after"], "", "", ""] for c in overview["comparisons"])
    summary.append(["说明", "", "", "", "", "按配置动作计数。仅工作台生效，现场变更前须核对设备及安全保护。"])
    alarms = data["alarms"]
    rules = {r["rule_key"]: r for r in alarms.get("plan_rules", [])}
    alarm_rows: list[list[Any]] = []
    funnel = alarms["funnel"]
    if "maintenance_enabled" in funnel:
        alarm_rows.append([RULE_NAMES[OFFLINE_RULE], "已开启" if funnel["maintenance_enabled"] else "可选，未开启",
                           "长期离线单独跟进", "", "", f"符合 {funnel['maintenance_eligible']} 条，已转 {funnel['maintenance_count']} 条"])
    for key, rule in rules.items():
        status = "已启用" if rule["calibrated"] else "建议启用"
        alarm_rows.append([RULE_NAMES[key], status, "规则汇总", "", "",
                           f"当前仍在报警 {rule['active']} 条，夜间反复出现 {rule['periodic']} 条，已通过配置过滤 {rule['circuit_resolved']} 条"])
    for item in alarms["clusters"]:
        key = item.get("rule_key")
        if key in rules:
            done = item.get("resolved", item["circuit_resolved"] or rules[key]["calibrated"])
            alarm_rows.append([RULE_NAMES[key], "已处理" if done else "待处理", "夜间反复出现" if item["periodic"] else "当前仍在报警",
                               item["road"], item["title"], item["evidence"]])

    def coord(value: float | None) -> str:
        return "" if value is None else f"{value:.6f}"

    positions: list[list[Any]] = []
    for p in data["coords"]["items"]:
        status = {"map_picked": "已人工选点", "interpolated": "已推算补录"}.get(
            p["current_source"], "可推算" if p["suggested_lng"] is not None else "待选点")
        positions.append([p["road"], p["pole_code"], p["cabinet_code"], status,
                          coord(p["suggested_lng"]), coord(p["suggested_lat"]), coord(p["lng"]), coord(p["lat"]), p["basis"]])
    circuits: list[list[Any]] = []
    bindings: list[list[Any]] = []
    for box in data["circuits"]["boxes"]:
        addresses = {
            c["rturoad_id"]: f"{c['addr']}（{circuit_location(c['addr'])}）" if "-" in str(c["addr"]) else c["addr"]
            for c in box["circuits"]
        }
        for c in box["circuits"]:
            if not _review_line(c):
                continue
            status = ("已生效" if c["applied"] else "已暂停" if c["saved"] else "推荐" if _auto(c) else "需核实")
            mode = {"mute_empty": "清零并关闭电流告警", "tune_rating": "调整额定电流"}.get(c["mode"], "现场复核")
            addr_label = addresses.get(c["rturoad_id"], c["addr"])
            circuits.append([box["rtu_code"], box["name"], addr_label, status, mode, c["pole_count"], c["lamp_count"],
                             c["peak_a"], c["warn_enabled"], c["rated_a"], c["recommended_a"], c["dimmed_a"], c["basis"]])
        for h in box["lamps"]:
            target = h["rturoad_id"] or h.get("suggested_id")
            status = "已补绑" if h["rturoad_id"] else "推荐" if target else "待指定"
            bindings.append([box["rtu_code"], box["name"], h["road"], h["pole_code"], h.get("arm_no"), h.get("lamp_code"),
                             status, addresses.get(target), h["basis"]])
    city = data["plans"]
    plans: list[list[Any]] = []
    renew, _, gaps = _plan_actions(city)
    for p in city["plans"]:
        actions: list[str] = []
        if p.get("renewed"):
            actions.append("已续期")
        if p in renew:
            actions.append("建议续期")
        if p.get("local_road"):
            actions.append("已新配")
        if p.get("resolution"):
            actions.append("已处理冲突")
        if p["conflicts"]:
            actions.append("建议合并" if p.get("resolution_preview") else "冲突待复核")
        if p.get("modified") and not actions:
            actions.append("已编辑")
        detail = "\n".join(f"{s['relative'] or s['time']} {s['action']} {'、'.join(s['effects'])}" for s in p["steps"])
        plans.append([p["name"], "、".join(p["roads"]), "、".join(actions) or "在用",
                      None if p.get("local_road") else p.get("original_end", p["end_date"]), END if p in renew else p["end_date"],
                      detail, p.get("resolution") or p.get("resolution_preview"), p.get("sync_dimming_rating")])
    renew_target = city.get("plan_checks", {}).get("renew_target") or END
    for ep in city.get("expired_plans") or ():
        days = ep.get("days_expired")
        note = f"原系统已于 {ep['end_date']} 到期（已过期 {days} 天）" if days is not None else f"原系统已于 {ep['end_date']} 到期"
        plans.append([
            ep["name"], "、".join(ep.get("roads") or ()), "已过期，建议续期" if ep.get("recent") else "已过期，待核实续期",
            ep.get("end_date") or "", renew_target, "续期后恢复原方案各时段与动作", note, True,
        ])
    for g in city["gaps"]:
        eligible = g in gaps
        plans.append(["待新配", g["road"], "建议配置" if eligible else "需核实", "", END if eligible else "",
                      "日落 100%，22:00 调光 70%，00:00 调光 50%，日出关灯" if eligible else "核对通信或采用支路时控",
                      f"在线单控 {g['online']} / {g['controllers']}", eligible])
    power = [[r["pole_code"], r["effect"], r["catalog_w"], r["calibrated_w"],
              "已生效" if r["applied"] else "建议校准", r["basis"], str(r.get("updated_at", ""))[:19].replace("T", " ")]
             for r in data["power"]]
    sheets: list[Sheet] = [
        ("治理总览", ["配置类别", "原系统问题", "可自动配置", "已生效", "需人工", "依据与说明"], summary),
        ("告警误报筛选规则", ["规则", "状态", "记录类型", "道路", "告警对象", "处理依据与参数"], alarm_rows),
        ("灯杆坐标补录", ["道路", "杆号", "关联箱号", "状态", "建议经度", "建议纬度", "工作台经度", "工作台纬度", "依据（国测局坐标）"], positions),
        ("空回路屏蔽与额定电流调整", ["终端编号", "配电箱", "回路", "状态", "处理", "杆数", "灯数", "峰值(A)", "原开告警",
                            "原额定(A)", "调整后额定电流(A)", "调光基准(A)", "依据"], circuits),
        ("单灯供电回路补绑", ["终端编号", "配电箱", "道路", "杆号", "输出序号", "灯具编号", "状态", "目标回路", "依据"], bindings),
        ("控灯方案续期与新配策略", ["方案", "道路", "处理", "原到期日", "目标到期日", "时段与动作", "依据与冲突处理", "联动调光基准"], plans),
        ("单灯额定瓦数校准", ["杆号", "灯臂", "台账(W)", "参考(W)", "状态", "稳定运行时的监测记录", "校准时间"], power),
    ]
    return encode_workbook("智慧照明配置治理与参数调整清单.xlsx", sheets)

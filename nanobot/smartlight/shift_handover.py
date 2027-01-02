"""Compose the operator handover from the same snapshot used by the lighting console."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from nanobot.smartlight.diagnosis_client import DIAGNOSIS_NODE_BY_KEY
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.xlsx_export import encode_workbook


def export_shift_handover(
    *,
    day: str,
    briefing: dict[str, Any],
    repair_columns: Sequence[str],
    repairs: Sequence[Mapping[str, Any]],
    readings: list[dict[str, Any]] | None,
    ledger: SmartLightOpsLedger,
    city: str = "",
) -> dict[str, Any]:
    clock, scale, kpis = briefing["clock"], briefing["scale"], briefing["kpis"]
    rehearsal = not briefing["live_control"]
    mode = "预演" if rehearsal else "实控"
    disabled = scale.get("rtus_disabled")
    active = scale["rtus_total"] - (disabled or 0)
    online = scale["rtus_online"]
    board = ledger.work_orders()
    counts = board["counts"]
    overview: list[list[Any]] = [
        ["交接日期", day],
        ["今日日出日落时间", f"日出 {clock['sunrise']}，日落 {clock['sunset']}"],
        ["亮灯考核日期", kpis.get("report_date") or "暂无"],
        ["设施规模", "，".join(
            f"{scale[key]} {unit}" for key, unit in (
                ("roads", "条道路"), ("cabinets", "个配电箱"), ("rtus_total", "台终端"),
                ("poles", "根灯杆"), ("lamps", "盏灯"),
            ) if scale.get(key) is not None
        )],
        ["亮灯率（%）", kpis.get("open_rate_pct")],
        ["单灯在线考核日期", kpis.get("online_report_date") or "暂无"],
        ["单灯在线率（%）", kpis.get("online_rate_pct")],
        ["在用配电箱在线率（%）" if disabled is not None else "终端在线率（%）", round(online * 100 / active, 1) if active else None],
        ["配电箱（台）", f"在线 {online}，离线 {scale['rtus_offline']}"
         + (f"，停用 {disabled}" if disabled is not None else "")],
        ["告警待办（项）", len(repairs)],
        ["抢修工单待办（张）", counts["pending"] + counts["in_progress"]],
        ["待派单 / 抢修中（张）", f"{counts['pending']} / {counts['in_progress']}"],
        ["台账范围", f"{mode}模式，控灯与告警处理各取最近 10 条，按更新时间倒序排列"],
    ]
    active_plans, expiring = scale.get("active_plans"), scale.get("expiring_plans")
    today, expired = scale.get("expiring_today"), scale.get("expired_plans")
    plans: list[str] = []
    if active_plans is not None:
        plans.append(f"有效 {active_plans}")
    if expiring is not None:
        plans.append(f"7日内到期 {expiring}" + (f"（含今日到期 {today}）" if (today or 0) > 0 else ""))
    elif (today or 0) > 0:
        plans.append(f"今日到期 {today}")
    if (expired or 0) > 0:
        plans.append(f"已过期 {expired}（请及时续期）")
    if plans:
        overview.append(["节能方案（套）", "，".join(plans)])
    if funnel := kpis.get("alarm_funnel"):
        overview.extend([
            ["合并重复告警后（条）", funnel["raw_total"]],
            ["已退出实时 / 停用箱排除 / 离线未满 72 小时（条）",
             f"{funnel['self_recovered']} / {funnel['disabled_excluded']} / {funnel['recent_offline']}"],
            ["离线满72小时（条，按首次告警时间）", funnel["chronic_comm_offline"]],
            ["当前已归档（条）", funnel["archived_active"]],
            ["并入箱体待办的单灯告警（条）", funnel["clustered_lamp_alarms"]],
            *(
                [["配置与阈值降噪（条）", funnel["plan_total"]]]
                if funnel.get("plan_total") is not None
                else []
            ),
            *(
                [["已转通信维保专账（条）", funnel["maintenance_count"]]]
                if funnel.get("maintenance_count")
                else []
            ),
            ["配电箱待办 / 独立单灯待办（项）", f"{funnel['active_clusters']} / {funnel['isolated_faults']}"],
        ])
    for insight in briefing["insights"]:
        overview.append(["AI 重点提醒", f"{insight['title']}。{insight['detail']}"])

    overview.append(["值班备忘", "最近 7 天及全部置顶事项，时间按北京时间显示"])
    for item in board["notes"]:
        prefix = "重点 / " if item["pinned"] else ""
        overview.append([prefix + item["shift_type"], f"{item['created_at']} {item['author']}：{item['content']}"])

    stages = {"pending": "待派单", "in_progress": "抢修中", "verified": "已复亮验收", "closed": "已关闭"}
    severity = {"critical": "紧急", "high": "高", "medium": "中", "low": "低"}
    sources = {"alarm_cluster": "告警", "pole": "灯杆", "cabinet": "配电箱", "subhealth": "设备巡检", "manual": "手动"}
    def subject(order: dict[str, Any]) -> str:
        ref = order["source_ref"]
        if order["source_kind"] == "subhealth":
            key, _, device = ref.partition("/")
            spec = DIAGNOSIS_NODE_BY_KEY.get(key)
            return f"{spec.title if spec else '设备巡检'} {device}".strip()
        if order["source_kind"] == "alarm_cluster":
            return order["pole_code"] or order["cabinet_code"] or order["title"]
        return ref

    orders = [
        [o["order_id"], stages[o["status"]], severity[o["severity"]], o["title"], o["crew"], o["road"],
         o["cabinet_code"], o["pole_code"], f"{o['lng']:.6f}" if o["lng"] else "",
         f"{o['lat']:.6f}" if o["lat"] else "", o["diagnosis"], o["suggested_parts"],
         o["note"], sources[o["source_kind"]], subject(o), o["created_at"], o["updated_at"]]
        for o in board["orders"]
    ]

    flags = {"drop": "电量骤降", "spike": "电量偏高", "missing_upload": "未抄表，需补抄"}
    anomalies: list[list[Any]] = []
    invalid_meters = 0
    if readings is None:
        anomalies.append(["暂无电表日用电数据，需另行核查"])
    for meter in readings or []:
        status_code = meter.get("status_code") or meter.get("anomaly_type")
        flag = meter["flag"]
        if status_code == "INVALID_METER_READING":
            kind = "电表读数异常，需现场核实"
            no_reading = True
            invalid_meters += 1
        elif flag in flags:
            kind = flags[flag]
            no_reading = flag == "missing_upload"
        else:
            continue
        anomalies.append([
            kind, meter["rtu_code"], meter["name"], meter["road"], meter.get("target_date"),
            meter["prev_avg_kwh"], None if no_reading else meter["latest_kwh"], None if no_reading else meter["delta_pct"],
        ])

    if readings is not None:
        overview.append(["电量骤降 / 偏高 / 未抄表（台）", " / ".join(
            str(sum(meter["flag"] == flag for meter in readings)) for flag in flags
        )])
        if invalid_meters:
            overview.append(["电表读数异常待查（台）", invalid_meters])

    statuses = {"applied": "已执行", "reverted": "已解除", "failed": "未成功", "conflict": "状态已变化"}
    records = [
        [op["updated_at"], mode, "控灯", op["title"], statuses.get(op["status"], "待核实"),
         op["receipt_code"], op["operation_id"]]
        for op in ledger.recent_operations(rehearsal=rehearsal)
    ]
    records.extend(
        [item["disposed_at"], mode, "消警", item["remark"], "已归档", "", item["event_id"]]
        for item in ledger.recent_disposals(rehearsal=rehearsal)
    )
    records.sort(key=lambda row: row[0], reverse=True)
    return encode_workbook(f"{city}照明值班交接单_{day.replace('-', '')}.xlsx", [
        ("值班总览与研判", ["交接项目", "值班记录"], overview),
        ("待处置配电箱与单灯", repair_columns, repairs),
        ("用电异常与未抄表", ["异常类型", "终端编号", "控制箱名称", "所属道路", "抄表日期",
                       "前7日均电量(kWh)", "最新日电量(kWh)", "变化率(%)"], anomalies),
        ("本班控灯与告警处理记录", ["更新时间", "模式", "操作", "处置内容", "状态", "回执", "操作单或告警编号"], records),
        ("抢修工单全量台账", ["工单号", "状态", "紧急度", "标题", "班组", "道路", "箱号或终端号", "灯杆号",
                         "经度", "纬度", "故障原因说明", "建议备件", "现场备注与验收说明", "来源", "关联对象", "创建时间", "更新时间"], orders),
    ])

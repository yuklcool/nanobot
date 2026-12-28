"""Compose the operator handover from the same snapshot used by the lighting console."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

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
    overview: list[list[Any]] = [
        ["交接日期", day],
        ["巡检窗口", f"{clock['sunset']} 至次日 {clock['sunrise']}"],
        ["亮灯考核日期", kpis.get("report_date") or "暂无"],
        ["设施规模", "，".join(
            f"{scale[key]} {unit}" for key, unit in (
                ("roads", "条道路"), ("cabinets", "个配电箱"), ("rtus_total", "台终端"),
                ("poles", "根灯杆"), ("lamps", "盏灯"),
            ) if scale.get(key) is not None
        )],
        ["亮灯率（%）", kpis.get("open_rate_pct")],
        ["在线率（%）", kpis.get("online_rate_pct")],
        ["待办数", len(repairs)],
        ["台账范围", f"{mode}模式，控灯与消警各取最近 10 条，按更新时间倒序排列"],
    ]
    if funnel := kpis.get("alarm_funnel"):
        overview.extend([
            ["去重后告警（条）", funnel["raw_total"]],
            ["已恢复 / 停用箱排除 / 72小时内离线（条）",
             f"{funnel['self_recovered']} / {funnel['disabled_excluded']} / {funnel['recent_offline']}"],
            ["长期离线（条，按首次告警时间）", funnel["chronic_comm_offline"]],
            ["未恢复已归档（条）", funnel["archived_active"]],
            ["并入箱体待办的单灯告警（条）", funnel["clustered_lamp_alarms"]],
            ["配电箱待办 / 独立单灯待办（项）", f"{funnel['active_clusters']} / {funnel['isolated_faults']}"],
        ])
    for insight in briefing["insights"]:
        overview.append(["AI 主动研判", f"{insight['title']}。{insight['detail']}"])

    board = ledger.work_orders()
    overview.append(["值班备忘", "最近 7 天及全部置顶事项，时间按北京时间显示"])
    for item in board["notes"]:
        prefix = "重点 / " if item["pinned"] else ""
        overview.append([prefix + item["shift_type"], f"{item['created_at']} {item['author']}：{item['content']}"])

    stages = {"pending": "待派单", "in_progress": "抢修中", "verified": "已复亮验收", "closed": "已关闭"}
    severity = {"critical": "紧急", "high": "高", "medium": "中", "low": "低"}
    sources = {"alarm_cluster": "告警", "pole": "灯杆", "cabinet": "配电箱", "subhealth": "体检", "manual": "手动"}
    orders = [
        [o["order_id"], stages[o["status"]], severity[o["severity"]], o["title"], o["crew"], o["road"],
         o["cabinet_code"], o["pole_code"], o["lng"], o["lat"], o["diagnosis"], o["suggested_parts"],
         o["note"], sources[o["source_kind"]], o["source_ref"], o["created_at"], o["updated_at"]]
        for o in board["orders"]
    ]

    flags = {"drop": "电量骤降", "spike": "电量偏高", "missing_upload": "抄表缺失待补抄"}
    anomalies: list[list[Any]] = []
    if readings is None:
        anomalies.append(["当前未提供日结电表数据，需另行核查"])
    for meter in readings or []:
        flag = meter["flag"]
        if flag not in flags:
            continue
        missing = flag == "missing_upload"
        anomalies.append([
            flags[flag], meter["rtu_code"], meter["name"], meter["road"], meter.get("target_date"),
            meter["prev_avg_kwh"], None if missing else meter["latest_kwh"], None if missing else meter["delta_pct"],
        ])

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
    return encode_workbook(f"{city}照明早班值班交接单_{day.replace('-', '')}.xlsx", [
        ("值班总览与研判", ["交接项目", "值班记录"], overview),
        ("待处置配电箱与单灯", repair_columns, repairs),
        ("能耗异动与缺抄表", ["稽核结果", "RTU编号", "控制箱名称", "所属道路", "抄表日期",
                       "前7日均电量(kWh)", "最新日电量(kWh)", "变化率(%)"], anomalies),
        ("本班操作与消警台账", ["更新时间", "模式", "操作", "处置内容", "状态", "回执", "操作单或告警编号"], records),
        ("抢修工单全量台账", ["工单号", "状态", "紧急度", "标题", "班组", "道路", "箱号或终端号", "灯杆号",
                         "经度", "纬度", "根因说明", "建议备件", "现场备注与验收说明", "来源", "关联对象", "创建时间", "更新时间"], orders),
    ])

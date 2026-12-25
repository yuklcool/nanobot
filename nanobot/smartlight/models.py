"""Shared column contracts and read result container for SmartLight."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nanobot.smartlight.operations import SourceMode, clip

MAX_RECORDS = 50
MAX_CELL_CHARS = 256

# Exact Chinese display columns per contract (order matters).
TOOL_COLUMNS: dict[str, tuple[str, ...]] = {
    "smartlight_overview": ("指标", "数值", "单位", "说明"),
    "smartlight_alarm_summary": ("报警类型", "报警条数", "未处置条数"),
    "smartlight_alarm_list": (
        "报警编号",
        "报警类型",
        "设备编号",
        "道路",
        "报警时间",
        "报警状态",
        "报警信息",
    ),
    "smartlight_lighting_rate": ("道路", "区域", "单灯亮灯率(%)", "单灯在线率(%)"),
    "smartlight_energy": ("控制箱编号", "道路", "期间用电量(kWh)"),
    "smartlight_daily_energy": ("日期", "控制箱编号", "日用电量(kWh)", "数据状态"),
    "smartlight_query_poles": (
        "灯杆编号",
        "道路",
        "灯具",
        "在线状态",
        "开关状态",
        "调光值(%)",
        "功率(W)",
        "末次上报时间",
    ),
    "smartlight_rtu_status": (
        "RTU编号",
        "控制箱",
        "在线状态",
        "支路状态",
        "A相电压(V)",
        "总电流(A)",
        "当前报警",
        "末次上报时间",
    ),
    "smartlight_diagnose_dark_area": ("诊断项", "结论", "涉及数量", "建议"),
    "smartlight_data_health": ("体检项", "异常数量", "严重程度", "说明"),
    "smartlight_schedule": ("对象", "今日开灯", "今日关灯", "控制方式", "状态"),
    "smartlight_propose_operation": ("序号", "对象", "当前状态", "变更后"),
}


def sanitize_cell(value: Any) -> str | int | float | bool | None:
    """Keep cell values OpenUI-safe (JSON primitives, bounded strings)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 2)
    return clip(str(value), MAX_CELL_CHARS)


def make_record(tool_name: str, values: dict[str, Any]) -> dict[str, Any]:
    """Build a record dict with the exact contract keys in exact column order."""
    cols = TOOL_COLUMNS[tool_name]
    return {col: sanitize_cell(values.get(col)) for col in cols}


@dataclass(frozen=True)
class SmartLightReadResult:
    """Standard read payload returned by SmartLightService read methods."""

    records: list[dict[str, Any]]
    summary: str
    source_mode: SourceMode
    truncated: bool = False

    def to_payload(self) -> dict[str, Any]:
        return {
            "records": self.records,
            "summary": self.summary,
            "source_mode": self.source_mode,
            "truncated": self.truncated,
        }

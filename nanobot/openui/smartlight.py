"""Built-in SmartLight display presets and confirmable operation state.

Proposals are captured only from the first-party SmartLight proposal tool. The
UI state is a projection; execution always happens in the gateway after an
explicit WebUI confirmation (see ``nanobot.webui.openui_operations``).
"""

from __future__ import annotations

import json
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError

from nanobot.agent.hook import (
    AgentHook,
    AgentHookContext,
    AgentTurnHookContext,
    AgentTurnHookFactory,
)
from nanobot.agent.tools.base import ToolResult
from nanobot.bus.events import INBOUND_META_TURN_ID
from nanobot.bus.queue import MessageBus
from nanobot.openui.data import TableAdapterConfig
from nanobot.providers.base import ToolCallRequest
from nanobot.smartlight.events import (
    SmartLightCanvasFocus,
    SmartLightCanvasTab,
    canvas_focus_from_tool_call,
)

PROPOSE_TOOL = "smartlight_propose_operation"
MAX_TURN_OPERATIONS = 3
# Leaves room in the 16 KiB snapshot state for results, drafts and follow-up data.
OPERATIONS_CAPTURE_BYTES = 6 * 1024
_MAX_PARAMS_BYTES = 2 * 1024
_TOOL_MODULE = "nanobot.agent.tools.smartlight"

_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "smartlight_overview": ("照明运行总览", ("指标", "数值", "单位", "说明")),
    "smartlight_alarm_summary": ("报警分类汇总", ("报警类型", "报警条数", "未处置条数")),
    "smartlight_alarm_list": ("报警明细", ("报警编号", "报警类型", "设备编号", "道路", "报警时间", "报警状态", "报警信息")),
    "smartlight_lighting_rate": ("道路亮灯率与在线率", ("道路", "区域", "单灯亮灯率(%)", "单灯在线率(%)")),
    "smartlight_energy": ("控制箱期间用电量", ("控制箱编号", "道路", "期间用电量(kWh)")),
    "smartlight_daily_energy": ("控制箱分日用电量", ("日期", "控制箱编号", "日用电量(kWh)", "数据状态")),
    "smartlight_query_poles": ("灯杆运行状态", ("灯杆编号", "道路", "灯具", "在线状态", "开关状态", "调光值(%)",
                                                "功率(W)", "末次上报时间")),
    "smartlight_rtu_status": ("控制箱（RTU）运行状态", ("RTU编号", "控制箱", "在线状态", "支路状态", "A相电压(V)",
                                                         "总电流(A)", "当前报警", "末次上报时间")),
    "smartlight_diagnose_dark_area": ("黑灯区域诊断", ("诊断项", "结论", "涉及数量", "建议")),
    "smartlight_data_health": ("设备数据健康体检", ("体检项", "异常数量", "严重程度", "说明")),
    "smartlight_schedule": ("今日开关灯安排", ("对象", "今日开灯", "今日关灯", "控制方式", "状态")),
    PROPOSE_TOOL: ("控制方案预览（尚未执行）", ("序号", "对象", "当前状态", "变更后")),
}

SMARTLIGHT_TABLE_PRESETS: dict[str, TableAdapterConfig] = {
    tool: TableAdapterConfig(title=title, result_format="records", records_key="records", id_field=None,
                             columns={key: key for key in keys})
    for tool, (title, keys) in _TABLES.items()
}


def with_smartlight_presets(adapters: dict[str, TableAdapterConfig]) -> dict[str, TableAdapterConfig]:
    """Built-in presets are inert unless the SmartLight tools are registered; configured tables win."""
    return {**SMARTLIGHT_TABLE_PRESETS, **adapters}


OperationStatus = Literal["prepared", "unknown", "applied", "failed", "conflict", "cancelled"]


class OperationEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    proposal: dict[str, JsonValue]
    status: OperationStatus
    result: dict[str, JsonValue] | None = None


OPERATION_ENTRIES = TypeAdapter(dict[str, OperationEntry])
_JSON = TypeAdapter(JsonValue)


def _encoded_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def is_smartlight_tool(tool: object) -> bool:
    module = type(tool).__module__
    return module == _TOOL_MODULE or module.startswith(_TOOL_MODULE + ".") or module.startswith(_TOOL_MODULE + "_")


def capture_proposal(result: object) -> dict[str, JsonValue] | None:
    """Validate a SmartLight proposal tool result; return its JSON proposal or None."""
    if not isinstance(result, str) or len(result.encode("utf-8")) > 256 * 1024:
        return None
    try:
        parsed = _JSON.validate_json(result)
        raw = parsed.get("operation_proposal") if isinstance(parsed, dict) else None
        if not isinstance(raw, dict):
            return None
        from nanobot.smartlight.operations import OperationProposal

        proposal = OperationProposal.model_validate_json(json.dumps(raw, ensure_ascii=False))
    except (ValueError, ValidationError, ImportError):
        return None
    dumped: Any = proposal.model_dump(mode="json")
    if _encoded_size(dumped.get("params")) > _MAX_PARAMS_BYTES:
        return None
    return dumped


def compact_operations(entries: dict[str, OperationEntry], budget: int) -> dict[str, JsonValue]:
    """Project entries into at most ``budget`` bytes by trimming preview-only fields.

    ``targets`` is only a preview sample (``target_count`` keeps the full count);
    execution re-resolves targets from the normalized parameters.
    """
    def project(target_limit: int, text_limit: int) -> dict[str, JsonValue]:
        projected: dict[str, JsonValue] = {}
        for key, entry in entries.items():
            proposal = dict(entry.proposal)
            targets = proposal.get("targets")
            if isinstance(targets, list):
                proposal["targets"] = targets[:target_limit]
            summary = proposal.get("summary")
            if isinstance(summary, str):
                proposal["summary"] = summary[:text_limit]
            result = dict(entry.result) if entry.result is not None else None
            if result is not None and isinstance(result.get("message"), str):
                result["message"] = str(result["message"])[:text_limit]
            projected[key] = {"proposal": proposal, "status": entry.status, "result": result}
        return projected

    for target_limit, text_limit in ((20, 300), (10, 300), (5, 300), (2, 200), (0, 120), (0, 60)):
        projected = project(target_limit, text_limit)
        if _encoded_size(projected) <= budget:
            return projected
    raise ValueError("operation state exceeds size limit")


def operations_state(state: dict[str, JsonValue], entries: dict[str, OperationEntry], *, limit: int) -> dict[str, JsonValue]:
    """Return ``state`` with ``$operations`` replaced, fitting the snapshot state limit."""
    rest = {key: value for key, value in state.items() if key != "$operations"}
    budget = limit - _encoded_size(rest) - len('"$operations":,'.encode())
    return {**rest, "$operations": compact_operations(entries, budget)}


def recent_receipts(states: list[JsonValue], *, limit: int = 6) -> list[dict[str, JsonValue]]:
    """Bounded, ID-free receipts for the next Agent turn (newest snapshots first)."""
    receipts: list[dict[str, JsonValue]] = []
    for raw in states:
        try:
            entries = OPERATION_ENTRIES.validate_python(raw)
        except ValidationError:
            continue
        for entry in reversed(list(entries.values())):
            receipt: dict[str, JsonValue] = {
                "title": entry.proposal.get("title"), "kind": entry.proposal.get("kind"),
                "source_mode": entry.proposal.get("source_mode"),
                "target_count": entry.proposal.get("target_count"), "status": entry.status,
            }
            if entry.result is not None:
                receipt.update({key: entry.result.get(key) for key in ("message", "receipt_code", "affected")})
            receipts.append(receipt)
            if len(receipts) >= limit:
                return receipts
    return receipts


class _CanvasFocusHook(AgentHook):
    def __init__(self, bus: MessageBus, *, chat_id: str, turn_id: str | None) -> None:
        super().__init__()
        self._bus = bus
        self._chat_id = chat_id
        self._turn_id = turn_id

    async def after_execute_tool(
        self,
        context: AgentHookContext,
        tool_call: ToolCallRequest,
        tool: Any,
        params: Any,
        result: Any,
    ) -> None:
        if not is_smartlight_tool(tool):
            return
        if isinstance(result, ToolResult) and result.is_error:
            return
        params_dict = cast(dict[str, Any], params) if isinstance(params, dict) else {}
        mapped = canvas_focus_from_tool_call(tool_call.name, params_dict, result)
        if mapped is None:
            return
        tab, focus = mapped
        await self._bus.publish(
            SmartLightCanvasFocus(
                chat_id=self._chat_id,
                tab=tab,
                focus=focus,
                turn_id=self._turn_id,
            )
        )


def create_smartlight_canvas_focus_hook(bus: MessageBus) -> AgentTurnHookFactory:
    """Create a per-turn WebSocket hook emitting SmartLightCanvasFocus in all UI modes."""

    def factory(context: AgentTurnHookContext) -> AgentHook | None:
        if context.channel != "websocket" or context.ephemeral or not context.chat_id:
            return None
        raw_turn_id = context.metadata.get(INBOUND_META_TURN_ID)
        turn_id = raw_turn_id if isinstance(raw_turn_id, str) and raw_turn_id else None
        return _CanvasFocusHook(bus, chat_id=context.chat_id, turn_id=turn_id)

    return factory


__all__ = [
    "MAX_TURN_OPERATIONS",
    "OPERATIONS_CAPTURE_BYTES",
    "OPERATION_ENTRIES",
    "OperationEntry",
    "OperationStatus",
    "PROPOSE_TOOL",
    "SMARTLIGHT_TABLE_PRESETS",
    "SmartLightCanvasFocus",
    "SmartLightCanvasTab",
    "canvas_focus_from_tool_call",
    "capture_proposal",
    "compact_operations",
    "create_smartlight_canvas_focus_hook",
    "is_smartlight_tool",
    "operations_state",
    "recent_receipts",
    "with_smartlight_presets",
]



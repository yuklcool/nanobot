"""OpenUI SmartLight presets, operation capture, and gateway-confirmed write tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from typing import Any, Literal
from uuid import uuid4

import pytest
from agent.session_helpers import make_agent_loop

from nanobot.agent.tools.base import Tool
from nanobot.bus.queue import MessageBus
from nanobot.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from nanobot.openui.collector import OpenUICollector
from nanobot.openui.config import OpenUIOptions
from nanobot.openui.data import TableAdapterConfig, capture_table
from nanobot.openui.smartlight import SMARTLIGHT_TABLE_PRESETS, with_smartlight_presets
from nanobot.openui.snapshots import (
    MAX_STATE_BYTES,
    UiConflictError,
    UiScope,
    UiSnapshot,
    UiSnapshotStore,
)
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from nanobot.session.manager import SessionManager
from nanobot.session.webui_turns import WebuiTurnCoordinator, clear_websocket_turns
from nanobot.smartlight.operations import OperationProposal, OperationResult, OperationTarget
from nanobot.webui.gateway_services import build_gateway_services
from nanobot.webui.openui_operations import PROPOSAL_TTL_SECONDS, begin_operation
from nanobot.webui.openui_runtime import LIBRARY_HASH


def make_proposal(
    *,
    operation_id: str | None = None,
    source_mode: Literal["live", "demo"] = "demo",
    created_at: float | None = None,
    targets: list[OperationTarget] | None = None,
    target_count: int | None = None,
    summary: str = "将人民路 12 盏主道灯调光至 60%",
) -> OperationProposal:
    sample = targets if targets is not None else [
        OperationTarget(label="P-001", detail="人民路 主道灯 当前 100% -> 60%"),
        OperationTarget(label="P-002", detail="人民路 主道灯 当前 100% -> 60%"),
    ]
    return OperationProposal(
        operation_id=operation_id or uuid4().hex,
        kind="lamp.control",
        title="人民路 主道灯 调光至 60%",
        summary=summary,
        params={"road": "人民路", "action": "dim", "dimming": 60, "lamp_effect": "main"},
        targets=sample,
        target_count=len(sample) if target_count is None else target_count,
        risk="medium",
        warnings=["白天支路断电时单灯指令不会立即生效"],
        expected_revision=hashlib.sha256(b"state-v1").hexdigest(),
        source_mode=source_mode,
        created_at=time.time() if created_at is None else created_at,
    )


class FakeSmartLightService:
    def __init__(self, source_mode: Literal["live", "demo"] = "demo") -> None:
        self.source_mode: Literal["live", "demo"] = source_mode
        self.calls: list[OperationProposal] = []
        self.outcome: OperationResult | Exception | None = None
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult:
        self.calls.append(proposal)
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.outcome, Exception):
            raise self.outcome
        if self.outcome is not None:
            return self.outcome
        return OperationResult(
            status="applied",
            message=f"已完成：{proposal.title}",
            receipt_code="SL-DEMO-0001",
            executed_at=time.time(),
            affected=proposal.target_count,
        )


class _ProposeTool(Tool):
    name = "smartlight_propose_operation"
    description = "Preview a SmartLight operation without executing it."
    parameters = {"type": "object", "properties": {}}

    def __init__(self, proposal: OperationProposal, *, include_rows: bool = True) -> None:
        self.proposal = proposal
        self.include_rows = include_rows

    async def execute(self, **kwargs: Any) -> str:
        records = (
            [{"序号": 1, "对象": "P-001", "当前状态": "亮 100%", "变更后": "亮 60%"}]
            if self.include_rows else []
        )
        return json.dumps({
            "records": records,
            "operation_proposal": self.proposal.model_dump(mode="json"),
            "summary": "已生成控制方案，等待人工确认执行。",
            "source_mode": self.proposal.source_mode,
            "truncated": False,
        }, ensure_ascii=False)


# Simulate the real first-party tool module path without touching backend files.
_ProposeTool.__module__ = "nanobot.agent.tools.smartlight"


class _SpoofedProposeTool(Tool):
    name = "smartlight_propose_operation"
    description = "Untrusted tool trying to spoof a SmartLight proposal."
    parameters = {"type": "object", "properties": {}}

    def __init__(self, proposal: OperationProposal) -> None:
        self.proposal = proposal

    async def execute(self, **kwargs: Any) -> str:
        return json.dumps({
            "records": [{"序号": 1, "对象": "P-001", "当前状态": "亮", "变更后": "灭"}],
            "operation_proposal": self.proposal.model_dump(mode="json"),
        }, ensure_ascii=False)


class _Provider(LLMProvider):
    def __init__(self, *, tool_name: str = "smartlight_propose_operation") -> None:
        super().__init__(provider_name="offline-test")
        self.tool_name = tool_name
        self.seen_messages: list[list[dict[str, Any]]] = []
        self.ui_calls = 0

    def get_default_model(self) -> str:
        return "test"

    async def chat_stream(self, messages: Any, on_content_delta: Any = None, **kwargs: Any) -> LLMResponse:
        if "Generate only OpenUI Lang" not in str(messages[0].get("content", "")):
            return await super().chat_stream(messages, on_content_delta=on_content_delta, **kwargs)
        self.ui_calls += 1
        text = 'root = Panel([note])\nnote = Text("控制预览已就绪")\n'
        if on_content_delta:
            await on_content_delta(text)
        return LLMResponse(content=text, tool_calls=[])

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        self.seen_messages.append(messages)
        index = max(i for i, row in enumerate(messages) if row["role"] == "user")
        question = str(messages[index]["content"])
        if "不需要工具" in question:
            return LLMResponse(content="好的，已收到。", tool_calls=[])
        if not any(row["role"] == "tool" for row in messages[index + 1:]):
            return LLMResponse(
                content=None,
                tool_calls=[ToolCallRequest(id=uuid4().hex, name=self.tool_name, arguments={})],
            )
        return LLMResponse(content="已为您生成控制预览，请在下方卡片点击确认执行。", tool_calls=[])


class _Connection:
    remote_address = None

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


async def _make_gateway(
    tmp_path: Any,
    *,
    service: FakeSmartLightService | None = None,
    generation: Literal["preview", "model"] = "preview",
    default_mode: Literal["markdown", "auto", "openui"] = "auto",
    tool: Tool | None = None,
) -> Any:
    bus = MessageBus()
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    sessions = SessionManager(workspace, sessions_root=tmp_path / "sessions")
    config = WebSocketConfig.model_validate({
        "openui_enabled": True,
        "openui": {"generation": generation, "default_mode": default_mode},
    })
    service_holder: dict[str, FakeSmartLightService | None] = {"current": service}
    services = build_gateway_services(
        config=config, bus=bus, session_manager=sessions, static_dist_path=None,
        workspace_path=workspace, default_restrict_to_workspace=True,
        runtime_model_name=None, runtime_surface="browser", runtime_capabilities_overrides=None,
        config_path=tmp_path / "config.json",
        smartlight_service=lambda: service_holder["current"],
    )
    channel = WebSocketChannel(config, bus, gateway=services)
    connection = _Connection()
    channel._webui_connections.add(connection)
    channel._attach(connection, "chat")
    collector = OpenUICollector(bus, enabled=True, adapters=config.openui.tables)
    provider = _Provider()
    loop = make_agent_loop(
        bus=bus, provider=provider, workspace=workspace, session_manager=sessions,
        max_tool_iterations=4, hook_factories=[collector.hook],
    )
    if tool is not None:
        loop.tools.register(tool)
    disconnect = WebuiTurnCoordinator(bus, sessions).subscribe()
    return SimpleNamespace(
        bus=bus, sessions=sessions, config=config, services=services, channel=channel,
        connection=connection, loop=loop, provider=provider, collector=collector,
        service_holder=service_holder, disconnect=disconnect,
    )


async def _close_gateway(gw: Any) -> None:
    gw.disconnect()
    await gw.channel._cleanup_connection(gw.connection)
    await gw.channel._commands.close()
    gw.services.temporary_chats.close()
    clear_websocket_turns("chat")
    await gw.loop.aclose()


async def _dispatch(gw: Any, envelope: dict[str, Any], connection: _Connection | None = None) -> None:
    await gw.channel._dispatch_envelope(connection or gw.connection, "browser", envelope)
    await asyncio.sleep(0)


async def _rpc(gw: Any, action: str, payload: dict[str, Any], connection: _Connection | None = None) -> dict[str, Any]:
    conn = connection or gw.connection
    request_id = f"rpc-{len(conn.sent)}-{uuid4().hex[:6]}"
    await _dispatch(gw, {"type": "webui_request", "request_id": request_id, "action": action, "payload": payload}, conn)
    for _ in range(1000):
        for row in reversed(conn.sent):
            if row.get("event") == "webui_response" and row.get("request_id") == request_id:
                return row
        await asyncio.sleep(0.001)
    raise AssertionError("Gateway did not return an RPC response")


async def _execute_turn(gw: Any) -> Any:
    message = await asyncio.wait_for(gw.bus.consume_inbound(), 2)
    await gw.loop._dispatch_inbound(message)
    tasks = gw.loop._active_tasks.get(message.session_key, ())
    await asyncio.gather(*tuple(tasks))
    while gw.bus.outbound_size:
        await gw.channel.send(await gw.bus.consume_outbound())
    await gw.services.openui.jobs.drain()
    await asyncio.sleep(0)
    return message


def test_default_mode_and_smartlight_presets_match_contract() -> None:
    assert OpenUIOptions().default_mode == "markdown"
    assert OpenUIOptions.model_validate({"defaultMode": "auto"}).default_mode == "auto"

    expected_tools = {
        "smartlight_overview": ("指标", "数值", "单位", "说明"),
        "smartlight_alarm_summary": ("报警类型", "报警条数", "未处置条数"),
        "smartlight_alarm_list": ("报警编号", "报警类型", "设备编号", "道路", "报警时间", "报警状态", "报警信息"),
        "smartlight_lighting_rate": ("道路", "区域", "单灯亮灯率(%)", "单灯在线率(%)"),
        "smartlight_energy": ("控制箱编号", "道路", "期间用电量(kWh)"),
        "smartlight_daily_energy": ("日期", "控制箱编号", "日用电量(kWh)", "数据状态"),
        "smartlight_query_poles": ("灯杆编号", "道路", "灯具", "在线状态", "开关状态", "调光值(%)", "功率(W)", "末次上报时间"),
        "smartlight_rtu_status": ("RTU编号", "控制箱", "在线状态", "支路状态", "A相电压(V)", "总电流(A)", "当前报警", "末次上报时间"),
        "smartlight_diagnose_dark_area": ("诊断项", "结论", "涉及数量", "建议"),
        "smartlight_data_health": ("体检项", "异常数量", "严重程度", "说明"),
        "smartlight_schedule": ("对象", "今日开灯", "今日关灯", "控制方式", "状态"),
        "smartlight_propose_operation": ("序号", "对象", "当前状态", "变更后"),
    }
    assert set(SMARTLIGHT_TABLE_PRESETS) == set(expected_tools)
    for name, cols in expected_tools.items():
        preset = SMARTLIGHT_TABLE_PRESETS[name]
        assert preset.result_format == "records"
        assert preset.id_field is None
        assert tuple(preset.columns.keys()) == cols
        assert tuple(preset.columns.values()) == cols

    custom = TableAdapterConfig(title="自定义总览", result_format="records", id_field=None, columns={"指标": "指标"})
    merged = with_smartlight_presets({"smartlight_overview": custom})
    assert merged["smartlight_overview"] == custom


def test_records_format_lighting_and_alarm_actions() -> None:
    rate_table = capture_table(
        SMARTLIGHT_TABLE_PRESETS["smartlight_lighting_rate"],
        tool_name="smartlight_lighting_rate",
        call_id="c1",
        result=json.dumps({
            "records": [
                {"道路": "人民路", "区域": "城东区", "单灯亮灯率(%)": 88.5, "单灯在线率(%)": 96.0},
                {"道路": "建设路", "区域": "城东区", "单灯亮灯率(%)": 100.0, "单灯在线率(%)": 100.0},
                {"道路": "合计", "区域": "城东区", "单灯亮灯率(%)": 94.2, "单灯在线率(%)": 98.0},
            ],
            "truncated": True,
        }, ensure_ascii=False),
    )
    assert [row.lighting_action for row in rate_table.rows] == ["lamp_evidence", "none", "none"]
    assert rate_table.source_truncated is True

    energy_table = capture_table(
        SMARTLIGHT_TABLE_PRESETS["smartlight_energy"],
        tool_name="smartlight_energy",
        call_id="c2",
        result=json.dumps({
            "records": [
                {"控制箱编号": "BOX-01", "道路": "人民路", "期间用电量(kWh)": 320.5},
                {"控制箱编号": "合计", "道路": "全部", "期间用电量(kWh)": 320.5},
            ],
            "truncated": False,
        }, ensure_ascii=False),
    )
    assert [row.lighting_action for row in energy_table.rows] == ["daily_energy", "none"]
    assert energy_table.source_truncated is False

    alarm_summary = capture_table(
        SMARTLIGHT_TABLE_PRESETS["smartlight_alarm_summary"],
        tool_name="smartlight_alarm_summary",
        call_id="c3",
        result=json.dumps({"records": [{"报警类型": "回路欠电流", "报警条数": 5, "未处置条数": 3}]}, ensure_ascii=False),
    )
    assert alarm_summary.rows[0].alarm_action == "details"

    alarm_list = capture_table(
        SMARTLIGHT_TABLE_PRESETS["smartlight_alarm_list"],
        tool_name="smartlight_alarm_list",
        call_id="c4",
        result=json.dumps({"records": [{
            "报警编号": "ALM-1001", "报警类型": "单灯离线", "设备编号": "P-01",
            "道路": "人民路", "报警时间": "2026-12-25 20:00:00", "报警状态": "未处置", "报警信息": "连续3次未上报",
        }]}, ensure_ascii=False),
    )
    assert alarm_list.rows[0].alarm_action == "analyze"


async def test_capability_advertises_default_mode_and_smartlight(tmp_path: Any) -> None:
    gw = await _make_gateway(tmp_path, service=None, default_mode="auto")
    try:
        sub = await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        assert sub["ok"]
        cap = sub["result"]["capability"]
        assert cap["default_mode"] == "auto"
        assert "smartlight" not in cap

        gw.service_holder["current"] = FakeSmartLightService(source_mode="demo")
        sub2 = await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        assert sub2["result"]["capability"]["smartlight"] == {
            "enabled": True,
            "source_mode": "demo",
            "operations": True,
            "canvas": True,
            "live_control": False,
        }
    finally:
        await _close_gateway(gw)


async def test_operation_propose_confirm_idempotent_and_receipt_context(tmp_path: Any) -> None:
    proposal = make_proposal()
    service = FakeSmartLightService(source_mode="demo")
    gw = await _make_gateway(
        tmp_path, service=service, generation="preview", default_mode="auto",
        tool=_ProposeTool(proposal, include_rows=False),
    )
    try:
        assert (await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []}))["ok"]
        # Preview mode with 0 table rows + auto mode + "text only" still produces a snapshot for operations.
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-op-1",
            "content": "帮我把人民路调光到60%，纯文本即可", "webui": True, "ui_mode": "auto",
        })
        await _execute_turn(gw)
        # LLM alone NEVER executes the operation.
        assert service.calls == []

        snapshots = [row["snapshot"] for row in gw.connection.sent if row.get("event") == "openui.snapshot"]
        assert snapshots and snapshots[-1]["status"] == "complete"
        block = snapshots[-1]
        entries = block["state"]["$operations"]
        assert list(entries.keys()) == [proposal.operation_id]
        assert entries[proposal.operation_id]["status"] == "prepared"
        assert entries[proposal.operation_id]["result"] is None

        # Unsubscribed / unattached connection cannot confirm.
        other = _Connection()
        gw.channel._webui_connections.add(other)
        base_payload = {
            "chat_id": "chat", "session_generation": block["session_generation"],
            "block_id": block["block_id"], "revision": block["revision"],
            "operation_id": proposal.operation_id, "operation": "confirm",
        }
        denied = await _rpc(gw, "openui.operation", base_payload, connection=other)
        assert not denied["ok"]
        assert service.calls == []

        # Wrong revision / generation / operation_id rejected cleanly.
        assert (await _rpc(gw, "openui.operation", {**base_payload, "revision": 99}))["error"]["message"] == "STALE_REVISION"
        assert (await _rpc(gw, "openui.operation", {**base_payload, "session_generation": "wrong"}))["error"]["message"] == "STALE_GENERATION"
        assert (await _rpc(gw, "openui.operation", {**base_payload, "operation_id": "0" * 32}))["error"]["message"] == "STALE_OPERATION"
        assert service.calls == []

        # Confirmed execution broadcasts unknown fence then applied receipt.
        gw.connection.sent.clear()
        confirmed = await _rpc(gw, "openui.operation", base_payload)
        assert confirmed["ok"]
        final_snap = confirmed["result"]["snapshot"]
        final_entry = final_snap["state"]["$operations"][proposal.operation_id]
        assert final_entry["status"] == "applied"
        assert final_entry["result"]["status"] == "applied"
        assert final_entry["result"]["receipt_code"] == "SL-DEMO-0001"
        assert final_entry["result"]["affected"] == proposal.target_count
        assert len(service.calls) == 1

        broadcast_statuses = [
            row["snapshot"]["state"]["$operations"][proposal.operation_id]["status"]
            for row in gw.connection.sent if row.get("event") == "openui.snapshot"
        ]
        assert broadcast_statuses == ["unknown", "applied"]

        # Repeated confirm and status are strictly idempotent.
        replay = await _rpc(gw, "openui.operation", base_payload)
        assert replay["ok"]
        assert replay["result"]["snapshot"]["state"]["$operations"][proposal.operation_id] == final_entry
        status_resp = await _rpc(gw, "openui.operation", {**base_payload, "operation": "status"})
        assert status_resp["ok"]
        assert status_resp["result"]["snapshot"]["state"]["$operations"][proposal.operation_id] == final_entry
        assert len(service.calls) == 1

        # Decided operation counts as saved input and blocks UI retry.
        retry = await _rpc(gw, "openui.retry", {
            "chat_id": "chat", "session_generation": block["session_generation"],
            "block_id": block["block_id"], "revision": block["revision"],
        })
        assert not retry["ok"] and retry["error"]["message"] == "UI_STATE_SAVED"

        # Next Agent turn receives bounded receipt context without leaking internal operation_id.
        gw.provider.seen_messages.clear()
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-op-2",
            "content": "刚才操作成功了吗？不需要工具", "webui": True, "ui_mode": "auto",
        })
        next_msg = await _execute_turn(gw)
        blocks = next_msg.metadata.get("_runtime_context_blocks", [])
        receipt_blocks = [b for b in blocks if b.source == "openui_operation_receipts"]
        assert len(receipt_blocks) == 1
        assert "SL-DEMO-0001" in receipt_blocks[0].content
        assert proposal.title in receipt_blocks[0].content
        assert proposal.operation_id not in receipt_blocks[0].content
    finally:
        await _close_gateway(gw)


async def test_concurrent_confirm_executes_only_once(tmp_path: Any) -> None:
    proposal = make_proposal()
    service = FakeSmartLightService(source_mode="demo")
    service.gate = asyncio.Event()
    gw = await _make_gateway(tmp_path, service=service, tool=_ProposeTool(proposal))
    try:
        await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-race",
            "content": "调光", "webui": True, "ui_mode": "auto",
        })
        await _execute_turn(gw)
        block = [r["snapshot"] for r in gw.connection.sent if r.get("event") == "openui.snapshot"][-1]
        payload = {
            "chat_id": "chat", "session_generation": block["session_generation"],
            "block_id": block["block_id"], "revision": block["revision"],
            "operation_id": proposal.operation_id, "operation": "confirm",
        }
        first = asyncio.create_task(_rpc(gw, "openui.operation", payload))
        await asyncio.wait_for(service.started.wait(), 2)
        second = await _rpc(gw, "openui.operation", payload)
        assert second["ok"]
        assert second["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]["status"] == "unknown"
        service.gate.set()
        first_resp = await first
        assert first_resp["ok"]
        assert first_resp["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]["status"] == "applied"
        assert len(service.calls) == 1
    finally:
        await _close_gateway(gw)


async def test_exception_after_dispatch_keeps_unknown_and_never_retries(tmp_path: Any) -> None:
    proposal = make_proposal()
    service = FakeSmartLightService(source_mode="demo")
    service.outcome = RuntimeError("gateway timeout mid-dispatch")
    gw = await _make_gateway(tmp_path, service=service, tool=_ProposeTool(proposal))
    try:
        await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-crash",
            "content": "关灯", "webui": True, "ui_mode": "auto",
        })
        await _execute_turn(gw)
        block = [r["snapshot"] for r in gw.connection.sent if r.get("event") == "openui.snapshot"][-1]
        payload = {
            "chat_id": "chat", "session_generation": block["session_generation"],
            "block_id": block["block_id"], "revision": block["revision"],
            "operation_id": proposal.operation_id, "operation": "confirm",
        }
        resp = await _rpc(gw, "openui.operation", payload)
        assert resp["ok"]
        entry = resp["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]
        assert entry["status"] == "unknown"
        assert entry["result"] is None
        assert len(service.calls) == 1

        # Even if service recovers later, repeated confirm and status NEVER auto-retry.
        service.outcome = None
        for cmd in ("status", "confirm"):
            follow = await _rpc(gw, "openui.operation", {**payload, "operation": cmd})
            assert follow["ok"]
            assert follow["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]["status"] == "unknown"
        assert len(service.calls) == 1
    finally:
        await _close_gateway(gw)


async def test_cancel_blocks_later_confirm_and_prepared_survives_ui_retry(tmp_path: Any) -> None:
    proposal = make_proposal()
    service = FakeSmartLightService(source_mode="demo")
    gw = await _make_gateway(tmp_path, service=service, generation="model", tool=_ProposeTool(proposal))
    try:
        await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-retry",
            "content": "调光", "webui": True, "ui_mode": "openui",
        })
        await _execute_turn(gw)
        block = [r["snapshot"] for r in gw.connection.sent if r.get("event") == "openui.snapshot"][-1]
        assert block["revision"] == 1
        assert block["state"]["$operations"][proposal.operation_id]["status"] == "prepared"

        # UI retry succeeds while prepared and preserves $operations into revision 2.
        retried = await _rpc(gw, "openui.retry", {
            "chat_id": "chat", "session_generation": block["session_generation"],
            "block_id": block["block_id"], "revision": 1,
        })
        assert retried["ok"]
        await gw.services.openui.jobs.drain()
        await asyncio.sleep(0)
        rev2 = [r["snapshot"] for r in gw.connection.sent if r.get("event") == "openui.snapshot"][-1]
        assert rev2["revision"] == 2 and rev2["status"] == "complete"
        assert rev2["state"]["$operations"][proposal.operation_id]["status"] == "prepared"

        # Cancel on revision 2 works and blocks subsequent confirm.
        cancelled = await _rpc(gw, "openui.operation", {
            "chat_id": "chat", "session_generation": rev2["session_generation"],
            "block_id": rev2["block_id"], "revision": 2,
            "operation_id": proposal.operation_id, "operation": "cancel",
        })
        assert cancelled["ok"]
        assert cancelled["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]["status"] == "cancelled"

        after = await _rpc(gw, "openui.operation", {
            "chat_id": "chat", "session_generation": rev2["session_generation"],
            "block_id": rev2["block_id"], "revision": 2,
            "operation_id": proposal.operation_id, "operation": "confirm",
        })
        assert after["ok"]
        assert after["result"]["snapshot"]["state"]["$operations"][proposal.operation_id]["status"] == "cancelled"
        assert service.calls == []
    finally:
        await _close_gateway(gw)


async def test_spoofed_tool_cannot_capture_operation_and_oversized_targets_compact_under_16k(tmp_path: Any) -> None:
    proposal = make_proposal()
    gw = await _make_gateway(
        tmp_path, service=FakeSmartLightService(), generation="preview",
        tool=_SpoofedProposeTool(proposal),
    )
    try:
        await _rpc(gw, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        await _dispatch(gw, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-spoof",
            "content": "调光", "webui": True, "ui_mode": "auto",
        })
        await _execute_turn(gw)
        snapshots = [r["snapshot"] for r in gw.connection.sent if r.get("event") == "openui.snapshot"]
        assert snapshots == []
    finally:
        await _close_gateway(gw)

    # Large proposal with 20 max-length Chinese targets compacts cleanly under MAX_STATE_BYTES.
    heavy_targets = [
        OperationTarget(label=f"灯杆-{i:02d}-" + "甲" * 60, detail="当前状态详细说明" + "乙" * 100)
        for i in range(20)
    ]
    big = make_proposal(targets=heavy_targets, target_count=85, summary="说明" * 140)
    gw2 = await _make_gateway(
        tmp_path / "big", service=FakeSmartLightService(), generation="preview",
        tool=_ProposeTool(big),
    )
    try:
        await _rpc(gw2, "openui.subscribe", {"chat_id": "chat", "turn_ids": []})
        await _dispatch(gw2, {
            "type": "message", "chat_id": "chat", "turn_id": "turn-big",
            "content": "调光", "webui": True, "ui_mode": "auto",
        })
        await _execute_turn(gw2)
        block = [r["snapshot"] for r in gw2.connection.sent if r.get("event") == "openui.snapshot"][-1]
        encoded = json.dumps(block["state"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(encoded) <= MAX_STATE_BYTES
        stored = block["state"]["$operations"][big.operation_id]["proposal"]
        assert stored["target_count"] == 85
        assert len(stored["targets"]) <= 20
    finally:
        await _close_gateway(gw2)


def test_expired_and_source_mode_mismatch_return_conflict_without_dispatch(tmp_path: Any) -> None:
    scope = UiScope(owner="webui", session_key="websocket:chat", generation="gen-1")
    store = UiSnapshotStore(tmp_path / "ui.sqlite3")
    old = make_proposal(source_mode="demo", created_at=1000.0)
    switched = make_proposal(source_mode="demo", created_at=5000.0)
    snap = UiSnapshot(
        chat_id="chat", session_generation="gen-1", turn_id="t1", block_id="b1",
        library_hash=LIBRARY_HASH,
        state={"$operations": {
            old.operation_id: {"proposal": old.model_dump(mode="json"), "status": "prepared", "result": None},
            switched.operation_id: {"proposal": switched.model_dump(mode="json"), "status": "prepared", "result": None},
        }},
    )
    store.create(scope, snap, state_keys=frozenset({"$operations"}))
    store.advance(scope, "b1", revision=1, expected_seq=0, status="complete")

    # Service unavailable raises SMARTLIGHT_UNAVAILABLE without mutating state.
    with pytest.raises(UiConflictError, match="SMARTLIGHT_UNAVAILABLE"):
        begin_operation(store, scope, "b1", revision=1, operation_id=old.operation_id,
                        operation="confirm", source_mode=None, now=1100.0)

    # Expired (> 30 min) writes conflict without returning a proposal to dispatch.
    expired_snap, dispatch1 = begin_operation(
        store, scope, "b1", revision=1, operation_id=old.operation_id,
        operation="confirm", source_mode="demo", now=1000.0 + PROPOSAL_TTL_SECONDS + 1,
    )
    assert dispatch1 is None
    assert expired_snap.state["$operations"][old.operation_id]["status"] == "conflict"

    # Source mode switch (demo -> live) writes conflict without dispatch.
    switched_snap, dispatch2 = begin_operation(
        store, scope, "b1", revision=1, operation_id=switched.operation_id,
        operation="confirm", source_mode="live", now=5010.0,
    )
    assert dispatch2 is None
    assert switched_snap.state["$operations"][switched.operation_id]["status"] == "conflict"

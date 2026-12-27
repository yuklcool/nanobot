"""Local repair and shift handover invariants."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nanobot.agent.tools.smartlight import SmartLightWorkOrdersTool
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.errors import SmartLightConflictError
from nanobot.smartlight.events import canvas_focus_from_tool_call
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.sandbox import DemoSmartLightService
from nanobot.smartlight.work_orders import (
    ChangeNote,
    CreateNote,
    CreateOrder,
    DeleteOrder,
    UpdateOrder,
)


def test_concurrent_orders_and_reopening(tmp_path: Path) -> None:
    ledger = SmartLightOpsLedger(tmp_path)
    ledger.mark_alarms_disposed([("old", 1)], disposed_at="2026-12-25 01:00:00")
    other = SmartLightOpsLedger(tmp_path)
    create = CreateOrder(action="create", source_kind="alarm_cluster", source_ref="CAB-1",
                         title="欠流", cabinet_code="07740085", road="江北路")
    with ThreadPoolExecutor(4) as pool:
        issued = list(pool.map(lambda store: store.act_work_order(create), [ledger, other] * 5))
    assert sum(not r["duplicate"] for r in issued) == 1
    item = issued[0]["order"]
    oid = item["order_id"]
    assert oid.startswith("WO-" + datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d"))
    assert "接触器" in item["suggested_parts"]
    assert ledger.work_orders(status="pending", query="江北路")["counts"]["pending"] == 1
    assert other.work_orders(status="closed")["orders"] == []
    with pytest.raises(SmartLightConflictError):
        ledger.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="verified"))
    with pytest.raises(SmartLightConflictError):
        ledger.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="in_progress"))
    other.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="in_progress", crew="二班"))
    with pytest.raises(SmartLightConflictError):
        ledger.act_work_order(DeleteOrder(action="delete", order_id=oid, revision=1))
    with pytest.raises(SmartLightConflictError):
        ledger.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="verified"))
    ledger.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="verified", note="现场复亮"))
    ledger.act_work_order(UpdateOrder(action="update_status", order_id=oid, status="closed"))
    assert ledger.act_work_order(create)["duplicate"]
    first = ledger.act_shift_note(CreateNote(action="create", content="置顶检查"))["note"]["note_id"]
    ledger.act_shift_note(CreateNote(action="create", shift_type="夜班", content="夜间巡检"))
    other.act_shift_note(ChangeNote(action="toggle_pin", note_id=first))
    ledger.close()
    other.close()
    reopened = SmartLightOpsLedger(tmp_path)
    data = reopened.work_orders()
    assert data["orders"][0]["status"] == "closed" and data["orders"][0]["note"] == "现场复亮"
    assert data["notes"][0]["pinned"] is True and data["notes"][0]["note_id"] == first
    reopened.act_shift_note(ChangeNote(action="delete", note_id=first))
    reopened.act_work_order(DeleteOrder(action="delete", order_id=oid))
    assert not reopened.work_orders()["orders"] and len(reopened.work_orders()["notes"]) == 1
    assert "old" in reopened.get_disposed_map()
    reopened.close()


@pytest.mark.asyncio
async def test_local_tool_focus_and_limits() -> None:
    service = DemoSmartLightService()
    tool = SmartLightWorkOrdersTool(service, SmartLightToolsConfig(enabled=True, mode="demo"))
    result = await tool.execute(action="create", title="单灯故障", pole_code="江北路042")
    created = json.loads(result)["order"]
    assert "驱动" in created["suggested_parts"]
    focus = canvas_focus_from_tool_call(tool.name, {"action": "create"}, result)
    assert focus and focus[0] == "alarms" and focus[1]["target"] == created["order_id"]
    assert json.loads(await tool.execute(action="create", title="重复", pole_code="江北路042"))["duplicate"]
    note = await tool.execute(action="add_note", content="关注复亮", pinned=True)
    target = canvas_focus_from_tool_call(tool.name, {"action": "add_note"}, note)
    assert target and target[0] == "briefing" and target[1]["category"] == "shift_notes"
    data = json.loads(await tool.execute(action="list", query="江北路", status="pending"))
    assert len(data["orders"]) == 1 and data["notes"][0]["pinned"]
    for invalid in ("delete", "confirm", "create", "update_status", "add_note"):
        bad = await tool.execute(action=invalid, allow_live_control=True)
        assert canvas_focus_from_tool_call(tool.name, {}, bad) is None
    assert not (await service.get_canvas_control_sim())["recent_operations"]

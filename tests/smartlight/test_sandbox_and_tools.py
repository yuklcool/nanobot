"""Unit tests for the SmartLight demo digital twin, 12 tools, and propose/execute/conflict flows."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.smartlight import (
    SmartLightAlarmListTool,
    SmartLightAlarmSummaryTool,
    SmartLightDailyEnergyTool,
    SmartLightDataHealthTool,
    SmartLightDiagnoseDarkAreaTool,
    SmartLightEnergyTool,
    SmartLightLightingRateTool,
    SmartLightOverviewTool,
    SmartLightProposeOperationTool,
    SmartLightQueryPolesTool,
    SmartLightRtuStatusTool,
    SmartLightScheduleTool,
)
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.openui.data import TableAdapterConfig, capture_table
from nanobot.smartlight import (
    TOOL_COLUMNS,
    DemoSmartLightService,
    OperationProposal,
    SmartLightError,
)

NIGHT_NOW = datetime(2026, 12, 25, 21, 0, 0)
DAY_NOW = datetime(2026, 12, 25, 14, 0, 0)


async def test_cabinet_wiring_covers_all_roads_in_cabinet_scope() -> None:
    svc = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    topology = await svc.get_canvas_topology(cabinet_code="CAB-02", road="解放路", scope_mode="cabinet")
    cabinet = next(c for c in topology["cabinets"] if c["cabinet_code"] == "CAB-02")
    codes = {
        code for relay in cabinet["wiring"]["relays"]
        for circuit in relay["circuits"] for code in circuit["pole_codes"]
    }
    assert codes and codes == {p["pole_code"] for p in topology["poles"]}
    assert len({p["road"] for p in topology["poles"]}) > 1
    assert any(len(p["arms"]) > 1 for p in topology["poles"])


async def test_sandbox_determinism_and_exact_record_keys() -> None:
    svc1 = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    svc2 = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    cfg = SmartLightToolsConfig(enabled=True, mode="demo")

    tool_pairs = [
        (SmartLightOverviewTool(svc1, cfg), SmartLightOverviewTool(svc2, cfg), {}),
        (SmartLightAlarmSummaryTool(svc1, cfg), SmartLightAlarmSummaryTool(svc2, cfg), {}),
        (SmartLightAlarmListTool(svc1, cfg), SmartLightAlarmListTool(svc2, cfg), {"limit": 20}),
        (SmartLightLightingRateTool(svc1, cfg), SmartLightLightingRateTool(svc2, cfg), {}),
        (SmartLightEnergyTool(svc1, cfg), SmartLightEnergyTool(svc2, cfg), {"days": 7}),
        (SmartLightDailyEnergyTool(svc1, cfg), SmartLightDailyEnergyTool(svc2, cfg), {"days": 7}),
        (SmartLightQueryPolesTool(svc1, cfg), SmartLightQueryPolesTool(svc2, cfg), {"limit": 50}),
        (SmartLightRtuStatusTool(svc1, cfg), SmartLightRtuStatusTool(svc2, cfg), {}),
        (SmartLightDiagnoseDarkAreaTool(svc1, cfg), SmartLightDiagnoseDarkAreaTool(svc2, cfg), {"road": "解放路"}),
        (SmartLightDataHealthTool(svc1, cfg), SmartLightDataHealthTool(svc2, cfg), {}),
        (SmartLightScheduleTool(svc1, cfg), SmartLightScheduleTool(svc2, cfg), {}),
    ]

    for t1, t2, kwargs in tool_pairs:
        out1 = await t1.execute(**kwargs)
        out2 = await t2.execute(**kwargs)
        assert not isinstance(out1, ToolResult) or not out1.is_error
        assert out1 == out2

        parsed = json.loads(out1)
        assert parsed["source_mode"] == "demo"
        assert isinstance(parsed["summary"], str) and parsed["summary"]
        assert isinstance(parsed["truncated"], bool)
        records = parsed["records"]
        assert isinstance(records, list) and len(records) > 0
        assert len(records) <= 50

        expected_cols = list(TOOL_COLUMNS[t1.name])
        for rec in records:
            assert list(rec.keys()) == expected_cols

        # Verify OpenUI TableAdapterConfig can capture every tool's output cleanly!
        adapter = TableAdapterConfig(
            title=t1.name,
            result_format="records",
            id_field=None,
            columns={col: col for col in expected_cols},
        )
        table = capture_table(adapter, tool_name=t1.name, call_id="c1", result=out1)
        assert len(table.rows) == len(records)


async def test_demo_asset_scale_duplicate_road_and_anomalies() -> None:
    svc = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    overview = await svc.overview()
    by_metric = {r["指标"]: r["数值"] for r in overview.records}
    assert by_metric["纳管灯杆总数"] == 120
    assert isinstance(by_metric["单灯亮灯率"], (int, float))
    assert isinstance(by_metric["昨日全区用电量"], (int, float))

    rates = await svc.lighting_rate()
    renmin = [r for r in rates.records if r["道路"] == "人民路"]
    assert len(renmin) == 2
    assert {r["区域"] for r in renmin} == {"城中区", "城东新区"}

    rtus = await svc.rtu_status()
    assert len(rtus.records) == 6
    assert any("常电" in r["支路状态"] for r in rtus.records)
    assert any(r["在线状态"] == "离线" for r in rtus.records)

    daily = await svc.daily_energy(days=7)
    statuses = {r["数据状态"] for r in daily.records}
    assert "正常" in statuses
    assert statuses & {"缺失", "抄表失败"}
    assert statuses & {"骤降异常", "偏高异常"}
    # Missing days keep numeric column clean via None (not string).
    missing_rows = [r for r in daily.records if r["数据状态"] in {"缺失", "抄表失败"}]
    assert all(r["日用电量(kWh)"] is None for r in missing_rows)


async def test_daytime_vs_nighttime_semantics_and_warnings() -> None:
    day_svc = DemoSmartLightService(clock=lambda: DAY_NOW)
    # Normal switched poles are unpowered during daytime; 24h smart poles (迎宾大道019) stay online.
    p_normal = await day_svc.query_poles(pole_code="人民路001")
    assert all("白天断电" in r["在线状态"] and r["功率(W)"] == 0.0 for r in p_normal.records)

    p_24h = await day_svc.query_poles(pole_code="迎宾大道019")
    assert all(r["在线状态"] == "在线" for r in p_24h.records)

    # Proposing lamp control during daytime warns about daytime unpowered lamps.
    prop = await day_svc.propose_operation(
        "lamp.control",
        {"scope": "pole", "pole_codes": ["人民路001"], "lamp_effect": "主道灯", "action": "dim", "dimming": 60},
    )
    assert any("白天" in w for w in prop.warnings)
    assert any("同杆其他灯具" in w for w in prop.warnings)
    # Executing on daytime unpowered lamp fails cleanly.
    res = await day_svc.execute_operation(prop)
    assert res.status == "failed"
    assert res.affected == 0


async def test_lamp_control_disambiguation_multi_arm_safety_trimmed_proposal_and_conflict() -> None:
    svc = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    cfg = SmartLightToolsConfig(enabled=True, mode="demo")
    propose_tool = SmartLightProposeOperationTool(svc, cfg)

    # Ambiguous duplicate road name without district must be rejected.
    with pytest.raises(SmartLightError, match="同名道路"):
        await svc.propose_operation(
            "lamp.control",
            {"scope": "street", "street": "人民路", "action": "dim", "dimming": 60},
        )

    # Specify district="城中区" and lamp_effect="主道灯": side-effect free preview!
    tool_out = await propose_tool.execute(
        kind="lamp.control",
        scope="street",
        street="人民路",
        district="城中区",
        lamp_effect="主道灯",
        action="dim",
        dimming=60,
    )
    parsed = json.loads(tool_out)
    assert list(parsed["records"][0].keys()) == list(TOOL_COLUMNS["smartlight_propose_operation"])
    proposal = OperationProposal.model_validate(parsed["operation_proposal"])
    assert proposal.target_count == 24
    assert len(proposal.targets) == 20  # preview capped at 20
    assert parsed["truncated"] is True
    assert any("离线" in w for w in proposal.warnings)
    assert any("同杆其他灯具" in w for w in proposal.warnings)

    # Verify propose did NOT mutate the twin.
    before = await svc.query_poles(pole_code="人民路001")
    before_by_eff = {r["灯具"]: r for r in before.records}
    assert before_by_eff["主道灯"]["调光值(%)"] == 100
    assert before_by_eff["辅道灯"]["调光值(%)"] == 80

    # Simulate OpenUI gateway trimming targets/summary to stay under 16 KiB state budget!
    trimmed = proposal.model_copy(update={"targets": [], "summary": ""})
    result = await svc.execute_operation(trimmed)
    assert result.status == "applied"
    assert result.affected == 23  # 24 poles minus 1 offline pole (人民路008)
    assert result.receipt_code is not None

    # After execution: 主道灯 is 60% manual, 辅道灯 is STILL 80% (never 0%!).
    after = await svc.query_poles(pole_code="人民路001")
    after_by_eff = {r["灯具"]: r for r in after.records}
    assert after_by_eff["主道灯"]["调光值(%)"] == 60
    assert "手动" in after_by_eff["主道灯"]["开关状态"]
    assert after_by_eff["辅道灯"]["调光值(%)"] == 80

    # Re-executing the stale proposal triggers revision conflict!
    conflict = await svc.execute_operation(proposal)
    assert conflict.status == "conflict"
    assert conflict.affected == 0

    # Cancel manual override restores 主道灯 back to 100% schedule.
    cancel_prop = await svc.propose_operation(
        "lamp.cancel_override",
        {"scope": "pole", "pole_codes": ["人民路001"], "lamp_effect": "主道灯"},
    )
    cancel_res = await svc.execute_operation(cancel_prop)
    assert cancel_res.status == "applied"
    assert cancel_res.affected == 1
    restored = await svc.query_poles(pole_code="人民路001")
    restored_by_eff = {r["灯具"]: r for r in restored.records}
    assert restored_by_eff["主道灯"]["调光值(%)"] == 100
    assert "手动" not in restored_by_eff["主道灯"]["开关状态"]


async def test_rtu_switch_protects_ext_power_and_heals_dark_area() -> None:
    svc = DemoSmartLightService(clock=lambda: NIGHT_NOW)

    # CAB-04 has 24h external power on relay 4 -> automatically excluded when switching CAB-04 off.
    prop_ext = await svc.propose_operation(
        "rtu.switch",
        {"cabinet_code": "CAB-04", "action": "off", "exclude_ext_power": True},
    )
    assert prop_ext.params["relays"] == [1, 2, 3]
    assert any("24小时外接电" in w for w in prop_ext.warnings)

    # Targeting ONLY relay 4 with exclude_ext_power=True is rejected.
    with pytest.raises(SmartLightError, match="24小时外接电"):
        await svc.propose_operation(
            "rtu.switch",
            {"cabinet_code": "CAB-04", "action": "off", "relays": [4], "exclude_ext_power": True},
        )

    # Dark-area diagnosis on 解放路 detects CAB-03 relay 2 contactor fault.
    diag_before = await svc.diagnose_dark_area(road="解放路")
    assert any("接触器" in r["结论"] for r in diag_before.records)
    rate_before = (await svc.lighting_rate(road="解放路")).records[0]["单灯亮灯率(%)"]

    # Switch CAB-03 relay 2 ON -> energizes downstream 8 poles and improves lighting rate!
    prop_fix = await svc.propose_operation(
        "rtu.switch",
        {"rtu_code": "RTU-370103", "action": "on", "relays": [2]},
    )
    res_fix = await svc.execute_operation(prop_fix)
    assert res_fix.status == "applied"
    assert res_fix.affected == 1

    rate_after = (await svc.lighting_rate(road="解放路")).records[0]["单灯亮灯率(%)"]
    assert rate_after > rate_before


async def test_alarm_dispose_updates_summary_and_rejects_stale_replay() -> None:
    svc = DemoSmartLightService(clock=lambda: NIGHT_NOW)
    clusters = (await svc.get_canvas_alarms())["clusters"]
    assert clusters and all(c["title"].startswith(c["device_code"] + " / ") for c in clusters)
    before_list = await svc.alarm_list(status="未处置", limit=50)
    before_count = len(before_list.records)

    prop = await svc.propose_operation(
        "alarm.dispose",
        {"alarm_ids": ["ALM-R001", "ALM-L001"], "remark": "已派单核实修复"},
    )
    assert prop.target_count == 2
    res = await svc.execute_operation(prop)
    assert res.status == "applied"
    assert res.affected == 2

    after_list = await svc.alarm_list(status="未处置", limit=50)
    assert len(after_list.records) == before_count - 2

    # Replay fails with conflict because alarms are no longer undisposed.
    replay = await svc.execute_operation(prop)
    assert replay.status == "conflict"

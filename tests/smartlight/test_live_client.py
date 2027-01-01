"""Unit tests for the live SmartWeb REST client using httpx.MockTransport (zero network)."""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import parse_qs

import httpx
import pytest

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight import (
    TOOL_COLUMNS,
    LiveSmartLightService,
    SmartLightOutcomeUnknownError,
)
from nanobot.smartlight.errors import SmartLightConflictError, SmartLightError

NIGHT_NOW = datetime(2026, 12, 25, 21, 0, 0)


def _live_config(*, allow_live_control: bool = False) -> SmartLightToolsConfig:
    return SmartLightToolsConfig(
        enabled=True,
        mode="live",
        api_base="http://smartweb.internal:9090/smartlight",
        organ_id="ORG-HZ",
        organrole_id="ROLE-HZ",
        headers={"X-Custom-Token": "tok-123"},
        timeout_seconds=10.0,
        allow_live_control=allow_live_control,
    )


def _parse_form(request: httpx.Request) -> dict[str, str]:
    parsed = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items()}


async def test_live_reads_request_shaping_and_record_normalization() -> None:
    captured: list[tuple[str, dict[str, str], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/smartlight")
        form = _parse_form(request)
        captured.append((path, form, request.headers.get("content-type", "")))
        assert request.headers.get("X-Custom-Token") == "tok-123"
        assert "application/x-www-form-urlencoded" in request.headers.get("content-type", "")
        assert form.get("organId") == "ORG-HZ"
        assert form.get("organroleId") == "ROLE-HZ"
        if "pageNum" in form:
            assert int(form["pageNum"]) >= 1
            assert 1 <= int(form["pageSize"]) <= 50

        if path == "/rRtu/getRtuStateCountDataByConditionNew":
            return httpx.Response(200, json={"rAllCount": 10, "rOnlineCount": 9})
        if path == "/lCoplog/getTotalCount":
            return httpx.Response(200, json={"lampPostCount": 100, "onlinePostCount": 95, "lampCount": 200, "openLampCount": 190})
        if path == "/rHitchAlarm/countHitchAlarm":
            return httpx.Response(200, json={"rtuUnremovedCount": 2, "lampUnremovedCount": 5})
        if path == "/rHisHitchAlarm/getDataByRtuAlarm":
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "list": [
                        {
                            "hitchAlarmId": "R-100",
                            "hitchName": "支路漏电警告",
                            "rtuCode": "RTU-01",
                            "streetName": "人民路",
                            "occurDate": "2026-12-25 20:00:00",
                            "conductStatue": 0,
                            "hitchIntro": "支路1漏电",
                        }
                    ],
                },
            )
        if path == "/lHitchAlarmReport/getDataByCondition":
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "list": [
                        {
                            "lampHitchAlarmId": "L-200",
                            "hitchName": "灯源故障",
                            "lampPostCode": "人民路001",
                            "streetName": "人民路",
                            "occurDate": "2026-12-25 19:30:00",
                            "isConduct": 0,
                            "hitchIntro": "功率0W",
                        }
                    ],
                },
            )
        if path == "/openRate/getReportDetailByConditionWithStreet":
            return httpx.Response(200, json=[{"streetName": "人民路", "cantonName": "城中区", "openRate": 96.5}])
        if path == "/lLampOnlineRate/getDataByCondition":
            return httpx.Response(200, json={"list": [{"streetName": "人民路", "onlineRate": 98.0}], "total": 1})
        if path == "/rEnergyReport/getDataByCondition":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "list": [
                        {"controlCabinetCode": "CAB-01", "streetName": "人民路", "readDateTime": "2026-12-24", "allElectricEnergy": 82.5},
                        {"controlCabinetCode": "CAB-01", "streetName": "人民路", "readDateTime": "2026-12-23", "allElectricEnergy": 80.0},
                    ],
                },
            )
        if path == "/lLamppost/getLampDetialList":
            return httpx.Response(
                200,
                json={
                    "totalCount": 1,
                    "list": [
                        {
                            "LampPostID": "P1",
                            "LampPostCode": "人民路001",
                            "StreetID": "S1",
                            "StreetName": "人民路",
                            "AloneLamps": [
                                {
                                    "AloneLampId": "A1",
                                    "EffectId": "EFF-MAIN",
                                    "Effect": "主道灯",
                                    "IsOnline": True,
                                    "IsSwitchOn": True,
                                    "dimmingValue": 100,
                                    "Ap": 148.5,
                                    "copDate": "2026-12-25 20:55:00",
                                },
                                {
                                    "AloneLampId": "A2",
                                    "EffectId": "EFF-AUX",
                                    "Effect": "辅道灯",
                                    "IsOnline": True,
                                    "IsSwitchOn": True,
                                    "dimmingValue": 80,
                                    "Ap": 48.0,
                                    "copDate": "2026-12-25 20:55:00",
                                },
                            ],
                        }
                    ],
                },
            )
        if path == "/rHisCoplogPhase/getRtuRealTimeStatusList":
            return httpx.Response(
                200,
                json=[
                    {
                        "rtuCode": "RTU-01",
                        "controlCabInet": "CAB-01",
                        "isOnline": True,
                        "onRelayIds": "1,2",
                        "offRelayIds": "3",
                        "rtuScaleU1": 223.4,
                        "phaseCurrentSum": 31.2,
                        "hitchIntro": "",
                        "copDateString": "2026-12-25 20:58:00",
                    }
                ],
            )
        if path in {"/lampPowerDeviation/getDataByCondition", "/lLampTelemetry/getLampOffLineAnalysis"}:
            return httpx.Response(200, json={"total": 2, "list": [{}, {}]})
        if path == "/lCoplog/getNotMatchedCount":
            return httpx.Response(200, json={"code": "200", "data": 3})
        if path == "/rRturelay/getRtuRelayOnOffTime":
            return httpx.Response(
                200,
                json={"total": 1, "list": [{"rturelayName": "人民路支路1", "onTime1": "18:15", "offTime1": "06:30", "workModelName": "全夜灯", "externalPowerFlag": 0}]},
            )
        raise AssertionError(f"Unexpected path: {path}")

    svc = LiveSmartLightService(_live_config(), transport=httpx.MockTransport(handler), clock=lambda: NIGHT_NOW)

    checks = [
        ("smartlight_overview", await svc.overview()),
        ("smartlight_alarm_summary", await svc.alarm_summary()),
        ("smartlight_alarm_list", await svc.alarm_list()),
        ("smartlight_lighting_rate", await svc.lighting_rate()),
        ("smartlight_energy", await svc.energy()),
        ("smartlight_daily_energy", await svc.daily_energy()),
        ("smartlight_query_poles", await svc.query_poles(pole_code="人民路001")),
        ("smartlight_rtu_status", await svc.rtu_status()),
        ("smartlight_diagnose_dark_area", await svc.diagnose_dark_area(road="人民路")),
        ("smartlight_data_health", await svc.data_health()),
        ("smartlight_schedule", await svc.schedule()),
    ]
    alarms = await svc.get_canvas_alarms()
    assert [c["title"] for c in alarms["clusters"]] == ["RTU-01 / 支路漏电警告", "人民路001 / 灯源故障"]
    topology = await svc.get_canvas_topology(cabinet_code="CAB-01")
    pole, = topology["poles"]
    assert [a["effect"] for a in pole["arms"]] == ["主道灯", "辅道灯"]
    assert topology["cabinets"][0]["wiring"]["phases"][0]["voltage_v"] == 223.4
    assert pole["arms"][0]["power_factor"] is None
    briefing = await svc.get_canvas_briefing()
    assert briefing["scale"]["rtus_total"] == 10
    assert briefing["scale"]["rtus_online"] == 9
    assert briefing["kpis"]["saving_potential_kwh_month"] is None
    handover = await svc.export_canvas_xlsx(kind="shift_handover")
    assert handover["filename"] == "照明值班交接单_20261225.xlsx"
    for tool_name, res in checks:
        assert res.source_mode == "live"
        assert len(res.records) > 0
        expected_cols = list(TOOL_COLUMNS[tool_name])
        for rec in res.records:
            assert list(rec.keys()) == expected_cols


async def test_live_writes_refused_without_allow_live_control_and_shaped_properly() -> None:
    writes: list[tuple[str, dict[str, str]]] = []
    pole_dimming = 100

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/smartlight")
        form = _parse_form(request)
        if path == "/lLamppost/getLampDetialList":
            return httpx.Response(
                200,
                json={
                    "totalCount": 1,
                    "list": [
                        {
                            "LampPostID": "P1",
                            "LampPostCode": "人民路001",
                            "StreetID": "S1",
                            "StreetName": "人民路",
                            "AloneLamps": [
                                {"AloneLampId": "A1", "EffectId": "EFF-MAIN", "Effect": "主道灯", "IsOnline": True, "IsSwitchOn": True, "dimmingValue": pole_dimming},
                                {"AloneLampId": "A2", "EffectId": "EFF-AUX", "Effect": "辅道灯", "IsOnline": True, "IsSwitchOn": True, "dimmingValue": 80},
                            ],
                        }
                    ],
                },
            )
        if path == "/rRtu/getDataByCondition":
            return httpx.Response(200, json={"total": 1, "list": [{"rtuId": "RTU-ID-1", "rtuCode": "RTU-01", "controlCabinetCode": "CAB-01"}]})
        if path == "/rRturelay/getDataByCondition":
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "list": [
                        {"rturelayNumber": 1, "externalPowerFlag": 0, "onOffState": "1"},
                        {"rturelayNumber": 4, "externalPowerFlag": 1, "onOffState": "1"},
                    ],
                },
            )
        if path == "/rHisHitchAlarm/getDataByRtuAlarm":
            return httpx.Response(200, json={"total": 1, "list": [{"hitchAlarmId": "R-100", "hitchName": "漏电", "rtuCode": "RTU-01", "conductStatue": 0}]})
        if path == "/lHitchAlarmReport/getDataByCondition":
            return httpx.Response(200, json={"total": 1, "list": [{"lampHitchAlarmId": "L-200", "hitchName": "灯源故障", "lampPostCode": "人民路001", "isConduct": 0}]})

        # Write endpoints
        writes.append((path, form))
        if path in {"/singlelamp/switch", "/singlelamp/cancelSwitch"}:
            return httpx.Response(200, text="true")
        if path == "/rtuCommand/rtuSwitch":
            return httpx.Response(200, json={"list": []})
        if path in {"/rHisHitchAlarm/setRtuConductStatusDisposed", "/lHitchAlarmReport/handlingAlarm"}:
            return httpx.Response(200, text="1")
        raise AssertionError(f"Unexpected path: {path}")

    # 1. allow_live_control=False refuses writes without calling write endpoints.
    locked_svc = LiveSmartLightService(_live_config(allow_live_control=False), transport=httpx.MockTransport(handler), clock=lambda: NIGHT_NOW)
    prop = await locked_svc.propose_operation(
        "lamp.control",
        {"scope": "pole", "pole_codes": ["人民路001"], "lamp_effect": "主道灯", "action": "dim", "dimming": 60},
    )
    assert any("仅可预览" in w and "allow_live_control" not in w for w in prop.warnings)
    res_refused = await locked_svc.execute_operation(prop)
    assert res_refused.status == "failed"
    assert writes == []

    # 2. allow_live_control=True dispatches exact form-urlencoded requests!
    live_svc = LiveSmartLightService(_live_config(allow_live_control=True), transport=httpx.MockTransport(handler), clock=lambda: NIGHT_NOW)

    assert (await live_svc.execute_operation(prop)).status == "conflict"
    with pytest.raises(SmartLightError):
        await live_svc.propose_operation("lamp.control", {"street": "人民", "action": "off"})
    with pytest.raises(SmartLightError):
        await live_svc.propose_operation("lamp.control", {"street": "人民路", "action": "off", "switch_on_mode": "odd"})
    assert writes == []

    sim = await live_svc.get_canvas_control_sim(target="人民路")
    assert sim["selected_target"]["poles"] == sim["selected_target"]["aux_lamps"] == 1
    assert sim["simulation"]["monthly_saved_kwh"] is None

    # 2a. Multi-arm pole dimming: ONLY EFF-MAIN in paramList (never EFF-AUX at 0%!).
    prop_dim = await live_svc.propose_operation(
        "lamp.control",
        {"scope": "pole", "pole_codes": ["人民路001"], "lamp_effect": "主道灯", "action": "dim", "dimming": 60},
    )
    res_dim = await live_svc.execute_operation(prop_dim)
    assert res_dim.status == "applied"
    assert writes[-1][0] == "/singlelamp/switch"
    assert writes[-1][1]["controlMode"] == "LAMPPOST"
    assert json.loads(writes[-1][1]["idList"]) == ["P1"]
    param_list = json.loads(writes[-1][1]["paramList"])
    assert len(param_list) == 1
    assert param_list[0]["lampPostLampEffectId"] == "EFF-MAIN"
    assert param_list[0]["lampPostDimmingValue"] == "60"

    # 2b. Revision conflict before write aborts without calling write endpoint.
    pole_dimming = 50
    before_writes = len(writes)
    res_conflict = await live_svc.execute_operation(prop_dim)
    assert res_conflict.status == "conflict"
    assert len(writes) == before_writes

    # 2c. cancelSwitch
    prop_cancel = await live_svc.propose_operation(
        "lamp.cancel_override",
        {"scope": "pole", "pole_codes": ["人民路001"], "lamp_effect": "主道灯"},
    )
    res_cancel = await live_svc.execute_operation(prop_cancel)
    assert res_cancel.status == "applied"
    assert writes[-1][0] == "/singlelamp/cancelSwitch"

    # 2d. RTU switch with excludeExtPower=1
    prop_rtu = await live_svc.propose_operation(
        "rtu.switch",
        {"rtu_code": "RTU-01", "action": "off", "exclude_ext_power": False},
    )
    res_rtu = await live_svc.execute_operation(prop_rtu)
    assert res_rtu.status == "applied"
    assert writes[-1][0] == "/rtuCommand/rtuSwitch"
    assert writes[-1][1]["excludeExtPower"] == "1"
    op_param = json.loads(writes[-1][1]["operateParam"])
    assert op_param == [{"rtuCode": "RTU-01", "rturelayNumberList": ["1"]}]

    # A canvas receipt can only release the exact arms that were confirmed.
    preview = await live_svc.act_canvas_control(
        step="prepare", target="人民路", main_enabled=False, aux_dimming=30,
    )
    op = preview["proposal"]["operation_id"]
    assert (await live_svc.act_canvas_control(step="confirm", operation_id=op))["stage"] == "applied"
    assert writes[-1][1]["controlMode"] == "LAMPPOST"
    assert json.loads(writes[-1][1]["idList"]) == ["P1"]
    assert json.loads(writes[-1][1]["paramList"])[0]["lampPostDimmingValue"] == "30"
    receipt, = (await live_svc.get_canvas_control_sim(target="人民路"))["recent_operations"]
    assert receipt["can_revert"] and not receipt["rehearsal"] and receipt["operation_id"] == op
    with pytest.raises(SmartLightConflictError):
        await live_svc.act_canvas_control(step="confirm", operation_id=op)
    with pytest.raises(SmartLightConflictError):
        await live_svc.act_canvas_control(step="revert", operation_id=op, target="其他路")
    assert (await live_svc.act_canvas_control(step="revert", operation_id=op))["stage"] == "reverted"
    assert writes[-1][0] == "/singlelamp/cancelSwitch"
    assert [p["lampPostLampEffectId"] for p in json.loads(writes[-1][1]["paramList"])] == ["EFF-AUX"]

    # 2e. Alarm dispose: passes json body for setRtuConductStatusDisposed + ids/json for handlingAlarm!
    prop_alarm = await live_svc.propose_operation(
        "alarm.dispose",
        {"alarm_ids": ["R-100", "L-200"], "remark": "核实恢复"},
    )
    res_alarm = await live_svc.execute_operation(prop_alarm)
    assert res_alarm.status == "applied"
    assert res_alarm.affected == 2
    rtu_disp = next(form for p, form in writes if p == "/rHisHitchAlarm/setRtuConductStatusDisposed")
    assert rtu_disp["json"] == "R-100"
    lamp_disp = next(form for p, form in writes if p == "/lHitchAlarmReport/handlingAlarm")
    assert lamp_disp["ids"] == "L-200"
    assert json.loads(lamp_disp["json"])["remark"] == "核实恢复"
    canvas = LiveSmartLightService(_live_config(allow_live_control=True), transport=httpx.MockTransport(handler))
    alarm_res = await canvas.dispose_canvas_alarms(event_ids=["LAMP-L-200"])
    assert writes[-1][0] == "/lHitchAlarmReport/handlingAlarm" and writes[-1][1]["ids"] == "L-200"
    assert not alarm_res["rehearsal"] and alarm_res["raw_archived"] == 1
    with pytest.raises(SmartLightConflictError):
        await canvas.dispose_canvas_alarms(event_ids=["LAMP-L-200"])


async def test_live_write_never_auto_retries_on_timeout() -> None:
    write_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_attempts
        path = request.url.path.removeprefix("/smartlight")
        if path == "/rRtu/getDataByCondition":
            return httpx.Response(200, json={"total": 1, "list": [{"rtuId": "RTU-ID-1", "rtuCode": "RTU-01", "controlCabinetCode": "CAB-01"}]})
        if path == "/rRturelay/getDataByCondition":
            return httpx.Response(200, json={"total": 1, "list": [{"rturelayNumber": 1, "externalPowerFlag": 0, "onOffState": "1"}]})
        if path == "/rtuCommand/rtuSwitch":
            write_attempts += 1
            raise httpx.ReadTimeout("timeout after dispatch")
        raise AssertionError(f"Unexpected path: {path}")

    svc = LiveSmartLightService(_live_config(allow_live_control=True), transport=httpx.MockTransport(handler), clock=lambda: NIGHT_NOW)
    prop = await svc.propose_operation("rtu.switch", {"rtu_code": "RTU-01", "action": "off"})
    with pytest.raises(SmartLightOutcomeUnknownError):
        await svc.execute_operation(prop)
    assert write_attempts == 1


async def test_extract_list_and_total_unwraps_rtu_his_hitch_alarm_variants() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/smartlight")
        if path == "/rHisHitchAlarm/getDataByRtuAlarm":
            return httpx.Response(
                200,
                json={
                    "code": "200",
                    "data": {
                        "total": 2,
                        "RtuHisHitchAlarm": [
                            {
                                "RtuHisHitchAlarm": {
                                    "hitchAlarmId": "RH-901",
                                    "hitchDicId": "htch012",
                                    "occurDate": "2026-12-25 22:10:00",
                                    "conductStatue": 1,
                                    "hitchIntro": "回路断路",
                                },
                                "hitchName": "回路断路",
                                "rtuCode": "07740085",
                                "streetName": "江北路",
                            },
                            {
                                "hitchAlarmId": "RH-902",
                                "hitchName": "支路漏电报警",
                                "rtuCode": "07740072",
                                "streetName": "潇贺大道",
                                "occurDate": "2026-12-25 22:15:00",
                                "conductStatue": 1,
                            },
                        ],
                    },
                },
            )
        raise AssertionError(f"Unexpected path: {path}")

    svc = LiveSmartLightService(_live_config(), transport=httpx.MockTransport(handler), clock=lambda: NIGHT_NOW)
    res = await svc.alarm_list(source="rtu")
    assert len(res.records) == 2
    assert res.records[0]["报警编号"] == "RH-901"
    assert res.records[0]["设备编号"] == "07740085"
    assert res.records[0]["报警类型"] == "回路断路"
    assert res.records[1]["报警编号"] == "RH-902"

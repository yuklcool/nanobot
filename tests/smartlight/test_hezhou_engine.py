"""Comprehensive MockTransport tests for HezhouSmartLightService, SQL rules, `:5100`, XLSX, OpsLedger & Events."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import openpyxl
import pytest

from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight import (
    SMARTLIGHT_CANVAS_TABS,
    TOOL_COLUMNS,
    XLSX_MIME_TYPE,
    HezhouSmartLightService,
    SmartLightCanvasFocus,
    SmartLightConflictError,
    build_multi_sheet_xlsx_bytes,
    build_xlsx_bytes,
    canvas_focus_from_tool_call,
    sql_ilike_contains,
    sql_quote,
)
from nanobot.smartlight.electrical import (
    arm_readings,
    cabinet_wiring,
    phase_readings,
    relay_label,
    relay_position,
)
from nanobot.smartlight.errors import SmartLightError, SmartLightOutcomeUnknownError
from nanobot.smartlight.hezhou_service import (
    _convert_pole_row,
    _filter_rows_by_exact_or_fuzzy_road,
    _resolve_coord,
    classify_pole_state,
)
from nanobot.smartlight.hezhou_sql import (
    Q1_1_COCKPIT_SUMMARY,
    Q2_1_ALL_CABINETS,
    Q5_2_DEDUP_ENERGY_ANOMALIES,
    Q_STREETS_CATALOG,
    HezhouSqlClient,
    ReplayWindow,
    build_alarm_snapshot_sql,
    build_directory_sql,
    build_night_interrupted_recovery_sql,
    build_plans_overview_sql,
    build_pole_classified_cte_sql,
    build_q2_2_poles_sql,
    build_q2_3_causal_topology_sql,
    build_q3_1_target_effects_sql,
    build_q3_2_relays_blast_sql,
    build_q3_3_street_plans_sql,
    build_wiring_sql,
)

NOW_HEZHOU = datetime(2026, 12, 26, 13, 30, 0)


def _hezhou_config(*, allow_live_control: bool = False) -> SmartLightToolsConfig:
    return SmartLightToolsConfig(
        enabled=True,
        mode="hezhou",
        sql_query_url="http://http-sql-server:8787/v1/query",
        sql_login_id="hezhou",
        sql_api_token="sql-tok-test",
        diagnosis_base_url="http://10.10.50.138:5100",
        api_base="http://123.232.113.241:4304/smartlight",
        organ_id="org934271147826487296",
        allow_live_control=allow_live_control,
    )


def test_coordinate_anchor_guards() -> None:
    from nanobot.smartlight.coord_governance import preview

    def pole(i: int, x: float | None = None, road: str = "江北路") -> dict[str, Any]:
        return dict(pole_code=f"{road}{i:03}", road=road, lng=x, lat=24, cabinet_code="0085")

    def first(*anchors: dict[str, Any]) -> float | None:
        return preview([pole(5), *anchors], {})["items"][0]["suggested_lng"]

    for left, right, method in [
        (3, 7, "按同侧相邻灯杆位置估算"), (4, 6, "按同路相邻灯杆位置估算"),
        (1, 3, "按同侧前两杆间距顺延估算"), (3, 4, "按同路前两杆间距顺延估算"),
    ]:
        row = preview([pole(5), pole(left, 111), pole(right, 111.001)], {})["items"][0]
        assert row["basis"].startswith(method)
    assert first(pole(3, 111), pole(4, 111.001), pole(7, 111.004)) == 111.002
    assert first(pole(4, 111.001), pole(6, 111.003)) == 111.002
    assert first(pole(3, 111), pole(4, 111.001)) == 111.002
    assert first(pole(1, 111), pole(2, 111.001)) is None
    assert first(pole(3, 111), pole(4, 111.002)) is None
    assert first(pole(3, 111), pole(7, 111.007)) is None
    assert first(pole(3, 111), pole(7, 111.001, "创业路")) is None
    assert first(pole(3, 110.499), pole(7, 110.501)) is None
    assert first() is None


@pytest.mark.asyncio
async def test_coordinates_rpc_overlay_and_rollback(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from nanobot.smartlight.errors import SmartLightError
    from nanobot.webui.smartlight_routes import CANVAS_ACTIONS, _dispatch_validated

    code = "江北路003"
    rows = [dict(pole_code=f"江北路{i:03}", road="江北路", cabinet_code="0085", lng=x, lat=24)
            for i, x in ((1, 111), (3, None), (5, 111.002), (7, None), (9, 111.004))]
    rows.append(dict(pole_code="建设路中001", road="建设路中", cabinet_lng=111.5, cabinet_lat=24))

    def sql(req: httpx.Request) -> httpx.Response:
        rid = json.loads(req.content)["request_id"]
        data: list[dict[str, Any]] = []
        if rid == "coordinate-roads":
            data = [{"entries": rows}]
        elif rid == "search-assets":
            data = [{"poles": [rows[1]]}]
        elif rid == "search-alarms":
            data = [_alarm_data()]
        elif "pole" in rid:
            data = [dict(lamp_post_code=code, street_name="江北路")]
        return httpx.Response(200, json={"ok": True, "rows": data})

    def service() -> HezhouSmartLightService:
        return HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql),
                                       diagnosis_transport=httpx.MockTransport(lambda _: httpx.Response(503)))

    svc = service()
    read, write = "smartlight.canvas.coords_preview", "smartlight.canvas.coords_act"
    assert {read, write} <= CANVAS_ACTIONS
    report = await _dispatch_validated(svc, read, {"road": "建设路中"})
    assert report["summary"] == dict(original=3, filled=0, remaining=3, suggested=2, manual=1)
    assert len(report["items"]) == 1 and report["items"][0]["cabinet_lng"] == 111.5
    request = dict(action="set_point", pole_code=code, lng=111.5, lat=24.5)
    with pytest.raises(SmartLightError, match="请在城区地图范围内为单根灯杆点选位置。"):
        await svc.act_canvas_coords(action="set_point", pole_code=code, lng=111.5, lat=0)
    for invalid in [dict(lng=113), dict(lat=0), dict(lng=float("nan")), dict(scope="all"),
                    dict(pole_code="江北路001"), dict(road="建设路中")]:
        with pytest.raises((ValidationError, SmartLightError)):
            await _dispatch_validated(svc, write, request | invalid)
    initial = (await svc.get_canvas_topology(pole_code=code))["poles"][0]
    assert initial["suggested_coord"]["lng"] == 111.001 and not initial["lng"]
    overview = await svc.get_canvas_audit()
    assert next(c["count"] for c in overview["health_cards"] if c["node"] == "pole_coords") == 3
    assert (await _dispatch_validated(svc, write, request))["changed"] == 1
    assert (await svc.act_canvas_coords(action="apply_suggested", scope="all"))["changed"] == 1
    svc.ledger.close()
    svc = service()
    current = (await svc.get_canvas_topology(pole_code=code))["poles"][0]
    assert current["coord_source"] == "map_picked" and current["lng"] == 111.5
    assert (await svc.get_canvas_global_search(query=code))["poles"][0]["lat"] == 24.5
    audit = await svc.get_canvas_audit(health_node="pole_coords")
    assert audit["health_detail"]["total_count"] == 1
    assert "原系统缺位置 3 杆，本页已补填 2 杆，剩余 1 杆待标位置" == next(c["summary"] for c in audit["health_cards"] if c["node"] == "pole_coords")
    assert (await svc.act_canvas_coords(action="restore", pole_code=code))["changed"] == 1
    assert (await svc.act_canvas_coords(action="apply_suggested", pole_code=code))["changed"] == 1
    assert (await svc.act_canvas_coords(action="restore", scope="road", road="江北路"))["changed"] == 2
    assert (await svc.act_canvas_coords(action="apply_suggested", scope="road", road="江北路"))["changed"] == 2
    assert (await svc.act_canvas_coords(action="restore", scope="all"))["summary"]["remaining"] == 3
    svc.ledger.close()


def _alarm_data() -> dict[str, Any]:
    return {
        "underload": [],
        "cabinets": [
            {"alarm_id": "r1", "rtu_id": "c", "rtu_code": "07740085", "control_cabinet_name": "江北路2#",
             "hitch_name": "回路断路", "occur_date": "2026-12-25T20:15:00", "street_name": "江北路",
             "gcj_lng": 111.551239, "gcj_lat": 24.410528},
            {"alarm_id": "r2", "rtu_id": "b", "rtu_code": "07740072", "hitch_name": "支路漏电报警"},
        ],
        "observations": [
            {"alarm_id": "r1", "rturoad_id": "line", "alone_lamp_id": f"a{i}", "branch": 2, "circuit": 4,
             "phase": "A", "before_on": True, "loss_at": "2026-12-25T20:17:00", "energized": False}
            for i in range(1, 53)
        ],
        "lamps": [
            *[{"alarm_id": f"lamp{i}", "origin_tbl": "report", "rtu_id": "c", "rtu_code": "07740085",
               "alone_lamp_id": f"a{i}", "hitch_name": "进缆无电故障", "lamp_post_code": f"江北路{i:03}",
               "occur_time": "2026-12-25 20:17:01"} for i in range(1, 53)],
            {"alarm_id": "LR-5001", "hitch_name": "灯源故障", "lamp_post_code": "建设路018"},
            {"alarm_id": "s", "bucket": "disabled"}, {"alarm_id": "a", "bucket": "recent"},
            {"alarm_id": "l", "bucket": "chronic", "hitch_name": "不在线", "occur_time": "2026-01-01"},
        ],
        "recovered_cabinets": [],
        "recovered": [{"alarm_id": "LA-8001", "item_category": "SELF_RECOVERED", "hitch_name": "灯杆漏电"}],
    }


def test_raw_alarm_snapshot_excludes_active_mirrors_and_keeps_newest_per_arm() -> None:
    for query in (build_alarm_snapshot_sql(), Q1_1_COCKPIT_SUMMARY):
        recovered = " ".join(query.split("self_recovered_lamp AS (")[1].split("\n)")[0].split())
        assert "SELECT DISTINCT ON (" in recovered
        assert "COALESCE(NULLIF(lp.lamp_post_code, ''), la.hitch_alarm_id)" in recovered
        assert "WHERE la.alarm_state = 1 AND NOT EXISTS" in recovered
        assert "FROM merged_active_lamp_alarms m WHERE m.lamp_post_code <> ''" in recovered
        assert "m.lamp_post_code = COALESCE(lp.lamp_post_code, '')" in recovered
        assert "m.hitch_dic_id = COALESCE(la.hitch_dic_id, '')" in recovered
        effect = "COALESCE(la.lamp_effect_id, al.lamp_effect_id, '')"
        assert f"m.lamp_effect_id = '' OR {effect} = '' OR m.lamp_effect_id = {effect}" in recovered
        order = recovered.split("ORDER BY ")[1]
        assert "COALESCE(la.hitch_dic_id, '')" in order and effect in order
        assert order.endswith("COALESCE(la.conduct_date, la.last_date) DESC NULLS LAST, la.hitch_alarm_id")
    assert "COUNT(*) FROM self_recovered_lamp) AS self_recovered_lamp_alarms" in Q1_1_COCKPIT_SUMMARY


async def test_raw_alarm_breakdown_counts_all_sources_before_filtering(tmp_path: Path) -> None:
    data = _alarm_data()
    data["recovered"].extend([
        {"alarm_id": "past-1", "item_category": "SELF_RECOVERED", "hitch_name": "灯源故障（htch010）"},
        {"alarm_id": "past-2", "item_category": "SELF_RECOVERED", "hitch_name": " HTCH045 "},
    ])
    data["recovered_cabinets"] = [
        {"alarm_id": "past-3", "occur_date": "2026-12-24 06:00:00", "rtu_id": "x", "hitch_name": "回路断路", "conduct_statue": 1},
        {"alarm_id": "past-4", "occur_date": "2026-12-24 06:00:00", "rtu_id": "y", "hitch_name": None, "conduct_statue": 1},
    ]
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    result = await svc.get_canvas_alarms(filter="cabinet")
    funnel = result["funnel"]
    assert next(c for c in result["clusters"] if c["alarm_name"] == "回路断路")["alarm_first_at"] == "2026-12-25 20:15:00"
    counts = funnel["raw_breakdown"]
    assert counts["lamp_types"] == [
        {"name": "进缆无电故障", "count": 52}, {"name": "单灯告警", "count": 3},
        {"name": "灯源故障", "count": 2}, {"name": "不在线", "count": 1}, {"name": "灯杆漏电", "count": 1},
    ]
    assert counts["cabinet_types"] == [
        {"name": "回路断路", "count": 2}, {"name": "支路漏电报警", "count": 1}, {"name": "配电箱告警", "count": 1},
    ]
    assert sum(x["count"] for x in counts["lamp_types"]) == counts["lamp_total"] == 59
    assert sum(x["count"] for x in counts["cabinet_types"]) == counts["cabinet_total"] == 4
    assert counts["lamp_total"] + counts["cabinet_total"] == funnel["raw_total"] == 63
    assert (funnel["raw_total"] - funnel["non_dispatch"] - funnel["clustered_lamp_alarms"]
            - funnel["plan_total"]) == funnel["actionable_events"]


@pytest.mark.asyncio
async def test_invalid_alarm_payload_cannot_silently_zero_counts() -> None:
    def sql(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "rows": [{**_alarm_data(), "lamps": "[truncated"}]})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(sql))
    with pytest.raises(SmartLightError, match="完整告警清单"):
        await svc.get_canvas_alarms()


def test_alarm_attribution_requires_physical_evidence() -> None:
    from nanobot.smartlight.alarm_evidence import correlate

    data = _alarm_data()
    cab, events, obs = data["cabinets"], data["lamps"][:10], data["observations"]
    for idx, name in enumerate(["灯杆漏电", "疑似漏电", "过流报警", "灯源故障"]):
        events[idx]["hitch_name"] = name
    events[4]["occur_time"] = "2026-12-24 20:15:01"
    events[5]["occur_time"] = "2026-12-25 20:45:01"
    events[6]["alone_lamp_id"] = "another-line"
    events[7]["alone_lamp_id"] = None
    obs[8]["loss_at"] = None
    boxes, lamps = correlate(cab, events, obs, set())
    assert len(lamps) == 9 and boxes[0]["linked"][0]["alarm_id"] == "lamp10"
    assert "第2支路A相第4回路" in boxes[0]["evidence"] and "20:17:00" in boxes[0]["evidence"]
    assert len(correlate(cab, events, obs, {"r1"})[1]) == 10
    obs[0]["powered"] = True
    boxes, lamps = correlate(cab, events, obs, set())
    assert len(lamps) == 10 and not boxes[0]["linked"]
    assert "互感器" in boxes[0]["evidence"] and "10条独立单灯待办" in boxes[0]["evidence"]


async def test_pole_patrol_history_alignment_and_local_archive(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from nanobot.webui.smartlight_routes import CANVAS_ACTIONS, _dispatch_validated

    code = "城西路（八达路段）006"
    arm = dict(alone_lamp_id="main", lamp_effect_name="主道灯", lamp_type_name="LED灯", rated_w=60,
               cop_date="2026-12-29 06:13:56", measured_dimming=None, dimming_value=100,
               active_power_w=32.21, is_switch_on=100)
    pole = dict(lamp_post_id="post", lamp_post_code=code, street_name="城西路", rtu_code="07740044",
                control_cabinet_code="0044", control_cabinet_name="爱民南路", arms=[arm, dict(
                    arm, alone_lamp_id="side", lamp_effect_name="辅道灯", measured_dimming=100)])
    outage = dict(alarm_id="report", origin_tbl="report", lamp_post_code=code, alone_lamp_id="main", rtu_code="07740044",
                  hitch_name="进缆无电故障", occur_time="2026-11-17 05:18:14", last_seen_time="2026-12-29 06:16:42")
    low = dict(outage, alarm_id="low", origin_tbl="live", hitch_name="欠流报警", rated_w=60, voltage=225,
               active_power=32.21, lamp_isp=0.15, is_switch_on=100, sample_at=arm["cop_date"],
               occur_time="2026-12-29 00:10:14", last_seen_time=arm["cop_date"])
    sample = dict(alone_lamp_id="main", switch_on=True, voltage_v=233.4, current_a=0.15, active_w=32.21, dimming=50)
    samples = [dict(sample, cop_date=t) for t in ["2026-11-17T05:14:06", "2026-12-29T00:10:14", arm["cop_date"]]]
    samples.insert(1, dict(sample, alone_lamp_id="side", cop_date=low["occur_time"], active_w=0))

    def sql(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        key, text = body["request_id"], body["sql"]
        rows: list[dict[str, Any]] = []
        if key == "patrol-pole" or ("canvas-topo" in key and "pole" in key):
            rows = [pole]
        elif key == "topology-dimming":
            assert "TIMESTAMP '2026-12-29 06:13:56'" in text and "side" not in text and "NOW()" not in text
            assert "h.cop_date = requested.stamp" in text
            rows = [{"alone_lamp_id": "main", "cop_date": arm["cop_date"], "dimming": 50}]
        elif key == "patrol-alarm-params":
            assert all(code in text for code in ("htch002", "htch003", "htch006", "htch019",
                                                  "htch041", "htch042", "htch054", "htch055"))
            rows = [{"param_code": "htch003-ledHid-1-lampPower", "param_value": "100"},
                    {"param_code": "htch003-ledHid-1-current", "param_value": "0.17"}]
        elif key == "patrol-history":
            assert "NULLIF(power_factor, -1) AS power_factor" in text
            assert "FROM sl.l_his_coplog" in text and "lamp_post_id = 'post'" in text
            assert "is_online" not in text and "NOW()" not in text and "NULLIF(dimming_value, -1)" in text
            assert "TIMESTAMP '2026-12-28 20:00:00'" in text and "TIMESTAMP '2026-12-29 20:00:00'" in text
            if "2026-11-17" in text:
                assert "04:48:14" in text and "05:48:14" in text
            rows = [{"samples": samples}]
        elif key.endswith("alarms"):
            rows = [{**_alarm_data(), "snapshot_at": "2026-12-29 20:00:00", "lamps": [outage, low]}]
        elif key == "canvas-topo-sun":
            rows = [{"is_daytime_cut": True}]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql),
                                 clock=lambda: datetime.fromisoformat("2026-12-29T12:00:00+00:00"))
    rpc = "smartlight.canvas.pole_patrol"
    assert rpc in CANVAS_ACTIONS
    for payload in [{}, {"pole_code": " "}, {"pole_code": code, "hours": 25}, {"pole_code": code, "hours": "24"}]:
        with pytest.raises(ValidationError):
            await _dispatch_validated(svc, rpc, payload)
    result = await _dispatch_validated(svc, rpc, {"pole_code": code})
    assert result["cabinet_code"] == "0044" and result["hours"] == 24
    assert len(result["arms"][0]["points"]) == 2
    assert result["arms"][1]["points"][0]["event_kind"] == "normal"
    events = {e["event_id"]: e for e in result["alarms"]}
    assert events["PLAN-low"]["tag"] == "调光引起低电流" and "0.15A" in result["verdict_text"]
    assert "≤ 0.17A" in events["PLAN-low"]["trigger_rule"]
    assert events["LAMP-report"]["nearest_point_ts"] == arm["cop_date"]
    assert "05:14:06" in events["LAMP-report"]["trigger_snapshot"]
    assert "32.21W" in events["LAMP-report"]["refresh_snapshot"]
    topo = await svc.get_canvas_topology(pole_code=code)
    assert [(a["dimming"], a["dimming_measured"]) for a in topo["poles"][0]["arms"]] == [(50, True), (100, True)]
    with pytest.raises(SmartLightConflictError):
        await svc.dispose_canvas_alarms(local_pole="另一杆", event_ids=list(events))
    with pytest.raises(SmartLightConflictError):
        await svc.dispose_canvas_alarms(local_pole=code, event_ids=["CAB-07740085"])
    archived = await _dispatch_validated(svc, "smartlight.canvas.alarms_dispose",
                                         {"event_ids": list(events), "local_pole": code})
    assert archived["rehearsal"] and archived["raw_archived"] == 2
    assert not (await svc.get_canvas_pole_patrol(pole_code=code))["alarms"]
    visible = build_q2_2_poles_sql(pole_code=code, disposed_alarm_ids=["archived-id"])
    before, merged = visible.split("merged_active_lamp_alarms AS")
    assert "archived-id" not in before.split("active_lamp_rep_dedup AS")[1]
    assert "FROM active_lamp_rep_dedup WHERE alarm_id NOT IN ('archived-id')" in merged
    assert "FROM active_lamp_live_only WHERE alarm_id NOT IN ('archived-id')" in merged


@pytest.mark.parametrize("main_state", [0, 1])
async def test_patrol_merge_live_round_before_history_query(tmp_path: Path, main_state: int) -> None:
    code = "江北路206"
    pole = dict(lamp_post_id="post206", lamp_post_code=code, street_name="江北路", rtu_code="07740085",
                gcj_lng=111.55, gcj_lat=24.4, arms=[
                    dict(alone_lamp_id=key, lamp_effect_name=effect, lamp_type_name="LED灯", rated_w=90)
                    for key, effect in [("main", "主道灯"), ("side", "辅道灯")]
                ])
    base = dict(lamp_post_code=code, hitch_dic_id="htch007", hitch_name="灯源异常灭灯",
                rtu_code="07740085", last_seen_time="2026-12-31 06:38:05")
    main = dict(base, alone_lamp_id="main", lamp_effect_name="主道灯")
    side = dict(base, alone_lamp_id="side", lamp_effect_name="辅道灯")
    reports = [
        dict(main, alarm_id="r1", origin_tbl="report", occur_time="2026-12-01 18:00:02"),
        dict(side, alarm_id="r2", origin_tbl="report", occur_time="2026-12-07 04:00:27"),
    ]
    live = [
        dict(main, alarm_id="l1", alarm_state=main_state, occur_time="2026-12-15 18:08:45"),
        dict(side, alarm_id="l2", alarm_state=1, occur_time="2026-12-31 04:00:09"),
    ]
    # The shared snapshot omits the shadowed current row, but includes non-current rows.
    recovered = [dict(r, origin_tbl="live", item_category="SELF_RECOVERED") for r in live if r["alarm_state"]]
    snapshot = dict(cabinets=[], observations=[], recovered_cabinets=[], underload=[], lamps=reports,
                    recovered=recovered, snapshot_at="2026-12-31 20:00:00")
    calls: list[str] = []

    def sql(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        rid, text = body["request_id"], body["sql"]
        calls.append(rid)
        rows: list[dict[str, Any]] = []
        if rid == "patrol-pole":
            rows = [pole]
        elif rid == "patrol-live":
            assert "FROM sl.l_hitch_alarm la" in text and "la.lamp_post_id = 'post206'" in text
            assert "la.alarm_state IN (0, 1)" in text and "la.alarm_add_date" in text
            rows = live + [dict(main, alarm_id="disposed", alarm_state=0, hitch_dic_id="htch050",
                                hitch_name="灯杆漏电", occur_time="2026-10-01 01:30:00"),
                           dict(side, alarm_id="archived", alarm_state=1, hitch_dic_id="htch003",
                                hitch_name="欠流报警", occur_time="2026-10-02 01:30:00")]
        elif rid.endswith("alarms"):
            rows = [snapshot]
        elif rid == "patrol-history":
            assert "patrol-live" in calls and "2026-10-" not in text
            assert "2026-12-15 17:38:45" in text and "2026-12-15 18:38:45" in text
            assert "2026-12-01" not in text and "2026-12-07" not in text
            rows = [{"samples": [
                dict(alone_lamp_id="main", cop_date="2026-12-15 18:08:44", voltage_v=231, current_a=0.2,
                     switch_on=False, power_factor=0.43, active_w=21.8),
                dict(alone_lamp_id="side", cop_date="2026-12-31 04:00:10", active_w=0),
            ]}]
        elif rid == "patrol-alarm-params":
            rows = [{"param_code": "htch006-ledHidLamp-" + key, "param_value": value} for key, value in (
                ("lampPower-1", 100), ("voltage-1", 80), ("lampIsp-1", 0.05), ("powerFactor-1", 0.5),
            )]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql),
                                 clock=lambda: datetime.fromisoformat("2026-12-31T12:00:00+00:00"))
    svc._ledger.mark_alarms_disposed([("disposed", 1), ("REC-archived", 1)], disposed_at="2026-12-31 07:30:00")
    result = await svc.get_canvas_pole_patrol(pole_code=code)
    assert len(result["alarms"]) == 2
    first, second = result["alarms"]
    assert first["event_id"] == "LAMP-r1" and first["alarm_id"] == "r1" and first["archivable"]
    assert first["first_at"] == "2026-12-15 18:08:45" and first["pending_days"] == 16
    assert first["report_first_at"] == "2026-12-01 18:00:02" and first["report_pending_days"] == 30
    assert first["live_state"] == ("active" if main_state == 0 else "non_current")
    assert "18:08:44" in first["trigger_snapshot"] and "功率因数 0.43" in first["trigger_rule"]
    assert first["trigger_points"][0]["cop_date"] == "2026-12-15 18:08:44"
    assert second["event_id"] == "LAMP-r2" and second["archivable"]
    assert second["first_at"] == "2026-12-31 04:00:09" and second["pending_days"] == 0
    assert second["report_first_at"] == "2026-12-07 04:00:27" and second["report_pending_days"] == 24
    assert second["live_state"] == "non_current" and not second["non_current"]
    assert all(a["source_mode"] == "both" and a["last_at"] == base["last_seen_time"] for a in (first, second))
    cached = svc._recent_alarm_snapshot()
    assert cached and len(cached["patrol_alarms"][code]) == 2 + len(recovered)
    assert cached["patrol_alarms"][code][0]["occur_time"] == reports[0]["occur_time"]


def test_patrol_merge_preserves_source_ownership_round_boundaries_and_history() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    end = datetime(2026, 12, 31, 20)
    arm = dict(alone_lamp_id="m", lamp_effect_name="主道灯")
    report = dict(origin_tbl="report", alarm_id="r", hitch_name="灯源异常灭灯", lamp_effect_name="主道灯",
                  occur_time="2026-12-31 04:00:00", last_seen_time="2026-12-31 06:00:00",
                  event_id="PLAN-r", archivable=True)
    live = dict(arm, origin_tbl="live", alarm_id="l", hitch_name="灯源异常灭灯", hitch_dic_id="htch007",
                occur_time="2026-12-31 04:00:59", last_seen_time="2026-12-31 05:00:00", alarm_state=1)
    past = dict(live, historical=True, cleared_time="2026-12-31 06:30:00")

    def patrol(*alarms: dict[str, Any]) -> dict[str, Any]:
        return assemble_patrol({}, [arm], list(alarms), [], end - timedelta(days=1), end)

    data = patrol(dict(live, event_id="REC-l"), report, live, past)
    assert len(data["alarms"]) == len(data["past_alarms"]) == 1
    card = data["alarms"][0]
    assert card["report_first_at"] is None and card["report_pending_days"] is None
    assert card["last_at"] == report["last_seen_time"] and card["event_id"] == "PLAN-r"
    assert card["live_event_id"] == "REC-l"
    boundary = patrol(report, dict(live, occur_time="2026-12-31 04:01:00"))["alarms"][0]
    assert boundary["report_first_at"] == report["occur_time"] and boundary["report_pending_days"] == 0
    only_report = patrol(report)["alarms"][0]
    assert only_report["source_mode"] == "report_only" and only_report["report_first_at"] is None
    assert only_report["first_at"] == report["occur_time"] and not only_report["non_current"]
    only_live = patrol(live)["alarms"][0]
    assert only_live["source_mode"] == "live_only" and only_live["live_state"] == "non_current"
    assert only_live["non_current"] and only_live["report_first_at"] is None
    assert len(patrol(report, dict(live, hitch_dic_id="htch003", hitch_name="欠流报警"))["alarms"]) == 2


def test_patrol_night_segments_and_latest_dimming() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    arm = dict(alone_lamp_id="one", lamp_effect_name="主道灯")
    start = datetime(2026, 12, 30, 23, 30)

    def verdict(*points: tuple[int, int | None]) -> str:
        samples = [dict(arm, cop_date=start + timedelta(minutes=minute), dimming=dim,
                        voltage_v=226, switch_on=True, active_w=42) for minute, dim in points]
        return assemble_patrol({}, [arm], [], samples, start, start + timedelta(hours=48))["verdict_text"]

    first = [(0, 100), (20, 70), (40, 70)]
    assert verdict(*first) == "主道灯 12-30 23:30 至 12-31 00:10，3 次巡测均有亮灯记录，调光 100% → 70%。"
    both = verdict(*first, (1320, 80), (1330, 60))
    assert "主道灯共 5 次巡测均有亮灯记录（分 2 段：12-30 23:30 至 12-31 00:10 3 次；12-31 21:30~21:40 2 次）" in both
    assert "调光 80% → 60%" in both and "100%" not in both and "另有" not in both
    assert "调光 100% → 70%" in verdict(*first, (1320, None))
    many = verdict(*first, (100, 90), (200, 75), (1320, 60))
    assert "共 4 段，最近两段" in many and "12-30" not in many and "12-31 02:50" in many and "12-31 21:30" in many


def test_patrol_unresolved_safety_first_then_newest_in_each_group() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    start = datetime(2026, 12, 31, 19)
    alarms = [
        dict(alarm_id="inactive", hitch_name="欠流报警", occur_time=start + timedelta(hours=4), non_current=True),
        dict(alarm_id="active", hitch_name="欠流报警", occur_time=start + timedelta(hours=2)),
        dict(alarm_id="leak", hitch_name="灯杆漏电", occur_time=start, non_current=True),
        dict(alarm_id="refresh", hitch_name="单灯欠压", occur_time=start, last_seen_time=start + timedelta(hours=3)),
        dict(alarm_id="over", hitch_name="过流报警", occur_time=start + timedelta(hours=1)),
        dict(alarm_id="past", hitch_name="接地报警", occur_time=start, historical=True),
    ]
    data = assemble_patrol({}, [], alarms, [], start, start + timedelta(hours=5))
    assert [a["alarm_id"] for a in data["alarms"]] == ["over", "leak", "refresh", "active", "inactive"]
    assert [a["alarm_id"] for a in data["past_alarms"]] == ["past"]


@pytest.mark.parametrize(("clock", "seconds_before", "matched"), [
    ("06:24", 13 * 60, True),
    ("06:24", 25 * 60, False),
    ("23:00", 13 * 60, False),
    ("06:00", 20 * 60, True),
    ("07:59", 20 * 60 + 1, False),
    ("08:00", 13 * 60, False),
    ("06:24", -1, False),
])
def test_morning_power_loss_patrol_window(clock: str, seconds_before: int, matched: bool) -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    last = datetime.fromisoformat(f"2027-01-01 {clock}")
    arm = dict(alone_lamp_id="main")
    alarm = dict(arm, alarm_id="cut", hitch_name="进缆无电故障", hitch_dic_id="htch074",
                 occur_time=last, last_seen_time=last)
    sample = dict(arm, cop_date=last - timedelta(seconds=seconds_before), voltage_v=234.8, active_w=43.67, switch_on=1)
    result = assemble_patrol({}, [arm], [alarm], [sample], last - timedelta(hours=1), last + timedelta(minutes=1))
    event, = result["alarms"]
    assert event["tag"] == ("清晨刷新待核" if matched else "待现场复核")
    if matched:
        assert event["reason"] == "刷新前仍亮灯，可能与清晨关灯有关。缺少分闸反馈，不能认定为误报。"


def test_midnight_patrol_off_position_and_night_schedule_evidence() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    arm = dict(alone_lamp_id="side")
    first = datetime(2027, 1, 1)

    def assess(name: str, *, hour: int = 0, seconds: int = 0, **readings: Any) -> dict[str, Any]:
        stamp = first.replace(hour=hour)
        alarm = dict(arm, alarm_id="one", hitch_name=name, occur_time=stamp, last_seen_time=stamp + timedelta(hours=8))
        sample = dict(arm, cop_date=stamp + timedelta(seconds=seconds), voltage_v=227.5, current_a=0.4,
                      active_w=89.18, switch_on=1, dimming=100, power_factor=0.98)
        sample.update(readings)
        return assemble_patrol({}, [arm], [alarm], [sample], stamp - timedelta(hours=1),
                               stamp + timedelta(hours=9))["alarms"][0]

    zero = dict(active_w=0, current_a=0)
    assert assess("灯源异常灭灯", **zero, dimming=0)["tag"] == "有电但处于关灯状态"
    assert assess("灯源异常灭灯", **zero, switch_on=0)["tag"] == "有电但处于关灯状态"
    assert assess("灯源异常灭灯", **zero)["tag"] == "有电但无电流"
    assert assess("灯杆漏电", **zero, dimming=0)["tag"] == "安全隐患"
    name = "灯源异常亮灯"
    event = assess(name)
    assert event["tag"] == "夜间计划待核" and "89.18W" in event["reason"] and "调光 100%" in event["reason"]
    assert assess(name, hour=18, seconds=600)["tag"] == "夜间计划待核"
    assert assess(name, hour=5, seconds=-600, dimming=None)["tag"] == "夜间计划待核"
    for hour, seconds in [(6, 0), (17, 0), (0, 601), (0, -601)]:
        assert assess(name, hour=hour, seconds=seconds)["tag"] == "待现场复核"
    assert assess(name, switch_on=0)["tag"] == "待现场复核"


def test_patrol_switch_rules_compare_first_sample_on_the_correct_arm() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    stamp = datetime(2026, 12, 31, 6, 36, 57)
    arm = dict(alone_lamp_id="side", lamp_type_name="LED灯", lamp_effect_name="辅道灯", rated_w=50)
    sample = dict(alone_lamp_id="side", cop_date=stamp, voltage_v=226.5, current_a=0.22,
                  active_w=23.92, switch_on=False, power_factor=0.48, dimming=50)
    alarm = dict(alarm_id="off", alone_lamp_id="side", hitch_dic_id="htch007", hitch_name="灯源异常灭灯",
                 occur_time=stamp, last_seen_time=stamp + timedelta(minutes=10))
    params = {
        "htch006-ledHidLamp-lampPower-1": "100", "htch006-ledHidLamp-voltage-1": "80",
        "htch006-ledHidLamp-lampIsp-1": "0.05", "htch006-ledHidLamp-powerFactor-1": "0.5",
        "htch006-ledHidLamp-voltage-2": "95", "htch006-ledHidLamp-lampIsp-2": "0.1",
        "htch006-ledHidLamp-powerFactor-2": "0.65",
    }
    start, end = stamp - timedelta(hours=1), stamp + timedelta(hours=1)
    data = assemble_patrol(
        {"pole_code": "贺州大道134"}, [dict(arm, alone_lamp_id="main", lamp_effect_name="主道灯"), arm],
        [alarm, dict(alarm, alarm_id="leak", hitch_dic_id="htch050", hitch_name="灯杆漏电")],
        [dict(sample, alone_lamp_id="main", power_factor=0.95, switch_on=True), sample,
         dict(sample, cop_date=alarm["last_seen_time"], power_factor=0.5, switch_on=True)],
        start, end, alarm_params=params,
    )
    assert data["arms"][1]["points"][0]["power_factor"] == 0.48
    leak, off = data["alarms"]
    assert off["trigger_snapshot"] == "12-31 06:36:57 / 226.5V / 0.22A / 23.92W / 功率因数 0.48 / 调光 50%"
    assert "功率因数 0.50" in off["refresh_snapshot"]
    assert "电压 > 80V、电流 ≥ 0.05A、功率因数 ≥ 0.50" in off["trigger_rule"]
    assert "功率因数 0.48 低于 0.50" in off["trigger_rule"] and "23.92W" in off["trigger_rule"]
    assert off["tag"] == "功率因数偏低"
    assert leak["trigger_rule"] is None and leak["tag"] == "安全隐患" and data["verdict_tone"] == "err"

    for changed in (dict(power_factor=0.5), dict(voltage_v=80), dict(current_a=0), dict(active_w=0),
                    dict(power_factor=None), dict(switch_on=True)):
        result = assemble_patrol({}, [arm], [alarm], [dict(sample, **changed)], start, end, alarm_params=params)
        assert result["alarms"][0]["tag"] != "功率因数偏低"
    on = dict(alarm, hitch_dic_id="htch006", hitch_name="灯源异常亮灯")
    large = assemble_patrol({}, [dict(arm, rated_w=150)], [on], [sample], start, end, alarm_params=params)
    assert "电压 > 95V、电流 ≥ 0.1A、功率因数 ≥ 0.65" in large["alarms"][0]["trigger_rule"]
    missing = assemble_patrol({}, [arm], [alarm], [dict(sample, power_factor=None)], start, end)
    assert missing["alarms"][0]["trigger_rule"] is None
    assert "功率因数" not in missing["alarms"][0]["trigger_snapshot"]


def test_patrol_thresholds_by_family_missing_settings_and_safety_priority() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    when = datetime(2026, 12, 31, 6)
    arm = dict(alone_lamp_id="a", lamp_type_name="LED灯", rated_w=50)
    sample = dict(alone_lamp_id="a", cop_date=when, voltage_v=232, current_a=0.03, power_factor=0.4, active_w=6)
    params = {
        "htch002-ledHid-1-lampPower": 45, "htch002-ledHid-2-current": 1.7,
        "htch003-ledHid-1-lampPower": 55, "htch003-ledHid-1-current": 0.08,
        "htch041-maxVoltage": 251, "htch042-minVoltage": 182,
        "htch054-overLoadRate-ledHidCosmoPolis": 1.3, "htch055-lowLoadRate-ledHidCosmoPolis": 0.72,
        "htch019-ledHid-voltage": 102, "htch019-ledHid-minLampIsp": 0, "htch019-ledHid-maxLampIsp": 0.06,
        "htch019-ledHid-minPowerFactor": "0", "htch019-ledHid-maxPowerFactor": 0.55,
    }
    names = {"002": "过流报警", "003": "欠流报警", "041": "单灯过压", "042": "单灯欠压",
             "054": "单灯过载", "055": "单灯欠载", "019": "灯源故障", "074": "进缆无电故障"}
    alarms = [dict(alarm_id=k, hitch_dic_id="htch" + k, hitch_name=v, occur_time=when) for k, v in names.items()]
    data = assemble_patrol({}, [arm], alarms, [sample], when, when + timedelta(hours=1),
                           alarm_params=[{"param_code": k, "param_value": v} for k, v in params.items()])
    rules = {a["alarm_id"]: a["trigger_rule"] for a in data["alarms"]}
    assert "≥ 1.7A" in rules["002"] and "0.03A" in rules["002"]
    assert data["alarms"][0]["tag"] == "安全隐患" and "现场复核" in data["alarms"][0]["reason"]
    assert "≤ 0.08A" in rules["003"] and "0.03A" in rules["003"]
    assert "> 251V" in rules["041"] and "232V" in rules["041"]
    assert "< 182V" in rules["042"] and "232V" in rules["042"]
    assert "额定 × 1.3" in rules["054"] and "65W" in rules["054"] and "6W" in rules["054"]
    assert "额定 × 0.72" in rules["055"] and "36W" in rules["055"]
    assert all(part in rules["019"] for part in ("102V", "0.06A", "0.55", "电流偏低", "功率因数偏低"))
    assert rules["074"] is None
    assert "htch" not in str(rules.values())

    stamp = when
    alarms = [dict(alarm_id=name, hitch_name=name, occur_time=stamp)
              for name in ("欠流报警", "灯源故障", "灯源异常亮灯", "单灯过载")]
    sample = dict(alone_lamp_id="a", cop_date=stamp, voltage_v=222, current_a=0.19, power_factor=0.55)
    params = {
        "htch003-sodium-1-lampPower": 250, "htch003-sodium-2-maxLampPower": 250,
        "htch003-sodium-2-minLampPower": 300, "htch003-sodium-2-current": 0.4,
        "htch019-sodiumLamp-voltage-2": 156, "htch019-sodiumLamp-lampIsp-2": 0.22,
        "htch019-sodiumLamp-minPowerFactor-2": 0.16, "htch019-sodiumLamp-maxPowerFactor-2": 1,
        "htch006-cosmoPolis-voltage": 119, "htch006-cosmoPolis-lampIsp": 0.07,
        "htch006-cosmoPolis-powerFactor": 0.46, "htch054-overLoadRate-other": 1.4,
    }

    def rules(kind: str) -> list[Any]:
        arm = dict(alone_lamp_id="a", lamp_type_name=kind, rated_w=280)
        data = assemble_patrol({}, [arm], alarms, [sample], stamp, stamp + timedelta(hours=1), alarm_params=params)
        return [a["trigger_rule"] for a in data["alarms"]]

    sodium = rules("高压钠灯")
    assert "≤ 0.4A" in sodium[0] and "电流 ≤ 0.22A" in sodium[1]
    assert "功率因数 ≥ 0.46" in rules("白钠灯")[2]
    assert "392W" in rules("节能灯")[3]
    assert rules("") == rules("LED灯") == [None] * 4


def test_patrol_missing_readings_and_historical_switches() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    arm = {"alone_lamp_id": "a", "lamp_effect_name": "主道灯"}
    first = {"alarm_id": "a1", "occur_time": "2026-12-29 00:10:00", "hitch_name": "欠流报警"}
    start, end = datetime(2026, 12, 28), datetime(2026, 12, 30)
    missing = assemble_patrol({}, [arm], [first], [], start, end)
    assert "亮灭待核" in missing["verdict_text"] and missing["alarms"][0]["nearest_point_ts"] is None
    samples = [{**arm, "cop_date": f"2026-12-29 00:{minute}:00", "dimming": dim}
               for minute, dim in [("00", 100), ("10", 60), ("25", 50)]]
    history = assemble_patrol({}, [arm], [dict(first, historical=True)], samples, start, end)
    assert not history["alarms"] and history["hours"] == 48
    assert [p["event_kind"] for p in history["arms"][0]["points"]] == ["normal", "alarm", "switch"]
    assert history["past_alarms"][0]["nearest_point_ts"] == first["occur_time"]


def _noise_card_sql(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    lamp = dict(rtu_code="8091", street_name="滨河路", has_pole=True, lamp_post_code="滨河路051",
                rtu_name="滨河路北箱", occur_time="2026-12-29 19:15:00", dark_arm=False, voltage=227,
                active_power=198, lamp_isp=0.91, sample_at="2026-12-30 06:15:00", is_switch_on=1)
    over = dict(lamp, alarm_id="watts", hitch_dic_id="htch002", hitch_name="过流报警", rated_w=100,
                alone_lamp_id="arm", lamp_effect_name="主道灯")
    cabinet = dict(rtu_code="8095", control_cabinet_name="环城路南箱", street_name="环城路",
                   occur_date="2026-12-29 21:10:00", hitch_dic_id="htch017", hitch_name="回路断路")
    hours = ["29 06:05", "29 06:15", "30 05:50", "30 06:05", "30 06:15"]
    if body["request_id"] == "alarm-patrol":
        phases = [dict(rtu_id=owner, cop_date=f"2026-12-{hour}:00", road_realy_ids="2", road_ids="3",
                       road_power_types="B", road_isps=amps, road_rating_isps="6", u_b=228)
                  for owner, amps in [("empty", "0"), ("over", "11")] for hour in hours]
        result = dict(phases=phases, heads=[dict(over, cop_date=f"2026-12-{hour}:00", dimming=100) for hour in hours])
    elif body["request_id"] == "alarm-cut":
        result = dict(samples=[dict(alone_lamp_id="cut", cop_date="2026-12-30 06:09:00",
                                    voltage=229, active_power=71, is_switch_on=1)])
    else:
        cut = dict(lamp, hitch_dic_id="htch074", hitch_name="进缆无电故障", alarm_sunrise="06:33")
        stale = dict(lamp, origin_tbl="report", hitch_dic_id="htch019", hitch_name="灯源故障", alone_lamp_id="stale")
        orphan = dict(rtu_code="8094", has_pole=False, hitch_dic_id="htch028", hitch_name="不在线",
                      occur_time="2026-12-26 19:00:00", street_name="新桥路")
        lamps = [over, dict(stale, alarm_id="old"), dict(stale, alarm_id="old2", lamp_post_code="滨河路052",
                 hitch_dic_id="htch007", hitch_name="灯源异常灭灯"),
                 dict(cut, alarm_id="cut", alone_lamp_id="cut", lamp_post_code="滨河路060", last_seen_time="2026-12-30 06:12:00"),
                 dict(orphan, alarm_id="lost", orphan_controller="C431"),
                 dict(orphan, alarm_id="bind", orphan_controller="C432", is_online=1),
                 dict(orphan, alarm_id="sample", orphan_controller="C433", sample_at="2026-12-29 18:20:00", voltage=220),
                 dict(orphan, alarm_id="report", orphan_controller="C434", hitch_name="欠流报警", hitch_dic_id="htch003"),
                 dict(orphan, alarm_id="danger", hitch_name="灯杆漏电", hitch_dic_id="htch050")]
        lamps.extend(dict(cut, alarm_id=f"batch{i}", lamp_post_code=f"滨河路0{i}", planned_off="06:25",
                          last_seen_time="2026-12-30 05:47:24") for i in range(5))
        lamps.extend(dict(lamp, alarm_id=f"light{i}", lamp_post_code=f"滨河路1{i}", hitch_dic_id="htch006",
                          hitch_name="灯源异常亮灯", alarm_sunrise="06:30", occur_time=f"2026-12-30 06:{30+i}:00",
                          last_seen_time=f"2026-12-30 06:{30+i}:00") for i in [6, 12, 15, 18, 23])
        cabinets = [dict(cabinet, alarm_id="empty", rtu_id="empty", hitch_intro="回路断路(2-B-3)"),
                    dict(cabinet, alarm_id="wire", hitch_intro="回路断路(1-C-2)"),
                    dict(cabinet, alarm_id="over", rtu_id="over", rtu_code="8096", control_cabinet_name="环城路北箱",
                         hitch_dic_id="htch068",
                         hitch_name="回路过电流", hitch_intro="回路过电流(2-B-3|11/6)")]
        cabinets.extend(dict(cabinet, alarm_id=key, rtu_code=code, control_cabinet_name=name,
                             hitch_dic_id="htch057", hitch_name="相欠电流", hitch_intro="相欠电流(A|3/10)",
                             sunrise="06:34", sunset="18:45", occur_date=f"2026-12-{stamp}:00")
                        for key, code, name, stamp in [("dawn", "8092", "环城路西箱", "30 06:20"),
                                                       ("dusk", "8093", "环城路东箱", "29 18:52")])
        result = dict(snapshot_at="2026-12-30 10:00:00", night_start="2026-12-29 18:45:00", night_end="2026-12-30 06:30:00",
                      lamps=lamps, cabinets=cabinets, observations=[], recovered=[], recovered_cabinets=[],
                      grey_zone_min=3, daylit_delay_cfg={"delay_time": 6, "delay_time_enable": "0"},
                      underload=[dict(alarm_id=key, address=addr, heads=n, lit=n, lost=False) for key, addr, n in
                                 [("wire", "1-C-2", 8), ("over", "2-B-3", 6), ("empty", "2-B-3", 0)]])
    return httpx.Response(200, json={"ok": True, "rows": [result]})


async def test_noise_cards_independent_actions(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from nanobot.webui.smartlight_routes import _dispatch_validated

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(_noise_card_sql))
    data = await svc.get_canvas_alarms()
    events = {r["event_id"]: r for r in data["clusters"]}
    assert [events["PLAN-" + k]["ledger_sub"] for k in ("watts", "empty", "over", "wire")] == ["2A", "2B", "2C", "2C"]
    assert events["PLAN-wire"]["ledger_kind"] == "wiring" and "屏蔽" not in events["PLAN-wire"]["recommendation"]
    assert events["PLAN-old"]["lit_v"] == 227
    assert events["PLAN-dawn"]["diff_min"] == 14 and events["PLAN-cut"]["diff_min"] == 21
    groups = data["noise_groups"]
    assert groups[1]["card_analysis"]["wiring_count"] == 1
    assert groups[4]["card_analysis"]["boxes"][0]["early_min"] == 38
    assert groups[5]["card_analysis"]["default_delay_min"] == 20
    assert groups[6]["card_analysis"]["sub_7b_count"] == 3
    assert groups[6]["keep_items"][0]["event_id"] == "LAMP-danger"
    rpc = "smartlight.canvas.alarms_calibrate"

    async def change(key: str, count: int, undo: bool = False, **config: Any) -> None:
        payload: dict[str, Any] = {"rule_key": key, "action": "restore" if undo else "calibrate"}
        if config:
            payload["rule_config"] = config
        result = await _dispatch_validated(svc, rpc, payload)
        f = result["funnel"]
        assert f["raw_total"] - f["non_dispatch"] - f["clustered_lamp_alarms"] - f["plan_total"] == f["actionable_events"] == 1
        assert f["plan_calibrated"] + result["category_counts"]["plan_false"] == f["plan_total"]
        assert sum(g["applied_count"] for g in result["noise_groups"]) == f["plan_calibrated"]
        group = next(g for g in result["noise_groups"] if g["group_key"] == key)
        assert group["applied_count"] == count
        assert group["applied"] == (group["pending_count"] == 0)

    for bad in [{"event_ids": []}, {"box_codes": []}, {"delay_min": 10}, {"buffer_min": 10}]:
        with pytest.raises(ValidationError):
            await change("ledger", 0, **bad)
    with pytest.raises(SmartLightError):
        await change("orphan_ledger", 0, event_ids=["PLAN-danger"])
    with pytest.raises(ValidationError):
        await _dispatch_validated(svc, rpc, {"action": "calibrate", "rule_key": "ledger",
                                           "dimming_config": {"mode": "pct"}, "rule_config": {"event_ids": ["PLAN-wire"]}})
    await change("ledger", 1, event_ids=["PLAN-wire"])
    await change("ledger", 3, event_ids=["PLAN-over", "PLAN-watts"])
    await change("ledger", 4)
    await change("ledger", 3, True, event_ids=["PLAN-wire"])
    await change("ledger", 1, True, event_ids=["PLAN-over", "PLAN-empty"])
    for minutes, count in [(10, 1), (15, 2), (25, 3)]:
        await change("switch_window", count, buffer_min=minutes)
    await change("switch_window", 2, True, box_codes=["8092"])
    assert svc.ledger.alarm_calibration_configs()["timing"] == {"buffer_min": 25, "box_codes": ["8093"]}
    await change("switch_window", 1, True, box_codes=["8091"])
    await change("switch_window", 2, box_codes=["8092"], buffer_min=15)
    await change("lit_stale", 1, event_ids=["PLAN-old"])
    await change("lit_stale", 0, True, event_ids=["PLAN-old"])
    await change("early_shutoff", 5, box_codes=["8091"])
    await change("early_shutoff", 0, True, box_codes=["8091"])
    for minutes, count in [(10, 1), (15, 3), (20, 4), (25, 5), (10, 1)]:
        await change("sunrise_daylit", count, delay_min=minutes)
    await change("orphan_ledger", 1, event_ids=["PLAN-bind"])
    file = await svc.export_canvas_xlsx(kind="noise_fix_sheet")
    rows = str(list(openpyxl.load_workbook(io.BytesIO(base64.b64decode(file["base64"]))).worksheets[0].values))
    assert all(term in rows for term in ["已处理", "待处理", "待补绑", "提前 38 分钟", "延时 10 分钟", "±15 分钟"])
    await change("orphan_ledger", 0, True, event_ids=["PLAN-bind"])
    await change("orphan_ledger", 4)
    await change("orphan_ledger", 3, True, event_ids=["PLAN-lost"])
    assert "orphan_ledger" in svc.ledger.alarm_calibrations()
    await change("orphan_ledger", 0, True)
    await change("sunrise_daylit", 0, True)
    assert not svc.ledger.get_disposed_map()
    svc.ledger.close()


async def test_alarm_dawn_batches_daylit_and_orphan_actions(tmp_path: Path) -> None:
    from nanobot.webui.smartlight_routes import _dispatch_validated

    cut = dict(hitch_name="进缆无电故障", hitch_dic_id="htch074", has_pole=True, alarm_sunrise="07:17",
               planned_off="07:09", rtu_code="07740076", occur_time="2026-12-28 05:34:00")
    lamps = [
        dict(cut, alarm_id=f"{prefix}{i}", lamp_post_code=f"测试路{prefix}{i}", last_seen_time=f"{minute}:{i:02}")
        for prefix, minute, count in [("early", "2026-12-30 05:34", 5), ("late", "2026-12-29 20:30", 5),
                                      ("isolated", "2026-12-30 05:35", 4)] for i in range(count)
    ]
    daylit = dict(cut, hitch_name="灯源异常亮灯", hitch_dic_id="htch006", occur_time="2026-12-30 07:20:25",
                  last_seen_time="2026-12-30 07:20:53", lamp_post_code="东路011", rtu_code="07740077")
    orphan = dict(has_pole=False, rtu_code="", occur_time="2026-12-30 08:00:00")
    lamps.extend([
        dict(daylit, alarm_id="dawn"),
        dict(daylit, alarm_id="day", occur_time="2026-12-30 11:00:00", last_seen_time="2026-12-30 11:00:00"),
        dict(orphan, alarm_id="removed", hitch_name="不在线", hitch_dic_id="htch028", orphan_controller="L123"),
        dict(orphan, alarm_id="leak", hitch_name="灯杆漏电", hitch_dic_id="htch050"),
        dict(orphan, alarm_id="amps", hitch_name="过流报警", hitch_dic_id="htch002", lamp_post_code="旧杆01"),
    ])
    data = dict(snapshot_at="2026-12-30 12:00:00", cabinets=[], observations=[], underload=[], recovered=[],
                recovered_cabinets=[], lamps=lamps, grey_zone_min="0",
                daylit_delay_cfg=json.dumps({"delay_time": 8, "delay_time_enable": "0"}))

    def sql(req: httpx.Request) -> httpx.Response:
        query = json.loads(req.content)["sql"]
        assert query.count("m.hitch_dic_id IN ('htch074', 'htch006')") == 2
        assert "abnormalLightingIgnoreTimeThreshold" in query and "sl.l_alarm_enable" in query
        return httpx.Response(200, json={"ok": True, "rows": [data]})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql))
    result = await svc.get_canvas_alarms()
    f = result["funnel"]
    assert f["grey_zone_min"] == 0 and f["daylit_delay_min"] == 8 and f["daylit_delay_enabled"] is False
    assert f["raw_total"] - f["non_dispatch"] - f["clustered_lamp_alarms"] - f["plan_total"] == f["actionable_events"] == 12
    groups = result["noise_groups"]
    assert [(g["can_count"], g["keep_count"]) for g in groups] == [
        (0, 0), (0, 0), (0, 4), (0, 0), (5, 5), (1, 1), (1, 2),
    ]
    retained = [r["event_id"] for g in groups for r in g["keep_items"]]
    assert len(retained) == len(set(retained)) == 12
    assert all("20:30" in r["evidence"] for r in groups[4]["keep_items"])
    assert groups[5]["keep_items"][0]["event_id"] == "LAMP-day"
    assert {r["event_id"] for r in groups[6]["keep_items"]} == {"LAMP-leak", "LAMP-amps"}
    planned = {r["event_id"]: r for r in result["clusters"] if r["kind"] == "plan_false"}
    assert planned["PLAN-removed"]["title"] == "未绑灯杆的单控 / 不在线"
    assert not planned["PLAN-removed"]["has_pole"]
    assert "距日出 07:17" in planned["PLAN-dawn"]["evidence"]
    assert "较计划关灯 07:09 提前 95 分钟" in planned["PLAN-early0"]["evidence"]
    assert "已持续 4 小时" in planned["PLAN-removed"]["evidence"]
    assert "待注销" in planned["PLAN-removed"]["evidence"]
    assert all("非清晨" in r["reason"] for r in groups[4]["keep_items"])
    for node, count, text in [(None, 7, "L123"), ("early_shutoff", 5, "5 盏灯在 12-30 05:34"),
                              ("sunrise_daylit", 1, "异常亮灯延时 8 分钟（未启用）"), ("orphan_ledger", 1, "补绑")]:
        file = await _dispatch_validated(svc, "smartlight.canvas.export_xlsx", {
            "kind": "noise_fix_sheet", "node": node, "snapshot_id": result["snapshot_id"],
        })
        sheet = openpyxl.load_workbook(io.BytesIO(base64.b64decode(file["base64"]))).worksheets[0]
        rows = list(sheet.values)
        assert len(rows) == count + 1 and text in str(rows)
        assert all(s not in str(rows) for s in ("20:30", "11:00", "漏电", "过流", "htch", "sl."))
    for action, total in [("calibrate", 7), ("restore", 0)]:
        changed = await svc.calibrate_canvas_alarms(action=action, rule_key="all", noise_only=True)
        assert changed["funnel"]["plan_calibrated"] == total
        assert changed["funnel"]["actionable_events"] == 12
        assert all(g["applied"] == bool(total) for g in changed["noise_groups"])
        assert (await svc.export_canvas_xlsx(kind="repair_sheet"))["row_count"] == 12
    svc.ledger.close()


def test_dawn_gates_require_valid_clocks_and_both_timestamps() -> None:
    from nanobot.smartlight.alarm_triage import separate_plan_alarms

    common = dict(hitch_name="灯源异常亮灯", hitch_dic_id="htch006", has_pole=True, rtu_code="01",
                  planned_off="07:17", alarm_sunrise="07:00", occur_time="2026-12-30 07:07:00",
                  last_seen_time="2026-12-30 07:42:00")
    cases = {
        "inclusive": {}, "one-clock": {"alarm_sunrise": None},
        "too-early": {"occur_time": "2026-12-30 07:06:59"},
        "too-late": {"last_seen_time": "2026-12-30 07:42:01"},
        "next-day": {"occur_time": "2026-12-29 07:07:00"},
        "old": {"occur_time": "2026-12-28 07:07:00", "last_seen_time": "2026-12-28 07:42:00"},
        "day": {"planned_off": "08:00", "occur_time": "2026-12-30 07:59", "last_seen_time": "2026-12-30 08:00"},
        "no-clock": {"planned_off": "04:59", "alarm_sunrise": "invalid"},
        "no-refresh": {"last_seen_time": None}, "no-pole": {"has_pole": False},
        "no-box": {"rtu_code": ""}, "unsafe": {"safety_block": True}, "other": {"hitch_dic_id": "htch052"},
    }
    rows = [dict(common, alarm_id=key, **patch) for key, patch in cases.items()]
    for periodic in (False, True):
        hits: list[dict[str, Any]] = []
        kept = separate_plan_alarms(rows, cabinet=False, periodic=periodic, snapshot_at="2026-12-30 11:00",
                                    loads={}, archived=set(), outages={}, matches=hits)
        assert len(kept) + len(hits) == len(rows)
        assert {r["event_id"] for r in hits} == (set() if periodic else {"PLAN-inclusive", "PLAN-one-clock"})


def test_switch_window_uses_same_early_clock_for_patrol_and_offset() -> None:
    from nanobot.smartlight.alarm_triage import separate_plan_alarms

    row = dict(alarm_id="early", lamp_post_code="北路1", has_pole=True, rtu_code="01", alone_lamp_id="a",
               hitch_dic_id="htch074", hitch_name="进缆无电故障", planned_off="4:43", alarm_sunrise="05:15",
               occur_time="2026-06-20 04:35:30", last_seen_time="2026-06-20 04:35:30", dark_arm=False,
               cut_samples=[dict(cop_date="2026-06-20 04:30:00", voltage=226, active_power=43, is_switch_on=1)])
    hits: list[dict[str, Any]] = []
    separate_plan_alarms([row], cabinet=False, periodic=False, snapshot_at="2026-06-20 06:00",
                         loads={}, archived=set(), outages={}, matches=hits)
    assert hits[0]["diff_min"] == 7.5 and "计划关灯 04:43" in hits[0]["evidence"]


def test_early_shutoff_excludes_safety_conflicts_and_respects_patrol_priority() -> None:
    from nanobot.smartlight.alarm_triage import separate_plan_alarms

    rows = [dict(alarm_id=str(i), lamp_post_code=f"南路{i}", has_pole=True, rtu_code="01",
                 hitch_dic_id="htch074", hitch_name="进缆无电故障", planned_off="07:15",
                 occur_time="2026-12-30 07:00:00", last_seen_time="2026-12-30 07:00:20") for i in range(5)]
    rows[0].update(alone_lamp_id="a", dark_arm=False, cut_samples=[
        dict(cop_date="2026-12-30 06:58:20", voltage=229, active_power=35, is_switch_on=1)])
    rows[1]["safety_block"] = True

    def classify(archived: set[str], outages: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
        hits: list[dict[str, Any]] = []
        separate_plan_alarms([row.copy() for row in rows], cabinet=False, periodic=False, snapshot_at="2026-12-30 11:00",
                             loads={}, archived=archived, outages=outages, matches=hits)
        return {row["event_id"]: row["rule_key"] for row in hits}

    assert classify(set(), {}) == {"PLAN-0": "contactor_timing", **{f"PLAN-{i}": "early_shutoff" for i in range(2, 5)}}
    assert classify({"LAMP-4"}, {}) == {"PLAN-0": "contactor_timing"}
    assert not classify(set(), {"01": [dict(alarm_id="box", hitch_name="缺相")]})
    for stamp in ("2026-12-30 07:30:00", "2026-12-30 02:00:00", "2026-12-27 05:00:00"):
        for row in rows:
            row.update(last_seen_time=stamp, occur_time=stamp)
        assert not classify(set(), {})


def test_noise_groups_keep_only_matching_actionable_roots() -> None:
    from nanobot.smartlight.alarm_triage import noise_groups

    expected = [
        ["欠流报警", "回路欠电流", "相欠电流"],
        ["过流报警", "回路过电流", "回路断路"],
        ["进缆无电故障"],
        ["灯源异常灭灯", "灯源故障", "超欠压故障", "不在线", "不在线（连续）"],
        [], ["灯源异常亮灯"], [],
    ]
    clusters = [
        dict(kind="cabinet" if name.startswith(("回路", "相")) else "lamp", event_id=name,
             alarm_name=name, title=f"设备 / {name}", evidence="核实回路欠电流和灯源故障", raw_count=3)
        for names in expected for name in names
    ]
    clusters.extend([
        dict(clusters[0], event_id="hidden", disposed=True),
        dict(clusters[1], event_id="recovered", kind="recovered"),
        dict(clusters[2], event_id="safety", alarm_name="支路漏电"),
    ])
    records = [
        dict(rule_key="rating", periodic=False, circuit_resolved=True),
        dict(rule_key="under05", periodic=True),
    ]
    groups = noise_groups(records, clusters, {"rating"})
    assert [[item["event_id"] for item in group["keep_items"]] for group in groups] == expected
    assert groups[0]["applied_count"] == groups[0]["pending_count"] == 1


def test_dimming_bands_read_only_configured_values() -> None:
    from nanobot.smartlight.electrical import resolve_undercurrent_band, undercurrent_param_bands

    params = {
        "htch003-ledHid-2-lampPower": "120", "htch003-ledHid-1-current": "0.18",
        "htch003-ledHid-1-current-pct": "36", "htch003-ledHid-2-current": "0",
        "htch003-sodium-1-lampPower": 250, "htch003-sodium-2-minLampPower": 400,
        "htch003-sodium-2-maxLampPower": 250, "htch003-sodium-2-current": "0.4",
        "htch003-sodium-3-current-pct": 45, "htch003-cosmoPolis-current": "0.07",
        "htch003-other-current-pct": 28, "htch002-other-current": 1,
    }
    bands = undercurrent_param_bands(json.dumps(params))
    assert bands["ledHid-1"]["label"] == "LED ≤120W"
    assert bands["ledHid-1"]["reserve_pct"] == 36
    assert bands["ledHid-2"]["threshold_a"] is None and bands["ledHid-2"]["reserve_pct"] is None
    assert bands["sodium-2"]["label"] == "钠灯 250~400W"
    assert bands["sodium-3"]["reserve_pct"] == 45
    assert bands["cosmoPolis"]["threshold_a"] == 0.07
    assert bands["other"]["threshold_a"] is None and bands["other"]["reserve_pct"] == 28
    for kind, watts, key in [
        ("LED", 120, "ledHid-1"), ("HID", 121, "ledHid-2"), ("高压钠灯", 250, "sodium-1"),
        ("钠灯", 400, "sodium-2"), ("钠灯", 401, "sodium-3"), ("白钠灯", 121, "cosmoPolis"),
        ("节能灯", 25, "other"), ("", 81, "unmapped"), ("LED", None, "unmapped"),
    ]:
        assert resolve_undercurrent_band(kind, watts, params) == key
    assert resolve_undercurrent_band("LED", 65, {}) == "unmapped"
    assert undercurrent_param_bands({})["ledHid-1"]["label"] == "LED 档位 1"
    assert "lc.dimming_value" in build_alarm_snapshot_sql().split("self_recovered_lamp AS (")[1]


@pytest.mark.parametrize(("clock", "phase", "cleared", "expired"), [
    ("10:00", "daytime", 0, 31),
    ("19:00", "evening_full", 1234, 31),
    ("19:00", "evening_full", 0, 31),
    ("22:00", "midnight_dimming", 1234, 31),
    ("02:00", "midnight_dimming", 0, 0),
    ("19:00", "evening_full", 1234, 0),
])
def test_dimming_cycle_plan_coverage(clock: str, phase: str, cleared: int, expired: int) -> None:
    from nanobot.smartlight.alarm_triage import _dimming_cycle

    source = dict(snapshot_at="2027-01-01 " + clock, dimming_evening_cleared_arms=cleared)
    cycle = _dimming_cycle(dict(source, active_plans=0, expired_plans=expired))
    assert cycle and cycle["phase"] == phase
    assert cycle["active_plans"] == 0 and cycle["expired_plans"] == expired
    notice = cycle["notice"]
    assert notice.startswith("当前全城无在运行调光方案")
    assert ("原有 31 套均已到期" in notice) == ("建议提前校准下限" in notice) == bool(expired)
    assert "调光后会再次上报" not in notice and "正在持续上报" not in notice
    if phase == "evening_full" and cleared:
        assert "已自动消除 1,234 盏灯的欠流误报，剩余条目多为小功率灯满亮触达欠流下限" in notice
    else:
        assert ("未批量执行半夜调光" if expired else "未执行半夜调光") in notice
        assert "小功率灯具 100% 满亮时已触达欠流下限" in notice and "已自动消除" not in notice

    original = _dimming_cycle(source)
    assert original and "active_plans" not in original and "expired_plans" not in original
    assert _dimming_cycle(dict(source, active_plans=None, expired_plans=None)) == original
    assert _dimming_cycle(dict(source, active_plans=5, expired_plans=0)) == {
        **original, "active_plans": 5, "expired_plans": 0,
    }


@pytest.mark.parametrize(("clock", "phase", "cleared", "message"), [
    ("06:22:59", "midnight_dimming", 0, "半夜调光时段"),
    ("06:23:00", "daytime", 0, "这些是昨夜半夜调光留下的误报"),
    ("18:41:59", "daytime", 1733, "约 18:42"),
    ("18:42:00", "evening_full", 0, "当前处于开灯满亮时段"),
    ("21:59:59", "evening_full", 1733, "原系统已自动消除 1,733 盏灯的欠流误报，不计入当前待办"),
    ("22:00:00", "midnight_dimming", 1733, "欠流误报正在持续上报"),
])
async def test_dimming_cycle_preserves_live_funnel(
    tmp_path: Path, clock: str, phase: str, cleared: int, message: str,
) -> None:
    stamp = "2027-01-01 " + clock
    lamp = dict(alarm_id="dim", rtu_code="A1", hitch_name="欠流报警", lamp_post_code="北路01",
                occur_time=stamp, sample_at=stamp, is_switch_on=1, active_power=25, voltage=225, lamp_isp=0.13)
    data = dict(snapshot_at=stamp, today_sunrise="06:23:00", today_sunset="18:42:00",
                dimming_evening_cleared_arms=cleared, observations=[], cabinets=[], underload=[],
                recovered=[], recovered_cabinets=[], lamps=[lamp, dict(lamp, alarm_id="fault", hitch_name="灯杆漏电")])
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})))
    result = await svc.get_canvas_alarms()
    group = result["noise_groups"][0]
    analysis = group["dimming_analysis"]
    context = analysis["cycle_context"]
    assert (context["phase"], context["evening_cleared_arms"]) == (phase, cleared)
    assert (context["sunrise"], context["sunset"], context["dimming_start"]) == ("06:23", "18:42", "22:00")
    assert message in context["notice"]
    assert ("1,733" in context["notice"]) == (phase == "evening_full" and cleared > 0)
    assert group["can_count"] == group["pending_count"] == analysis["single_lamp_count"] == 1
    data.update(snapshot_at="2027-01-02 03:00:00", dimming_evening_cleared_arms=0)
    cached = await svc.get_canvas_alarms(filter="plan_false", snapshot_id=result["snapshot_id"])
    assert cached["noise_groups"][0]["dimming_analysis"]["cycle_context"] == context
    f = result["funnel"]
    assert f["raw_total"] == 2 and f["plan_total"] == 1
    assert f["raw_total"] - f["non_dispatch"] - f["clustered_lamp_alarms"] - f["plan_total"] == f["actionable_events"] == 1
    svc.ledger.close()


async def test_dimming_cycle_empty_and_daylit_evidence(tmp_path: Path) -> None:
    base = dict(hitch_name="灯源异常亮灯", hitch_dic_id="htch006", rtu_code="A1", has_pole=True,
                alarm_sunrise="07:17:00", alarm_sunset="17:57:00", active_power=65)
    times = ["19:59", "17:57", "07:01:59", "07:02", "12:15", "17:56:59"]
    lamps = [dict(base, alarm_id=t, lamp_post_code=t, occur_time="2026-12-31 " + t,
                  last_seen_time="2026-12-31 " + t) for t in times]
    lamps[0].update(occur_time="2026-12-31 18:00", safety_block=True)
    lamps[1].update(active_power=None)
    data = dict(snapshot_at="2027-01-01 18:10", dimming_evening_cleared_arms=1234, active_plans=0, expired_plans=31, lamps=lamps,
                cabinets=[], observations=[], underload=[], recovered=[], recovered_cabinets=[])
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})))
    result = await svc.get_canvas_alarms()
    group = result["noise_groups"][0]
    assert group["can_count"] == group["pending_count"] == result["funnel"]["plan_total"] == 0
    assert result["funnel"]["actionable_events"] == len(lamps)
    reasons = {r["pole_code"]: r["reason"] for r in result["noise_groups"][5]["keep_items"]}
    events = {c["device_code"]: c["evidence_detail"] for c in result["clusters"]}
    for t in times[:3]:
        for text in (events[t]["verdict"], reasons[t]):
            assert "夜间亮灯时段" in text and "日落 17:57 至日出 07:17" in text and "晚于日出" not in text
        assert "配电箱通信与继电器状态" in events[t]["advice"]
    assert "末次刷新于 19:59" in events["19:59"]["verdict"] and "实测亮灯" in events["19:59"]["verdict"]
    assert "告警于 17:57" in events["17:57"]["verdict"] and "仍上报异常亮灯" in events["17:57"]["verdict"]
    for t in times[3:]:
        for text in (events[t]["verdict"], reasons[t]):
            assert "日出 07:17" in text and "夜间亮灯时段" not in text
    assert "同杆或同箱存在安全告警" in reasons["19:59"]
    assert "晚于日出 07:17" in reasons["12:15"] and "早于日出 07:17" in reasons["07:02"]
    context = group["dimming_analysis"]["cycle_context"]
    assert context["sunrise"] == "07:15" and context["sunset"] == "17:53" and "1,234" in context["notice"]
    assert context["active_plans"] == 0 and context["expired_plans"] == 31
    assert "当前全城无在运行调光方案（原有 31 套均已到期）" in context["notice"]
    svc.ledger.close()


def test_dimming_analysis_missing_band_keeps_samples_without_inventing_settings() -> None:
    from nanobot.smartlight.alarm_triage import build_dimming_analysis, separate_plan_alarms
    from nanobot.smartlight.electrical import undercurrent_rule_note

    params = {"htch003-ledHid-1-current": 0.22, "htch003-other-current-pct": 38}
    lamp = dict(hitch_name="欠流报警", rtu_code="test", lamp_type_name="LED灯", rated_w=81,
                occur_time="2026-12-30 22:00:00", sample_at="2026-12-30 22:05:00",
                voltage=224, active_power=27, lamp_isp=0.14, is_switch_on=100)
    hits: list[dict[str, Any]] = []
    rows = [dict(lamp, alarm_id=str(i), dimming_value=dim, power_factor=0.92) for i, dim in enumerate([-1, 0, 100, 101])]
    assert not separate_plan_alarms(rows, cabinet=False, periodic=False, snapshot_at="2026-12-30 23:00:00",
                                     loads={}, archived=set(), outages={}, matches=hits, undercurrent_params=params)
    assert [hit["dimming_pct"] for hit in hits] == [None, 0, 100, None]
    assert "调光 100%" in hits[2]["evidence"] and "功率因数 0.92" in hits[2]["evidence"]
    assert "调光 -1%" not in hits[0]["evidence"]
    assert all(hit["threshold_a"] is None and hit["band_key"] == "unmapped" for hit in hits)
    assert all("下限" not in hit["original_setting"] and "现行欠流阈值" not in hit["evidence"] for hit in hits)
    assert undercurrent_rule_note(params) == "当前欠流告警阈值：LED 档位 1 为 0.22A。"
    result = build_dimming_analysis(hits, params, 2, 3)
    assert result["unrated_active_boxes"] == 0 and result["threshold_simulation"] is None
    assert result["single_lamp_count"] == result["bands"][-1]["hit_count"] == len(rows)


def test_dimming_analysis_cross_city_sodium_and_unknowns() -> None:
    from nanobot.smartlight.alarm_triage import build_dimming_analysis

    params = {"htch003-ledHid-1-lampPower": 120, "htch003-sodium-1-lampPower": 250,
              "htch003-sodium-3-lampPower": 400, "htch003-sodium-2-current": 0.4}
    lamps = [dict(rule_key="under05", lamp_type_name="高压钠灯", rated_w=w, measured_a=0.33)
             for w in [400, 400, 250, 315, 315, 315, 275, 280, 310, 320, 350, None]]
    lamps.append(dict(rule_key="under05", lamp_type_name="", rated_w=250))
    analysis = build_dimming_analysis(lamps, params, 8, 3)
    assert analysis["single_lamp_count"] == 13 and analysis["unrated_active_boxes"] == 5
    bands = {b["band_key"]: b for b in analysis["bands"]}
    assert sum(b["hit_count"] for b in bands.values()) == 13 and bands["unmapped"]["hit_count"] == 2
    assert bands["unmapped"]["wattage_buckets"][-1]["label"] == "瓦数待核"
    assert bands["other"]["threshold_a"] is None and bands["other"]["reserve_pct"] is None
    assert bands["ledHid-1"]["label"] == "LED ≤120W"
    assert analysis["primary_band_key"] == "sodium-2" and bands["sodium-2"]["is_primary"]
    assert analysis["primary_top2_wattages"] == ["315W", "400W"]
    assert analysis["primary_top2_share_pct"] == 50
    assert bands["sodium-2"]["wattage_buckets"][-1] == dict(label="310~350W", watts=None, count=3, is_range=True)
    assert analysis["wattage_filters"][-1]["key"] == "other"
    assert sum(v["count"] for v in analysis["wattage_filters"]) == 13
    assert not analysis["pct_mode"]["configured"] and not analysis["pct_mode"]["examples"]
    assert [r["threshold_a"] for r in analysis["threshold_simulation"]["candidates"]] == [0.4, 0.32, 0.25, 0.2, 0.15]
    missing = build_dimming_analysis(lamps, {}, 9)
    assert missing["primary_band_key"] == "unmapped" and missing["threshold_simulation"] is None
    assert missing["band_simulations"] == {}
    assert missing["unrated_active_boxes"] is None
    assert not any(b["threshold_a"] or b["reserve_pct"] for b in missing["bands"])
    assert build_dimming_analysis([], params)["primary_band_key"] is None


@pytest.mark.parametrize(("threshold", "options"), [
    (0.15, [0.15, 0.12, 0.1, 0.08, 0.06]), (0.2, [0.2, 0.16, 0.12, 0.1, 0.08]),
    (0.4, [0.4, 0.32, 0.25, 0.2, 0.15]),
])
def test_dimming_simulation_rebound_never_counts_at_current_threshold(threshold: float, options: list[float]) -> None:
    from nanobot.smartlight.alarm_triage import build_dimming_analysis

    params = {"htch003-ledHid-1-lampPower": 130, "htch003-ledHid-1-current": threshold,
              "htch003-ledHid-1-current-pct": 36}
    lamps = [dict(rule_key="under05", lamp_type_name="LED", rated_w=w, measured_a=a)
             for w, a in [(55, options[1]), (55, threshold), (77, 0.45), (44, 0.43)]]
    result = build_dimming_analysis(lamps, params)
    sim = result["threshold_simulation"]
    rows = sim["candidates"]
    assert [r["threshold_a"] for r in rows] == options
    assert sim["direct_low_count"] == 2 and sim["default_candidate_a"] == options[2]
    assert rows[0]["estimated_cleared"] == rows[0]["direct_cleared"] == 0
    assert rows[1]["direct_cleared"] == 1
    assert rows[1]["estimated_cleared"] == 1 + int(77 / 440 > options[1]) + int(44 / 440 > options[1])
    for row in rows:
        assert row["estimated_cleared"] + row["estimated_remain"] == 4
        assert row["direct_cleared"] + row["direct_remain"] == 2
    for key in ("estimated_cleared", "direct_cleared"):
        assert [r[key] for r in rows] == sorted(r[key] for r in rows)
    example = result["pct_mode"]["examples"][0]
    assert example["watts"] == 55 and example["pct_limit_a"] == 0.09 and example["safe_at_dim50"]
    floor = result["dim_floor_mode"]["items"][0]
    assert floor["watts"] == 55 and floor["count"] == 2
    assert floor["min_dimming_pct"] == min(100, round(threshold * 400) + 5)
    assert floor["above_threshold"] == (threshold < 55 / 220)
    assert len(set(options)) == len(options)


def test_dimming_migration_and_snapshot(tmp_path: Path) -> None:
    import sqlite3

    from nanobot.smartlight.ops_ledger import LEDGER_FILENAME, SmartLightOpsLedger

    with sqlite3.connect(tmp_path / LEDGER_FILENAME) as db:
        db.execute("CREATE TABLE local_alarm_calibrations (rule_key TEXT PRIMARY KEY CHECK(rule_key IN "
                   "('under05','rating','orphan_ledger')),calibrated_at TEXT NOT NULL)")
        db.execute("INSERT INTO local_alarm_calibrations VALUES ('rating','2026-12-29 12:00:00')")
    ledger = SmartLightOpsLedger(tmp_path)
    assert ledger.alarm_calibration_configs() == {"rating": {}}
    before = ledger.config_snapshot()
    assert before["local_alarm_calibrations"][0]["calibrated_at"] == "2026-12-29 12:00:00"
    cfg = {"mode": "global", "threshold_a": 0.1}
    ledger.set_alarm_calibrations(["under05"], restore=False, config=cfg)
    after = ledger.config_snapshot()
    ledger.commit_configs(after, before)
    assert ledger.alarm_calibrations() == {"rating"}
    ledger.commit_configs(before, after)
    ledger.close()
    ledger = SmartLightOpsLedger(tmp_path)
    assert ledger.alarm_calibration_configs() == {"rating": {}, "under05": cfg}
    ledger.close()


async def test_dimming_secondary_band_simulations_and_restore(tmp_path: Path) -> None:
    from nanobot.smartlight.alarm_triage import is_plan_record_resolved
    from nanobot.webui.smartlight_routes import _dispatch_validated

    params = {"htch003-ledHid-1-lampPower": 120, "htch003-ledHid-1-current": .18,
              "htch003-ledHid-1-current-pct": 36, "htch003-other-current": .2,
              "htch003-other-current-pct": 32, "htch003-ledHid-2-current": .26}
    lamps = [dict(alarm_id=str(i), lamp_post_code=f"乙路{i}", hitch_name="欠流报警", rtu_code="0091",
                  lamp_type_name=kind, rated_w=watts, voltage=224, lamp_isp=amps, active_power=24,
                  is_switch_on=100, occur_time="2026-12-28 23:00:00", sample_at="2026-12-29 06:00:00")
             for i, (kind, watts, amps) in enumerate([("LED", 55, .13), ("LED", 55, .14), ("节能灯", 80, .16)])]
    data = dict(snapshot_at="2026-12-29 08:00:00", undercurrent_params=params, lamps=lamps,
                cabinets=[], recovered_cabinets=[], recovered=[], underload=[], observations=[])
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})))
    rpc = "smartlight.canvas.alarms_calibrate"
    for mode in ("global", "pct", "dim_floor"):
        cfg = {"mode": mode, "band_key": "other", **({"threshold_a": .135} if mode == "global" else {})}
        result = await _dispatch_validated(svc, rpc, dict(action="calibrate", rule_key="under05", dimming_config=cfg))
        analysis = result["noise_groups"][0]["dimming_analysis"]
        sims = analysis["band_simulations"]
        assert set(sims) == {"ledHid-1", "other"} and analysis["primary_band_key"] == "ledHid-1"
        assert all(analysis[k] == sims["ledHid-1"][k] for k in ("threshold_simulation", "pct_mode", "dim_floor_mode"))
        other = sims["other"]
        assert other["pct_mode"]["reserve_pct"] == 32 and other["pct_mode"]["estimated_cleared"] == 1
        assert other["dim_floor_mode"]["items"][0]["watts"] == 80
        assert other["dim_floor_mode"]["clearable_count"] == 1
        for key in sims:
            options = sims[key]["threshold_simulation"]["candidates"]
            assert any(o["threshold_a"] == .135 for o in options) == (mode == "global" and key == "other")
            assert all(o["estimated_cleared"] + o["estimated_remain"] == (1 if key == "other" else 2) for o in options)
        assert analysis["applied_1a"]["band_key"] == "other"
        assert svc.ledger.alarm_calibration_configs() == {"under05": cfg}
        assert result["funnel"]["plan_calibrated"] == 1
        for row in result["clusters"]:
            expected = row["band_key"] == "other"
            assert row["resolved"] == expected
            assert is_plan_record_resolved(row, {"under05"}, {"under05": cfg}, analysis) == expected
        restored = await _dispatch_validated(svc, rpc, dict(action="restore", rule_key="under05"))
        assert not svc.ledger.alarm_calibration_configs()
        assert restored["funnel"]["plan_calibrated"] == 0 and restored["funnel"]["plan_total"] == 3
        assert not any(r["resolved"] for r in restored["clusters"])
    svc.ledger.close()


async def test_dimming_granular_calibrations(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from nanobot.webui.smartlight_routes import _dispatch_validated

    lamp = dict(hitch_name="欠流报警", rtu_code="8071", lamp_type_name="LED", voltage=225, active_power=24,
                is_switch_on=100, occur_time="2026-12-28 23:00:00", sample_at="2026-12-29 06:00:00")
    box = dict(alarm_id="box", hitch_name="回路欠电流", rtu_code="8071", timed_rating=False,
               hitch_intro="回路欠电流(4-B-11|23.75/30.30)", occur_date="2026-12-28 23:00:02")
    params = {"htch003-ledHid-1-lampPower": 100, "htch003-ledHid-1-current": 0.15,
              "htch003-ledHid-1-current-pct": 30, "htch003-ledHid-2-current": 0.25}
    data = {"snapshot_at": "2026-12-29 08:00:00", "undercurrent_params": params,
            "cabinets": [box], "recovered_cabinets": [], "recovered": [], "underload": [], "observations": [],
            "lamps": [dict(lamp, alarm_id=str(i), lamp_post_code=f"甲路{i}", rated_w=w, lamp_isp=a)
                      for i, (w, a) in enumerate([(60, .11), (60, .1), (60, .08), (60, .23),
                                                   (90, .14), (30, .07), (180, .19)])]}
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    rpc = "smartlight.canvas.alarms_calibrate"
    cfg = {"mode": "global", "threshold_a": .1, "band_key": "ledHid-1"}

    async def change(key: str, expected: set[str], config: dict[str, Any] | None = None, *, undo: bool = False) -> dict:
        payload: dict[str, Any] = {"action": "restore" if undo else "calibrate", "rule_key": key}
        if config is not None:
            payload["dimming_config"] = config
        result = await _dispatch_validated(svc, rpc, payload)
        assert {c["event_id"][5:] for c in result["clusters"] if c["resolved"]} == expected
        group = result["noise_groups"][0]
        assert group["applied_count"] == result["funnel"]["plan_calibrated"] == len(expected)
        assert group["pending_count"] == result["category_counts"]["plan_false"] == 8 - len(expected)
        assert group["applied"] == (len(expected) == 8)
        assert result["funnel"]["plan_total"] == group["can_count"] == 8
        return group["dimming_analysis"]

    for payload in [
        {"action": "restore", "rule_key": "under05", "dimming_config": cfg},
        {"action": "calibrate", "rule_key": "rating", "dimming_config": cfg},
        *[{"action": "calibrate", "rule_key": "under05", "dimming_config": bad}
          for bad in [{"mode": "global"}, dict(cfg, threshold_a=float("nan")), dict(cfg, extra=True)]],
    ]:
        with pytest.raises(ValidationError):
            await _dispatch_validated(svc, rpc, payload)
    for bad in [dict(cfg, threshold_a=.15), dict(cfg, threshold_a=.2), {"mode": "pct", "band_key": "ledHid-2"},
                {"mode": "dim_floor", "band_key": "ledHid-2"}]:
        with pytest.raises(SmartLightError):
            await change("under05", set(), bad)
    assert not svc.ledger.alarm_calibrations()
    analysis = await change("under05", {"3", "4"}, dict(cfg, threshold_a=.12))
    assert analysis["applied_1a"]["remaining_count"] == 5
    assert not analysis["applied_1b"]["applied"]
    floor = analysis["dim_floor_mode"]["items"][0]
    assert floor["watts"] == 60 and floor["min_dimming_pct"] == 60 and floor["above_threshold"]
    selected = {"0", "3", "4"}
    custom = await change("under05", selected, dict(cfg, threshold_a=.105))
    assert .105 in [c["threshold_a"] for c in custom["threshold_simulation"]["candidates"]]
    analysis = await change("under05", selected, cfg)
    assert analysis["applied_1a"]["resolved_count"] == 3
    assert analysis["applied_1a"]["threshold_a"] == .1
    file = await svc.export_canvas_xlsx(kind="noise_fix_sheet", node="dimming")
    rows = list(openpyxl.load_workbook(io.BytesIO(base64.b64decode(file["base64"]))).worksheets[0].values)
    assert sum("由 0.15A 改为 0.10A" in r[-2] for r in rows[1:]) == 6
    await change("rating", selected | {"box"})
    await change("rating", selected, undo=True)
    assert svc.ledger.alarm_calibration_configs() == {"under05": cfg}
    analysis = await change("under05", {"0", "1", "3", "4", "5"}, {"mode": "pct"})
    assert analysis["pct_mode"]["estimated_cleared"] == 5 and analysis["pct_mode"]["estimated_remain"] == 1
    assert analysis["applied_1a"]["mode"] == "pct" and analysis["applied_1a"]["reserve_pct"] == 30
    analysis = await change("under05", {"0", "1", "2", "3"}, {"mode": "dim_floor"})
    assert analysis["dim_floor_mode"]["clearable_count"] == 4
    analysis = await change("dimming", selected | {"box"}, cfg)
    assert svc.ledger.alarm_calibration_configs() == {"under05": cfg, "rating": {}}
    analysis = await change("under05", {"box"}, undo=True)
    assert analysis["applied_1a"] is None and analysis["applied_1b"]["applied"]
    await change("under05", selected | {"box"}, cfg)
    analysis = await change("dimming", {"box", *map(str, range(7))})
    assert analysis["applied_1a"]["mode"] == "all"
    assert svc.ledger.alarm_calibration_configs() == {"under05": {}, "rating": {}}
    await change("dimming", set(), undo=True)
    svc.ledger.close()


async def test_alarm_calibration_partition_persistence_and_dispatch(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from nanobot.webui.smartlight_routes import _dispatch_validated

    lamp = dict(alarm_id="lamp", hitch_name="欠流报警", rtu_code="07740084", lamp_post_code="桃源路001",
                lamp_type_name="LED灯",
                rated_w=90, voltage=225, active_power=78, lamp_isp=0.39, is_switch_on=100, dimming_value=60,
                occur_time="2026-12-28 23:00:00", sample_at="2026-12-29 06:00:00")
    box = dict(alarm_id="box", hitch_name="回路欠电流", rtu_code="07740084", timed_rating=False,
               hitch_intro="回路欠电流(4-B-11|23.75/30.30)", occur_date="2026-12-28 23:00:02")
    data = {
        "snapshot_at": "2026-12-29 08:00:00", "unrated_boxes": 127, "unrated_disabled": 2,
        "undercurrent_params": {"htch003-ledHid-1-lampPower": 110, "htch003-ledHid-1-current": 0.17,
                                "htch003-ledHid-2-current": 0.24, "htch003-other-current": 0.23},
        "observations": [], "underload": [],
        "lamps": [lamp, dict(lamp, alarm_id="dark", active_power=0, lamp_post_code="真灭灯"),
                  dict(lamp, alarm_id="leak", hitch_name="灯杆漏电")],
        "recovered": [dict(lamp, alarm_id="y", item_category="SELF_RECOVERED"),
                      dict(lamp, alarm_id="old", item_category="SELF_RECOVERED", occur_time="2026-12-27 01:00:00")],
        "cabinets": [box],
        "recovered_cabinets": [dict(box, alarm_id="morning", occur_date="2026-12-29 07:00:01", conduct_statue=1)],
    }

    def service() -> HezhouSmartLightService:
        return HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
        ))

    svc = service()
    result = await svc.get_canvas_alarms()
    f = result["funnel"]
    assert f["raw_total"] == f["plan_total"] + f["self_recovered"] + f["actionable_events"] == 7
    assert f["raw_breakdown"]["lamp_types"] == [{"name": "欠流报警", "count": 4}, {"name": "灯杆漏电", "count": 1}]
    assert f["raw_breakdown"]["cabinet_types"] == [{"name": "回路欠电流", "count": 2}]
    assert f["actionable_events"] == 2 and f["plan_total"] == 4
    assert [(r["active"], r["periodic"]) for r in result["plan_rules"]] == [(1, 1), (1, 0), (0, 1)] + [(0, 0)] * 7
    planned = await _dispatch_validated(svc, "smartlight.canvas.alarms", {"filter": "plan_false"})
    groups = result["noise_groups"]
    assert planned["noise_groups"] == groups
    assert [g["group_key"] for g in groups] == [
        "dimming", "ledger", "switch_window", "lit_stale", "early_shutoff", "sunrise_daylit", "orphan_ledger",
    ]
    assert [(g["can_count"], g["active_count"], g["periodic_count"], g["keep_count"]) for g in groups] == [
        (3, 2, 1, 1), (0, 0, 0, 0), (1, 0, 1, 0),
    ] + [(0, 0, 0, 0)] * 4
    analysis = groups[0]["dimming_analysis"]
    assert analysis["single_lamp_count"] == 2 and analysis["cabinet_rating_count"] == 1
    assert analysis["unrated_active_boxes"] == 125
    assert "23.75A" in analysis["cabinet_items"][0]["original_setting"]
    assert analysis["threshold_simulation"]["direct_low_count"] == 0
    assert analysis["threshold_simulation"]["candidates"][0]["estimated_cleared"] == 0
    sample = next(c for c in planned["clusters"] if c["event_id"] == "PLAN-y")
    assert sample["band_key"] == "ledHid-1" and sample["threshold_a"] == 0.17
    assert [sample[k] for k in ("measured_a", "measured_w", "measured_v", "dimming_pct")] == [0.39, 78, 225, 60]
    assert groups[0]["keep_items"][0]["event_id"] == "LAMP-dark"
    assert groups[0]["keep_items"][0]["pole_code"] == "真灭灯"
    assert sum(g["pending_count"] for g in groups) == f["plan_total"]
    assert f["raw_total"] - f["non_dispatch"] - f["clustered_lamp_alarms"] - f["plan_total"] == f["actionable_events"]
    for node, count in [(None, 4), ("dimming", 3), ("switch_window", 1), ("ledger", 0)]:
        file = await _dispatch_validated(svc, "smartlight.canvas.export_xlsx", {
            "kind": "noise_fix_sheet", "snapshot_id": planned["snapshot_id"], "node": node,
        })
        assert file["filename"].startswith("照明原系统参数修改清单_")
        rows = list(openpyxl.load_workbook(io.BytesIO(base64.b64decode(file["base64"]))).worksheets[0].values)
        assert len(rows) == file["row_count"] + 1 == count + 1
        assert "真灭灯" not in str(rows) and "灯杆漏电" not in str(rows)
        if node == "dimming":
            assert "桃源路001" in str(rows) and "23.75A" in str(rows) and "07740084" in str(rows)
            assert all(r[-1] and r[-2] and r[-3] for r in rows[1:])
            assert "欠流下限 0.17A" in str(rows) and "调光 60% 时参考下限 0.102A" in str(rows)
            assert all(s not in str(rows) for s in ("under05", "htch", "sl.", "alarm_state"))
    with pytest.raises(SmartLightError):
        await svc.export_canvas_xlsx(kind="noise_fix_sheet", node="lit_stale")
    assert len(planned["clusters"]) == 4 and all(c["kind"] == "plan_false" for c in planned["clusters"])
    rpc = "smartlight.canvas.alarms_calibrate"
    for payload in [{"action": "write", "rule_key": "all"}, {"action": "calibrate", "rule_key": "x"}]:
        with pytest.raises(ValidationError):
            await _dispatch_validated(svc, rpc, payload)
    for _ in range(2):
        updated = await _dispatch_validated(svc, rpc, {"action": "calibrate", "rule_key": "under05"})
        assert updated["funnel"]["plan_calibrated"] == 2
        assert updated["category_counts"]["plan_false"] == 2
    svc.ledger.close()
    svc = service()
    partial = await svc.get_canvas_alarms()
    assert partial["funnel"]["plan_calibrated"] == 2
    dim = partial["noise_groups"][0]
    assert not dim["applied"] and dim["applied_count"] == 2 and dim["pending_count"] == 1
    for group in groups:
        for action in ("calibrate", "restore"):
            changed = await _dispatch_validated(svc, rpc, {"action": action, "rule_key": group["group_key"]})
            assert svc.ledger.alarm_calibrations() == (set(group["rule_keys"]) if action == "calibrate" else set())
            g = next(x for x in changed["noise_groups"] if x["group_key"] == group["group_key"])
            assert g["applied"] == (action == "calibrate")
            assert g["pending_count"] + g["applied_count"] == g["can_count"]
            assert changed["funnel"]["actionable_events"] == 2
            assert changed["noise_groups"][0]["keep_items"] == dim["keep_items"]
    for action, count in [("calibrate", 4), ("restore", 0)]:
        fresh = await _dispatch_validated(svc, rpc, {"action": action, "rule_key": "all"})
        assert fresh["funnel"]["plan_calibrated"] == count and fresh["funnel"]["actionable_events"] == 2
    assert not svc.ledger.get_disposed_map()
    sheet = await svc.export_canvas_xlsx(kind="repair_sheet")
    assert sheet["row_count"] == 2
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(sheet["base64"])))
    assert "真灭灯" in str(list(wb.worksheets[0].values))
    assert (await svc.dispose_canvas_alarms(recovered_only=True))["disposed_count"] == 1
    assert (await svc.get_canvas_alarms())["funnel"]["plan_total"] == 4
    data["cabinets"].append(dict(box, alarm_id="outage", hitch_name="电源停电", occur_date="2026-12-29 07:55:00"))
    # Current events on this box stay with field staff. Earlier closed records remain reviewable.
    after = await svc.get_canvas_alarms(filter="plan_false")
    assert {c["event_id"] for c in after["clusters"]} == {"PLAN-y", "PLAN-morning"}
    svc.ledger.close()


async def test_alarm_governance_exact_arm_night_safety_and_repair_sheet(tmp_path: Path) -> None:
    from nanobot.webui.smartlight_routes import _dispatch_validated

    common = dict(origin_tbl="report", hitch_name="灯源故障", hitch_dic_id="htch019", lamp_post_code="测试路001",
                  rtu_code="07740044", alone_lamp_id="head", occur_time="2026-12-28 20:00:00",
                  sample_at="2026-12-29 20:30:00", active_power=75, voltage=220, is_switch_on=1,
                  dark_arm=False, is_online=1)
    keep = [
        dict(dark_arm=True), dict(voltage=179), dict(active_power=0), dict(active_power=4.99),
        dict(sample_at="2026-12-29 17:54:59"), dict(occur_time=common["sample_at"]), dict(alone_lamp_id=None),
        dict(origin_tbl="live"), dict(hitch_name="超欠压故障", hitch_dic_id="htch075", voltage=194),
        dict(hitch_name="超欠压故障", hitch_dic_id="htch075", voltage=256),
        dict(hitch_name="不在线", hitch_dic_id="htch028", is_online=0),
        dict(hitch_name="灯杆漏电", hitch_dic_id="htch050"), dict(hitch_name="疑似漏电", hitch_dic_id="htch049"),
        dict(hitch_name="灯源异常亮灯", hitch_dic_id="htch006"), dict(hitch_name="异常亮灯", hitch_dic_id="htch052"),
    ]
    matched = [dict(voltage=180, active_power=5), dict(hitch_name="进缆无电故障", hitch_dic_id="htch074"),
               dict(hitch_name="超欠压故障", hitch_dic_id="htch075", voltage=195),
               dict(hitch_name="不在线", hitch_dic_id="htch028", bucket="chronic"),
               dict(hitch_name="灯源异常灭灯", hitch_dic_id="htch007")]
    over = dict(common, origin_tbl="live", hitch_dic_id="htch002", hitch_name="过流报警", rated_w=120,
                lamp_post_code="城西路三G001", rtu_code="07740054", voltage=229.6, lamp_isp=1.28, active_power=282.1,
                dark_arm=True)
    lamps = [dict(common, **changes, alarm_id=str(i)) for i, changes in enumerate(keep + matched)]
    lamps += [dict(over, alarm_id="high"),
              dict(over, alarm_id="low", lamp_post_code="鞍山西路032", voltage=28.8, active_power=38.49)]
    data = dict(snapshot_at="2026-12-29 20:32:00", night_start="2026-12-29 17:55:00", night_end="2026-12-29 20:32:00",
                lamps=lamps, cabinets=[], recovered=[], recovered_cabinets=[], observations=[], underload=[])
    samples = [dict(over, cop_date=f"2026-12-29 20:{minute}:00", dimming=80) for minute in ("00", "15", "30")]

    def sql(req: httpx.Request) -> httpx.Response:
        params = json.loads(req.content)
        rid = params["request_id"]
        rows: list[dict[str, Any]] = []
        if rid == "alarm-patrol":
            assert "TIMESTAMP '2026-12-29 19:02:00'" in params["sql"] and "NOW()" not in params["sql"]
            assert "alone_lamp_id IN ('head')" in params["sql"]
            rows = [{"heads": samples}]
        elif rid == "canvas-alarms":
            rows = [data]
        elif rid == "canvas-topo-sun":
            rows = [{"is_daytime_cut": False}]
        elif "pole" in rid:
            rows = [{"lamp_post_code": over["lamp_post_code"], "active_alarm_names": "过流报警",
                     "arms": [{"alone_lamp_id": "head", "rated_w": 120, "active_power_w": 282.1, "alarm_names": "过流报警",
                               "measured_dimming": 80, "dimming_value": 80, "is_switch_on": 1}]}]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql))
    response = await svc.get_canvas_alarms()
    f = response["funnel"]
    assert f["raw_total"] - f["non_dispatch"] - f["clustered_lamp_alarms"] - f["plan_total"] == len(keep) + 1
    assert f["actionable_events"] == f["active_clusters"] + f["isolated_faults"] == len(keep) + 1
    assert f["plan_total"] == len(matched) + 1
    groups = response["noise_groups"]
    retained = [item["event_id"] for group in groups for item in group["keep_items"]]
    assert len(retained) == len(set(retained)) == sum(g["keep_count"] for g in groups)
    assert [r["event_id"] for r in groups[1]["keep_items"]] == ["LAMP-low"]
    assert "28.8V" in groups[1]["keep_items"][0]["evidence"]
    assert groups[3]["can_count"] == len(matched)
    assert not any("漏电" in r["title"] for g in groups for r in g["keep_items"])
    export = await svc.export_canvas_xlsx(kind="noise_fix_sheet", snapshot_id=response["snapshot_id"])
    assert export["row_count"] == 1
    contents = str(list(openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["base64"]))).worksheets[0].values))
    assert "360W" in contents and "120W" in contents and "鞍山西路032" not in contents
    assert {c["event_id"] for c in response["clusters"] if c["kind"] == "lamp"} == {
        *(f"LAMP-{i}" for i in range(len(keep))), "LAMP-low",
    }
    rpc = "smartlight.canvas.alarms_calibrate"
    for action, ref in [("calibrate", 360), ("restore", None)]:
        await _dispatch_validated(svc, rpc, {"action": action, "rule_key": "overcurrent_mismatch"})
        arm = (await svc.get_canvas_topology(pole_code="城西路三G001"))["poles"][0]["arms"][0]
        assert arm["rated_w"] == 120 and arm["reference_w"] == ref
    result = await svc.calibrate_canvas_alarms(action="calibrate", rule_key="all")
    assert len(result["plan_rules"]) == 10 and result["funnel"]["plan_calibrated"] == len(matched) + 1
    sheet = await svc.export_canvas_xlsx(kind="repair_sheet")
    assert sheet["row_count"] == f["actionable_events"]
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(sheet["base64"])))
    text = str(list(book.worksheets[0].values))
    assert all(s in text for s in ["灯杆漏电", "疑似漏电", "鞍山西路032", "28.8V"])
    assert "城西路三G001" not in text
    samples[0]["voltage"] = 120
    assert (await svc.get_canvas_alarms())["funnel"]["actionable_events"] == len(keep) + 2
    pinned = await _dispatch_validated(svc, "smartlight.canvas.export_xlsx",
                                       {"kind": "repair_sheet", "snapshot_id": result["snapshot_id"]})
    assert pinned["row_count"] == len(keep) + 1
    svc.ledger.mark_alarms_disposed([("low", 1)], rehearsal=True, disposed_at="2026-12-29 20:35:00")
    with pytest.raises(SmartLightConflictError):
        await svc.export_canvas_xlsx(snapshot_id=result["snapshot_id"])
    svc.ledger.close()


async def test_circuit_governance_rejects_outage_leakage_bad_phase_and_partial_matches() -> None:
    common = dict(occur_date="2026-12-29 18:15:00", rtu_code="07740041", rtu_id="box", hitch_dic_id="htch017",
                  hitch_name="回路断路", hitch_intro="回路断路(1-C-3)")
    over = dict(common, alarm_id="over", hitch_dic_id="htch068", hitch_name="回路过电流",
                hitch_intro="回路过电流(1-B-2|10.01/1.93)")
    boxes = [over, dict(common, alarm_id="empty"), dict(common, alarm_id="partial", hitch_intro="回路断路(1-C-3,1-A-1)"),
             dict(common, alarm_id="lost"), dict(common, alarm_id="lit")]
    samples = [dict(rtu_id="box", cop_date=f"2026-12-{day} 20:{minute}:00", road_ids=" 1, 2,3",
                    road_realy_ids=" 1,1,1", road_power_types=" A,B,C", road_isps="0,10.01,0",
                    road_rating_isps="0,1.93,9.58", u_a=220, u_b=219, u_c=230)
               for day in (28, 29) for minute in ("00", "15", "30")]
    loads = [dict(alarm_id=key, address="1-B-2" if key == "over" else "1-C-3",
                  heads=10 if key in {"lost", "lit"} else 0, lit=8 if key == "lit" else 0, lost=key == "lost")
             for key in ("over", "empty", "partial", "lost", "lit")]
    data = dict(snapshot_at="2026-12-29 20:32:00", night_start="2026-12-29 17:55:00", night_end="2026-12-29 20:32:00",
                cabinets=boxes, lamps=[], recovered=[], recovered_cabinets=[], observations=[], underload=loads)

    def sql(req: httpx.Request) -> httpx.Response:
        result = {"phases": samples} if json.loads(req.content)["request_id"] == "alarm-patrol" else data
        return httpx.Response(200, json={"ok": True, "rows": [result]})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(sql))

    async def plans() -> dict[str, dict[str, str]]:
        return {c["event_id"]: c for c in (await svc.get_canvas_alarms(filter="plan_false"))["clusters"]}

    matches = await plans()
    assert set(matches) == {"PLAN-over", "PLAN-empty", "PLAN-lit"}
    assert "第1支路B相第2回路近 3 次稳定" in matches["PLAN-over"]["evidence"]
    assert "近 48 小时监测记录调整额定电流" in matches["PLAN-over"]["evidence"]
    assert "第1支路B相第2回路 参考" in matches["PLAN-over"]["recommendation"]
    assert "第1支路C相第3回路（空载电流报警开启）" in matches["PLAN-empty"]["original_setting"]
    assert "第1支路C相第3回路未接灯" in matches["PLAN-empty"]["evidence"]
    assert "第1支路C相第3回路告警后 8/10 盏亮灯" in matches["PLAN-lit"]["evidence"]
    assert all("1-B-2" not in c["evidence"] and "1-C-3" not in c["evidence"] for c in matches.values())
    samples[-1]["u_b"] = 28
    assert "PLAN-over" not in await plans()
    samples[-1]["u_b"] = 220
    samples[0]["road_isps"] = "0,10.01,2"
    assert "PLAN-empty" not in await plans()
    boxes.append(dict(common, alarm_id="leak", hitch_dic_id="htch047", hitch_name="支路漏电报警"))
    assert "PLAN-over" not in await plans()


def test_upgrade_local_alarm_calibrations_preserves_active_switches(tmp_path: Path) -> None:
    import sqlite3

    from nanobot.smartlight.ops_ledger import LEDGER_FILENAME, SmartLightOpsLedger

    with sqlite3.connect(tmp_path / LEDGER_FILENAME) as db:
        db.execute("CREATE TABLE local_alarm_calibrations (rule_key TEXT PRIMARY KEY CHECK(rule_key IN "
                   "('under05','rating','timing','chronic_offline_ledger')),calibrated_at TEXT NOT NULL)")
        db.execute("INSERT INTO local_alarm_calibrations VALUES ('rating','2026-12-28 10:00:00')")
    ledger = SmartLightOpsLedger(tmp_path)
    added = {"lit_stale", "empty_circuit", "overcurrent_mismatch", "early_shutoff", "sunrise_daylit", "orphan_ledger"}
    ledger.set_alarm_calibrations(added, restore=False)
    assert ledger.alarm_calibrations() == {"rating", *added}
    ledger.close()
    with sqlite3.connect(tmp_path / LEDGER_FILENAME) as db:
        assert db.execute("SELECT calibrated_at FROM local_alarm_calibrations WHERE rule_key='rating'").fetchone()[0] == "2026-12-28 10:00:00"


def test_alarm_evidence_measurement_and_time_boundaries() -> None:
    from nanobot.smartlight.alarm_evidence import correlate, lamp_evidence

    query = build_alarm_snapshot_sql()
    assert "LEFT JOIN cab_pole_counts" in query
    for cte in ("lamp_items AS (", "self_recovered_lamp AS ("):
        fields = query.split(cte, 1)[1].split("    FROM ", 1)[0]
        assert all(k in fields for k in ("lc.is_online", "lc.power_factor", "AS arm_dark", "AS elapsed_hours"))

    now = datetime(2026, 12, 21, 12)
    row = dict(occur_time="2026-12-21 11:20:00", last_seen_time="2026-12-21 11:20:59",
               sample_at="2026-12-19 12:00:00", hitch_name="超欠压故障", voltage=28.8, lamp_post_code="北路01")
    text = lamp_evidence(row, now, recovered=False)["evidence"]
    assert "已持续 40 分钟" in text and "最近刷新" not in text
    assert "巡测已停更 2 天" in text and "-191.2V" in text and "0W" not in text
    cab = dict(alarm_id="one", rtu_code="B3", occur_date=row["occur_time"], last_date="2026-12-21 11:21:00",
               hitch_name="通信失败", patrol_at="2026-12-21 11:10:00", relay_patrol_fresh=True, incoming_a=3)
    boxes, _ = correlate([cab], [], [], set(), now=now)
    assert all(word in boxes[0]["evidence"] for word in ("最近刷新", "未满 24 小时", "进线 3A"))


async def test_alarm_evidence_detail_and_retention_reasons(tmp_path: Path) -> None:
    base = dict(occur_time="2026-12-01 00:01:00", last_seen_time="2026-12-01 00:01:00",
                rtu_code="B1", rtu_id="b", sample_at="2026-12-01 01:00:00", voltage=228,
                active_power=0, lamp_isp=0, rated_w=100, arm_dark=True, dark_arm=True,
                has_pole=True, alarm_sunrise="07:17")

    def lamp(key: str, name: str, **kw: Any) -> dict[str, Any]:
        return dict(base | kw, alarm_id=key, lamp_post_code=key, hitch_name=name)

    loaded = dict(active_power=270, lamp_isp=1.23, power_factor=0.96, dimming_value=100, arm_dark=False)
    box = dict(occur_date="2026-12-01 00:00:00", last_date="2026-12-19 00:00:00", hitch_name="通信失败")
    data = dict(
        snapshot_at="2026-12-21 00:01:00", observations=[], underload=[],
        cabinets=[dict(box, alarm_id="missing"), dict(box, alarm_id="box", rtu_code="B1", rtu_id="b",
                                                     pole_count=23, patrol_at="2026-11-30 00:00:00")],
        recovered=[lamp("past", "灯杆漏电", **loaded, item_category="SELF_RECOVERED",
                        last_seen_time="2026-12-01 02:00:00")],
        recovered_cabinets=[dict(box, alarm_id="past-box", hitch_name="回路过电流", rtu_code="B2",
                                 patrol_at="2026-12-21 00:00:00", relay_patrol_fresh=True, outgoing_a=6)],
        lamps=[
            lamp("drive", "灯源异常灭灯"), lamp("lost", "灯源故障", arm_dark=False, dark_arm=False, voltage=0),
            lamp("over", "过流报警", **loaded), lamp("leak", "疑似漏电", **loaded),
            lamp("cut", "进缆无电故障", last_seen_time="2026-12-01 06:24:00"),
            lamp("day", "灯源异常亮灯", **loaded),
            lamp("comm", "不在线", bucket="chronic", alone_lamp_id="one", hitch_dic_id="htch028",
                 is_online=0, arm_dark=False, dark_arm=False, active_power=None, lamp_isp=None, voltage=None),
            lamp("old", "灯源故障", sample_at="2026-11-30 23:00:00", **loaded),
        ],
    )
    service = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})))
    result = await service.get_canvas_alarms()
    export = await service.export_canvas_xlsx(kind="repair_sheet", snapshot_id=result["snapshot_id"])
    service.ledger.close()
    events = {c["event_id"]: c for c in result["clusters"]}
    assert result["funnel"]["actionable_events"] == 10
    sheet = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["base64"]))).worksheets[0]
    header, *rows = list(sheet.values)
    assert len(rows) == 10
    assert {r[header.index("研判依据与核查建议")] for r in rows} == {
        c["evidence"] for c in events.values() if not c["recovered"]
    }
    for c in events.values():
        detail = c["evidence_detail"]
        assert set(detail) == {"timeline", "telemetry", "verdict", "advice"}
        assert all(value and value in c["evidence"] for value in detail.values())
    past = events["REC-past"]["evidence"]
    assert all(word in past for word in ("首次告警", "02:00:00", "已退出实时", "退出实时告警不代表已修好", "配电箱 B1",
                                          "228V / 1.23A / 270W", "功率因数 0.96", "调光 100%", "现场复核安全"))
    assert "夜间反复出现" in events["REC-past-box"]["evidence"] and "出线 6A" in events["REC-past-box"]["evidence"]
    comm = events["LAMP-comm"]["evidence"]
    assert all(word in comm for word in ("已持续离线 20 天", "暂无同臂有效巡测", "符合长期离线单独跟进条件", "离线满 7 天", "通信卡"))
    assert "暂不符合" not in comm
    assert "本臂带电但零功率" in events["LAMP-drive"]["evidence"]
    assert "驱动" in events["LAMP-drive"]["evidence"] and "上游支路失电" in events["LAMP-lost"]["evidence"]
    assert "断电隔离" in events["LAMP-leak"]["evidence"]
    over = events["LAMP-over"]["evidence"]
    assert all(word in over for word in ("1.23A", "270W", "额定 100W", "同杆另一灯臂", "停更 19 天", "过载"))
    assert "该杆有灯臂" not in over and "本臂带电" not in over
    boxes = {c["rtu_code"]: c["evidence"] for c in events.values() if c["kind"] == "cabinet"}
    assert "台账漏登" in boxes[""] and "无关联终端" in boxes[""]
    assert all(word in boxes["B1"] for word in ("下辖 23 杆", "长期失联", "同箱另有8条", "已停更 21 天"))
    kept = {r["pole_code"]: r for g in result["noise_groups"] for r in g["keep_items"] if r["pole_code"]}
    assert "53 分钟" in kept["cut"]["reason"] and "开关灯前后 25 分钟" in kept["cut"]["reason"]
    assert "0W" in kept["drive"]["reason"] and "失电" in kept["lost"]["reason"]
    assert "告警后" in kept["old"]["reason"] and "离线" in kept["comm"]["reason"]
    assert "07:17" in kept["day"]["reason"] and "7 小时" in kept["day"]["reason"]
    assert "1.23A" in kept["over"]["reason"] and "额定 100W" in kept["over"]["reason"]
    assert "不能只改台账，需现场排查线路是否过载" in kept["over"]["reason"]
    assert kept["drive"]["evidence_detail"] == events["LAMP-drive"]["evidence_detail"]


async def test_dimming_clock_drift_and_cabinet_safety_reasons(tmp_path: Path) -> None:
    lamp = dict(hitch_name="欠流报警", hitch_dic_id="htch003", occur_time="2026-12-28 22:50:00",
                sample_at="2026-12-28 22:55:00", voltage=230, active_power=24, lamp_isp=0.11, is_switch_on=1)
    cases = {
        "fast": {"sample_at": "2026-12-28 22:58:00"},
        "edge": {"occur_time": "2026-12-28 23:05:00", "sample_at": "2026-12-28 23:05:00"},
        "before": {"sample_at": "2026-12-28 22:45:00"},
        "future": {"sample_at": "2026-12-28 23:05:01"},
        "early": {"sample_at": "2026-12-28 22:44:59"},
        "late": {"occur_time": "2026-12-28 23:05:01", "sample_at": "2026-12-28 23:05:00"},
    }
    boxes = {"over": "回路过电流", "comm": "通信失败", "open": "回路断路", "leak": "支路漏电报警", "low": "欠压报警"}
    data = {
        "snapshot_at": "2026-12-28 22:55:00",
        "observations": [], "recovered": [], "recovered_cabinets": [], "underload": [],
        "lamps": [dict(lamp | cases.get(key, {}), rtu_code=key, lamp_post_code=key, alarm_id=key)
                  for key in [*cases, *boxes]],
        "cabinets": [dict(rtu_code=key, alarm_id=f"box-{key}", hitch_name=name, occur_date="2026-12-28 22:40:00")
                     for key, name in boxes.items()],
    }
    service = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    result = await service.get_canvas_alarms(filter="plan_false")
    assert {c["event_id"] for c in result["clusters"] if c["rule_key"] == "under05"} == {
        "PLAN-fast", "PLAN-edge", "PLAN-before", "PLAN-over", "PLAN-comm", "PLAN-open",
    }
    dimming = next(g for g in result["noise_groups"] if g["group_key"] == "dimming")
    kept = {c["rtu_code"]: c["reason"] for c in dimming["keep_items"]}
    assert set(kept) == {"leak", "low", "future", "early", "late"}
    for key in ("leak", "low"):
        assert boxes[key] in kept[key] and "为防漏报不作误报处理" in kept[key]
    assert "为防漏报不作误报处理" not in kept["early"]
    funnel = result["funnel"]
    assert funnel["actionable_events"] == funnel["raw_total"] - funnel["non_dispatch"] - (
        funnel["clustered_lamp_alarms"] + funnel["plan_total"]
    ) == 10
    service.ledger.close()


async def test_alarm_triage_time_and_electrical_safety_guards() -> None:
    box = dict(hitch_name="回路欠电流", rtu_code="07740084", timed_rating=False,
               hitch_intro="回路欠电流(4-B-11| 23.75/30.30)", sunset="17:55:00")
    clocks = ["06:52:59", "06:53:00", "07:10:59", "07:11:00", "17:44:59", "17:45:00",
              "18:05:00", "18:05:01", "19:59:59", "20:00:00"]
    boxes = [dict(box, alarm_id=c, occur_date=f"2026-12-28 {c}") for c in clocks]
    base = boxes[-1]
    lamp = dict(hitch_name="欠流报警", rtu_code="07740084", occur_time="2026-12-28 23:00:00",
                sample_at="2026-12-28 23:10:00", voltage=220, active_power=50, lamp_isp=0.25, is_switch_on=100)
    unsafe = [{"hitch_name": n} for n in ["过流报警", "疑似漏电", "灯源故障", "通信失败", "进缆无电故障"]]
    unsafe += [dict(rated_w=30, active_power=0), dict(voltage=0), dict(lamp_isp=0.5), dict(is_switch_on=0),
               dict(sample_at="2026-12-28 22:54:59"), dict(active_power=None)]
    data = {
        "snapshot_at": "2026-12-29 00:00:00",
        "observations": [], "recovered": [], "recovered_cabinets": [],
        "cabinets": [*boxes, dict(base, alarm_id="zero", hitch_intro="回路欠电流(4-B-11|0/30)"),
                     dict(base, alarm_id="rated", timed_rating=True), dict(base, alarm_id="lost"),
                     dict(base, alarm_id="lit", timed_rating=True), dict(base, alarm_id="danger", hitch_name="回路过电流")],
        "underload": [dict(alarm_id="lost", address="4-B-11", lit=0, heads=3, lost=True),
                      dict(alarm_id="lit", address="4-B-11", lit=2, heads=3, lost=False)],
        "lamps": [dict(lamp, alarm_id=str(i), **changes) for i, changes in enumerate(unsafe)],
    }
    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    events = (await svc.get_canvas_alarms(filter="plan_false"))["clusters"]
    assert {r["event_id"].removeprefix("PLAN-"): r["rule_key"] for r in events} == {
        "06:52:59": "rating", "06:53:00": "timing", "07:10:59": "timing",
        "17:45:00": "timing", "18:05:00": "timing", "20:00:00": "rating", "lit": "rating",
    }


async def test_midnight_active_circuit_and_unregistered_pole() -> None:
    data = _alarm_data()
    data["cabinets"][0] = {
        **data["cabinets"][0], "conduct_statue": 0, "hitch_intro": "回路断路(2-A-4)",
        "relay_patrol_fresh": True, "patrol_at": "2026-12-25 20:17:00",
        "off_relay_ids": " 2,2,2", "relay_ids": "2", "relay_isps": "2.39",
    }
    data["observations"][0]["powered"] = True
    data["lamps"].extend([
        {"alarm_id": "old", "bucket": "chronic", "hitch_name": "不在线", "occur_time": "2025-12-25", "elapsed_hours": 9000},
        {"alarm_id": "removed", "has_pole": False, "lamp_post_code": "旧路1", "rtu_code": "07740085", "hitch_name": "欠流"},
    ])
    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    result = await svc.get_canvas_alarms()
    assert result["offline_ledger"][0]["hours"] == 9000
    assert result["funnel"]["self_recovered"] == 1 and result["funnel"]["clustered_lamp_alarms"] == 0
    events = {c["event_id"]: c for c in result["clusters"]}
    event = next(c for c in events.values() if c["event_id"].startswith("CAB-07740085-"))
    assert "第2支路A相第4回路" in event["evidence"] and not event["recovered"]
    assert "反馈分闸" in event["evidence"] and "1盏灯仍有电压和功率读数" in event["evidence"]
    assert not events["LAMP-removed"]["sample_poles"]
    assert "杆号未匹配" in events["LAMP-removed"]["evidence"]


def test_alarm_excludes_live_circuit_and_contradictory_samples() -> None:
    from nanobot.smartlight.alarm_evidence import cabinet_description, correlate

    data = _alarm_data()
    cab = data["cabinets"][0]
    cab.update(relay_patrol_fresh=True, road_ids="1,4", road_isps="0,1", patrol_at="2026-12-25 20:17:00")
    boxes, _ = correlate([cab], data["lamps"][:1], data["observations"], set())
    assert not boxes[0]["linked"]
    cab.update(road_isps="0,0", u_a=220, u_b=220, u_c=220, i_a=0, i_b=0, i_c=0, outgoing_a=3)
    boxes, _ = correlate([cab], data["lamps"][:1], data["observations"], set())
    assert not boxes[0]["linked"] and "进线为零" in boxes[0]["evidence"]
    name, details = cabinet_description({"hitch_intro": "回路欠电流(1-A-1| 7.85/ 11.20,1-B-2|2/5)"})
    assert name == "回路欠电流" and "告警时7.85A，基准11.20A" in details and "第2回路" in details


def _sql_rows(rows: list[Any], **metadata: Any) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "rows": rows, **metadata})


def _sun_row(daytime: bool, **fields: Any) -> dict[str, Any]:
    return {"sun_date": "2026-12-26", "sunrise_time": "07:15", "sunset_time": "17:53",
            "is_daytime_cut": daytime, **fields}


def _street_row(street_id: str, name: str, poles: int, lamps: int, **fields: Any) -> dict[str, Any]:
    return {"street_id": street_id, "street_name": name, "pole_count": poles, "lamp_count": lamps, **fields}


def _cabinet_row(rtu_code: str, name: str, **fields: Any) -> dict[str, Any]:
    code = rtu_code[-4:]
    return {"control_cabinet_id": f"cab-{code}", "control_cabinet_code": code,
            "control_cabinet_name": name, "rtu_id": f"rtu-{code}", "rtu_code": rtu_code,
            "rtu_name": name, **fields}


def _wanbao_streets() -> list[dict[str, Any]]:
    return [
        {"road": "万宝街", "poles": 25, "fault_poles": 4, "unlit": 2, "lit_alarm": 2, "lit": 13, "unmonitored": 8},
        {"road": "宝泉巷", "poles": 5, "fault_poles": 0, "unlit": 0, "lit_alarm": 0, "lit": 5, "unmonitored": 0},
    ]


def _make_sql_mock() -> tuple[httpx.MockTransport, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/query"
        assert request.headers.get("X-Login-Id") == "hezhou"
        assert request.headers.get("Authorization") == "Bearer sql-tok-test"
        assert "application/json" in request.headers.get("Content-Type", "")
        content_len = int(request.headers.get("Content-Length", "0"))
        assert content_len == len(request.content) and content_len > 0

        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])
        if body.get("request_id") == "audit-pole-roads":
            return _sql_rows([dict(pole="爱莲西路001", road="爱莲西路")])
        max_rows = int(body["max_rows"])
        assert 1 <= max_rows <= 500
        assert "sl." in sql
        # Guard against unprefixed tables or forbidden date cast trap
        assert "read_date_time::date" not in sql
        recorded.append(body)

        req_id = str(body.get("request_id") or "")

        if req_id == "canvas-alarms":
            assert "WHERE a.conduct_statue = 0) AS cabinets" in sql
            assert "WHERE a.conduct_statue = 1) AS recovered_cabinets" in sql
            assert "WHERE la.alarm_state = 0" in sql.split("active_lamp_live_only AS")[1].split("merged_active_lamp_alarms AS")[0]
            assert "WHERE la.alarm_state = 1" in sql.split("self_recovered_lamp AS")[1]
            assert "sl.r_hitch_alarm_single" in sql and "sl.l_his_coplog" in sql
            assert "m.occur_date <= NOW() - INTERVAL '72 hours'" in sql
            return _sql_rows([_alarm_data()])

        # Q1.1 Unified Cockpit Summary
        if "yesterday_total_kwh" in sql or "SELECT * FROM sun" in sql:
            return _sql_rows([
                _sun_row(
                    daytime=True, sunrise_time="7:15", cabinet_total=131, rtu_total=131, rtu_disabled=2,
                    rtu_online=128, rtu_offline=1, street_total=99, active_street_total=96, pole_total=6276,
                    controller_total=6276, lamp_total=11454, total_rated_kw=1227.05, main_road_lamps=6276,
                    aux_road_lamps=4615, sidewalk_lamps=375, landscape_lamps=188, open_rate_date="2026-12-25",
                    open_rate_pct=98.52, lamp_count=11454, plan_open_count=11432, open_count=8393,
                    abnormal_close_count=126, non_calc_count=2913, online_rate_date="2026-12-25",
                    online_rate_pct=91.1, alone_lamp_control_count=6276, online_count=5330,
                    online_lamp_count=8854, total_plans=31, active_plans=31, raw_rtu_alarms=76,
                    active_rtu_alarms=74, recovered_rtu_alarms=2, raw_lamp_report_alarms=1015,
                    lamp_offline_noise=447, actionable_lamp_report_alarms=568, self_recovered_lamp_alarms=118,
                    fault_rtu_clusters=53, yesterday_total_kwh=6842.5, latest_energy_date="2026-12-25",
                ),
            ], rowcount=1)

        # Q1.2 & Q5.1 Street Rates & Q_STREETS_CATALOG
        if "prev_7d_open_pct" in sql:
            return _sql_rows([
                _street_row(
                    "st1061681277387153408", "桃源路", 61, 124, report_date="2026-12-25", open_count=0,
                    abnormal_close_count=111, latest_open_pct=0.0, prev_7d_open_pct=96.4, open_delta_pct=-96.4,
                    latest_online_pct=95.08, prev_7d_online_pct=95.5, online_delta_pct=-0.42,
                ),
                _street_row(
                    "st-xhw", "潇贺大道西段", 452, 769, report_date="2026-12-25", open_count=762,
                    abnormal_close_count=2, latest_open_pct=99.1, prev_7d_open_pct=99.0, open_delta_pct=0.1,
                    latest_online_pct=97.2, prev_7d_online_pct=97.0, online_delta_pct=0.2,
                ),
            ])

        if "effective_eval_lamps" in sql or "st_assets" in sql:
            return _sql_rows([
                _street_row(
                    "st1061681277387153408", "桃源路", 61, 124, plan_open_count=124, open_count=0,
                    abnormal_close_count=111, non_calc_count=13, open_rate_pct=0.0, online_rate_pct=95.08,
                ),
                _street_row(
                    "st-jg", "景观大道", 262, 578, plan_open_count=578, open_count=570, abnormal_close_count=3,
                    non_calc_count=5, open_rate_pct=99.48, online_rate_pct=98.1,
                ),
                _street_row(
                    "st-xhw", "潇贺大道西段", 452, 769, plan_open_count=769, open_count=762, abnormal_close_count=2,
                    non_calc_count=5, open_rate_pct=99.1, online_rate_pct=97.2,
                ),
            ])

        # Q2.1 All Cabinets
        if "coord_anomaly" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740084", "桃源路1#箱变", street_id="st1061681277387153408", street_name="桃源路", gcj_lng=111.5542,
                    gcj_lat=24.4126, coord_anomaly=False, online_state="online", u_a=228.1, u_b=229.0, u_c=227.5,
                    i_a=0.0, i_b=0.0, i_c=0.0, total_current_a=0.0, a_power_factor="0.96", time_based_rating=True,
                    road_ids=" 6", road_rating_isps=" 7.71", road_isps="4.69",
                    alarm_details="回路欠电流(2-C-6|4.69/7.71)", relay_patrol_fresh=True, relay_ids=" 1,2",
                    relay_isps=" 10.0,4.69", off_relay_ids="2,2", last_patrol_time="2026-12-26 13:15:00",
                    pole_count=61, lamp_count=124, active_rtu_alarms=2, rtu_alarm_names="回路欠电流",
                    downstream_lamp_faults=55, relay_total=3, relay_enabled_cnt=1, ext_power_cnt=0,
                ),
                _cabinet_row(
                    "07740001", "景观大道1#49号杆", street_id="st-jg", street_name="景观大道", gcj_lng=0.0, gcj_lat=0.0,
                    coord_anomaly=True, online_state="online", relay_patrol_fresh=True, on_relay_ids=" 4,4,4",
                    off_relay_ids=" 1,1,1", u_a=222.8, u_b=223.1, u_c=222.5, i_a=14.2, i_b=13.8, i_c=14.0,
                    total_current_a=42.0, last_patrol_time="2026-12-26 13:20:00", pole_count=68, lamp_count=136,
                    active_rtu_alarms=0, rtu_alarm_names="", downstream_lamp_faults=0, relay_total=4,
                    relay_enabled_cnt=4, ext_power_cnt=1,
                ),
            ])

        # Q2.2 Poles with JSON_AGG arms
        if "wiring_roads AS" in sql:
            return _sql_rows([
                dict(
                    rtu_id="rtu-0084",
                    wiring_rows=[
                        dict(
                            relay_no=2, circuit_no=6, phase="C", external_power_flag=1, rated_a=7.71,
                            current_a=4.69,
                            pole_codes=[
                                "桃源路001",
                                "桃源路001",
                            ],
                            leak_ma=0.55,
                        ),
                    ],
                ),
            ])
        if "JSON_AGG" in sql and "matched_lamps" not in sql:
            return _sql_rows([
                dict(
                    lamp_post_id="lp-ty-001", lamp_post_code="桃源路001", lamp_post_number=1,
                    street_id="st1061681277387153408", street_name="桃源路", control_cabinet_id="cab-0084",
                    control_cabinet_code="0084", control_cabinet_name="桃源路1#箱变", rtu_id="rtu-0084",
                    rtu_code="07740084", gcj_lng=111.5548, gcj_lat=24.4129, arm_count=2, live_online_arms=0,
                    last_lit_arms=0, total_rated_w=200.0, last_energized_v=0.0, last_energized_i=0.0,
                    last_energized_w=0.0, last_telemetry_time="2026-12-25 23:40:00", active_alarm_count=1,
                    active_alarm_names="进缆无电故障",
                    arms=[
                        dict(
                            alone_lamp_id="al-ty-1", last_energized_at="2026-12-25T15:40:00+00:00",
                            alarm_names="进缆无电故障", power_factor=0.96, arm_no=1,
                            lamp_effect_id="le934271148199780353", lamp_effect_name="主道灯", rated_w=140.0,
                            is_online=0, is_switch_on=0, dimming_value=0, voltage_v=0.0, current_a=0.0,
                            active_power_w=0.0, cop_date="2026-12-25 23:40:00",
                        ),
                        dict(
                            alone_lamp_id="al-ty-2", arm_no=2, lamp_effect_id="le934271148199780354",
                            lamp_effect_name="辅道灯", rated_w=60.0, is_online=0, is_switch_on=0, dimming_value=0,
                            voltage_v=0.0, current_a=0.0, active_power_w=0.0, cop_date="2026-12-25 23:40:00",
                        ),
                    ],
                ),
                dict(
                    lamp_post_id="lp-pa-002", lamp_post_code="平安西路002", lamp_post_number=2, street_id="st-pa",
                    street_name="平安西路", control_cabinet_id="cab-0065", control_cabinet_code="0065",
                    control_cabinet_name="平安西路2#明华酒店", rtu_id="rtu-0065", rtu_code="07740065", gcj_lng=111.567237,
                    gcj_lat=24.400836, arm_count=2, live_online_arms=0, last_lit_arms=2, total_rated_w=140.0,
                    last_energized_v=239.1, last_energized_i=0.63, last_energized_w=138.4,
                    last_telemetry_time="2026-12-25 23:55:00", active_alarm_count=0, active_alarm_names="",
                    arms=[
                        dict(
                            alone_lamp_id="al-pa-1", restored=True, arm_no=1,
                            lamp_effect_id="le934271148199780353", lamp_effect_name="主道灯", rated_w=90.0,
                            is_online=0, is_switch_on=100, dimming_value=100, voltage_v=239.1, current_a=0.41,
                            active_power_w=89.2, cop_date="2026-12-25 23:55:00",
                        ),
                        dict(
                            alone_lamp_id="al-pa-2", arm_no=2, lamp_effect_id="le934271148199780354",
                            lamp_effect_name="辅道灯", rated_w=50.0, is_online=0, is_switch_on=100,
                            dimming_value=100, voltage_v=239.1, current_a=0.22, active_power_w=49.2,
                            cop_date="2026-12-25 23:55:00",
                        ),
                    ],
                ),
            ])

        # Q2.3 9-Layer Causal Topology
        if "diagnosis_verdict" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740084", "桃源路1#箱变", cabinet_street_name="桃源路", rtu_state="online", u_a=228.1, u_b=229.0,
                    u_c=227.5, rtu_alarm_cnt=2, active_rtu_alarms="回路欠电流", rturelay_id="rel-0084-1",
                    rturelay_number=1, rturelay_name="支路1", relay_enabled=0, external_power_flag=0,
                    road_switch_id="rs-0084-1", road_switch_number=1, rturoad_id="rd-0084-1", rturoad_number=1,
                    rturoad_name="回路1", phase="A相", rated_current_a=25.0, live_loop_current_a=0.0,
                    live_relay_on=0, leak_current_ma=2.1, downstream_poles=55, downstream_controllers=55,
                    downstream_lamps=111, loop_rated_w=15540.0, unlit_lamps=111, alarm_lamps=55,
                    power_or_dark_alarm_lamps=55, hw_fault_lamps=0, diagnosis_verdict="RELAY_DISABLED_UNLIT",
                ),
            ])

        # Q3.1 Dual-arm effects on target street/pole
        if "last_measured_kw" in sql:
            return _sql_rows([
                _street_row(
                    "st-jg", "景观大道", 262, 262, lamp_effect_id="le934271148199780353", lamp_effect_name="主道灯",
                    controller_count=262, total_rated_w=39030.0, total_rated_kw=39.03, avg_lamp_w=149.0,
                    last_lit_lamps=260, last_measured_kw=38.5,
                ),
                _street_row(
                    "st-jg", "景观大道", 262, 262, lamp_effect_id="le934271148199780354", lamp_effect_name="辅道灯",
                    controller_count=262, total_rated_w=38970.0, total_rated_kw=38.97, avg_lamp_w=148.7,
                    last_lit_lamps=259, last_measured_kw=38.1,
                ),
                _street_row(
                    "st-jg", "景观大道", 54, 54, lamp_effect_id="le934271148203974656", lamp_effect_name="人行道",
                    controller_count=54, total_rated_w=8040.0, total_rated_kw=8.04, avg_lamp_w=148.9,
                    last_lit_lamps=54, last_measured_kw=7.9,
                ),
            ])

        # Q3.2 Associated relays & blast radius
        if "cross_street_poles" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740001", "景观大道1#49号杆", rturelay_id="rel-1", rturelay_number=1, rturelay_name="支路1",
                    is_enabled=1, external_power_flag=0, target_street_poles=130, target_street_lamps=260,
                    cross_street_poles=0, cross_street_names=None, target_rated_w=39000.0,
                ),
                _cabinet_row(
                    "07740001", "景观大道1#49号杆", rturelay_id="rel-4", rturelay_number=4, rturelay_name="支路4(智慧合杆常电)",
                    is_enabled=1, external_power_flag=1, target_street_poles=12, target_street_lamps=24,
                    cross_street_poles=0, cross_street_names=None, target_rated_w=3600.0,
                ),
            ])

        # Q3.3 Street plans via control_unit_filter & strat_time_type
        if "strat_time_type" in sql:
            return _sql_rows([
                dict(
                    street_name="景观大道", onoff_plan_id="plan-jg-4", onoff_plan_name="4景观大道22点关辅道", is_enable=1,
                    step_index=1, start_time="22:00", strat_time_type=0, dimming_pct=80, power_model=2,
                    on_off_model=0,
                    matched_lamps=[
                        [
                            "80",
                            "主道灯",
                            100,
                        ],
                    ],
                    action_label="调光 80%", target_effects="主道灯",
                ),
                dict(
                    street_name="景观大道", onoff_plan_id="plan-jg-4", onoff_plan_name="4景观大道22点关辅道", is_enable=1,
                    step_index=2, start_time="22:30", strat_time_type=0, dimming_pct=50, power_model=2,
                    on_off_model=0,
                    matched_lamps=[
                        [
                            "50",
                            "辅道灯",
                            100,
                        ],
                    ],
                    action_label="调光 50%", target_effects="辅道灯",
                ),
            ])

        # Q5.2 Deduplicated Energy Anomalies
        if "energy_anomaly_type" in sql:
            return _sql_rows([
                dict(
                    control_cabinet_code="0046", control_cabinet_name="前进路控制箱", rtu_id="rtu-0046",
                    rtu_code="07740046", rtu_name="前进路控制箱", street_name="前进路", target_date="2026-12-25",
                    yesterday_kwh=18.8, prior_7d_avg_kwh=70.0, delta_kwh=-51.2, delta_pct=-73.1,
                    energy_anomaly_type="DROP_GT_50PCT",
                ),
                dict(
                    control_cabinet_code="0035", control_cabinet_name="建设路11#金泰花园", rtu_id="rtu-0035",
                    rtu_code="07740035", rtu_name="建设路11#金泰花园", street_name="建设路", target_date="2026-12-25",
                    yesterday_kwh=132.4, prior_7d_avg_kwh=76.23, delta_kwh=56.17, delta_pct=73.7,
                    energy_anomaly_type="SPIKE_GT_50PCT",
                ),
            ])

        # Period energy tool query
        if "period_kwh" in sql:
            return _sql_rows([
                dict(
                    control_cabinet_code="0001", control_cabinet_name="景观大道1#49号杆", rtu_code="07740001",
                    rtu_name="景观大道1#49号杆", street_name="景观大道", period_kwh=612.4, days_reported=7,
                ),
            ])

        # Daily energy tool query
        if "positive_days" in sql:
            return _sql_rows([
                dict(
                    report_date="2026-12-25", rtu_code="07740046", control_cabinet_code="0046",
                    control_cabinet_name="前进路控制箱", daily_kwh=18.8, avg_kwh=70.0,
                ),
            ])

        # Unified raw alarms tool query
        if "db_disposed_or_recovered" in sql:
            return _sql_rows([
                dict(
                    alarm_id="RA-101", source="rtu", hitch_dic_id="htch012", alarm_type="回路断路",
                    device_code="07740085", device_name="江北路2#贺州税务局", road_name="江北路",
                    occur_time="2026-12-25 20:15:00", db_disposed_or_recovered=0, alarm_info="支路1回路断路",
                ),
                dict(
                    alarm_id="LR-5001", source="lamp", hitch_dic_id="htch019", alarm_type="灯源故障",
                    device_code="建设路018", device_name="建设路2#控制箱", road_name="建设路",
                    occur_time="2026-12-25 21:10:00", db_disposed_or_recovered=0, alarm_info="主道灯功率0W",
                ),
            ])

        # Resolve lamps for propose_operation / act_canvas_control
        if "AS post_code" in sql:
            return _sql_rows([
                dict(
                    lamp_id="al-jg-001-m", post_id="lp-jg-001", post_code="景观大道001", post_number=1,
                    street_id="st-jg", street_name="景观大道", effect_id="le934271148199780353", effect_name="主道灯",
                    rated_w=150.0, is_online=0, is_switch_on=100, dimming_value=100, power_curb=0,
                ),
                dict(
                    lamp_id="al-jg-001-a", post_id="lp-jg-001", post_code="景观大道001", post_number=1,
                    street_id="st-jg", street_name="景观大道", effect_id="le934271148199780354", effect_name="辅道灯",
                    rated_w=150.0, is_online=0, is_switch_on=100, dimming_value=100, power_curb=0,
                ),
                dict(
                    lamp_id="al-jg-001-s", post_id="lp-jg-001", post_code="景观大道001", post_number=1,
                    street_id="st-jg", street_name="景观大道", effect_id="le934271148203974656", effect_name="人行道",
                    rated_w=60.0, is_online=0, is_switch_on=100, dimming_value=100, power_curb=0,
                ),
            ])

        # Resolve RTU relays for rtu.switch
        if "rl.external_power_flag" in sql and "on_relay_ids" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740001", "景观大道1#49号杆", online_state="online", on_relay_ids="1,4", rturelay_id="rel-1",
                    rturelay_number=1, rturelay_name="支路1", is_enabled=1, external_power_flag=0,
                ),
                _cabinet_row(
                    "07740001", "景观大道1#49号杆", online_state="online", on_relay_ids="1,4", rturelay_id="rel-4",
                    rturelay_number=4, rturelay_name="支路4(24h常电)", is_enabled=1, external_power_flag=1,
                ),
            ])

        if req_id in {"coordinate-roads", "circuit-gaps", "canvas-plans"}:
            return _sql_rows([])
        raise AssertionError(f"Unhandled SQL in mock ({req_id}):\n{sql}")

    return httpx.MockTransport(handler), recorded


def _make_diag_mock(*, fail_timeout: bool = False) -> tuple[httpx.MockTransport, list[str]]:
    called_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        called_paths.append(str(request.url))
        # Ensure slow 17.8s abnormal-device endpoint is NEVER called on tab load
        assert "abnormal-device" not in path
        if fail_timeout:
            raise httpx.ReadTimeout("diagnosis engine timeout")
        if path != "/api/v0/light/summary":
            # Verify camelCase pageNum & pageSize query params!
            assert "pageNum" in request.url.params
            assert "pageSize" in request.url.params

        if path == "/api/v0/light/summary":
            return httpx.Response(
                200,
                json={
                    "type": "df",
                    "data": {
                        "A2": 19,
                        "B1": 2,
                        "C1": -1,
                        "C2": -1,
                        "C3": -1,
                        "D2_T2": 656,
                        "D4_T2": 17,
                        "E1": 1211,
                        "F1": 787,
                    },
                    "cached": True,
                },
            )
        if path == "/api/v0/light/power/deviation":
            return httpx.Response(
                200,
                json={
                    "type": "df",
                    "data": [
                        {
                            "灯杆编号": "爱莲西路001",
                            "灯源用途": "主道灯",
                            "额定功率(W)": 220.0,
                            "实测功率(W)": 8.59,
                            "偏差值(W)": -211.41,
                            "偏差比(%)": -96.1,
                        }
                    ],
                    "total": 1,
                    "pageNum": 1,
                    "pageSize": 5,
                },
            )
        return httpx.Response(200, json={"type": "df", "data": [], "total": 0, "pageNum": 1, "pageSize": 5})

    return httpx.MockTransport(handler), called_paths


def test_sql_literal_escaping_blocks_injection() -> None:
    malicious = "桃源路'; DROP TABLE sl.b_street; --\x00"
    quoted = sql_quote(malicious)
    assert "\x00" not in quoted
    assert quoted == "'桃源路''; DROP TABLE sl.b_street; --'"

    ilike = sql_ilike_contains("100%_箱'变\\A")
    assert ilike == "'%100\\%\\_箱''变\\\\A%' ESCAPE '\\'"


async def test_hezhou_all_12_agent_tools_exact_columns_and_live_data() -> None:
    sql_transport, sql_calls = _make_sql_mock()
    diag_transport, _ = _make_diag_mock()
    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        sql_transport=sql_transport,
        diagnosis_transport=diag_transport,
        clock=lambda: NOW_HEZHOU,
    )

    checks = [
        ("smartlight_overview", await svc.overview()),
        ("smartlight_alarm_summary", await svc.alarm_summary()),
        ("smartlight_alarm_list", await svc.alarm_list(road="江北路")),
        ("smartlight_lighting_rate", await svc.lighting_rate(days=1)),
        ("smartlight_lighting_rate", await svc.lighting_rate(days=7)),
        ("smartlight_energy", await svc.energy(days=7)),
        ("smartlight_daily_energy", await svc.daily_energy(days=7)),
        ("smartlight_query_poles", await svc.query_poles(pole_code="平安西路002")),
        ("smartlight_rtu_status", await svc.rtu_status()),
        ("smartlight_diagnose_dark_area", await svc.diagnose_dark_area(road="桃源路")),
        ("smartlight_data_health", await svc.data_health()),
        ("smartlight_schedule", await svc.schedule(road="景观大道")),
    ]

    results = dict(checks)
    overview = results["smartlight_overview"]
    assert overview.summary.startswith("智慧照明实时总览：")
    assert overview.records[0]["说明"].startswith("覆盖全市")
    assert "RTU" not in str(overview.records)
    assert results["smartlight_alarm_summary"].summary.startswith("全城共统计")
    assert "条照明报警明细" in results["smartlight_alarm_list"].summary
    rates = results["smartlight_lighting_rate"]
    assert {r["区域"] for r in rates.records} == {"全市本级"}
    assert "条道路亮灯率与在线率" in rates.summary
    schedule = results["smartlight_schedule"]
    assert schedule.summary.startswith("今日当地日落")
    assert "仅作参考" in schedule.summary and "日落开灯" not in schedule.summary
    assert all(r["今日开灯"] in ("待核", "不适用") for r in schedule.records)
    health = dict(checks)["smartlight_data_health"]
    audit = await svc.get_canvas_audit()
    assert len(health.records) == len(audit["health_cards"]) == 28
    assert [r["异常数量"] for r in health.records] == [
        c["count"] if c["available"] else None for c in audit["health_cards"]
    ]
    assert f"{audit['health_summary']['score']}分" in health.summary
    for tool_name, res in checks:
        assert res.source_mode == "live"
        assert "演示环境" not in res.summary
        assert len(res.records) > 0
        expected_cols = list(TOOL_COLUMNS[tool_name])
        for rec in res.records:
            assert list(rec.keys()) == expected_cols

    # Verify propose_operation & rehearsal execute_operation
    prop_lamp = await svc.propose_operation(
        "lamp.control",
        {"scope": "street", "street": "景观大道", "lamp_effect": "辅道灯", "action": "dim", "dimming": 50},
    )
    assert prop_lamp.source_mode == "live"
    assert prop_lamp.summary.startswith("拟对「")
    res_exec = await svc.execute_operation(prop_lamp)
    assert res_exec.status == "applied"
    assert res_exec.receipt_code is not None and res_exec.receipt_code.startswith("REHEARSAL-")
    assert "模拟记录已生成（未开启现场控灯权限，未操作现场设备）" in res_exec.message

    # RTU switch protects 24h external_power_flag relay 4
    prop_rtu = await svc.propose_operation(
        "rtu.switch",
        {"rtu_code": "07740001", "action": "off", "exclude_ext_power": True},
    )
    assert prop_rtu.params["relays"] == [1]
    assert prop_rtu.summary.startswith("拟对「")
    assert any("24小时外接电" in w for w in prop_rtu.warnings)

    assert len(sql_calls) > 10


@pytest.mark.parametrize(("plans", "expected"), [
    (dict(active_plans=4, expiring_plans=2, expiring_today=1, expired_plans=3),
     "有效 4，7日内到期 2（含今日到期 1），已过期 3（请及时续期）"),
    (dict(active_plans=0, expiring_plans=0, expired_plans=0), "有效 0，7日内到期 0"),
    (dict(expired_plans=2), "已过期 2（请及时续期）"),
    (dict(expiring_plans=1), "7日内到期 1"),
    ({}, None),
])
def test_shift_handover_plan_summary(plans: dict[str, int], expected: str | None) -> None:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
    from nanobot.smartlight.shift_handover import export_shift_handover

    ledger = SmartLightOpsLedger()
    try:
        exported = export_shift_handover(
            day="2027-01-01", city="示例市", ledger=ledger, repair_columns=["告警"], repairs=[], readings=[],
            briefing=dict(clock=dict(sunrise="06:30", sunset="18:00"), kpis={}, insights=[], live_control=False,
                          scale=dict(rtus_total=1, rtus_online=1, rtus_offline=0, **plans)),
        )
    finally:
        ledger.close()
    assert exported["filename"] == "示例市照明值班交接单_20270101.xlsx"
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(exported["base64"])))
    assert len(book.worksheets) == 5
    overview = dict(book["值班总览与研判"].values)
    if expected is None:
        assert "节能方案（套）" not in overview
    else:
        assert overview["节能方案（套）"] == expected


async def test_briefing_year_boundary_renewals_and_lit_alarms(tmp_path: Path) -> None:
    base, _ = _make_sql_mock()
    today = "2026-12-31"
    street = dict(street_name="测试路", abnormal_close_count=111, pole_count=61, live_fault_poles=56,
                  live_lit_poles=5, live_lit_alarm_poles=53, live_unlit_poles=3)

    async def sql(request: httpx.Request) -> httpx.Response:
        key = json.loads(request.content)["request_id"]
        due = int(today == "2026-12-31")
        if key == "canvas-brief-q11":
            row = dict(sun_date=today, is_daytime_cut=False, expiring_plans=due, expiring_today=due,
                       expired_plans=2 - due, active_plans=due)
        elif key in {"canvas-brief-q12", "canvas-brief-streets"}:
            row = street
        elif key == "canvas-plans":
            row = dict(as_of=today + " 00:10", sunrise="06:30", sunset="18:00", expired=2 - due, disabled=0,
                       expired_list=[dict(plan_id="one", days_expired=1 if today == "2027-01-01" else 32)] if not due else [],
                       plans=[dict(plan_id="one", name="夜间方案", end_date="2026-12-31")],
                       inventory=[dict(street_id="s", road="测试路", watts=90, effect="主道灯", lamps=1,
                                       rated=True, poles=["p"], online=True, controllers=["one"])])
        else:
            return await base.handle_async_request(request)
        return httpx.Response(200, json={"ok": True, "rows": [row]})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql),
                                 diagnosis_transport=_make_diag_mock()[0])
    brief = await svc.get_canvas_briefing()
    assert brief["scale"]["expiring_today"] == brief["scale"]["expired_plans"] == 1
    insight = brief["insights"][0]
    assert insight["id"] == "insight-critical-outage"
    assert "最近监测 61 杆中已亮灯 58 杆（其中 53 杆亮灯有告警），灭灯 3 杆。" in insight["detail"]
    assert "调光欠流" in insight["detail"] and "接触器" not in insight["detail"]
    street.update(live_lit_alarm_poles=3, live_unlit_poles=53)
    today = "2027-01-01"
    after = await svc.get_canvas_briefing()
    assert after["scale"]["expiring_today"] == 0 and after["scale"]["expired_plans"] == 2
    notice = after["insights"][0]
    assert notice["id"] == "insight-plans-expired" and notice["badge"] == "方案已全到期"
    assert notice["title"] == "全城 2 套节能方案均已到期，当前无在运行调光方案"
    assert "其中 1 套为近期到期" in notice["detail"] and "1 条支持单灯调光" in notice["detail"]
    assert notice["target_tab"] == "control" and notice["focus"] == {"category": "expired_plans"}
    assert notice["level"] == "critical" and "续期" in notice["ask_prompt"]
    outage = next(i for i in after["insights"] if i["id"] == "insight-critical-outage")
    assert "灭灯 53 杆" in outage["detail"] and "接触器" in outage["detail"]
    today = "2027-02-01"
    older = (await svc.get_canvas_briefing())["insights"][0]
    assert older["id"] == notice["id"] and "近期到期" not in older["detail"]
    svc.ledger.save_plans([dict(plan_id="one", plan_name="夜间方案", renewed_end_date="2027-12-31",
                                conflict_resolved=None, custom_steps_json=None)], [])
    for today in ("2026-12-31", "2027-01-01"):
        renewed = await svc.get_canvas_briefing()
        assert not any(item["id"] == "insight-plans-expired" for item in renewed["insights"])
        scale = renewed["scale"]
        assert scale["expired_plans"] == 1 and scale["expiring_today"] == scale["expiring_plans"] == 0
        assert scale["renewed"] == scale["active_plans"] == 1
    svc.ledger.close()


async def test_hezhou_all_8_canvas_rpcs_ops_ledger_persistence_and_live_dispatch(tmp_path: Path) -> None:
    sql_transport, requests = _make_sql_mock()
    diag_transport, diag_urls = _make_diag_mock()
    smartweb_writes: list[tuple[str, dict[str, str]]] = []

    def smartweb_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/smartlight")
        parsed = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
        form = {k: v[0] for k, v in parsed.items()}
        smartweb_writes.append((path, form))
        return httpx.Response(200, text="true")

    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        data_dir=tmp_path,
        sql_transport=sql_transport,
        diagnosis_transport=diag_transport,
        smartweb_transport=httpx.MockTransport(smartweb_handler),
        clock=lambda: NOW_HEZHOU,
    )

    # 1. Briefing RPC
    brief = await svc.get_canvas_briefing()
    before = len(requests)
    aligned = await svc.get_canvas_alarms(snapshot_id=brief["alarm_snapshot_id"])
    assert aligned["funnel"]["actionable_events"] == brief["kpis"]["actionable_events"]
    assert len(requests) == before
    await svc.get_canvas_alarms(snapshot_id="0" * 32)
    assert len(requests) == before + 1
    assert brief["source_mode"] == "live"
    assert brief["live_control"] is False
    assert brief["clock"] == {"date": "2026-12-26", "sunrise": "07:15", "sunset": "17:53", "is_daytime_cut": True}
    assert brief["scale"]["roads"] == 96
    assert brief["scale"]["registered_roads"] == 99
    assert brief["scale"]["cabinets"] == 131
    assert brief["scale"]["rtus_online"] == 128
    assert brief["scale"]["poles"] == 6276
    assert brief["scale"]["lamps"] == 11454
    assert brief["kpis"]["open_rate_pct"] == 98.52
    assert brief["kpis"]["raw_alarms"] == 59
    assert len(brief["insights"]) == 3

    # 2. Topology RPC (9-layer causal chain + GCJ-02 coord anomaly protection)
    topo = await svc.get_canvas_topology(road="桃源路")
    assert topo["selected"]["road"] == "桃源路"
    assert len(topo["cabinets"]) >= 1
    assert all(110.4 <= c["lng"] <= 112.6 and 23.4 <= c["lat"] <= 25.6 for c in topo["cabinets"])
    assert len(topo["poles"]) >= 1
    assert len(topo["poles"][0]["arms"]) == 2
    assert topo["causal_chain"]["verdict_level"] == "cabinet_root_cause"
    assert len(topo["causal_chain"]["nodes"]) == 9

    # 3. Control Simulator RPC
    sim = await svc.get_canvas_control_sim(
        target_type="street",
        target="景观大道",
        main_enabled=True,
        main_dimming=100,
        aux_enabled=True,
        aux_dimming=50,
    )
    assert sim["selected_target"]["poles"] == 262
    assert sim["selected_target"]["main_kw"] == 39.03
    assert sim["selected_target"]["aux_kw"] == 38.97
    assert sim["simulation"]["nightly_saved_kwh"] > 0
    first, protected = sim["relays"]
    assert first["state"] == "当前分闸" and first["name"] == "支路1" and first["cabinet_code"] == "0001"
    assert protected["state"] == "当前合闸" and protected["protected_24h"]
    assert protected["name"] == "支路4（智慧合杆常电）"
    assert any("4景观大道22点关辅道" in p["plan_name"] for p in sim["existing_plans"])

    # 4. Control Act RPC (Rehearsal prepare -> confirm -> duplicate conflict -> revert)
    prep = await svc.act_canvas_control(
        step="prepare",
        target_type="street",
        target="景观大道",
        main_enabled=False,  # Locked! Only aux arm controlled!
        main_dimming=100,
        aux_enabled=True,
        aux_dimming=50,
    )
    assert prep["stage"] == "prepared"
    op_id = prep["proposal"]["operation_id"]
    assert any("主道灯" in w for w in prep["proposal"]["warnings"])

    conf = await svc.act_canvas_control(step="confirm", operation_id=op_id, target="景观大道")
    assert conf["stage"] == "applied"
    assert conf["rehearsal"] is True
    assert "模拟记录已生成（未开启现场控灯权限，未操作现场设备）" in conf["result"]["message"]
    assert smartweb_writes == []  # Hardware untouched!

    with pytest.raises(SmartLightConflictError):
        await svc.act_canvas_control(step="confirm", operation_id=op_id, target="景观大道")

    rev = await svc.act_canvas_control(step="revert", operation_id=op_id, target="景观大道")
    assert rev["stage"] == "reverted"
    assert rev["rehearsal"] is True

    # 5 & 6. Alarms Funnel & Disposal Persistence across restarts!
    alarms_before = await svc.get_canvas_alarms(filter="all")
    assert next(c for c in alarms_before["clusters"] if c["event_id"] == "LAMP-l")["alarm_first_at"] == "2026-01-01 00:00:00"
    funnel = alarms_before["funnel"]
    assert funnel["raw_total"] == brief["kpis"]["raw_alarms"] == 59
    assert funnel["daytime_or_transient_filtered"] == 2
    assert funnel["disabled_excluded"] == funnel["recent_offline"] == 1
    assert funnel["chronic_comm_offline"] == len(alarms_before["offline_ledger"]) == 1
    assert funnel["self_recovered"] == 1
    assert funnel["clustered_lamp_alarms"] == 52
    assert funnel["active_clusters"] == 2
    assert "现场复核安全" in alarms_before["clusters"][-1]["evidence"]

    disp_rec = await svc.dispose_canvas_alarms(recovered_only=True)
    assert disp_rec["disposed_count"] == 1
    event_id = next(c["event_id"] for c in alarms_before["clusters"] if c.get("rtu_code") == "07740085")
    disp_cab = await svc.dispose_canvas_alarms(event_ids=[event_id])
    assert disp_cab["disposed_count"] == 1
    assert disp_cab["raw_archived"] == 53
    assert disp_cab["alarms"]["funnel"]["archived_active"] == 53
    assert disp_cab["alarms"]["funnel"]["actionable_events"] == 3
    assert (await svc.get_canvas_alarms(snapshot_id=brief["alarm_snapshot_id"]))["funnel"]["actionable_events"] == 3
    assert not (await svc.get_canvas_alarms(filter="recovered"))["clusters"]
    svc.ledger.close()

    # Reopening the same ledger in live mode must not hide rehearsal-only disposals.
    svc_reopened = HezhouSmartLightService(
        _hezhou_config(allow_live_control=True),
        data_dir=tmp_path,
        sql_transport=sql_transport,
        diagnosis_transport=diag_transport,
        smartweb_transport=httpx.MockTransport(smartweb_handler),
        clock=lambda: NOW_HEZHOU,
    )
    alarms_after = await svc_reopened.get_canvas_alarms(filter="cabinet")
    cab_0085 = next(c for c in alarms_after["clusters"] if c["event_id"] == event_id)
    assert cab_0085["disposed"] is False
    assert cab_0085["disposed_at"] is None

    # Live hardware dispatch when allow_live_control=True: only checked aux arm sent in paramList!
    live_prep = await svc_reopened.act_canvas_control(
        step="prepare",
        target_type="street",
        target="景观大道",
        main_enabled=False,
        main_dimming=100,
        aux_enabled=True,
        aux_dimming=50,
    )
    live_conf = await svc_reopened.act_canvas_control(
        step="confirm",
        operation_id=live_prep["proposal"]["operation_id"],
        target="景观大道",
    )
    assert live_conf["stage"] == "applied"
    assert live_conf["rehearsal"] is False
    assert live_conf["result"]["message"] == "已向现场下发指令，覆盖1盏灯具。"
    assert live_conf["result"]["receipt_code"].startswith("LIVE-")
    assert smartweb_writes[-1][0] == "/singlelamp/switch"
    assert smartweb_writes[-1][1]["controlMode"] == "LAMPPOST"
    assert json.loads(smartweb_writes[-1][1]["idList"]) == ["lp-jg-001"]
    sent_params = json.loads(smartweb_writes[-1][1]["paramList"])
    assert sent_params == [
        dict(
            lampPostLampEffectId="le934271148199780354", lampPostOperationMode="ON", lampPostEnergyMode="DIMMING",
            lampPostDimmingValue="50",
        )
    ]

    await svc_reopened.act_canvas_control(step="revert", operation_id=live_prep["proposal"]["operation_id"])
    assert smartweb_writes[-1][0] == "/singlelamp/cancelSwitch"
    assert [a["lampPostLampEffectId"] for a in json.loads(smartweb_writes[-1][1]["paramList"])] == [
        "le934271148199780354"
    ]

    # 7. Audit RPC & `:5100` graceful fallback on timeout
    audit = await svc_reopened.get_canvas_audit(chart_mode="energy", health_node="power_deviation")
    assert len(audit["rate_ranking"]) == 2
    assert audit["rate_ranking"][0]["lamp_count"] == 124
    assert audit["rate_ranking"][0]["poles"] == 61
    assert audit["rate_ranking"][0]["open_rate_pct"] == 0
    assert audit["rate_ranking"][0]["road"] == "桃源路"
    assert audit["energy_anomalies"][0]["flag"] == "drop"
    assert audit["energy_anomalies"][1]["flag"] == "spike"
    assert audit["health_detail"] is not None
    assert audit["health_detail"]["node"] == "power_deviation"
    assert audit["health_detail"]["rows"][0]["灯杆编号"] == "爱莲西路001"
    assert audit["health_detail"]["rows"][0]["所属道路"] == "爱莲西路"
    assert len({c["node"] for c in audit["health_cards"]}) == 28
    assert all(c["category"] and c["advice"] for c in audit["health_cards"])
    for card in audit["health_cards"]:
        copy = card["title"] + card["advice"] + card["summary"]
        assert not any(word in copy for word in ("巡测", "采集链路", "补录", "均值", "定值", "沉默控制器"))
    assert audit["health_summary"]["checked"] == 28
    assert any("pageNum=1" in u and "pageSize=" in u for u in diag_urls)

    timeout_diag, _ = _make_diag_mock(fail_timeout=True)
    svc_fallback = HezhouSmartLightService(
        _hezhou_config(),
        sql_transport=sql_transport,
        diagnosis_transport=timeout_diag,
        clock=lambda: NOW_HEZHOU,
    )
    degraded = await svc_fallback.get_canvas_briefing()
    insight = degraded["insights"][-1]
    assert "爱莲西路001" not in str(insight) and "8.59" not in str(insight)
    assert "暂不可用" in insight["detail"]
    audit_fb = await svc_fallback.get_canvas_audit(chart_mode="energy", health_node="rtu_energy")
    assert len(audit_fb["energy_anomalies"]) == 2
    assert audit_fb["health_summary"]["score"] is None
    assert not next(c for c in audit_fb["health_cards"] if c["node"] == "power_deviation")["available"]
    assert audit_fb["health_detail"] is not None
    assert len(audit_fb["health_detail"]["rows"]) == 2  # Populated via SQL fallback!

    # 8. Export XLSX RPC (repair_sheet, subhealth_sheet, energy_audit + stdlib OOXML fallback)
    for export_kind in ("repair_sheet", "subhealth_sheet", "energy_audit"):
        exported = await svc_reopened.export_canvas_xlsx(kind=export_kind, node="power_deviation")
        assert exported["filename"].endswith(".xlsx")
        assert exported["mime_type"] == XLSX_MIME_TYPE
        assert exported["row_count"] > 0
        raw_xlsx = base64.b64decode(exported["base64"])
        assert raw_xlsx[:4] == b"PK\x03\x04"
        wb = openpyxl.load_workbook(io.BytesIO(raw_xlsx))
        ws = wb.active
        assert ws is not None
        assert ws.max_row == exported["row_count"] + 1
        if export_kind == "repair_sheet":
            header, *rows = ws.values
            orders = [dict(zip(header, row, strict=True)) for row in rows]
            order = next(r for r in orders if r["配电箱终端号"] == "07740085")
            assert order["GCJ-02经度"] == "111.551239"
            assert "江北路006" in order["关联灯杆"]
            assert order["备件建议"]
            assert next(r for r in orders if r["关联灯杆"] == "建设路018")["GCJ-02经度"] is None

    svc_reopened.ledger.close()


def test_xlsx_stdlib_ooxml_fallback_and_formula_sanitization() -> None:
    raw = build_xlsx_bytes(
        sheet_title="抢修单:测试/Sheet",
        columns=["灯杆编号", "偏差(W)", "恶意公式"],
        rows=[
            {"灯杆编号": "爱莲西路001", "偏差(W)": -211.41, "恶意公式": "=CMD|' /C calc'!A0"},
        ],
        force_stdlib=True,
    )
    assert raw[:4] == b"PK\x03\x04"
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert "xl/workbook.xml" in zf.namelist()
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
    # Even openpyxl can load our stdlib OOXML workbook cleanly!
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    ws = wb.active
    assert ws is not None
    assert ws["A2"].value == "爱莲西路001"
    assert ws["B2"].value == pytest.approx(-211.41)
    assert str(ws["C2"].value).startswith("'=CMD")


def test_events_canvas_focus_mapping_for_all_12_tools() -> None:
    tool_cases: list[tuple[str, dict[str, Any], dict[str, Any], str]] = [
        ("smartlight_overview", {}, {"summary": "贺州总览", "records": []}, "briefing"),
        ("smartlight_schedule", {"road": "景观大道"}, {"summary": "时间表", "records": []}, "control"),
        ("smartlight_query_poles", {"pole_code": "平安西路002"}, {"summary": "单灯", "records": [{"道路": "平安西路", "灯杆编号": "平安西路002"}]}, "topology"),
        ("smartlight_rtu_status", {"rtu_code": "07740084"}, {"summary": "RTU", "records": []}, "topology"),
        ("smartlight_diagnose_dark_area", {}, {"summary": "已完成「桃源路」9层供电拓扑黑灯根因诊断", "records": []}, "topology"),
        ("smartlight_propose_operation", {"kind": "lamp.control", "street": "景观大道"}, {"summary": "控灯预览", "records": [],
         "operation_proposal": {"kind": "lamp.control", "params": {
             "scope": "street", "street": "景观大道", "lamp_effect": "辅道灯", "dimming": 30,
         }}}, "control"),
        ("smartlight_alarm_summary", {"road": "江北路"}, {"summary": "告警汇总", "records": []}, "alarms"),
        ("smartlight_alarm_list", {"device": "07740085"}, {"summary": "告警明细", "records": [{"道路": "江北路", "设备编号": "07740085"}]}, "alarms"),
        ("smartlight_lighting_rate", {"road": "桃源路"}, {"summary": "亮灯率", "records": []}, "audit"),
        ("smartlight_energy", {"cabinet_code": "07740046"}, {"summary": "能耗", "records": [{"道路": "前进路"}]}, "audit"),
        ("smartlight_daily_energy", {"cabinet_code": "07740035"}, {"summary": "分日用电", "records": []}, "audit"),
        ("smartlight_data_health", {"severity": "高"}, {"summary": "体检", "records": []}, "audit"),
    ]

    assert len(tool_cases) == len(TOOL_COLUMNS) == 12
    for tool_name, params, payload, expected_tab in tool_cases:
        mapped = canvas_focus_from_tool_call(tool_name, params, json.dumps(payload, ensure_ascii=False))
        assert mapped is not None
        tab, focus = mapped
        assert tab == expected_tab
        assert tab in SMARTLIGHT_CANVAS_TABS
        assert focus["summary"] == payload["summary"]
        assert isinstance(focus["category"], str) and focus["category"]
        ev = SmartLightCanvasFocus(chat_id="chat-1", tab=tab, focus=focus, turn_id="turn-1")
        assert ev.chat_id == "chat-1"

    # Diagnose without road param extracts "桃源路" from summary!
    diag_mapped = canvas_focus_from_tool_call(
        "smartlight_diagnose_dark_area",
        {},
        json.dumps({"summary": "已完成「桃源路」9层供电拓扑黑灯根因诊断", "records": []}, ensure_ascii=False),
    )
    assert diag_mapped is not None and diag_mapped[1].get("road") == "桃源路"

    # Non-smartlight tools & error results return None
    assert canvas_focus_from_tool_call("web_search", {"query": "x"}, "{}") is None
    assert canvas_focus_from_tool_call("smartlight_overview", {}, ToolResult.error("boom")) is None


async def test_jiangbei_road_cabinet_click_scoping_and_three_tier_cabinet_colors() -> None:
    """Regression test for 江北路: clicking healthy 0120 must never bleed sibling 0085 faults or drop map pins."""
    recorded_q23_sqls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])

        if "yesterday_total_kwh" in sql or "SELECT * FROM sun" in sql:
            return _sql_rows([_sun_row(daytime=True)])

        if "st_assets" in sql:
            return _sql_rows([_street_row("st-jb", "江北路", 81, 152, open_rate_pct=62.5, abnormal_close_count=60)])

        if "coord_anomaly" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740021", "贺州大道3#土地局门口", street_id="st-hzdd", street_name="贺州大道", gcj_lng=111.5512,
                    gcj_lat=24.4118, coord_anomaly=False, online_state="online", u_a=229.4, u_b=228.9, u_c=229.1,
                    i_a=8.4, i_b=7.9, i_c=8.1, total_current_a=24.4, last_patrol_time="2026-12-26 13:20:00",
                    pole_count=67, downstream_pole_count=67, downstream_fault_poles=6, lamp_count=128,
                    active_rtu_alarms=0, rtu_alarm_names="", downstream_lamp_faults=6, relay_total=3,
                    relay_enabled_cnt=3, ext_power_cnt=0,
                ),
                _cabinet_row(
                    "07740085", "江北路2#贺州税务局", street_id="st-jb", street_name="江北路", gcj_lng=111.5535,
                    gcj_lat=24.4132, coord_anomaly=False, online_state="online", u_a=228.7, u_b=228.5, u_c=228.4,
                    i_a=0.0, i_b=6.2, i_c=0.0, total_current_a=6.2, last_patrol_time="2026-12-26 13:21:00",
                    pole_count=93, downstream_pole_count=93, downstream_fault_poles=60, lamp_count=155,
                    active_rtu_alarms=1, rtu_alarm_names="回路断路", downstream_lamp_faults=52, relay_total=3,
                    relay_enabled_cnt=3, ext_power_cnt=0,
                ),
                _cabinet_row(
                    "07740120", "利群巷（人民路交口）", street_id="st-jb", street_name="江北路", gcj_lng=111.5561,
                    gcj_lat=24.4148, coord_anomaly=False, online_state="online", u_a=238.0, u_b=237.0, u_c=237.4,
                    i_a=0.0, i_b=0.0, i_c=0.0, total_current_a=0.0, last_patrol_time="2026-12-26 13:22:00",
                    pole_count=0, downstream_pole_count=0, downstream_fault_poles=0, lamp_count=0,
                    active_rtu_alarms=0, rtu_alarm_names="", downstream_lamp_faults=0, relay_total=3,
                    relay_enabled_cnt=3, ext_power_cnt=0,
                ),
            ])

        if "wiring_roads AS" in sql:
            return _sql_rows([])
        if "JSON_AGG" in sql:
            all_jb_poles = [
                dict(
                    lamp_post_id="lp-jb-021", lamp_post_code="江北路021", lamp_post_number=21, street_id="st-jb",
                    street_name="江北路", control_cabinet_id="cab-0021", control_cabinet_code="0021",
                    control_cabinet_name="贺州大道3#土地局门口", rtu_id="rtu-0021", rtu_code="07740021", gcj_lng=111.5515,
                    gcj_lat=24.412, arm_count=1, live_online_arms=0, last_lit_arms=0, total_rated_w=120.0,
                    last_energized_v=225.0, last_energized_i=0.0, last_energized_w=0.0,
                    last_telemetry_time="2026-12-25 23:40:00", active_alarm_count=1, active_alarm_names="灯源故障",
                    arms=[
                        dict(
                            alone_lamp_id="al-jb-021-1", arm_no=1, lamp_effect_name="主道灯", rated_w=120.0,
                            is_online=0, is_switch_on=0, dimming_value=100, active_power_w=0.0,
                        ),
                    ],
                ),
                dict(
                    lamp_post_id="lp-jb-085", lamp_post_code="江北路085", lamp_post_number=85, street_id="st-jb",
                    street_name="江北路", control_cabinet_id="cab-0085", control_cabinet_code="0085",
                    control_cabinet_name="江北路2#贺州税务局", rtu_id="rtu-0085", rtu_code="07740085", gcj_lng=111.5539,
                    gcj_lat=24.4135, arm_count=1, live_online_arms=0, last_lit_arms=0, total_rated_w=120.0,
                    last_energized_v=0.0, last_energized_i=0.0, last_energized_w=0.0,
                    last_telemetry_time="2026-12-25 23:40:00", active_alarm_count=1, active_alarm_names="进缆无电故障",
                    arms=[
                        dict(
                            alone_lamp_id="al-jb-085-1", arm_no=1, lamp_effect_name="主道灯", rated_w=120.0,
                            is_online=0, is_switch_on=0, dimming_value=0, active_power_w=0.0,
                        ),
                    ],
                ),
            ]
            if "'07740120'" in sql:
                return _sql_rows([])
            return _sql_rows(all_jb_poles)

        if "diagnosis_verdict" in sql:
            recorded_q23_sqls.append(sql)
            all_q23 = [
                _cabinet_row(
                    "07740021", "贺州大道3#土地局门口", cabinet_street_name="贺州大道", rtu_state="online", u_a=229.4,
                    u_b=228.9, u_c=229.1, rtu_alarm_cnt=0, active_rtu_alarms="", rturelay_id="rel-0021-1",
                    rturelay_number=1, relay_enabled=1, road_switch_id="rs-0021-1", rturoad_id="rd-0021-1",
                    downstream_poles=67, downstream_lamps=128, unlit_lamps=1, alarm_lamps=1,
                    diagnosis_verdict="ISOLATED_LAMP_FAULTS",
                ),
                _cabinet_row(
                    "07740085", "江北路2#贺州税务局", cabinet_street_name="江北路", rtu_state="online", u_a=228.7, u_b=228.5,
                    u_c=228.4, rtu_alarm_cnt=1, active_rtu_alarms="回路断路", rturelay_id="rel-0085-1",
                    rturelay_number=1, relay_enabled=1, road_switch_id="rs-0085-1", rturoad_id="rd-0085-3",
                    downstream_poles=23, downstream_lamps=23, unlit_lamps=10, alarm_lamps=10,
                    diagnosis_verdict="BRANCH_OR_LOOP_OUTAGE",
                ),
                _cabinet_row(
                    "07740120", "利群巷（人民路交口）", cabinet_street_name="江北路", rtu_state="online", u_a=238.0, u_b=237.0,
                    u_c=237.4, rtu_alarm_cnt=0, active_rtu_alarms="", rturelay_id="rel-0120-1", rturelay_number=1,
                    relay_enabled=1, road_switch_id="rs-0120-1", rturoad_id="rd-0120-1", downstream_poles=0,
                    downstream_lamps=0, unlit_lamps=0, alarm_lamps=0, diagnosis_verdict="NORMAL",
                ),
            ]
            # Filter rows according to the exact SQL WHERE clause just like PostgreSQL!
            matched = [r for r in all_q23 if f"'{r['rtu_code']}'" in sql or "'江北路'" in sql]
            return _sql_rows(matched)

        raise AssertionError(f"Unexpected SQL:\n{sql}")

    diag_transport, _ = _make_diag_mock()
    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        sql_transport=httpx.MockTransport(handler),
        diagnosis_transport=diag_transport,
        clock=lambda: NOW_HEZHOU,
    )

    # 1) Full-road summary (no cabinet_code): 3-tier cabinet statuses + primary root-cause cabinet 07740085
    road_topo = await svc.get_canvas_topology(road="江北路")
    assert road_topo["selected"] == dict(road="江北路", origin_road="江北路", cabinet_code="", pole_code="", search="", scope_mode="road")
    cabs_by_rtu = {c["rtu_code"]: c for c in road_topo["cabinets"]}
    assert set(cabs_by_rtu.keys()) == {"07740021", "07740085", "07740120"}
    assert cabs_by_rtu["07740120"]["status"] == "online"
    assert cabs_by_rtu["07740120"]["downstream_poles"] == 0
    assert cabs_by_rtu["07740120"]["downstream_faults"] == 0
    assert cabs_by_rtu["07740021"]["status"] == "downstream_warn"
    assert cabs_by_rtu["07740021"]["downstream_poles"] == 67
    assert cabs_by_rtu["07740021"]["downstream_faults"] == 6
    assert cabs_by_rtu["07740085"]["status"] == "alarm"
    assert cabs_by_rtu["07740085"]["downstream_poles"] == 93
    assert cabs_by_rtu["07740085"]["downstream_faults"] == 60
    assert road_topo["causal_chain"]["scope"] == "road"
    assert road_topo["causal_chain"]["focus_cabinet_code"] == "07740085"
    assert road_topo["causal_chain"]["verdict_level"] == "cabinet_root_cause"

    # 2) Clicking healthy blue 0120 on 江北路: keeps ALL 3 road cabinets & ALL road poles on map,
    #    but strictly scopes 9-layer causal_chain to 07740120 -> verdict_level == "healthy", 0 red/orange cards!
    recorded_q23_sqls.clear()
    cab_0120_topo = await svc.get_canvas_topology(road="江北路", cabinet_code="07740120")
    assert len(recorded_q23_sqls) == 1
    assert "'07740120'" in recorded_q23_sqls[0]
    assert "'07740085'" not in recorded_q23_sqls[0]
    assert "'江北路'" not in recorded_q23_sqls[0]

    assert cab_0120_topo["selected"] == dict(road="江北路", origin_road="江北路", cabinet_code="07740120", pole_code="", search="", scope_mode="road")
    assert {c["rtu_code"] for c in cab_0120_topo["cabinets"]} == {"07740021", "07740085", "07740120"}
    assert len(cab_0120_topo["poles"]) == 2  # Sibling poles remain visible on the street map!

    chain_0120 = cab_0120_topo["causal_chain"]
    assert chain_0120["scope"] == "cabinet"
    assert chain_0120["focus_cabinet_code"] == "07740120"
    assert chain_0120["verdict_level"] == "healthy"
    assert "0120" in chain_0120["verdict_title"]
    assert "未挂载单灯杆" in chain_0120["verdict_detail"]
    assert "0085" not in chain_0120["verdict_title"]
    assert "0085" not in chain_0120["verdict_detail"]
    assert len(chain_0120["nodes"]) == 9
    assert all(node["status"] == "ok" for node in chain_0120["nodes"])

    # 3) Clicking orange 0021 on 江北路 -> isolated_lamp scoped to 07740021
    cab_0021_topo = await svc.get_canvas_topology(road="江北路", cabinet_code="07740021")
    assert {c["rtu_code"] for c in cab_0021_topo["cabinets"]} == {"07740021", "07740085", "07740120"}
    assert cab_0021_topo["causal_chain"]["scope"] == "cabinet"
    assert cab_0021_topo["causal_chain"]["focus_cabinet_code"] == "07740021"
    assert cab_0021_topo["causal_chain"]["verdict_level"] == "isolated_lamp"

    # 4) Clicking red 0085 on 江北路 -> cabinet_root_cause scoped to 07740085
    cab_0085_topo = await svc.get_canvas_topology(road="江北路", cabinet_code="07740085")
    assert {c["rtu_code"] for c in cab_0085_topo["cabinets"]} == {"07740021", "07740085", "07740120"}
    assert cab_0085_topo["causal_chain"]["scope"] == "cabinet"
    assert cab_0085_topo["causal_chain"]["focus_cabinet_code"] == "07740085"
    assert cab_0085_topo["causal_chain"]["verdict_level"] == "cabinet_root_cause"
    assert "0085" in cab_0085_topo["causal_chain"]["verdict_title"]

    # 5) Single healthy cabinet WITH >0 healthy downstream poles also returns verdict_level == "healthy"
    healthy_with_poles = svc._build_9_layer_causal_chain(
        road_name="景观大道",
        cabinets=[
            dict(
                cabinet_id="cab-0001", cabinet_code="0001", rtu_code="07740001", name="景观大道1#49号杆",
                status="online", alarm_count=0, u_a=223.0, u_b=223.1, u_c=222.8,
            )
        ],
        poles=[
            dict(
                pole_id="p1", pole_code="景观大道001", road="景观大道", cabinet_code="07740001", status="daytime_off",
                arms=[dict(effect="主道灯", rated_w=150, active_w=0, switch_on=False, dimming=100)],
            )
        ],
        causal_rows=[
            dict(
                rtu_code="07740001", diagnosis_verdict="NORMAL", active_rtu_alarms="", rturelay_id="rel-1",
                relay_enabled=1, downstream_lamps=2, road_switch_id="rs-1", rturoad_id="rd-1",
            )
        ],
        is_daytime_cut=True,
        scoped_to_cabinet=True,
    )
    assert healthy_with_poles["verdict_level"] == "healthy"
    assert "下游 1 杆有正常亮灯记录" in healthy_with_poles["verdict_title"]
    assert all(node["status"] == "ok" for node in healthy_with_poles["nodes"])


async def test_honest_missing_coord_returns_zero_without_fake_hezhou_center_offsets() -> None:
    """Missing/zero/out-of-bounds DB coords must return (0.0, 0.0) instead of fabricated grid offsets."""
    assert _resolve_coord({}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 0.0, "gcj_lat": 0.0}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": None, "gcj_lat": None, "wgs84_lng": "", "wgs84_lat": ""}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 121.47, "gcj_lat": 31.23}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 0.0, "gcj_lat": 0.0, "wgs84_lng": 111.545018, "wgs84_lat": 24.430646}) == (0.0, 0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])
        if "yesterday_total_kwh" in sql or "SELECT * FROM sun" in sql:
            return _sql_rows([dict(sun_date="2026-12-26", is_daytime_cut=True)])
        if "st_assets" in sql:
            return _sql_rows([_street_row("st-jb", "江北路", 3, 6, open_rate_pct=100.0)])
        if "coord_anomaly" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740087", "灵峰巷（变电房）", street_name="江北路", gcj_lng=111.549538, gcj_lat=24.409234,
                    online_state="online",
                ),
            ])
        if "wiring_roads AS" in sql:
            return _sql_rows([])
        if "JSON_AGG" in sql:
            return _sql_rows([
                dict(
                    lamp_post_id="lp-jb-1", lamp_post_code="江北路001", street_name="江北路", rtu_code="07740087",
                    gcj_lng=111.549612, gcj_lat=24.409301, last_lit_arms=1, arms=[],
                ),
                dict(
                    lamp_post_id="lp-jb-missing", lamp_post_code="江北路景观灯001", street_name="江北路",
                    rtu_code="07740087", gcj_lng=None, gcj_lat=None, wgs84_lng=0.0, wgs84_lat=0.0,
                    last_lit_arms=1, arms=[],
                ),
            ])
        if "json_agg(points) AS entries" in sql:
            return _sql_rows([])
        if "diagnosis_verdict" in sql:
            return _sql_rows([])
        raise AssertionError(f"Unexpected SQL:\n{sql}")

    diag_transport, _ = _make_diag_mock()
    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        sql_transport=httpx.MockTransport(handler),
        diagnosis_transport=diag_transport,
        clock=lambda: NOW_HEZHOU,
    )
    topo = await svc.get_canvas_topology(road="江北路")
    poles_by_code = {p["pole_code"]: p for p in topo["poles"]}
    assert poles_by_code["江北路001"]["lng"] == 111.549612
    assert poles_by_code["江北路001"]["lat"] == 24.409301
    assert poles_by_code["江北路景观灯001"]["lng"] == 0.0
    assert poles_by_code["江北路景观灯001"]["lat"] == 0.0


async def test_v3_cross_street_0079_dual_scope_0117_unmonitored_and_multi_cab_attribution() -> None:
    """V3 Invariants I-2 & I-3: Cross-street 0079 (road vs cabinet scope), 0117 74A unmonitored, and 星光路 attribution."""
    night_now = datetime(2026, 12, 26, 20, 15, 0)

    street_breakdown_0079 = _wanbao_streets()
    street_breakdown_0117 = [
        {"road": "永丰路", "poles": 132, "fault_poles": 0, "unlit": 0, "lit_alarm": 0, "lit": 0, "unmonitored": 132},
    ]

    baoquan_poles = [
        dict(
            lamp_post_id=f'lp-bq-{i}', lamp_post_code=f'宝泉巷00{i}', lamp_post_number=i, street_name="宝泉巷",
            control_cabinet_id="cab-0079", control_cabinet_code="0079", rtu_id="rtu-0079", rtu_code="07740079",
            gcj_lng=111.551 + i * 0.0001, gcj_lat=24.412 + i * 0.0001, arm_count=1, has_coplog=True,
            live_online_arms=1, last_lit_arms=1, active_hw_alarms=0, active_alarm_names="",
            upstream_energized=True, last_energized_v=228.5, last_energized_i=0.65, last_energized_w=148.0,
            last_telemetry_time="2026-12-26 20:05:00",
            arms=[
                dict(
                    alone_lamp_id=f'al-bq-{i}', lamp_effect_name="主道灯", rated_w=150.0, is_switch_on=100,
                    dimming_value=100, active_power_w=148.0,
                ),
            ],
        )
        for i in range(1, 6)
    ]

    wanbao_poles: list[dict[str, Any]] = []
    for i in range(1, 26):
        is_unlit = i in (1, 2)
        is_lit_alarm = i in (3, 4)
        is_unmonitored = 5 <= i <= 12
        has_cop = not is_unmonitored
        lit_arms = 0 if (is_unlit or is_unmonitored) else 1
        hw_alarms = 1 if (is_unlit or is_lit_alarm) else 0
        al_names = "灯源异常灭灯" if is_unlit else ("灯杆漏电、单灯欠流" if is_lit_alarm else "")
        wanbao_poles.append(
            dict(
                lamp_post_id=f'lp-wb-{i}', lamp_post_code=f'万宝街{i:03d}', lamp_post_number=i, street_name="万宝街",
                control_cabinet_id="cab-0079", control_cabinet_code="0079", rtu_id="rtu-0079",
                rtu_code="07740079", gcj_lng=111.552 + i * 0.0001, gcj_lat=24.413 + i * 0.0001, arm_count=1,
                has_coplog=has_cop, live_online_arms=1 if lit_arms > 0 else 0, last_lit_arms=lit_arms,
                active_hw_alarms=hw_alarms, active_alarm_names=al_names, has_dark_alarm=is_unlit,
                upstream_energized=True, last_energized_v=227.0 if lit_arms > 0 else 0.0,
                last_energized_i=0.62 if lit_arms > 0 else 0.0, last_energized_w=141.0 if lit_arms > 0 else 0.0,
                last_telemetry_time='2026-12-26 20:05:00' if has_cop else '',
                arms=[
                    dict(
                        alone_lamp_id=f'al-wb-{i}', lamp_effect_name="主道灯", rated_w=150.0,
                        is_switch_on=100 if lit_arms > 0 else 0, dimming_value=100 if lit_arms > 0 else 0,
                        active_power_w=141.0 if lit_arms > 0 else 0.0,
                    ),
                ],
            )
        )

    yongfeng_poles = [
        dict(
            lamp_post_id=f'lp-yf-{i}', lamp_post_code=f'永丰路{i:03d}', lamp_post_number=i, street_name="永丰路",
            control_cabinet_id="cab-0117", control_cabinet_code="0117", rtu_id="rtu-0117", rtu_code="07740117",
            gcj_lng=111.56 + i % 40 * 0.0001, gcj_lat=24.42 + i // 40 * 0.0001, arm_count=1, has_coplog=False,
            live_online_arms=0, last_lit_arms=0, active_hw_alarms=0, active_alarm_names="",
            upstream_energized=True, arms=[],
        )
        for i in range(1, 133)
    ]

    ailian_poles = [
        dict(
            lamp_post_id="lp-al-1", lamp_post_code="爱莲西路001", lamp_post_number=1, street_name="爱莲西路",
            control_cabinet_id="cab-0116", control_cabinet_code="0116", rtu_id="rtu-0116", rtu_code="07740116",
            gcj_lng=111.558, gcj_lat=24.418, arm_count=1, has_coplog=True, live_online_arms=1, last_lit_arms=1,
            active_hw_alarms=0, upstream_energized=True, arms=[],
        )
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])
        if "yesterday_total_kwh" in sql or "SELECT * FROM sun" in sql:
            return _sql_rows([_sun_row(daytime=False)])
        if "st_assets" in sql:
            return _sql_rows([
                _street_row(
                    "st-bq", "宝泉巷", 5, 5, report_open_rate_pct=100.0, live_fault_poles=0, live_lit_poles=5,
                ),
                _street_row(
                    "st-wb", "万宝街", 25, 29, report_open_rate_pct=100.0, report_date="2026-12-25",
                    non_calc_lamps=16, live_fault_poles=4, live_unlit_poles=2, live_lit_alarm_poles=2,
                    live_lit_poles=13, unmonitored_poles=8,
                ),
                _street_row(
                    "st-yf", "永丰路", 132, 132, report_open_rate_pct=100.0, live_fault_poles=0,
                    unmonitored_poles=132,
                ),
                _street_row(
                    "st-al", "爱莲西路", 1, 1, report_open_rate_pct=100.0, live_fault_poles=0, live_lit_poles=1,
                ),
            ])
        if "coord_anomaly" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740079", "万宝街", street_name="万宝街", gcj_lng=111.551, gcj_lat=24.412, online_state="online",
                    u_a=229.1, u_b=228.6, u_c=229.0, i_a=8.4, i_b=7.9, i_c=8.1, total_current_a=24.4,
                    downstream_pole_count=30, downstream_fault_poles=4, lamp_count=34, active_rtu_alarms=0,
                    street_breakdown=street_breakdown_0079,
                ),
                _cabinet_row(
                    "07740117", "爱莲湖公园2#", street_name="爱莲西路", gcj_lng=111.559, gcj_lat=24.419,
                    online_state="online", u_a=230.2, u_b=229.8, u_c=230.0, i_a=24.8, i_b=24.6, i_c=24.63,
                    total_current_a=74.03, downstream_pole_count=132, downstream_fault_poles=0, lamp_count=132,
                    active_rtu_alarms=0, street_breakdown=street_breakdown_0117,
                ),
                _cabinet_row(
                    "07740116", "爱莲湖公园1#", street_name="爱莲西路", gcj_lng=111.558, gcj_lat=24.418,
                    online_state="online", u_a=229.0, u_b=229.0, u_c=229.0, total_current_a=12.0,
                    downstream_pole_count=1, downstream_fault_poles=0, lamp_count=1, active_rtu_alarms=0,
                    street_breakdown=[dict(road="爱莲西路", poles=1, fault_poles=0, unlit=0, lit_alarm=0, lit=1, unmonitored=0)],
                ),
            ])
        if "wiring_roads AS" in sql:
            return _sql_rows([])
        if "JSON_AGG" in sql:
            if "OFFSET 500" in sql:
                return _sql_rows([])
            if "'07740079'" in sql:
                return _sql_rows([
                    *baoquan_poles,
                    *wanbao_poles,
                ])
            if "'07740117'" in sql or "'永丰路'" in sql:
                return _sql_rows(yongfeng_poles)
            if "'宝泉巷'" in sql:
                return _sql_rows(baoquan_poles)
            if "'爱莲西路'" in sql:
                return _sql_rows(ailian_poles)
        if "diagnosis_verdict" in sql:
            return _sql_rows([
                dict(
                    rtu_code="07740079", diagnosis_verdict="ISOLATED_LAMP_FAULTS", active_rtu_alarms="",
                    rturelay_id="rel-0079-1", relay_enabled=1, downstream_lamps=34, road_switch_id="rs-0079-1",
                    rturoad_id="rd-0079-1", alarm_lamps=4,
                ),
            ] if "'07740079'" in sql else [])
        raise AssertionError(f"Unexpected SQL:\n{sql}")

    diag_transport, _ = _make_diag_mock()
    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        sql_transport=httpx.MockTransport(handler),
        diagnosis_transport=diag_transport,
        clock=lambda: night_now,
    )

    # 1) 宝泉巷 + 0079 in road scope: 5 healthy poles on road, cabinet card shows BOTH 5 road poles and 30 total poles
    bq_road = await svc.get_canvas_topology(road="宝泉巷", cabinet_code="07740079", scope_mode="road")
    for query in ("07740079", "0079"):
        searched = await svc.get_canvas_topology(road="宝泉巷", search=query, scope_mode="road")
        assert searched["scope_mode"] == "cabinet"
        assert len(searched["cabinets"]) == 1
        assert searched["selected"]["cabinet_code"] == "07740079"
        assert len(searched["poles"]) == 30
        assert "单箱下辖 30 杆" in searched["causal_chain"]["nodes"][0]["subtitle"]
    assert bq_road["scope_mode"] == "road"
    assert len(bq_road["poles"]) == 5
    cab_79_road = bq_road["cabinets"][0]
    assert cab_79_road["is_cross_street"] is True
    assert cab_79_road["road_poles"] == 5
    assert cab_79_road["road_fault_poles"] == 0
    assert cab_79_road["downstream_poles"] == 30
    assert cab_79_road["downstream_faults"] == 4
    assert bq_road["causal_chain"]["verdict_level"] == "healthy"
    assert bq_road["causal_chain"]["fault_poles"] == 0
    assert "万宝街 25杆(异常4)" in bq_road["causal_chain"]["cross_street_note"]
    assert "下游灯杆 5 杆" in bq_road["causal_chain"]["nodes"][6]["title"]

    assert bq_road["causal_chain"]["nodes"][7]["status"] == "ok"
    assert bq_road["causal_chain"]["nodes"][8]["subtitle"].startswith("0 告警")
    cross = svc._build_9_layer_causal_chain(
        road_name="宝泉巷", cabinets=[cab_79_road], poles=bq_road["poles"],
        causal_rows=[{"rtu_code": "07740079", "rturoad_id": "other", "diagnosis_verdict": "BRANCH_OR_LOOP_OUTAGE"}],
        is_daytime_cut=False, scoped_to_cabinet=True,
    )
    assert cross["verdict_level"] == "healthy"

    # A pole can have multiple arms/controllers, or a hardware fault without a reading.
    sample = [
        dict(bq_road["poles"][0], status=status, last_night_status=night, has_coplog=bool(reports),
             registered_controllers=registered, reporting_controllers=reports, recent_controllers=recent)
        for status, night, registered, reports, recent in [
            ("daytime_off", "lit", 2, 2, 2),
            ("daytime_off", "unmonitored", 1, 0, 0),
            ("unlit", "unlit", 1, 1, 0),
            ("unlit", "unlit", 1, 0, 0),
        ]
    ]
    daytime = svc._build_9_layer_causal_chain(
        road_name="宝泉巷", cabinets=[cab_79_road], poles=sample, causal_rows=[], is_daytime_cut=True,
    )
    assert daytime["fault_poles"] == 2 and daytime["unmonitored_poles"] == 1
    poles_node, controllers = daytime["nodes"][6:8]
    assert "正常亮灯记录 1 杆 / 异常 2 杆" in poles_node["subtitle"]
    assert "无巡测 1 杆，仅旧记录 1 杆，亮灭待核实" in poles_node["subtitle"]
    assert "未装单控或暂未上报 1 杆（不计入异常）" in poles_node["subtitle"]
    mixed = svc._build_9_layer_causal_chain(
        road_name="测试路", cabinets=[cab_79_road], causal_rows=[], is_daytime_cut=True,
        poles=[dict(sample[0], sub_status="daytime_off"), sample[1],
               dict(sample[1], has_coplog=True, sub_status="daytime_unmonitored")],
    )
    assert mixed["fault_poles"] == 0 and mixed["unmonitored_poles"] == 2
    assert "正常巡测记录 1 杆 / 异常 0 杆 / 昨夜无数据 1 杆 / 未装单控或暂未上报 1 杆" in mixed["nodes"][6]["subtitle"]
    assert controllers["title"] == "台账登记单控 5 台"
    assert controllers["subtitle"] == "有巡测记录 3 台（近24小时 2 台，仅旧记录 1 台） / 无巡测记录 2 台"
    diag = await svc.diagnose_dark_area(road="宝泉巷", cabinet_code="07740079")
    assert "故障" not in diag.summary and "正常" in diag.summary

    # 2) 0079 in cabinet scope: ALL 30 poles across 万宝街(25) + 宝泉巷(5) with 100% mathematical equality!
    cab_full = await svc.get_canvas_topology(cabinet_code="07740079", scope_mode="cabinet")
    assert cab_full["scope_mode"] == "cabinet"
    assert cab_full["selected"]["road"] == "万宝街"  # Dominant street, NOT alphabetical "宝泉巷"!
    assert len(cab_full["poles"]) == 30
    pole_fault_cnt = sum(1 for p in cab_full["poles"] if p["status"] in {"unlit", "lit_alarm"})
    unlit_cnt = sum(1 for p in cab_full["poles"] if p["status"] == "unlit")
    lit_alarm_cnt = sum(1 for p in cab_full["poles"] if p["status"] == "lit_alarm")
    unmon_cnt = sum(1 for p in cab_full["poles"] if p["status"] == "unmonitored")
    assert (unlit_cnt, lit_alarm_cnt, unmon_cnt) == (2, 2, 8)
    assert cab_full["cabinets"][0]["downstream_faults"] == pole_fault_cnt == cab_full["causal_chain"]["fault_poles"] == 4
    # No Python `1 or 12` short-circuit bug: banner states 4 fault poles (未亮 2 杆 / 带告警亮灯 2 杆)!
    assert "4 杆异常（未亮 2 杆 / 亮灯有告警 2 杆）" in cab_full["causal_chain"]["verdict_title"]
    lit_alarm_pole = next(p for p in cab_full["poles"] if p["status"] == "lit_alarm")
    assert lit_alarm_pole["alarm_names"] == ["灯杆漏电", "单灯欠流"]

    # 3) 0117 (永丰路 132 unmonitored poles, 74.03A energized) clicked from 爱莲西路 auto-promotes & never accuses 132 faults!
    cab_0117 = await svc.get_canvas_topology(road="爱莲西路", cabinet_code="07740117")
    assert cab_0117["scope_mode"] == "cabinet"
    assert len(cab_0117["poles"]) == 132
    assert all(p["status"] == "unmonitored" and p["is_fault"] is False for p in cab_0117["poles"])
    assert cab_0117["cabinets"][0]["downstream_faults"] == 0
    assert cab_0117["causal_chain"]["verdict_level"] == "healthy"
    assert cab_0117["causal_chain"]["fault_poles"] == 0
    assert "74.0A" in cab_0117["causal_chain"]["verdict_detail"]

    # 4) Multi-cabinet road attribution (星光路): 0037 with 1 lit_alarm pole (partial_arm_dark, 0 unlit!) on 星光路 is NEVER blamed for unlit faults on 0088!
    xingguang_chain = svc._build_9_layer_causal_chain(
        road_name="星光路",
        cabinets=[
            {"cabinet_id": "c-37", "cabinet_code": "0037", "rtu_code": "07740037", "name": "新风街", "status": "alarm", "alarm_count": 1, "u_a": 228.0},
            {"cabinet_id": "c-88", "cabinet_code": "0088", "rtu_code": "07740088", "name": "城东公园", "status": "downstream_warn", "alarm_count": 0, "u_a": 229.0},
        ],
        poles=[
            {"pole_id": "xg-1", "pole_code": "星光路三G001", "road": "星光路", "cabinet_code": "07740037", "status": "lit_alarm", "sub_status": "partial_arm_dark", "is_fault": True, "arms": []},
            *[
                {"pole_id": f"xg-f{k}", "pole_code": f"星光路0{10 + k}", "road": "星光路", "cabinet_code": "07740088", "status": "unlit", "is_fault": True, "arms": []}
                for k in range(3)
            ],
        ],
        causal_rows=[
            {"rtu_code": "07740037", "diagnosis_verdict": "BRANCH_OR_LOOP_OUTAGE", "active_rtu_alarms": "回路欠电流", "rturelay_id": "r37", "relay_enabled": 1, "downstream_lamps": 40, "rturoad_id": "rd37"},
            {"rtu_code": "07740088", "diagnosis_verdict": "ISOLATED_LAMP_FAULTS", "active_rtu_alarms": "", "rturelay_id": "r88", "relay_enabled": 1, "downstream_lamps": 58, "rturoad_id": "rd88"},
        ],
        is_daytime_cut=False,
        scoped_to_cabinet=False,
    )
    assert xingguang_chain["verdict_level"] == "isolated_lamp"
    assert xingguang_chain["focus_cabinet_code"] == "07740088"
    assert "07740037" not in xingguang_chain["verdict_title"]
    assert "收敛至上游配电箱（RTU 07740037）" not in xingguang_chain["verdict_detail"]


async def test_v3_exact_street_plans_alarms_badge_control_pagination_energy_and_lossless_xlsx() -> None:
    """V3 Invariants I-1, I-5, I-6, I-7: Exact street match, on_off_model=3, badge invariance, >500 lamps, MISSING_METER_UPLOAD & full XLSX."""
    # 1) Exact street match precedence (潇贺大道 never unconditionally appends OR ILIKE '%潇贺大道%')
    poles_sql = build_q2_2_poles_sql(road="潇贺大道")
    assert "bs_exact" in poles_sql and "'潇贺大道'" in poles_sql
    effects_sql = build_q3_1_target_effects_sql(target_type="street", target="潇贺大道")
    assert "'潇贺大道'" in effects_sql and "ILIKE" not in effects_sql
    sample_roads = [
        {"street_name": "潇贺大道", "pole_count": 300},
        {"street_name": "潇贺大道西段", "pole_count": 452},
    ]
    assert _filter_rows_by_exact_or_fuzzy_road(sample_roads, "潇贺大道") == [{"street_name": "潇贺大道", "pole_count": 300}]

    # 2) Non-expired plans filter, cabinet plan query without invalid rtu_filter, & on_off_model=3 -> 关灯
    plans_sql = build_q3_3_street_plans_sql(street_name="贺州大道")
    cab_plans_sql = build_q3_3_street_plans_sql(cabinet_code="07740079")
    assert "rtu_filter" not in cab_plans_sql
    assert "expiring_today" in Q1_1_COCKPIT_SUMMARY and "expired_plans" in Q1_1_COCKPIT_SUMMARY
    assert "WHEN u.on_off_model = 3 THEN '关灯'" in plans_sql
    assert "'07740079'" in cab_plans_sql
    assert "'建设路245'" in build_q3_3_street_plans_sql(street_name="建设路", pole_code="建设路245")
    assert "lrm.rturelay_id IS NULL" not in build_q3_2_relays_blast_sql(cabinet_code="0079")

    # 3) MISSING_METER_UPLOAD SQL clause & service formatting
    assert "MISSING_METER_UPLOAD" in Q5_2_DEDUP_ENERGY_ANOMALIES
    assert "has_target_reading" in Q5_2_DEDUP_ENERGY_ANOMALIES

    # Build 524 lamps across 2 pages (500 + 24) for 景观大道, 30 poles for cabinet 07740079, and 131 energy cabinets
    all_524_lamps = [
        dict(
            lamp_id=f'al-jg-{idx}', post_id=f'lp-jg-{(idx - 1) // 2 + 1}',
            post_code=f'景观大道{(idx - 1) // 2 + 1:03d}', post_number=(idx - 1) // 2 + 1, street_id="st-jg",
            street_name="景观大道", effect_id='le-main' if idx % 2 == 1 else 'le-aux',
            effect_name='主道灯' if idx % 2 == 1 else '辅道灯', rated_w=150.0, is_online=1, is_switch_on=100,
            dimming_value=100, power_curb=0,
        )
        for idx in range(1, 525)
    ]
    all_131_energy = [
        dict(
            control_cabinet_code=f'{i:04d}', control_cabinet_name=f'控制箱{i:04d}', rtu_id=f'rtu-{i:04d}',
            rtu_code=f'0774{i:04d}', rtu_name=f'控制箱{i:04d}',
            street_name='永丰路' if i in (116, 117, 119) else '景观大道', target_date="2026-12-25",
            has_target_reading=i not in (116, 117, 119), yesterday_kwh=0.0 if i in (116, 117, 119) else 52.4,
            prior_7d_avg_kwh=68.5, delta_kwh=0.0 if i in (116, 117, 119) else -16.1,
            delta_pct=0.0 if i in (116, 117, 119) else -23.5,
            energy_anomaly_type='MISSING_METER_UPLOAD' if i in (116, 117, 119) else 'DROP_GT_50PCT' if i == 46 else 'NORMAL',
        )
        for i in range(1, 132)
    ]

    for reading in all_131_energy[:6]:
        reading["energy_anomaly_type"] = "INVALID_METER_READING"

    def sql_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])
        if "yesterday_total_kwh" in sql or "SELECT * FROM sun" in sql:
            return _sql_rows([
                _sun_row(
                    daytime=False, active_street_total=96, street_total=99, cabinet_total=131, rtu_total=131,
                    rtu_online=128, rtu_offline=1, rtu_disabled=2, pole_total=6276, lamp_total=11454,
                    total_rated_kw=1227.05, aux_road_kw=380.0, active_plans=26, expiring_plans=13,
                    open_rate_pct=98.52, online_rate_pct=91.1, open_rate_date="2026-12-25",
                ),
            ])
        if "cabinet_alarms AS MATERIALIZED" in sql:
            result = _alarm_data()
            result["lamps"] = [{"alarm_id": f"L-{k}", "hitch_name": "灯杆漏电", "lamp_post_code": f"建设路{k}"}
                               for k in range(3)]
            result["recovered"] = [{"alarm_id": f"R-{k}", "item_category": "SELF_RECOVERED", "hitch_name": "单灯欠压"}
                                   for k in range(20)]
            return _sql_rows([result])
        if "st_assets" in sql or "effective_eval_lamps" in sql or "prev_7d_open_pct" in sql:
            return _sql_rows([
                _street_row(
                    f'st-{k}', '景观大道' if k == 1 else f'测试路{k}', 262 if k == 1 else 30, 524 if k == 1 else 60,
                    open_rate_pct=99.0, latest_open_pct=99.0, latest_online_pct=97.0, abnormal_close_count=0,
                )
                for k in range(1, 97)
            ])
        if "coord_anomaly" in sql:
            return _sql_rows([
                _cabinet_row(
                    "07740079", "万宝街", street_name="万宝街", downstream_pole_count=30, lamp_count=34,
                    coord_anomaly=False, street_breakdown=_wanbao_streets(),
                ),
            ])
        if "last_measured_kw" in sql:
            return _sql_rows([
                dict(
                    street_name="万宝街", rtu_code="07740079", total_target_poles=30, lamp_effect_name="主道灯",
                    pole_count=30, lamp_count=30, total_rated_w=4500.0,
                ),
                dict(
                    street_name="万宝街", rtu_code="07740079", total_target_poles=30, lamp_effect_name="辅道灯",
                    pole_count=4, lamp_count=4, total_rated_w=400.0,
                ),
            ])
        if "cross_street_poles" in sql or "strat_time_type" in sql:
            return _sql_rows([])
        if "AS post_code" in sql:
            if "OFFSET 500" in sql:
                return _sql_rows(all_524_lamps[500:])
            return _sql_rows(all_524_lamps[:500])
        if "AS pole, MIN(s.street_name)" in sql:
            return _sql_rows([])
        if "energy_anomaly_type" in sql:
            return _sql_rows(all_131_energy)
        if "json_agg(points) AS entries" in sql or "AS line_key" in sql or "JSON_AGG(inventory)" in sql:
            return _sql_rows([])
        raise AssertionError(f"Unexpected SQL:\n{sql}")

    def diag_1230_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v0/light/power/deviation":
            pnum = int(request.url.params.get("pageNum", "1"))
            psize = int(request.url.params.get("pageSize", "50"))
            total = 1230
            start = (pnum - 1) * psize
            end = min(total, start + psize)
            rows = [
                {"灯杆编号": f"测试路{idx:04d}", "灯源用途": "主道灯", "额定功率(W)": 220.0, "实测功率(W)": 12.5}
                for idx in range(start + 1, end + 1)
            ]
            return httpx.Response(200, json={"type": "df", "data": rows, "total": total, "pageNum": pnum, "pageSize": psize})
        return httpx.Response(200, json={"type": "df", "data": [], "total": 0, "pageNum": 1, "pageSize": 1})

    svc = HezhouSmartLightService(
        _hezhou_config(allow_live_control=False),
        sql_transport=httpx.MockTransport(sql_handler),
        diagnosis_transport=httpx.MockTransport(diag_1230_handler),
        clock=lambda: NOW_HEZHOU,
    )

    # 4) Alarm badge invariance across Briefing & all Tab 4 filters (excluding 20 SELF_RECOVERED items!)
    briefing = await svc.get_canvas_briefing()
    assert briefing["scale"]["expiring_plans"] == 13
    insight = next(i for i in briefing["insights"] if i["id"] == "insight-subhealth-audit")
    assert insight["ask_prompt"].startswith("帮我梳理全城")
    assert "3 台未抄表、6 台读数异常待查" in insight["detail"]
    alm_all = await svc.get_canvas_alarms(filter="all")
    alm_cab = await svc.get_canvas_alarms(filter="cabinet")
    alm_lamp = await svc.get_canvas_alarms(filter="lamp")
    alm_rec = await svc.get_canvas_alarms(filter="recovered")
    assert briefing["kpis"]["actionable_events"] == 5  # 2 cabinet + 3 isolated lamp (20 recovered excluded!)
    assert (
        briefing["kpis"]["actionable_events"]
        == alm_all["funnel"]["actionable_events"]
        == alm_cab["funnel"]["actionable_events"]
        == alm_lamp["funnel"]["actionable_events"]
        == alm_rec["funnel"]["actionable_events"]
    )
    assert alm_all["funnel"]["category_counts"] == dict(all_active=5, plan_false=0, cabinet=2, lamp=3, recovered=20, disposed=0)

    # 5) Control simulator: 96 streets + target_type="cabinet" (07740079 -> 30 poles) + >500 lamp pagination (524 lamps)
    sim_cab = await svc.get_canvas_control_sim(target_type="cabinet", target="07740079")
    assert len(sim_cab["streets"]) == 96
    assert sim_cab["selected_target"]["target_type"] == "cabinet"
    assert sim_cab["selected_target"]["poles"] == 30
    assert sim_cab["selected_target"]["main_lamps"] + sim_cab["selected_target"]["aux_lamps"] == 34

    prep_524 = await svc.act_canvas_control(
        step="prepare",
        target_type="street",
        target="景观大道",
        main_enabled=True,
        main_dimming=100,
        aux_enabled=True,
        aux_dimming=50,
    )
    assert prep_524["proposal"]["target_count"] == 524  # Zero 500-row truncation!

    # 6) Audit MISSING_METER_UPLOAD (0116/0117/0119 not -100% drop), :5100 paged_total == detail total_count, & lossless XLSX!
    audit = await svc.get_canvas_audit(chart_mode="energy", health_node="power_deviation")
    assert briefing["health_summary"] == audit["health_summary"]
    assert "获取失败的检查项不扣分" in audit["health_summary"]["rule"]
    assert len(audit["energy_anomalies"]) == 131
    by_rtu = {r["rtu_code"]: r for r in audit["energy_anomalies"]}
    for code in ("07740116", "07740117", "07740119"):
        assert by_rtu[code]["flag"] == "missing_upload"
        assert by_rtu[code]["status_code"] == "MISSING_METER_UPLOAD"
        assert by_rtu[code]["has_target_reading"] is False
        assert by_rtu[code]["delta_pct"] == 0.0
    missing_card = next(c for c in audit["health_cards"] if c["node"] == "missing_upload")
    assert missing_card["count"] == 3 and missing_card["category"] == "meter"
    missing_detail = await svc.get_canvas_audit(health_node="missing_upload")
    assert all(row["最新日电量(kWh)"] == "待补抄" for row in missing_detail["health_detail"]["rows"])
    pd_card = next(c for c in audit["health_cards"] if c["node"] == "power_deviation")
    assert pd_card["count"] == 1230
    assert audit["health_detail"] is not None
    assert audit["health_detail"]["total_count"] == pd_card["count"] == 1230

    xlsx_energy = await svc.export_canvas_xlsx(kind="energy_audit")
    assert xlsx_energy["row_count"] == 131
    energy_sheet = openpyxl.load_workbook(io.BytesIO(base64.b64decode(xlsx_energy["base64"]))).worksheets[0]
    assert energy_sheet.title == "配电箱日用电异常排查"
    assert energy_sheet["A1"].value == "终端编号" and energy_sheet["H1"].value == "核查结果"
    assert {r[0] for r in energy_sheet.values if r[-1] == "未抄表，需补抄"} == {
        code for code, row in by_rtu.items() if row["flag"] == "missing_upload"
    }
    handover = await svc.export_canvas_xlsx(kind="shift_handover")
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(handover["base64"])))
    assert wb.worksheets[1].max_row == 6
    missing = [r for r in wb.worksheets[2].values if r[0] == "未抄表，需补抄"]
    assert {r[1] for r in missing} == {"07740116", "07740117", "07740119"}
    assert all(r[-2:] == (None, None) for r in missing)
    xlsx_subhealth = await svc.export_canvas_xlsx(kind="subhealth_sheet", node="power_deviation")
    assert xlsx_subhealth["row_count"] == 1230
    assert xlsx_subhealth["filename"].startswith("照明设备隐患整改清单_")



def test_focus_uses_control_parameters_and_energy_view() -> None:
    event = canvas_focus_from_tool_call("smartlight_propose_operation", {}, json.dumps({
        "operation_proposal": {"kind": "lamp.control", "params": {
            "scope": "street", "street": "景观大道", "lamp_effect": "辅道灯", "dimming": 30,
        }},
    }))
    assert event is not None
    assert event[1]["main_enabled"] is False and event[1]["aux_dimming"] == 30
    assert canvas_focus_from_tool_call("smartlight_propose_operation", {}, "{}") is None
    assert canvas_focus_from_tool_call("smartlight_propose_operation", {}, json.dumps({
        "operation_proposal": {"kind": "lamp.control", "params": {
            "scope": "street", "street": "景观大道", "lamp_effect": "辅道灯", "dimming": 0, "switch_on_mode": "half_odd",
        }},
    })) is None
    energy = canvas_focus_from_tool_call("smartlight_daily_energy", {}, "{}")
    assert energy is not None and energy[1]["chart_mode"] == "energy"


async def test_canvas_rejects_missing_arm_and_duplicate_or_changed_mode(tmp_path: Path) -> None:
    writes = []

    def query(request: httpx.Request) -> httpx.Response:
        sql = json.loads(request.content)["sql"]
        lamps = [{"lamp_id": "a", "post_id": "p", "post_code": "路001", "effect_name": "主道灯",
                  "effect_id": "main", "is_switch_on": 1, "dimming_value": 90}] if "AS post_code" in sql else []
        return httpx.Response(200, json={"ok": True, "rows": lamps})

    async def write(request: httpx.Request) -> httpx.Response:
        writes.append(request)
        await asyncio.sleep(0)
        return httpx.Response(200, json=True)

    def service(live: bool) -> HezhouSmartLightService:
        return HezhouSmartLightService(
            _hezhou_config(allow_live_control=live), data_dir=tmp_path,
            sql_transport=httpx.MockTransport(query), smartweb_transport=httpx.MockTransport(write),
        )

    preview, live = service(False), service(True)
    with pytest.raises(SmartLightError):
        await preview.act_canvas_control(step="prepare", target_type="pole", target="路001",
                                         main_enabled=False, aux_enabled=True, aux_dimming=0)
    params = {"target": "路001", "target_type": "pole", "aux_enabled": False}
    old = await preview.act_canvas_control(step="prepare", **params)
    with pytest.raises(SmartLightConflictError):
        await live.act_canvas_control(step="confirm", operation_id=old["proposal"]["operation_id"])
    with pytest.raises(SmartLightError):
        await live.act_canvas_control(step="revert", target_type="pole", target="路001")
    assert not writes
    prep = await live.act_canvas_control(step="prepare", **params)
    oid = prep["proposal"]["operation_id"]
    results = await asyncio.gather(
        *(live.act_canvas_control(step="confirm", operation_id=oid) for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(x, SmartLightConflictError) for x in results) == 1
    assert len(writes) == 1
    assert (await live.act_canvas_control(step="revert", operation_id=oid))["stage"] == "reverted"
    assert writes[-1].url.path.endswith("/singlelamp/cancelSwitch")
    params_sent = json.loads(parse_qs(writes[-1].content.decode())["paramList"][0])
    assert [p["lampPostLampEffectId"] for p in params_sent] == ["main"]

    def reject_cancel(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=not request.url.path.endswith("/cancelSwitch"))

    failed = HezhouSmartLightService(
        _hezhou_config(allow_live_control=True), sql_transport=httpx.MockTransport(query),
        smartweb_transport=httpx.MockTransport(reject_cancel),
    )
    oid = (await failed.act_canvas_control(step="prepare", **params))["proposal"]["operation_id"]
    await failed.act_canvas_control(step="confirm", operation_id=oid)
    assert (await failed.act_canvas_control(step="revert", operation_id=oid))["stage"] == "failed"
    assert failed.ledger.get_operation(oid).status == "failed"

    def timeout(request: httpx.Request) -> httpx.Response:
        writes.append(request)
        raise httpx.ReadTimeout("timeout after dispatch")

    uncertain = HezhouSmartLightService(
        _hezhou_config(allow_live_control=True), sql_transport=httpx.MockTransport(query),
        smartweb_transport=httpx.MockTransport(timeout),
    )
    oid = (await uncertain.act_canvas_control(step="prepare", **params))["proposal"]["operation_id"]
    before = len(writes)
    with pytest.raises(SmartLightOutcomeUnknownError):
        await uncertain.act_canvas_control(step="confirm", operation_id=oid)
    assert uncertain.ledger.get_operation(oid).status == "unknown"
    with pytest.raises(SmartLightConflictError):
        await uncertain.act_canvas_control(step="confirm", operation_id=oid)
    assert len(writes) == before + 1


async def test_abnormal_pole_after_initial_window() -> None:
    def query(request: httpx.Request) -> httpx.Response:
        sql = json.loads(request.content)["sql"]
        rows = [{"lamp_post_code": f"杆{i}", "has_coplog": True, "fresh_tonight": True,
                 "arms": [{"is_switch_on": int(i != 161)}]} for i in range(1, 162)]
        if "JSON_AGG" not in sql:
            rows = []
        elif "LIMIT 160" in sql:
            rows = rows[:160]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(query))
    result = await svc.query_poles(road="测试路", only_abnormal=True)
    assert [r["灯杆编号"] for r in result.records] == ["杆161"]


async def test_export_refuses_partial_pages() -> None:
    def diagnosis(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["pageNum"])
        if page == 2:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={"data": [{"杆": i} for i in range(100)], "total": 300})

    svc = HezhouSmartLightService(_hezhou_config(), diagnosis_transport=httpx.MockTransport(diagnosis))
    with pytest.raises(SmartLightError, match="完整"):
        await svc.export_canvas_xlsx(kind="subhealth_sheet", node="power_deviation")


async def test_disposal_batches_are_confirmed_before_archiving_and_new_events_remain_visible() -> None:
    batch_sizes = []
    current_ids = [f"r{i}" for i in range(101)]

    def sql(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["sql"]
        assert "cabinet_alarms" in query
        rows = [{"cabinets": [{"rtu_code": "07740001", "alarm_id": aid} for aid in current_ids],
                 "observations": [], "underload": [], "recovered": [], "recovered_cabinets": [], "lamps": []}]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    def write(request: httpx.Request) -> httpx.Response:
        ids = parse_qs(request.content.decode())["json"][0].split(",")
        batch_sizes.append(len(ids))
        return httpx.Response(200, json=0 if len(batch_sizes) == 2 else len(ids))

    svc = HezhouSmartLightService(_hezhou_config(allow_live_control=True),
                                  sql_transport=httpx.MockTransport(sql), smartweb_transport=httpx.MockTransport(write))
    initial = (await svc.get_canvas_alarms())["clusters"]
    first = initial[0]
    assert len(initial) == 101
    with pytest.raises(SmartLightError):
        await svc.dispose_canvas_alarms(event_ids=[item["event_id"] for item in initial])
    assert batch_sizes == [100, 1]
    assert len(svc.ledger.get_disposed_map(rehearsal=False)) == 100
    remaining = [item for item in (await svc.get_canvas_alarms())["clusters"] if not item["disposed"]]
    assert len(remaining) == 1
    await svc.dispose_canvas_alarms(event_ids=[remaining[0]["event_id"]])
    assert batch_sizes == [100, 1, 1]
    assert (await svc.get_canvas_alarms())["clusters"][0]["disposed"]
    current_ids[:] = ["next-incident"]
    fresh = (await svc.get_canvas_alarms())["clusters"][0]
    assert not fresh["disposed"] and fresh["event_id"] != first["event_id"]
    with pytest.raises(SmartLightConflictError):
        await svc.dispose_canvas_alarms(event_ids=[first["event_id"]])


async def test_relay_protection_cannot_be_disabled_and_is_rechecked() -> None:
    changed = False

    def sql(request: httpx.Request) -> httpx.Response:
        rows = [{"rtu_code": "RT1", "rtu_id": "one", "rturelay_number": i, "rturelay_id": str(i),
                 "external_power_flag": int(i == 2 or changed)} for i in (1, 2)]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    def no_writes(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Protected relay must not receive writes")

    svc = HezhouSmartLightService(_hezhou_config(allow_live_control=True), sql_transport=httpx.MockTransport(sql),
                                  smartweb_transport=httpx.MockTransport(no_writes))
    prop = await svc.propose_operation("rtu.switch", {"rtu_code": "RT1", "action": "off", "exclude_ext_power": False})
    assert prop.params["relays"] == [1]
    changed = True
    assert (await svc.execute_operation(prop)).status == "conflict"

@pytest.mark.parametrize("mode, expected", [("half_odd", ["P1", "P3"]), ("half_even", ["P2"])])
async def test_control_only_dispatches_selected_post_numbers(mode: str, expected: list[str]) -> None:
    def query(request: httpx.Request) -> httpx.Response:
        lamps = [{"lamp_id": str(i), "post_id": f"P{i}", "post_code": f"路00{i}", "post_number": i,
                  "street_id": "S", "effect_id": "M", "effect_name": "主道灯"} for i in range(1, 4)]
        return httpx.Response(200, json={"ok": True, "rows": lamps})

    def write(request: httpx.Request) -> httpx.Response:
        assert json.loads(parse_qs(request.content.decode())["idList"][0]) == expected
        return httpx.Response(200, json=True)

    svc = HezhouSmartLightService(_hezhou_config(allow_live_control=True),
                                  sql_transport=httpx.MockTransport(query), smartweb_transport=httpx.MockTransport(write))
    preview = await svc.propose_operation("lamp.control", {"action": "off", "street": "路", "switch_on_mode": mode})
    assert preview.target_count == len(expected)
    assert (await svc.execute_operation(preview)).status == "applied"


async def test_missing_simulation_and_unknown_cabinet_never_choose_another_target() -> None:
    def query(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "rows": []})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(query))
    sim = await svc.get_canvas_control_sim(target_type="pole", target="不存在001")
    assert sim["selected_target"]["poles"] == sim["targets"][0]["lamps"] == 0
    assert sim["simulation"]["monthly_saved_kwh"] is None
    assert sim["simulation"]["incremental_saving_kwh_month"] is None
    with pytest.raises(SmartLightError):
        await svc.get_canvas_control_sim(target_type="pole")


@pytest.mark.parametrize("bad_total", [None, "unknown", -1, 1.5])
async def test_export_rejects_missing_or_malformed_total(bad_total: object) -> None:
    def diagnosis(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"杆": "A"}], "total": bad_total})

    svc = HezhouSmartLightService(_hezhou_config(), diagnosis_transport=httpx.MockTransport(diagnosis))
    with pytest.raises(SmartLightError, match="完整"):
        await svc.export_canvas_xlsx(kind="subhealth_sheet", node="power_deviation")


def test_operation_focus_and_schedule_use_exact_targets() -> None:
    def focus(kind: str, **params: Any) -> tuple[str, dict[str, Any]] | None:
        return canvas_focus_from_tool_call("smartlight_propose_operation", {}, json.dumps({
            "operation_proposal": {"kind": kind, "params": params},
        }))

    alarm = focus("alarm.dispose", alarm_ids=["1"])
    assert alarm and alarm[0] == "alarms" and alarm[1]["category"] == "alarm.dispose"
    rtu = focus("rtu.switch", rtu_code="07740079", cabinet_code="箱名")
    assert rtu and rtu[0] == "control" and rtu[1]["target_type"] == "cabinet" and rtu[1]["target"] == "07740079"
    cancel = focus("lamp.cancel_override", scope="pole", pole_codes=["桃源路001"])
    assert cancel and cancel[1]["target"] == "桃源路001" and "main_dimming" not in cancel[1]
    assert focus("lamp.cancel_override", scope="pole", pole_codes=["A", "B"]) is None
    for action, dim in [("on", 100), ("off", 0)]:
        f = focus("lamp.control", scope="street", street="桃源路", action=action)
        assert f and f[1]["main_enabled"] and f[1]["aux_enabled"]
        assert f[1]["main_dimming"] == f[1]["aux_dimming"] == dim
    main = focus("lamp.control", scope="cabinet", cabinet_code="0079", action="on", lamp_effect="主道灯", dimming=35)
    assert main and main[1]["main_dimming"] == 35 and not main[1]["aux_enabled"]
    assert focus("lamp.control", scope="street", street="桃源路", action="dim") is None
    assert focus("lamp.control", scope="street", street="桃源路", dimming=True) is None
    assert focus("lamp.control", scope="street", street="桃源路", lamp_effect="景观灯", action="off") is None
    schedule = canvas_focus_from_tool_call("smartlight_schedule", {"road": "桃源路"}, "{}")
    assert schedule and schedule[0] == "control" and schedule[1]["target"] == "桃源路"
    city = canvas_focus_from_tool_call("smartlight_schedule", {}, '{"records":[{"道路":"桃源路"}]}')
    assert city and city[0] == "briefing"


@pytest.mark.parametrize("force_stdlib", [True, False])
def test_export_labels_keep_original_data_keys(force_stdlib: bool) -> None:
    row = {"RTU编号": "0012", "RTU名称": "东路配电箱", "巡测时间": "22:10", "巡测日期": "2027-01-01",
           "突变比例": 20.2128, "设备备注": "核对原表 RTU编号"}
    raw = build_multi_sheet_xlsx_bytes([
        ("设备体检", list(row), [row]),
        ("用电稽核", ["非当前", "周期复发", "核销", "整定", "高置信度"], []),
    ], force_stdlib=force_stdlib)
    book = openpyxl.load_workbook(io.BytesIO(raw))
    assert book.sheetnames == ["设备巡检", "用电核查"]
    headers, values = book.worksheets[0].values
    assert headers == ("终端编号", "配电箱名称", "监测时间", "监测日期", "突变比例", "设备备注")
    assert values == ("0012", "东路配电箱", "22:10", "2027-01-01", 20.213, "核对原表 RTU编号")
    assert next(book.worksheets[1].values) == ("已退出实时", "反复出现", "关闭旧告警", "调整", "可自动处理")


@pytest.mark.parametrize("force_stdlib", [True, False])
def test_multiple_sheets_protect_formulas_and_fit_chinese(force_stdlib: bool) -> None:
    raw = build_multi_sheet_xlsx_bytes([
        ("第一/页", ["道路名称"], [{"道路名称": "贺州景观大道辅道灯"}]),
        ("第二页", ["=标题", "电量", "内容"], [["   +高危", -42, "@公式"], ["-表达式", 0, "=1+1"]]),
    ], force_stdlib=force_stdlib)
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    assert wb.sheetnames == ["第一_页", "第二页"]
    assert wb.worksheets[0].column_dimensions["A"].width >= 18
    assert list(wb.worksheets[1].values) == [
        ("'=标题", "电量", "内容"), ("'+高危", -42, "'@公式"), ("'-表达式", 0, "'=1+1"),
    ]


async def test_handover_and_control_ledger_reopen(tmp_path: Path) -> None:
    transport, calls = _make_sql_mock()
    diag, _ = _make_diag_mock()

    def service(live: bool = False) -> HezhouSmartLightService:
        return HezhouSmartLightService(
            _hezhou_config(allow_live_control=live), data_dir=tmp_path,
            sql_transport=transport, diagnosis_transport=diag, clock=lambda: NOW_HEZHOU,
        )

    svc = service()
    prep = await svc.act_canvas_control(step="prepare", target="景观大道", main_enabled=False)
    oid = prep["proposal"]["operation_id"]
    assert not svc.ledger.recent_operations(rehearsal=True)
    await svc.act_canvas_control(step="confirm", operation_id=oid)
    svc.ledger.mark_alarms_disposed([("A100", 1)], disposed_at="2026-12-26 07:50:00", remark="已恢复")
    svc.ledger.mark_alarms_disposed([("B200", 1)], disposed_at="2026-12-26 07:52:00", rehearsal=False)
    svc.ledger.close()
    svc = service()
    sim = await svc.get_canvas_control_sim(target="桃源路")
    op, = sim["recent_operations"]
    assert op["operation_id"] == oid and op["can_revert"] and op["target"] == "景观大道"
    assert op["rehearsal"] and op["receipt_code"] and "params" not in op
    assert not (await service(True).get_canvas_control_sim(target="景观大道"))["recent_operations"]
    with pytest.raises(SmartLightConflictError):
        await svc.act_canvas_control(step="revert", operation_id=oid, target="桃源路")
    calls.clear()
    from nanobot.smartlight.work_orders import CreateNote, CreateOrder

    await svc.act_canvas_shift_note(CreateNote(action="create", content="复核夜间抢修", pinned=True))
    await svc.act_canvas_work_order(CreateOrder(action="create", title="补换驱动", road="桃源路",
                                                source_kind="subhealth", source_ref="other/杆001"))
    exported = await svc.export_canvas_xlsx(kind="shift_handover")
    assert exported["filename"] == "照明值班交接单_20261226.xlsx"
    assert not any(call["request_id"] in {"canvas-brief-cabs", "canvas-handover-cabs"} for call in calls)
    for request_id in ("canvas-alarms", "canvas-handover-q52"):
        assert sum(call["request_id"] == request_id for call in calls) == 1
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(exported["base64"])))
    assert wb.sheetnames == ["值班总览与研判", "待处置配电箱与单灯", "用电异常与未抄表", "本班控灯与告警处理记录", "抢修工单全量台账"]
    overview, repairs, energy, logs, orders = wb.worksheets
    assert "今日日出日落时间" in dict(overview.values)
    assert "已退出实时 / 停用箱排除 / 离线未满 72 小时（条）" in dict(overview.values)
    assert (orders["N2"].value, orders["O2"].value) == ("设备巡检", "设备巡检 杆001")
    assert (energy["A1"].value, energy["B1"].value) == ("异常类型", "终端编号")
    assert "故障原因说明" in next(orders.values)
    assert "复核夜间抢修" in dict(overview.values)["重点 / 交接提醒"]
    for ws in wb:
        assert ws["A2"].alignment.wrap_text and ws.print_title_rows and ws.page_setup.fitToWidth == 1
    assert dict(overview.values)["抢修工单待办（张）"] == 1
    assert "在用配电箱在线率（%）" in dict(overview.values)
    assert "单灯在线率（%）" in dict(overview.values)
    assert orders["B2"].value == "待派单" and orders["D2"].value == "补换驱动"
    assert dict(overview.values)["告警待办（项）"] == repairs.max_row - 1
    assert dict(overview.values)["亮灯率（%）"] == 98.52
    assert energy.max_row == 3
    assert {r[0] for r in list(energy.values)[1:]} == {"电量骤降", "电量偏高"}
    assert {r[-1] for r in list(logs.values)[1:]} == {oid, "A100"}
    assert exported["row_count"] == sum(ws.max_row - 1 for ws in wb.worksheets)
    await svc.act_canvas_control(step="revert", operation_id=oid)
    after = (await svc.get_canvas_control_sim(target="景观大道"))["recent_operations"][0]
    assert after["status"] == "reverted" and not after["can_revert"]
    with pytest.raises(SmartLightConflictError):
        await svc.act_canvas_control(step="revert", operation_id=oid)


async def test_previous_simulator_receipts_recover_only_verified_rehearsals(tmp_path: Path) -> None:
    transport, _ = _make_sql_mock()
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=transport)
    prep = await svc.act_canvas_control(step="prepare", target="景观大道", main_enabled=False)
    oid = prep["proposal"]["operation_id"]
    await svc.act_canvas_control(step="confirm", operation_id=oid)
    stored = svc.ledger.get_operation(oid)
    assert stored and stored.result
    params = dict(stored.proposal.params)
    del params["lamp_set"]
    for idx in range(13):
        proposal = stored.proposal.model_copy(update={"params": params, "operation_id": f"{idx:032x}"})
        svc.ledger.save_prepared_operation(
            proposal, target_type="street", target="景观大道", rehearsal=idx != 12,
            extra_params={"origin": "hezhou.tool"} if idx == 11 else None,
        )
        svc.ledger.finalize_operation(
            proposal.operation_id, status="applied", rehearsal=idx != 12, result=stored.result,
        )
    recent = svc.ledger.recent_operations(rehearsal=True, origin="hezhou.canvas")
    assert [r["operation_id"] for r in recent] == [f"{i:032x}" for i in range(10, 0, -1)]
    assert not svc.ledger.recent_operations(rehearsal=False, origin="hezhou.canvas")
    assert (await svc.act_canvas_control(step="revert", operation_id=f"{10:032x}"))["stage"] == "reverted"
    with pytest.raises(SmartLightConflictError):
        await svc.act_canvas_control(step="revert", operation_id=f"{11:032x}")
    live = HezhouSmartLightService(_hezhou_config(allow_live_control=True), data_dir=tmp_path)
    with pytest.raises(SmartLightConflictError):
        await live.act_canvas_control(step="revert", operation_id=f"{12:032x}")
    live.ledger.close()
    svc.ledger.close()


def test_wiring_alarms_match_full_address_and_preserve_each_reading() -> None:
    cab = {"alarm_details": (
        "回路欠电流(1-A-1| 14.21/ 24.68,1-B-2|0.51/8.12);回路断路(1-B-2,2-C-6);"
        "回路欠电流（1-A-1 | 14.21/24.68）；相欠电流(A|14.36/30.14);柜门报警;"
        "回路过电流(2-A-1| 23.97/18.20);支路漏电报警(2|0.83/0.5,3|0.80/0.5);(3-C-5)"
    )}
    rows = [{"relay_no": relay, "phase": phase, "circuit_no": circuit}
            for relay, phase, circuit in [(1, "A", 1), (1, "B", 2), (1, "C", 1), (2, "C", 6),
                                           (2, "A", 1), (3, "C", 5), (3, "A", 4), (4, "A", 1)]]
    first, second, third, fourth = cabinet_wiring(cab, rows)["relays"]
    assert not first["alarm"] and not first["alarm_labels"]
    assert [c["alarm_labels"] for c in first["circuits"]] == [
        ["欠流（告警时 14.21A / 基准 24.68A）"], ["欠流（告警时 0.51A / 基准 8.12A）", "回路断路"], [],
    ]
    assert not first["circuits"][2]["alarm"]
    assert second["alarm"] and second["alarm_labels"] == ["支路漏电报警"]
    assert second["circuits"][1]["alarm_labels"] == ["过流（告警时 23.97A / 基准 18.20A）"]
    assert third["circuits"][0]["alarm_labels"] == ["回路告警"]
    assert not third["circuits"][1]["alarm"]
    assert not fourth["alarm"] and not fourth["alarm_labels"]


async def test_topology_search_resolves_street_before_cabinet_and_pole_before_partial_matches() -> None:
    transport, _ = _make_sql_mock()
    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=transport)
    road = await svc.get_canvas_topology(search="桃源路")
    assert road["scope_mode"] == "road" and road["selected"]["road"] == "桃源路"
    pole = await svc.get_canvas_topology(search="平安西路002")
    assert "单杆检索 平安西路002" in pole["causal_chain"]["nodes"][0]["subtitle"]
    assert pole["selected"]["road"] == "平安西路" and pole["selected"]["pole_code"] == "平安西路002"
    assert [p["pole_code"] for p in pole["poles"]] == ["平安西路002"]


def test_multi_box_scope_uses_all_boxes_even_if_only_one_is_selected_for_wiring() -> None:
    service = HezhouSmartLightService(_hezhou_config())
    boxes: list[dict[str, Any]] = []
    for code, count in [("0004", 6), ("0005", 6), ("0059", 3)]:
        rows = [
            {"relay_no": i // 3 + 1, "circuit_no": i + 1, "road_switch_id": f"{code}-{i // 3}",
             "has_lamps": i < (1 if code == "0059" else 2)}
            for i in range(count * 3)
        ]
        boxes.append({"cabinet_code": code, "rtu_code": "0774" + code, "name": "光明大道", "status": "online",
                      "wiring": cabinet_wiring({}, rows)})

    def nodes() -> list[dict[str, Any]]:
        return service._build_9_layer_causal_chain(
            road_name="光明大道", cabinets=boxes, poles=[], is_daytime_cut=False, causal_rows=[],
        )["nodes"]

    full = nodes()
    assert "rs.road_switch_id" in build_wiring_sql(["07740005"]).split("FROM sl.r_rturelay")[0]
    assert full[4]["layer"] == "5. 出线开关"
    assert full[4]["title"] == "3 箱共 15 组出线开关"
    assert [n["subtitle"] for n in full[3:6]] == ["3 路挂灯", "3 组挂灯 / 接三相出线回路", "5 条挂灯"]
    assert [full[i]["title"] for i in [1, 2, 3, 5]] == [
        "共 3 座配电箱", "共 3 台 RTU", "3 箱共 15 路支路", "3 箱共 45 条回路",
    ]
    assert full[1]["subtitle"] == "0004 / 0005 / 0059" and full[2]["subtitle"] == "3 台均在线"
    boxes[0]["status"] = "offline"
    boxes[1]["status"] = "disabled"
    boxes[2]["status"] = "alarm"
    assert nodes()[2]["subtitle"] == "1 在线 / 1 离线 / 1 停用，其中 1 台有告警"
    boxes[:] = boxes[1:2]
    single = nodes()
    assert single[4]["title"] == "共 6 组出线开关"
    assert [n["subtitle"] for n in single[3:6]] == ["1 路挂灯", "1 组挂灯 / 接三相出线回路", "2 条挂灯"]
    assert [single[i]["title"] for i in [1, 2, 3, 5]] == [
        "0005 光明大道", "RTU 07740005", "共 6 路支路", "共 18 条回路",
    ]


def test_switches_include_empty_outlets_and_fallback_only_for_unwired_boxes() -> None:
    svc = HezhouSmartLightService(_hezhou_config())

    def outlet(rows: list[dict[str, Any]], fallback: list[dict[str, Any]]) -> dict[str, str]:
        cab = {"rtu_code": "R", "status": "online", "wiring": cabinet_wiring({}, rows)}
        return svc._build_9_layer_causal_chain(
            road_name="测试路", cabinets=[cab], poles=[], is_daytime_cut=False, causal_rows=fallback,
        )["nodes"][4]

    fallback = [{"rtu_code": "R", "road_switch_id": "S1", "downstream_lamps": 2}] * 2
    empty = outlet([], [])
    assert (empty["title"], empty["subtitle"]) == ("暂无出线开关记录", "请核对出线开关台账")
    assert outlet([], fallback)["subtitle"] == "1 组挂灯 / 接三相出线回路"
    two = outlet([{"relay_no": 1, "road_switch_id": sid} for sid in ("A", "B", None)], fallback)
    assert two["title"] == "共 2 组出线开关" and two["subtitle"].startswith("0 组挂灯")


@pytest.mark.parametrize(("changes", "status", "reason"), [
    ({}, "unlit", "controller_offline"),
    ({"active_hw_alarms": 1}, "unlit", "controller_offline"),
    ({"lit_arms": 0}, "unlit", "controller_offline"),
    ({"live_online_arms": 1}, "unlit", "old_record"),
    ({"live_online_arms": 1, "lit_arms": 0}, "unlit", "old_record"),
    ({"has_dark_alarm": True}, "unlit", "dark_alarm"),
    ({"upstream_energized": False, "has_dark_alarm": True}, "unlit", "upstream_deenergized"),
    ({"upstream_energized": False, "box_offline": True, "has_dark_alarm": True}, "unlit", "box_offline"),
    ({"in_patrol_window": True}, "unmonitored", "patrol_pending"),
    ({"in_patrol_window": True, "active_hw_alarms": 1}, "unlit", "hw_alarm"),
    ({"in_patrol_window": True, "has_dark_alarm": True}, "unlit", "dark_alarm"),
    ({"fresh_tonight": True}, "lit", "normal"),
    ({"fresh_tonight": True, "active_hw_alarms": 1}, "lit_alarm", "hw_alarm"),
    ({"fresh_tonight": True, "lit_arms": 0}, "unlit", "coplog_off"),
    ({"has_coplog": False, "lit_arms": 0}, "unmonitored", "no_controller"),
    ({"is_daytime_cut": True, "has_dark_alarm": True}, "unlit", "dark_alarm"),
    ({"is_daytime_cut": True, "active_hw_alarms": 1}, "unlit", "controller_offline"),
    ({"is_daytime_cut": True, "active_hw_alarms": 1, "lit_arms": 0}, "unlit", "controller_offline"),
    ({"is_daytime_cut": True, "has_daytime_fault": True}, "unlit", "controller_offline"),
    ({"is_daytime_cut": True, "has_daytime_fault": True, "live_online_arms": 1}, "unlit", "old_record"),
    ({"is_daytime_cut": True, "has_dark_alarm": True, "upstream_energized": False}, "unlit", "upstream_deenergized"),
    ({"is_daytime_cut": True, "has_dark_alarm": True, "upstream_energized": False, "box_offline": True}, "unlit", "box_offline"),
    ({"is_daytime_cut": True}, "daytime_off", "daytime_unmonitored"),
    ({"is_daytime_cut": True, "active_hw_alarms": 1, "live_online_arms": 1, "fresh_tonight": True}, "lit_alarm", "hw_alarm"),
    ({"is_daytime_cut": True, "active_hw_alarms": 1, "live_online_arms": 1,
      "daytime_sample": True, "daytime_live_sample": True}, "lit_alarm", "hw_alarm"),
])
def test_day_and_night_pole_evidence_matches_map_and_search(changes: dict[str, Any], status: str, reason: str) -> None:
    _assert_pole_evidence(changes, status, reason, "unmonitored" if status == "daytime_off" else status)


def _assert_pole_evidence(changes: dict[str, Any], status: str, reason: str, last_night: str) -> None:
    import sqlite3

    fields = dict(arm_count=1, has_coplog=True, lit_arms=1, live_online_arms=0, active_hw_alarms=0,
                  has_dark_alarm=False, has_daytime_fault=False, upstream_energized=True, box_offline=False,
                  is_daytime_cut=False, fresh_tonight=False, daytime_sample=False, daytime_live_sample=False,
                  in_patrol_window=False, partial_arm_dark=False) | changes
    expected = (status, status in ("lit", "lit_alarm"), status in ("unlit", "lit_alarm"), reason, last_night)
    assert classify_pole_state(**fields) == expected
    cte = build_pole_classified_cte_sql(scoped=True)
    assert cte in build_q2_2_poles_sql(road="测试路")
    assert cte in build_directory_sql([], "测试路")
    classification = cte[cte.index("pole_night_eval AS ("):]
    params = ", ".join(f":{k} AS {k}" for k in fields)
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute(f"""WITH pole_obs_base AS (
            SELECT {params}, FALSE AS has_watts, TRUE AS has_volts, FALSE AS uncertain_off,
                   FALSE AS night_offline_poll
        ), {classification} SELECT *, lit_arms AS last_lit_arms FROM pole_classified""", fields).fetchone())
    assert (row["pole_status"], row["sub_status"], row["last_night_status"]) == (status, reason, last_night)
    pole = _convert_pole_row(row, fallback_road="", is_daytime=fields["is_daytime_cut"])
    assert tuple(pole[k] for k in ("status", "is_lit", "is_fault", "sub_status", "last_night_status")) == expected
    assert pole["historical_reading"] == (
        fields["has_coplog"] and (fields["is_daytime_cut"] or not fields["fresh_tonight"])
    )


async def test_stale_night_poles_keep_history_and_skip_interruption_recovery() -> None:
    stamp = "2026-02-02 22:15:00"
    codes = ["光明大道267", "昌盛路001(无电）", "无电光明大道六G026"]
    calls = []
    rows = [
        dict(lamp_post_code=code, street_name="测试路", rtu_code="A", has_coplog=True,
             last_report_at=stamp, fresh_tonight=False, live_online_arms=0, last_lit_arms=int(i != 2),
             active_hw_alarms=int(i == 1), upstream_energized=True, pole_status="unlit",
             sub_status="controller_offline", last_energized_w=power,
             arms=[dict(alone_lamp_id=str(i), is_switch_on=int(i != 2), active_power_w=power, cop_date=stamp)])
        for i, (code, power) in enumerate(zip(codes, (33, 36, 0), strict=True))
    ]

    def answer(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        key = body["request_id"]
        calls.append(key)
        result = []
        if key == "canvas-topo-sun":
            result = [dict(is_daytime_cut=False)]
        elif key == "canvas-topo-streets":
            result = [dict(street_name="测试路", pole_count=3, live_fault_poles=3, live_unlit_poles=3)]
        elif key.startswith("canvas-topo-road-poles"):
            result = rows
        elif key == "search-assets":
            assert "p.sub_status = 'controller_offline' AND p.fresh_tonight" in body["sql"]
            result = [dict(poles=[dict(pole_code=code, status="unlit", sub_status="controller_offline",
                                       last_report_at=stamp, historical_reading=True, lng=111.6, lat=24.4)
                                  for code in codes if code in body["sql"]])]
        elif key == "search-alarms":
            result = [_alarm_data()]
        return httpx.Response(200, json={"ok": True, "rows": result})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(answer),
                                  clock=lambda: datetime(2027, 1, 1, 22, 10))
    topo = await svc.get_canvas_topology(road="测试路")
    assert len(topo["poles"]) == 3
    for pole in topo["poles"]:
        assert pole["is_fault"] and not pole["is_lit"]
        assert pole["arms"][0]["historical_at"] == stamp
        hit, = (await svc.get_canvas_global_search(query=pole["pole_code"]))["poles"]
        for key in ("pole_code", "status", "sub_status", "historical_reading", "last_report_at"):
            assert hit[key] == pole[key]
        assert hit["historical_reading"] and hit["sub_status"] == "controller_offline"
    assert "topology-night-interrupted" not in calls


def test_previous_reading_stops_being_pending_after_45_minutes() -> None:
    row = dict(has_coplog=True, arm_count=1, last_lit_arms=1, live_online_arms=0,
               last_report_at="2027-01-01 06:35:00", upstream_energized=True)
    for at, expected in (("17:57", "patrol_pending"), ("18:42", "patrol_pending"), ("18:42:01", "controller_offline")):
        pole = _convert_pole_row(row, fallback_road="", is_daytime=False, sunset_hhmm="17:57",
                                 now_dt=datetime.fromisoformat("2027-01-01 " + at))
        assert pole["sub_status"] == expected and pole["historical_reading"] and not pole["is_lit"]


def test_offline_box_is_not_an_outage_during_evening_patrol() -> None:
    def observe(at: str, **fields: Any) -> dict[str, Any]:
        row = dict(lamp_post_code="建设路245", arm_count=2, last_lit_arms=2, box_offline=True,
                   upstream_energized=False, last_telemetry_time="2026-12-28 07:00:08",
                   last_energized_w=110.94, last_energized_v=218.9)
        row.update(fields)
        return _convert_pole_row(row, is_daytime=False, fallback_road="建设路",
                                 now_dt=datetime.fromisoformat(at), sunset_hhmm="17:55")

    early = "2026-12-28 18:03"
    pending = observe(early)
    assert pending["status"] == "unmonitored" and pending["sub_status"] == "patrol_pending"
    assert pending["historical_reading"] and not pending["is_fault"] and not pending["is_lit"]
    assert observe(early, active_hw_alarms=1)["is_fault"]
    assert observe(early, has_dark_alarm=True)["is_fault"]
    assert observe(early, last_telemetry_time="2026-12-27 17:00")["sub_status"] == "box_offline"
    assert observe("2026-12-28 18:41")["sub_status"] == "box_offline"
    assert observe(early, last_telemetry_time=early, last_lit_arms=0)["sub_status"] == "coplog_off"
    assert observe(early, last_telemetry_time=early, last_lit_arms=1)["sub_status"] == "partial_arm_dark"
    for at in ("2026-12-28 23:05", "2026-12-29 00:10"):
        fresh = observe(at, last_telemetry_time="2026-12-28 23:00:49", last_lit_arms=1)
        assert fresh["status"] == "lit" and not fresh["historical_reading"]
        assert observe(at, last_telemetry_time="2026-12-28 23:00:49", active_hw_alarms=1)["status"] == "lit_alarm"


def test_sunrise_preserves_last_night_evidence_until_sunset() -> None:
    sql = build_q2_2_poles_sql(road="建设路")
    assert "stamp::time >= sunrise_t AND stamp::time < sunset_t" in sql
    assert "st.stamp::time < st.sunset_t" in sql and "sw.sunrise_ts + INTERVAL '60 minutes'" in sql
    for at, expected in (
        ("06:30", "normal"), ("07:00", "normal"), ("07:15:59", "normal"),
        ("07:16", "daytime_lit"), ("07:30", "daytime_lit"), ("08:47", "daytime_lit"),
        ("17:54:59", "daytime_lit"), ("17:55", "patrol_pending"),
    ):
        day = "07:16" <= at < "17:55"
        sample = "2026-12-28 23:29" if at < "07:00" else "2026-12-29 07:00"

        def observe(**overrides: Any) -> dict[str, Any]:
            p: dict[str, Any] = dict(lamp_post_code="建设路245", arm_count=2, last_lit_arms=2,
                                     last_telemetry_time=sample, box_offline=True, upstream_energized=False)
            return _convert_pole_row(p | overrides, fallback_road="建设路", is_daytime=day,
                                     now_dt=datetime.fromisoformat(f"2026-12-29 {at}"),
                                     sunrise_hhmm="07:16", sunset_hhmm="17:55")

        pole = observe()
        assert pole["sub_status"] == expected and not pole["is_fault"] and not pole["live_online"]
        assert pole["historical_reading"] == (day or at == "17:55")
        assert observe(active_hw_alarms=1)["is_fault"]
        assert observe(last_telemetry_time=None, last_lit_arms=0)["last_night_status"] == "unmonitored"
        if day:
            assert observe(last_lit_arms=0)["sub_status"] == "night_off"
            assert not observe(last_telemetry_time="2026-12-29 07:16", last_lit_arms=0)["is_fault"]
            assert observe(last_telemetry_time="2026-12-27 23:29")["sub_status"] != "daytime_lit"
            for reason in ("controller_offline", "invalid_reading", "off_with_power", "no_voltage", "night_off"):
                off = observe(last_lit_arms=0, fresh_tonight=True, pole_status="unlit", sub_status=reason)
                assert off["is_fault"] and off["sub_status"] == reason and off["historical_reading"]


@pytest.mark.parametrize(("sample", "lit", "reason"), [
    ("2026-12-29 07:16:00", 0, "daytime_off"),
    ("2026-12-29 07:16:00", 1, "daytime_lit"),
    ("2026-12-29 07:41:21", 1, "daytime_lit"),
    ("2026-12-29 08:16:00", 1, "daytime_lit"),
    ("2026-12-29 08:16:01", 1, "daytime_energized"),
    ("2026-12-29 16:30:00", 1, "daytime_energized"),
    ("2026-12-29 16:30:00", 0, "daytime_off"),
    ("2026-12-28 17:54:59", 1, "daytime_unmonitored"),
    ("2026-12-28 17:54:59", 0, "daytime_unmonitored"),
    (None, 0, "daytime_unmonitored"),
])
def test_daytime_patrol_evidence(sample: str | None, lit: int, reason: str) -> None:
    row = dict(last_telemetry_time=sample, has_coplog=bool(sample), last_lit_arms=lit, arm_count=1,
               upstream_energized=False, box_offline=True)
    now = datetime(2026, 12, 29, 16, 45)
    pole = _convert_pole_row(row, fallback_road="", is_daytime=True, now_dt=now,
                             sunrise_hhmm="07:16", sunset_hhmm="17:55")
    assert (pole["status"], pole["sub_status"], pole["is_fault"]) == ("daytime_off", reason, False)
    assert pole["last_night_status"] == ("unmonitored" if reason == "daytime_unmonitored" else "lit")
    assert pole["has_coplog"] == bool(sample)
    assert pole["historical_reading"] == (bool(sample) and reason in ("daytime_lit", "daytime_unmonitored"))


def test_sunrise_grace_keeps_recent_lit_sample_as_night_evidence() -> None:
    row = dict(lamp_post_code="光明大道264", last_telemetry_time="2027-01-01 07:34:00",
               arm_count=1, has_coplog=True, last_lit_arms=1)
    pole = _convert_pole_row(row, fallback_road="", is_daytime=True, now_dt=datetime(2027, 1, 1, 7, 38),
                             sunrise_hhmm="07:18")
    assert (pole["status"], pole["sub_status"], pole["last_night_status"]) == ("daytime_off", "daytime_lit", "lit")
    assert not pole["is_fault"]


def test_daytime_patrol_never_masks_hardware_or_daytime_faults() -> None:
    for at in ("07:41", "16:30"):
        for lit in (0, 1):
            row = dict(last_telemetry_time="2026-12-29 " + at, last_lit_arms=lit, active_hw_alarms=1,
                       has_daytime_fault=True, has_coplog=True)
            pole = _convert_pole_row(row, fallback_road="", is_daytime=True, now_dt=datetime(2026, 12, 29, 17))
            assert pole["is_fault"] and pole["status"] == ("lit_alarm" if lit else "unlit")
            assert pole["last_night_status"] == pole["status"]


def test_daytime_sql_classification_matches_topology_for_mixed_arm_reports() -> None:
    import sqlite3

    # Run the generated observation, arm counts and classification with times in seconds from sunrise.
    sql = build_pole_classified_cte_sql()
    observation = sql.split(") obs\n")[0].rsplit("CROSS JOIN LATERAL (", 1)[1]
    observation = observation.replace("INTERVAL '60 minutes'", "3600")
    counts = sql.split("AS live_online_arms,")[1].split("AS night_lit,")[0]
    counts = counts.replace("BOOL_OR", "MAX").replace("obs.", "lc.").replace("al.alone_lamp_id", "*")
    lit = sql.split("AS live_online_arms,")[2].split("AS lit_arms,")[0]
    classification = sql[sql.index("pole_night_eval AS ("):]
    query = f"""WITH sw AS (SELECT -50000 AS sunset_ts, 0 AS sunrise_ts, 36000 AS stamp, TRUE AS is_daytime_cut),
        observations AS ({observation}, lc.* FROM samples lc CROSS JOIN sw),
        pca AS (SELECT {counts} AS night_lit FROM observations lc),
        pole_obs_base AS (
            SELECT {lit} AS lit_arms, sw.is_daytime_cut, TRUE AS has_coplog,
                   pca.max_cop_date BETWEEN sw.sunrise_ts AND sw.stamp AS daytime_sample,
                   pca.daytime_live_sample, pca.night_samples > 0 AS fresh_tonight,
                   0 AS active_hw_alarms, FALSE AS has_dark_alarm, FALSE AS has_daytime_fault,
                   FALSE AS in_patrol_window, FALSE AS partial_arm_dark, FALSE AS upstream_energized,
                   TRUE AS box_offline, FALSE AS has_watts, TRUE AS has_volts, FALSE AS uncertain_off,
                   FALSE AS night_offline_poll, 0 AS live_online_arms
            FROM pca CROSS JOIN sw
        ), {classification} SELECT *, lit_arms AS last_lit_arms FROM pole_classified"""
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE samples (cop_date, is_switch_on)")
        for samples, expected in [
            ([(-50001, 0)], "daytime_unmonitored"),
            ([(-50001, 1), (0, 0)], "daytime_off"),
            ([(3600, 1), (0, 0)], "daytime_lit"),
            ([(-300, 0), (3601, 1)], "daytime_energized"),
            ([(3600, 1), (3601, 0)], "daytime_off"),
            ([(-300, 0)], "night_off"),
        ]:
            db.execute("DELETE FROM samples")
            db.executemany("INSERT INTO samples VALUES (?, ?)", samples)
            row = dict(db.execute(query).fetchone())
            pole = _convert_pole_row(row, fallback_road="", is_daytime=True)
            assert row["sub_status"] == pole["sub_status"] == expected
            assert row["pole_status"] == pole["status"]
            assert row["last_night_status"] == pole["last_night_status"]


@pytest.mark.parametrize("replay", [None, ReplayWindow(datetime(2026, 12, 28, 20), datetime(2026, 12, 28, 22))])
def test_offline_poll_requires_every_observed_arm_to_be_offline_without_readings(replay: ReplayWindow | None) -> None:
    import sqlite3

    sql = build_q2_2_poles_sql(road="测试路", replay=replay)
    assert "pca.night_offline_poll" in sql
    # Run the generated night aggregates and unlit branch on normalized samples in SQLite.
    aggregates = sql.split(" AS night_off,")[1].split("FROM sl.l_alonelamp al")[0]
    aggregates = aggregates.replace("BOOL_AND", "MIN").replace("BOOL_OR", "MAX").replace("obs.in_night", "lc.in_night")
    branch = sql.split("WHEN pob.fresh_tonight AND pob.lit_arms = 0 THEN")[1].split("END")[0]
    query = f"""SELECT {branch} END FROM (
        SELECT {aggregates}, FALSE AS is_daytime_cut FROM samples lc HAVING COUNT(*) FILTER (WHERE in_night) > 0
    ) pob"""
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE samples (is_online, sample_online, voltage, lamp_isp, active_power, in_night, is_switch_on)")

        def reason(*samples: tuple[Any, ...]) -> str | None:
            db.execute("DELETE FROM samples")
            db.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?, 0)", samples)
            row = db.execute(query).fetchone()
            return row[0] if row else None

        missing = (0, 0, None, None, None, True)
        assert reason(missing, missing, (1, 1, 220, 1, 150, False)) == "controller_offline"
        assert reason((0, 0, None, None, None, False)) is None
        assert reason((0, 0, 220, 1, 150, True)) == "off_with_power"
        assert reason((0, 0, 0, 0, 0, True)) == "no_voltage"
        assert reason((1, 1, None, None, None, True)) == "invalid_reading"
        assert reason(missing, (1, 1, None, None, None, True)) == "invalid_reading"
        assert reason(missing, (0, 0, None, 0, None, True)) == "invalid_reading"
        assert reason((1, 0, None, None, None, True)) == ("controller_offline" if replay else "invalid_reading")
        assert reason((0, 1, None, None, None, True)) == ("invalid_reading" if replay else "controller_offline")


def test_interrupted_history_uses_literal_night_bounds_and_only_later_misses() -> None:
    sql = build_night_interrupted_recovery_sql(
        ["a'1", "b"], datetime(2026, 12, 31, 18), datetime(2027, 1, 1, 7, 16),
    )
    assert "h.alone_lamp_id IN ('a''1', 'b')" in sql
    assert "h.cop_date >= TIMESTAMP '2026-12-31 18:00:00'" in sql
    assert "h.cop_date <= TIMESTAMP '2027-01-01 07:16:00'" in sql
    assert "h.voltage > 80 AND h.lamp_isp >= 0.05" in sql
    assert "COALESCE(h.is_online, 0) = 0 AND h.voltage = -1" in sql
    assert "cop_date > lit.valid_at" in sql and "cop_date DESC" in sql


@pytest.mark.parametrize("day", [True, False])
async def test_topology_recovers_interrupted_arms_without_hiding_alarms_or_other_streets(day: bool) -> None:
    start = "2026-12-31 17:58:00"
    end = "2027-01-01 07:16:00" if day else "2027-01-01 02:00:00"
    valid = "2026-12-31 21:00:00"
    first, last = "2027-01-01 00:00:00", "2027-01-01 01:00:00"
    road = "测试路"
    calls = []
    unavailable = False
    pole = dict(street_name=road, rtu_code="A", has_coplog=True, pole_status="unlit", fresh_tonight=True,
                sub_status="controller_offline", last_lit_arms=0, last_report_at=last)
    poles = [
        dict(pole, lamp_post_id=code, lamp_post_code=code, active_hw_alarms=int(code == "P3"),
             arms=[dict(alone_lamp_id=arm, rated_w=150, has_power=False) for arm in ids])
        for code, ids in [("P1", ["a", "b"]), ("P2", ["c"]), ("P3", ["d", "e"])]
    ]

    def answer(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        key = body["request_id"]
        rows = []
        if key == "canvas-topo-sun":
            rows = [dict(is_daytime_cut=day, starts=start, ends=end)]
        elif key == "canvas-topo-streets":
            rows = [dict(street_name=road, pole_count=3, live_fault_poles=3, live_unlit_poles=3)]
        elif key == "canvas-topo-cabs":
            rows = [dict(rtu_code="A", street_name=road, street_breakdown=[
                dict(road=road, poles=3, fault_poles=3, unlit=3), dict(road="邻路", poles=2, fault_poles=1, unlit=1),
            ])]
        elif key.startswith("canvas-topo-road-poles"):
            rows = poles
        elif key == "topology-night-interrupted":
            calls.append(body["sql"])
            if unavailable:
                return httpx.Response(503)
            rows = [dict(alone_lamp_id=arm, valid_at=valid, voltage_v=230, current_a=amps, active_w=watts,
                         power_factor=0.99, dimming=80, is_switch_on=1, missed_polls=4,
                         first_missed_at=first, last_missed_at=last)
                    for arm, amps, watts in [("a", 0.63, 143.4), ("b", 0.24, 54.1), ("d", 0.3, 65)]]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(answer),
                                  clock=lambda: datetime.fromisoformat(end))
    topo = await svc.get_canvas_topology(road=road)
    lit, offline, alarm = topo["poles"]
    assert lit["status"] == ("daytime_off" if day else "lit") and lit["is_lit"] != day
    assert not lit["is_fault"] and lit["last_night_status"] == "lit" and lit["historical_reading"]
    assert lit["sub_status"] == "night_interrupted" and lit["last_report_at"] == valid
    assert (lit["voltage"], lit["current_a"], lit["power_w"]) == (230, 0.87, 197.5)
    assert lit["patrol_interruption"] == dict(last_valid_at=valid, first_missed_at=first, last_missed_at=last, missed_polls=4)
    arm = lit["arms"][0]
    assert arm["restored"] and arm["switch_on"] and arm["energized"] and arm["has_power_reading"]
    assert arm["last_lit_at"] == arm["last_energized_at"] == valid and arm["missed_poll_at"] == last
    assert arm["power_factor"] == 0.99 and arm["dimming"] == 80 and arm["missed_polls"] == 4
    assert offline["sub_status"] == "controller_offline" and offline["is_fault"]
    assert alarm["status"] == "lit_alarm" and alarm["is_fault"] and not alarm["arms"][1]["restored"]
    cab = topo["cabinets"][0]
    assert cab["downstream_faults"] == cab["total_fault_poles"] == 3 and cab["road_fault_poles"] == 2
    assert cab["unlit_poles"] == 2 and cab["lit_alarm_poles"] == 1
    assert topo["streets"][0]["live_fault_poles"] == topo["causal_chain"]["fault_poles"] == 2
    assert "2 杆昨晚前半夜正常亮灯" in topo["causal_chain"]["verdict_detail"]
    await svc.get_canvas_topology(road=road)
    assert len(calls) == 1 and start in calls[0] and end in calls[0]
    svc.refresh_sources("topology")
    unavailable = True
    fallback = await svc.get_canvas_topology(road=road)
    assert fallback["poles"][0]["sub_status"] == "controller_offline" and len(calls) == 2
    await svc.get_canvas_topology(road=road, window_mode="last_night")
    for item in poles:
        item.update(sub_status="invalid_reading")
    await svc.get_canvas_topology(road=road)
    assert len(calls) == 2


def test_night_reading_evidence_is_not_a_confirmed_outage() -> None:
    sql = build_q2_2_poles_sql(road="光明大道")
    assert "NULLIF(COALESCE(h.active_power, lc.active_power), -1)" in sql
    causal = build_q2_3_causal_topology_sql(cabinet_codes=["0004"])
    assert causal.count("lc.is_switch_on = 0 AND lc.voltage = 0 AND lc.active_power = 0") == 2
    for reason in ("controller_offline", "invalid_reading", "off_with_power", "no_voltage", "coplog_off"):
        assert f"THEN '{reason}'" in sql
        pole = _convert_pole_row(
            {"pole_status": "unlit", "sub_status": reason, "fresh_tonight": True,
             "has_coplog": True, "last_lit_arms": 0, "arm_count": 1},
            fallback_road="光明大道", is_daytime=False,
        )
        assert pole["is_fault"] and pole["sub_status"] == reason and not pole["historical_reading"]

    chain = HezhouSmartLightService(_hezhou_config())._build_9_layer_causal_chain(
        road_name="测试路", cabinets=[], causal_rows=[], is_daytime_cut=False,
        poles=[dict(status="unlit", sub_status=reason, arms=[]) for reason in ("controller_offline", "invalid_reading")],
    )
    assert "1 杆单灯控制器离线（无有效电压电流读数）" in chain["verdict_detail"]
    assert "1 杆监测数据无效" in chain["verdict_detail"]
    assert "单灯控制器离线 1 杆" in chain["nodes"][-2]["subtitle"]
    assert chain["nodes"][-2]["status"] == "warn"


async def test_dimmed_power_and_confirmed_scheduled_off_are_not_arm_faults() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["request_id"] == "tool-poles-sun":
            return httpx.Response(200, json={"ok": True, "rows": [{"is_daytime_cut": False}]})
        rows = [
            {"lamp_post_code": code, "last_lit_arms": 1, "fresh_tonight": True, "has_coplog": True,
             "active_hw_alarms": alarms, "arms": [
                 {"rated_w": 100, "active_power_w": 28, "is_switch_on": 1, "dimming_value": dim},
                 {"is_switch_on": 0, "scheduled_off": planned},
             ]}
            for code, dim, planned, alarms in [
                ("节能", 30, True, 0), ("满亮偏低", 100, True, 0), ("非计划", 30, False, 0), ("硬件告警", 30, True, 1),
            ]
        ]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    service = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(answer),
                                      clock=lambda: datetime(2026, 12, 29, 23, 30))
    result = await service.query_poles(only_abnormal=True)
    assert [r["灯杆编号"] for r in result.records] == ["满亮偏低", "非计划", "硬件告警", "硬件告警"]


def test_chain_zero_current_and_lit_undercurrent_breakdown() -> None:
    service = HezhouSmartLightService(_hezhou_config())
    lamp = dict(status="lit_alarm", alarm_names=["欠流报警"], arms=[], cabinet_code="A")
    poles = [lamp] * 4 + [dict(lamp, sub_status="partial_arm_dark"), dict(lamp, alarm_names=[]),
                          dict(lamp, alarm_names=["欠流报警", "灯杆漏电"]), dict(lamp, status="unlit")]
    cab = dict(rtu_code="A", status="online", cop_date="2026-12-28 23:00:00", total_current_a=0, total_poles=8)

    def chain(*boxes: dict[str, Any]) -> dict[str, Any]:
        return service._build_9_layer_causal_chain(
            road_name="测试路", cabinets=list(boxes), poles=poles, causal_rows=[], is_daytime_cut=False,
        )

    result = chain(cab)
    assert result["undercurrent_only_poles"] == 4
    assert "4 杆仅报调光欠流且实际亮灯，其余 4 杆" in result["verdict_detail"]
    assert "箱体电流采样为 0A" in result["verdict_detail"] and "互感器" in result["verdict_detail"]
    for changes in (dict(total_current_a=None), dict(cop_date=""), dict(status="offline"), dict(total_current_a=1),
                    dict(total_poles=14), dict(street_breakdown=[dict(lit=1, lit_alarm=3, poles=8)])):
        assert "箱体电流采样为 0A" not in chain(cab | changes)["verdict_detail"]
    assert "箱体电流采样为 0A" not in chain(dict(cab, total_current_a=2), dict(cab, rtu_code="B"))["verdict_detail"]


def test_chain_counts_wired_equipment_not_inferred_outages_or_unbound_lamps() -> None:
    service = HezhouSmartLightService(_hezhou_config())
    rows = [
        {"relay_no": i // 3 + 1, "circuit_no": i + 1, "phase": "ABC"[i % 3], "has_lamps": i < 3}
        for i in range(9)
    ]
    cab = {"rtu_code": "07740026", "status": "alarm", "alarm_count": 1,
           "alarm_details": "回路欠电流(1-A-1|11.17/17.54,1-B-2|7.85/11.20,3-C-9|19.51/28.15);回路断路(1-A-1)"}
    wiring = cabinet_wiring(cab, rows)
    assert not wiring["time_based_rating"]
    chain = service._build_9_layer_causal_chain(
        road_name="建设路", cabinets=[dict(cab, wiring=wiring)], poles=[], is_daytime_cut=True,
        scoped_to_cabinet=True, scope_mode="cabinet",
        causal_rows=[
            {"rtu_code": "07740026", "diagnosis_verdict": "UNBOUND_LAMPS", "downstream_lamps": 44},
            {"rtu_code": "07740026", "diagnosis_verdict": "SUSPECTED_LOOP_OUTAGE", "rturoad_id": "1"},
        ],
    )
    relay, circuit = chain["nodes"][3], chain["nodes"][5]
    assert relay["title"] == "共 3 路支路" and relay["subtitle"] == "1 路挂灯" and relay["status"] == "ok"
    assert circuit["title"] == "共 9 条回路" and circuit["subtitle"] == "3 条挂灯 / 44 盏未绑回路"
    assert "3 条回路告警" in chain["verdict_title"]


def test_wiring_phase_loss_no_load_and_arm_reading_quality() -> None:
    sample = {"u_a": 225, "u_b": 222, "u_c": 219, "i_a": 12, "i_b": 8, "i_c": 10}
    assert phase_readings(sample, set())["imbalance_pct"] == 20
    assert phase_readings(sample, set())["status"] == "偏高"
    assert phase_readings(dict(sample, i_a=10, i_b=10), set())["status"] == "正常"
    assert phase_readings(dict(sample, u_c=0), set())["status"] == "C 相电压为零，电流待核"
    assert phase_readings(dict(sample, u_c=0, i_c=0), set("ABC"))["status"] == "疑似缺相"
    assert phase_readings(dict(sample, u_c=0, u_b=0, i_b=0, i_c=0), {"A"})["status"] == "单相供电"
    assert phase_readings(dict(sample, i_a=0, i_b=0, i_c=0), set())["status"] == "空载"
    assert phase_readings(dict(sample, i_c=None), set())["imbalance_pct"] is None
    relay = cabinet_wiring({"on_relay_ids": "1", "off_relay_ids": "1"}, [{"relay_no": 1}])["relays"][0]
    assert relay["state"] == "未知" and relay["current_a"] is None and not relay["circuits"]
    arm = arm_readings(rated=150, power=120, voltage=230, current=0.56, factor=0.93, last_at=None, alarms="")
    assert arm["power_deviation_pct"] == -20 and arm["energized"] is True
    arm = arm_readings(rated=0, power=None, voltage=None, current=None, factor=None, last_at=None, alarms="")
    assert arm["power_deviation_pct"] is None and arm["energized"] is None and not arm["has_power_reading"]


def test_load_phases_and_same_patrol_ratings() -> None:
    two = dict(u_a=241.5, u_b=0, u_c=228, i_a=8.9, i_b=0, i_c=7.37,
               road_power_types=" A,B,C", road_rating_isps=" 24.86,0,15.95", road_isps="8.8,0,7.3")
    assert phase_readings(two, set("ABC"))["status"] == "两相供电"
    assert phase_readings(dict(two, u_b=230), set("ABC"))["status"] == "两相负载"
    for case, expected in (
        (dict(two, i_a=0), "A 相进线为零，支路出线有电流"),
        (dict(two, i_a=0, i_c=0), "进线为零，支路出线有电流"),
    ):
        result = phase_readings(case, set("ABC"))
        assert result["status"] == expected and result["imbalance_pct"] is None
    assert phase_readings(dict(two, online_state="offline"), set("ABC"))["status"] == "非实时"
    switched = dict(two, u_b=230, i_c=0, road_isps="8.8,0,0", road_rating_isps="9,3,4",
                    road_realy_ids="1,2,2", on_relay_ids="1", off_relay_ids=" 2, 2 ", relay_patrol_fresh=True)
    assert phase_readings(switched, set("ABC"))["status"] == "单相负载"
    assert phase_readings(dict(switched, on_relay_ids="1,2"), set("ABC"))["status"] == "偏高"
    cab = dict(two, road_ids=" 1, 3, 9", relay_ids=" 1, 2", relay_isps=" 8.8, 7.3",
               on_relay_ids=" 1,1,1 ", off_relay_ids=" 2,2, 2", relay_patrol_fresh=True,
               time_based_rating=True, rating_periods=[
                   {"start_type": 2, "start": "15", "end_type": 1, "end": "00:00", "roads": json.dumps([
                       {"roadNumber": 9, "roadIps": 15.95}, {"roadNumber": 1, "roadIps": 24.86},
                       {"roadNumber": 3, "roadIps": 0},
                   ])},
                   {"start_type": 1, "start": "00:00", "end_type": 3, "end": "15", "roads": "invalid"},
               ])
    wiring = cabinet_wiring(cab, [{"relay_no": 2, "circuit_no": 9, "rated_a": 42, "current_a": 13}])
    assert wiring["status"] == "两相供电"
    assert [p["matched"] for p in wiring["rating_periods"]] == [True, False]
    assert wiring["rating_periods"][0]["label"] == "开灯后15分 至 00:00"
    relay, = wiring["relays"]
    assert relay["state"] == "分闸" and relay["current_a"] == 7.3
    assert relay["circuits"][0]["rated_a"] == 15.95 and relay["circuits"][0]["current_a"] == 7.3
    missing = cabinet_wiring(dict(cab, road_rating_isps="1,2"), [{"relay_no": 1, "circuit_no": 1, "rated_a": 42}])
    assert missing["relays"][0]["circuits"][0]["rated_a"] is None


def test_relay_position_requires_recent_unambiguous_patrol() -> None:
    cab: dict[str, Any] = {"on_relay_ids": " 1,1,1,3,10", "off_relay_ids": " 2,2,3"}
    assert relay_position(cab, "1") == "未知"
    cab["relay_patrol_fresh"] = False
    assert relay_position(cab, "2") == "未知"
    cab["relay_patrol_fresh"] = True
    assert [relay_position(cab, str(i)) for i in range(1, 5)] == ["合闸", "分闸", "未知", "未知"]
    assert "p.cop_date BETWEEN NOW() - INTERVAL '2 hours' AND NOW()" in Q2_1_ALL_CABINETS
    for raw in ("1", " 01 ", "支路1", "支路 1", "2", "支路2", "", None):
        assert relay_label(1, raw) == "支路1"
    assert relay_label(1, "支路1（人行道）") == "支路1（人行道）"


async def test_control_sim_separates_disabled_unknown_and_protected_contacts() -> None:
    base, _ = _make_sql_mock()

    async def handler(request: httpx.Request) -> httpx.Response:
        response = await base.handle_async_request(request)
        doc = response.json()
        if json.loads(request.content)["request_id"] == "canvas-sim-q32":
            first, second = doc["rows"]
            first.update(is_enabled=0)
            second.update(rtu_id="no-patrol", rtu_code="07740002", control_cabinet_code="0002")
        return httpx.Response(200, json=doc)

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(handler))
    data = await svc.get_canvas_control_sim(target="景观大道")
    disabled, stale = data["relays"]
    assert disabled["state"] == "台账停用"
    assert stale["state"] == "状态待回传" and stale["protected_24h"]


async def test_topology_dimming_backfill_bounds_each_query_to_one_day() -> None:
    calls: list[str] = []

    def sql(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content)["sql"])
        return httpx.Response(200, json={"ok": True, "rows": []})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(sql))
    arms = [dict(alone_lamp_id=f"lamp{i}", cop_date=f"2026-12-{day} 19:00:00")
            for i, day in enumerate(("06", "29", "29"))]
    await svc._backfill_dimming([{"arms": arms}])
    assert len(calls) == 2
    assert all(("2026-12-06" in q) != ("2026-12-29" in q) for q in calls)
    assert any("lamp1" in q and "lamp2" in q for q in calls)


async def test_topology_batches_wiring_and_keeps_patrol_readings_per_arm() -> None:
    transport, calls = _make_sql_mock()
    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=transport)
    topo = await svc.get_canvas_topology(road="桃源路")
    cabinet = next(c for c in topo["cabinets"] if c["rtu_code"] == "07740084")
    wiring = cabinet["wiring"]
    assert wiring["time_based_rating"] is True
    assert wiring["phases"][0]["power_factor"] == 0.96
    relay, = wiring["relays"]
    assert relay["protected_24h"] and not relay["alarm"] and relay["state"] == "分闸"
    assert relay["current_a"] == 4.69 and relay["leak_ma"] == 0.55
    circuit, = relay["circuits"]
    assert relay["alarm_labels"] == []
    assert circuit["alarm"] and circuit["alarm_labels"] == ["欠流（告警时 4.69A / 基准 7.71A）"]
    assert circuit["rated_a"] == 7.71 and circuit["pole_codes"] == ["桃源路001"] and circuit["pole_count"] == 1
    arm = topo["poles"][0]["arms"][0]
    assert arm["last_energized_at"] == "2026-12-25 23:40:00"
    assert arm["alarm_names"] == "进缆无电故障" and arm["energized"] is False
    assert sum(c["request_id"] == "canvas-topo-wiring" for c in calls) == 1
    assert len(calls) == 6


async def test_history_preserves_gaps_zeroes_and_separate_week_baselines() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sql = json.loads(request.content)["sql"]
        calls.append(sql)
        if "sl.r_his_coplog_phase" in sql:
            assert "rtu_id = '120'" in sql and "is_succeeded = 1" in sql
            assert "cop_date >= TIMESTAMP '2026-12-30 03:00:00'" in sql
            assert "cop_date < TIMESTAMP '2027-01-01 03:00:00'" in sql
            rows = [{"hour": "2027-01-01 02:00", "a": 10, "b": 0, "total": 18, "outgoing": 22, "feedback_mismatch": True, "leak_ma": 3.2, "over_limit": True}]
        else:
            assert "m.next_dt = n.dt" in sql and "m.closing = n.opening" in sql and "o.calc_mode = 2" in sql
            rows = [
                {"day": f"2026-12-{i + 18}", "end_hour": "2027-01-01 03:00", "rtu_id": "120",
                 "name": "一号箱", "rtu_code": "07740001", "cabinet_count": 1,
                 "kwh": kwh, "missing": int(kwh is None), "online_pct": None, "open_pct": 98 if i < 7 else 97}
                for i, kwh in enumerate([None, 10, 10, 10, 10, 10, 10, 0, None, 10, 10, 10, 10, 20])
            ]
        return httpx.Response(200, json={"ok": True, "rows": rows, "rowcount": len(rows)})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(handler))
    city = await svc.get_canvas_trends()
    assert len(calls) == 1 and len(city["days"]) == 14
    assert city["week_change"]["open_pct"] == -1 and city["week_change"]["online_pct"] is None
    box = await svc.get_canvas_trends(cabinet_code="0001")
    assert len(calls) == 3 and box["baseline_kwh"] == 8.33 and box["baseline_days"] == 6
    assert len(box["days"]) == 7 and box["days"][0]["kwh"] == 0 and box["days"][1]["kwh"] is None
    assert len(box["hours"]) == 48 and box["hours"][0]["a"] is None and box["hours"][-1]["b"] == 0
    assert "漏电超限" in box["notes"][0] and "支路出线有电流" in box["notes"][1]
    assert "不能仅凭此判断停电" in box["notes"][1]
    assert "骤降" in box["notes"][2] and "上升" in box["notes"][3]
    assert box["hours"][-1]["outgoing"] == 22 and box["hours"][-1]["feedback_mismatch"]


def test_offline_snapshot_exact_history_scope() -> None:
    for sql in (
        Q_STREETS_CATALOG, Q2_1_ALL_CABINETS, build_directory_sql([]), build_directory_sql([], "向阳路"),
        build_q2_2_poles_sql(road="向阳路"), build_q2_3_causal_topology_sql(cabinet_codes=["0085"]),
        build_q3_1_target_effects_sql(target_type="street", target="向阳路"),
    ):
        assert sql.count("FROM sl.l_his_coplog h") == 1 and "LEFT JOIN LATERAL" in sql
        assert "lc.is_online = 0" in sql and "lc.cop_date IS NOT NULL" in sql
        for col in ("voltage", "active_power", "is_switch_on"):
            assert f"COALESCE(lc.{col}, 0) = 0" in sql
        assert "h.cop_date = t.cop_date AND h.alone_lamp_id = ANY(t.lamps)" in sql
        assert "h.alone_lamp_id = lc.alone_lamp_id AND h.cop_date = lc.cop_date" in sql
        assert "HAVING COUNT(*) = 1 AND BOOL_OR(" in sql and "h.is_online" not in sql
        assert "LEFT JOIN lamp_readings lc" in sql
        for col in ("voltage", "lamp_isp", "active_power", "power_factor", "is_switch_on", "dimming_value"):
            assert f"COALESCE(h.{col}, lc.{col})" in sql
    assert "NULLIF(lc.voltage, 0)" not in build_q2_2_poles_sql(road="向阳路")


async def test_same_second_history_is_not_live_or_an_outage() -> None:
    sql, _ = _make_sql_mock()
    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=sql, clock=lambda: NOW_HEZHOU)
    topology = await svc.get_canvas_topology(road="平安西路")
    lit = next(p for p in topology["poles"] if p["pole_code"] == "平安西路002")
    assert lit["arms"][0]["restored"] and lit["arms"][0]["active_w"] == 89.2
    assert lit["arms"][0]["switch_on"] and not lit["live_online"]
    assert lit["last_night_status"] == "lit" and not lit["is_fault"]
    result = await svc.query_poles(road="平安西路")
    restored = next(r for r in result.records if r["灯杆编号"] == "平安西路002")
    assert restored["在线状态"] == "离线" and restored["开关状态"] == "开（同秒历史巡测）"
    assert restored["功率(W)"] == 89.2 and "末次巡测" in result.summary
    assert any(r["功率(W)"] == 0 and r["开关状态"] == "关" for r in result.records)


@pytest.mark.parametrize("day", [False, True])
async def test_search_recovers_only_offline_hits_with_lit_evidence(day: bool) -> None:
    calls: list[str] = []
    start = "2026-12-31 17:58:00"
    end = "2027-01-01 07:16:00" if day else "2027-01-01 02:00:00"
    pole = dict(road="测试路", status="unlit", sub_status="controller_offline", lng=111.6, lat=24.4,
                last_report_at="2027-01-01 01:00:00", alarm_count=0)
    hits = [dict(pole, pole_code="A", alone_lamp_ids=["a", "b"]),
            dict(pole, pole_code="B", alone_lamp_ids=["c"], alarm_count=1),
            dict(pole, pole_code="C", alone_lamp_ids=["d"]),
            dict(pole, pole_code="D", sub_status="no_voltage", alone_lamp_ids=["e"])]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key, sql = body["request_id"], body["sql"]
        calls.append(key)
        if key == "search-assets":
            assert "AS alone_lamp_ids" in sql and "AS last_report_at" in sql
            rows = [dict(poles=hits, is_daytime_cut=day, starts=start, ends=end)]
        elif key == "search-alarms":
            rows = [_alarm_data()]
        else:
            assert key == "topology-night-interrupted"
            assert start in sql and end in sql and "IN ('a', 'b', 'c', 'd')" in sql
            if calls.count(key) > 1:
                return httpx.Response(503)
            rows = [dict(alone_lamp_id=arm, valid_at="2026-12-31 21:20:00", voltage_v=230, current_a=1)
                    for arm in ("b", "c")]
        return httpx.Response(200, json={"ok": True, "rows": rows})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(handler))
    for _ in range(2):
        poles = (await svc.get_canvas_global_search(query="测试"))["poles"]
        assert [(p["status"], p["sub_status"]) for p in poles] == [
            ("daytime_off" if day else "lit", "night_interrupted"), ("lit_alarm", "night_interrupted"),
            ("unlit", "controller_offline"), ("unlit", "no_voltage"),
        ]
        assert all("alone_lamp_ids" not in p for p in poles)
    assert calls.count("topology-night-interrupted") == 1
    hits[0]["last_report_at"] = "2027-01-01 01:30:00"
    degraded = await svc.get_canvas_global_search(query="测试")
    assert calls.count("topology-night-interrupted") == 2
    assert degraded["poles"][0]["sub_status"] == "controller_offline"
    hits[:] = hits[-1:]
    calls.clear()
    await svc.get_canvas_global_search(query="测试")
    assert calls == ["search-assets"]


async def test_directory_shares_alarm_identity_and_scoped_pole_classification() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sql = body["sql"]
        calls.append(body["request_id"])
        result: dict[str, Any]
        if body["request_id"] == "search-alarms":
            assert "merged_active_lamp_alarms" in sql and "observations" in sql
            result = _alarm_data()
            result["cabinets"] = [dict(result["cabinets"][0], hitch_name="回路欠电流")]
            result["lamps"] = [{"alarm_id": "a", "hitch_name": "漏电", "lamp_post_code": "测试001"}]
        else:
            assert "pole_classified" in sql and "AS rtu_gcj_lng" in sql and "AS gcj_lat" in sql
            if body["request_id"] == "search-assets":
                assert "target_poles" in sql and "LIMIT 2" in sql
            if len(calls) == 4:
                assert "''" in sql and r"\%" in sql and r"\_" in sql
            result = {"cabinets": [
                {"cabinet_code": "0085", "rtu_code": "07740085", "roads": ["甲", "乙"], "downstream_faults": 2,
                 "u_a": 220, "u_b": 0, "u_c": 0, "road_power_types": " A,A"},
                {"online_state": "disabled", "alarm_count": 1}, {"online_state": "offline", "alarm_count": 2},
                {"alarm_count": 2}, {"online_state": "online"},
            ]}
        return httpx.Response(200, json={"ok": True, "rows": [result], "rowcount": 1})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(handler))
    matrix = await svc.get_canvas_cabinet_matrix()
    assert matrix["summary"] == {"total": 5, "disabled": 1, "offline": 1, "healthy": 1, "downstream_warn": 1, "alarm": 1}
    assert matrix["cabinets"][0]["road_count"] == 2 and matrix["cabinets"][0]["imbalance_status"] == "单相供电"
    first = await svc.get_canvas_global_search(query="欠流", limit=2)
    assert first["alarms"][0]["raw_count"] == 1 and first["alarms"][0]["event_id"].startswith("CAB-07740085-")
    await svc.get_canvas_global_search(query="a'%_", limit=2)
    lamp = await svc.get_canvas_global_search(query="漏电", limit=2)
    assert lamp["alarms"][0]["event_id"] == "LAMP-a" and calls.count("search-alarms") == 1


def test_daytime_controller_response_in_plans_and_simulation() -> None:
    import sqlite3

    plans = build_plans_overview_sql()
    simulation = build_q3_1_target_effects_sql(target_type="street", target="测试路")
    assert "lc.is_online = 1 AND lc.voltage > 100" in plans
    assert "BETWEEN stamp - INTERVAL '1 hour' AND stamp) AS samples" in plans
    # Execute the actual predicates, substituting an integer hour clock for PostgreSQL timestamps.
    with sqlite3.connect(":memory:") as db:
        for sql, alias, suffix, clock in (
            (plans, "a", " AS online,", "stamp"),
            (simulation, "al", " AS recent_online,", "(NOW() AT TIME ZONE 'Asia/Shanghai')"),
        ):
            predicate = sql[sql.index(f"(NULLIF({alias}.alone_lamp_control_id,'')"):].split(suffix)[0]
            assert f"BETWEEN {clock} - INTERVAL '48 hours'" in predicate
            predicate = predicate.replace(clock, "48").replace("INTERVAL '48 hours'", "48")
            query = f"""SELECT {predicate} FROM (SELECT ? AS alone_lamp_control_id) {alias}
                        CROSS JOIN (SELECT ? AS cop_date, ? AS is_online, ? AS voltage, ? AS active_power) lc"""
            for sample, expected in [
                (("A", 36, 0, 220, 0), True), (("B", 0, 0, 0, 80), True), (("C", 48, 1, 0, 0), True),
                (("D", -1, 1, 220, 80), False), (("E", 49, 1, 220, 80), False),
                (("", 36, 1, 220, 80), False), (("F", 35, 0, 0, 0), False),
            ]:
                assert bool(db.execute(query, sample).fetchone()[0]) is expected


@pytest.mark.asyncio
async def test_city_plan_night_order_scope_and_energy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        sql = json.loads(request.content)["sql"]
        assert "is_enable = 1 AND (end_date IS NULL OR end_date >= (NOW() AT TIME ZONE 'Asia/Shanghai')::date)" in sql
        assert "WHEN u.on_off_model = 3 THEN '关灯'" in sql and "strat_time_type" in sql
        assert "LIMIT 200" not in sql
        group = {"street_id": "a", "road": "甲", "side": "n", "number": "3", "effect": "辅道灯",
                 "effect_id": "aux", "poles": [1], "lamps": 1, "watts": 1000, "rated": True}
        step = {"plan_id": "p", "strat_time_type": 0, "start_adjust_min": 0, "on_off_model": 0, "power_model": 2,
                "dimming_pct": 50, "action_label": "调光 50%", "streets": ["a", "b"], "sides": ["n"],
                "effects": ["aux"], "numbers": None, "start_time": "22:00"}
        data = {
            "sunset": "18:00", "sunrise": "6:00", "effects": {"aux": "辅道灯"}, "sides": {"n": "北侧"},
            "expired": 1, "disabled": 2, "plans": [
                {"plan_id": "p", "name": "跨路", "expiring": True, "end_date": "2026-12-31"},
                {"plan_id": "q", "name": "单杆"},
            ],
            "as_of": "2026-12-29 00:30",
            "inventory": [group, dict(group, street_id="b", road="乙", poles=[2], samples=[["00:15", 50]]), dict(group, side="s", poles=[3]),
                          dict(group, street_id="c", road="丙", side="s", poles=[4]), dict(group, number="4", poles=[5], samples=[["00:05", 30]])],
            "steps": [dict(step, on_off_model=3, start_time="02:00", dimming_pct=100, action_label="全亮"),
                      step, dict(step, strat_time_type=1, start_adjust_min=15, dimming_pct=100),
                      dict(step, strat_time_type=2, on_off_model=3),
                      dict(step, plan_id="q", numbers=["3"], streets=["a", "c"], on_off_model=1)],
        }
        return httpx.Response(200, json={"ok": True, "rows": [data]})

    svc = HezhouSmartLightService(_hezhou_config(), sql_transport=httpx.MockTransport(handler))
    from nanobot.agent.tools.smartlight import SmartLightScheduleTool

    tool = SmartLightScheduleTool(svc, _hezhou_config())
    for view, key, expected, category in [
        ("expiring", "方案", "跨路", "plans_overview"), ("gaps", "道路", "丙", "plan_gaps"),
    ]:
        payload = await tool.execute(view=view)
        records = json.loads(payload)["records"]
        assert len(records) == 1 and records[0][key] == expected
        focus = canvas_focus_from_tool_call(tool.name, {"view": view}, payload)
        assert focus and focus[0] == "control" and focus[1]["category"] == category
    result = await svc.get_canvas_plans_overview()
    plan, single = result["plans"]
    assert result["covered_roads"] == 2 and result["covered_lamps"] == 3
    assert single["lamps"] == 1 and single["overlap_roads"] == ["甲"]
    assert plan["lamps"] == plan["poles"] == 3 and plan["roads"] == ["乙", "甲"]
    assert [s["time"] for s in plan["steps"]] == ["18:15", "22:00", "02:00", "06:00"]
    assert plan["steps"][2]["action"] == "关灯" and plan["steps"][2]["brightness"] == 0
    assert plan["monthly_kwh"] == 540 and plan["monthly_cny"] == 421.2
    assert plan["verification"] == {"same": 1, "different": 1, "uncertain": 1}
    assert single["monthly_kwh"] == 180
    assert single["unmatched_roads"] == ["丙"] and result["gaps"][0]["unmatched"]
    assert result["gaps"][0]["road"] == "丙" and result["potential_kwh"] == 0
    assert result["gaps"][0]["monthly_kwh"] is None  # No confirmed online controls and an unmatched plan.


def test_matrix_coordinates_use_only_complete_hezhou_gcj_pairs() -> None:
    from nanobot.smartlight.directory import cabinet_matrix

    rows = [{"gcj_lng": 111.54321239, "gcj_lat": 24.41}] * 125 + [
        {"gcj_lng": 111.51, "rtu_gcj_lat": 24.42},
        {"gcj_lng": 0, "gcj_lat": 0},
        {"gcj_lng": 121.5, "gcj_lat": 31.2},
        {"gcj_lng": float("nan"), "gcj_lat": 24.5},
        {"wgs84_lng": 111.52, "wgs84_lat": 24.41},
        {"gcj_lng": 111.53, "rtu_gcj_lng": 111.51, "rtu_gcj_lat": 24.42},
    ]
    matrix = cabinet_matrix(rows)
    assert matrix["summary"]["total"] == 131
    assert matrix["valid_coordinates"] == 126 and matrix["missing_coordinates"] == 5
    boxes = matrix["cabinets"]
    assert boxes[0]["lng"] == 111.543212
    assert boxes[-1]["lng"] == 111.51 and boxes[-1]["coord_valid"]
    assert all(not c["coord_valid"] and c["lng"] is None and c["lat"] is None for c in boxes[125:-1])


def test_health_scoring_bands_limits_and_unavailable_dimensions() -> None:
    from nanobot.smartlight.diagnosis_client import DIMENSIONS, health_summary

    cards = [{"category": k, "count": 0, "severity": "high"} for k in DIMENSIONS]
    assert health_summary(cards)["score"] == 100
    for row, n in zip(cards, [1, 10, 50, 200], strict=True):
        row["count"] = n
    summary = health_summary(cards)
    assert [d["score"] for d in summary["dimensions"]] == [94, 88, 82, 76]
    assert summary["score"] == 85 and summary["grade"] == "良好"
    assert health_summary(cards * 20)["score"] == 0
    assert health_summary(cards[1:])["score"] is None


def test_schedule_per_lamp_weighted_time_and_conflict() -> None:
    from nanobot.smartlight.plans import schedule_baseline

    one = {"clock": "22:00", "on_off_model": 0, "power_model": 2, "dimming_pct": 80,
           "matched_lamps": [[1, "主道灯", 1000], [2, "辅道灯", 1000]]}
    two = dict(one, clock="02:30", on_off_model=3, matched_lamps=[[2, "辅道灯", 1000]])
    dawn = dict(two, clock="06:30", matched_lamps=one["matched_lamps"])
    assert schedule_baseline([one, one, two, dawn], "06:30", True, True) == pytest.approx((0.2, 0.6))
    assert schedule_baseline([one, two], "06:30", False, True) == pytest.approx((0, 0.6))
    assert schedule_baseline([one, dict(one, dimming_pct=30)], "06:30", True, True) is None
    assert schedule_baseline([two], "06:30", True, False) is None

@pytest.mark.asyncio
async def test_canvas_demo_control_never_substitutes_missing_arms(tmp_path: Path) -> None:
    from nanobot.smartlight.sandbox import DemoSmartLightService

    svc = DemoSmartLightService(data_dir=tmp_path)
    empty = await svc.get_canvas_control_sim(target_type="pole", target="不存在")
    assert empty["selected_target"]["poles"] == 0 and empty["simulation"]["monthly_saved_kwh"] is None
    with pytest.raises(SmartLightError, match="没有所选灯臂"):
        await svc.act_canvas_control(step="prepare", target="滨河路", main_enabled=False)
    box = await svc.get_canvas_control_sim(target_type="cabinet", target="CAB-02")
    assert box["selected_target"]["poles"] == 18
    assert sum(relay["target_lamps"] for relay in box["relays"]) == 36
    item = await svc.act_canvas_control(step="prepare", target_type="cabinet", target="CAB-02", aux_dimming=30)
    assert item["proposal"]["target_count"] == 36 and "辅道30%" in item["proposal"]["summary"]
    result = await svc.act_canvas_control(step="confirm", operation_id=item["proposal"]["operation_id"])
    assert result["rehearsal"] and result["result"]["affected"] == 36


def test_night_audit_reconciles_active_cabinets_and_sample_quality() -> None:
    from nanobot.smartlight.hezhou_service import (
        _detail_columns,
        _format_energy_anomaly_row,
        _health_checks,
    )

    cases = [
        _format_energy_anomaly_row({"rtu_code": str(i), "energy_anomaly_type": state,
                                    "has_target_reading": state in {"ZERO_METER_READING", "LOW_BASELINE"},
                                    "nonzero_prior_days": 3, "delta_pct": 248})
        for i, state in enumerate(("DISABLED", "INVALID_METER_READING", "ZERO_METER_READING",
                                   "LOW_BASELINE", "MISSING_METER_UPLOAD"))
    ]
    assert not any(r["comparable"] for r in cases)
    assert cases[2]["has_reading"] and cases[2]["latest_kwh"] == 0
    assert cases[3]["nonzero_prior_days"] == 3
    cabinets = [{"rtu_code": "0", "online_state": "disabled"}, {"rtu_code": "1", "online_state": "online"}]
    pages = {"no_energy": ([{"RTU编号": code} for code in ("0", "1", "unknown")], 3)}
    cards, _ = _health_checks(cases, cabinets, pages)
    counts = {c["node"]: c["count"] for c in cards}
    assert counts["no_energy"] == counts["missing_upload"] == 1 and counts["rtu_energy"] == 0
    assert pages["no_energy"][0][0]["RTU编号"] == "1"
    assert _detail_columns([{"甲": 0, "乙": None}, {"丙": "测试", "乙": ""}]) == ["甲", "丙"]


def test_health_records_convert_utc_and_keep_local_readings() -> None:
    from nanobot.smartlight.diagnosis_client import _display_row

    raw = {"回路ID": "rrd1", "电源类型": "B", "灯杆ID": "lp1", "灯杆编号": "建设路023",
           "巡测时间": "2026-12-28T20:42:49.000+0000", "设备时间": "2026-12-29 04:00:00"}
    assert _display_row(raw) == {"相别": "B相", "灯杆编号": "建设路023", "巡测时间": "2026-12-29 04:42:49",
                                 "设备时间": "2026-12-29 04:00:00"}


def test_canvas_focus_handles_scoped_queries_without_picking_the_first_row() -> None:
    def focus(name: str, **args: Any) -> dict[str, Any]:
        result = canvas_focus_from_tool_call("smartlight_" + name, args, '{"records":[{"杆号":"旧路001","箱号":"0001"}]}')
        assert result is not None
        return result[1]

    assert focus("query_poles", road="建设路") == {"road": "建设路", "category": "poles", "summary": ""}
    assert focus("query_poles", street_name="新路", rtu_code="0085", only_abnormal=True) == {
        "road": "新路", "cabinet_code": "0085", "scope_mode": "road", "category": "fault_poles", "summary": "",
    }
    assert focus("diagnose_dark_area", road="新路", cabinet_code="0085")["scope_mode"] == "road"
    assert focus("diagnose_dark_area", cabinet_code="0085")["scope_mode"] == "cabinet"
    assert focus("query_poles", lamp_post_code="建设路009")["pole_code"] == "建设路009"
    assert focus("rtu_status")["category"] == "city_map"
    for code in ("01234567", "98765432", "0012", "CAB-12", "RTU-12"):
        assert focus("rtu_status", device=code)["cabinet_code"] == code
    for code in ("1234567", "123456789", "东路12345678"):
        assert focus("query_poles", device=code)["pole_code"] == code
    assert focus("query_poles", pole_codes=["A", "B"])["category"] == "city_map"
    assert focus("data_health", node="x")["health_node"] == "x"
    assert focus("alarm_list", source="rtu", alarm_type="缺相", event_id="C") == {
        "summary": "", "category": "cabinet", "alarm_type": "缺相", "event_id": "C",
    }
    assert focus("work_orders", action="list", query="0085", status="pending")["target"] == "0085"
    assert focus("work_orders", action="add_note")["category"] == "shift_notes"
    assert focus("schedule", view="gaps")["category"] == "plan_gaps"
    for failure in ('{"ok":false}', '{"error":"invalid"}', 'timeout'):
        assert canvas_focus_from_tool_call("smartlight_query_poles", {}, failure) is None


def test_inactive_or_unmetered_cabinet_does_not_infer_lamp_failure() -> None:
    service = HezhouSmartLightService(_hezhou_config())
    for state in ("disabled", "online"):
        chain = service._build_9_layer_causal_chain(
            road_name="", cabinets=[{"rtu_code": "07740091", "name": "测试", "status": state}],
            poles=[], is_daytime_cut=False, causal_rows=[],
        )
        if state == "disabled":
            assert chain["verdict_level"] == "disabled" and "停用" in chain["verdict_title"]
            assert not any(n["status"] == "fault" for n in chain["nodes"])
        else:
            assert "未挂载" in chain["verdict_detail"]


async def test_shared_query_budget_for_simultaneous_dashboard_refreshes() -> None:
    active = peak = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(200, json={"ok": True, "rows": [{"n": 1}]})

    client = HezhouSqlClient(query_url="https://local.invalid", transport=httpx.MockTransport(handle))
    results = await asyncio.gather(*(client.query("SELECT 1 AS n") for _ in range(16)))
    assert 1 < peak <= 5 and results == [[{"n": 1}]] * 16


def test_archive_timestamp_is_not_a_patrol_report() -> None:
    pole = _convert_pole_row(
        {"has_coplog": False, "last_telemetry_time": "2025-08-13 21:38:31", "lamp_post_code": "光明大道001"},
        fallback_road="光明大道", is_daytime=False,
    )
    assert not pole["last_report_at"] and not pole["is_fault"]
    sql = build_q2_2_poles_sql()
    assert "MAX(lc.cop_date)::text AS last_telemetry_time" in sql
    assert "'cop_date', lc.cop_date::text" in sql


@pytest.mark.asyncio
async def test_maintenance_opt_in_reversible_and_dawn_evidence(tmp_path: Path) -> None:
    from nanobot.smartlight.alarm_triage import OFFLINE_RULE

    offline = dict(alarm_id="old", bucket="chronic", hitch_name="不在线", hitch_dic_id="htch028",
                   lamp_post_code="甲路001", rtu_code="01", alone_lamp_id="head", dark_arm=False,
                   is_online=0, occur_time="2026-12-22 08:00:00", sample_at="2026-12-22 08:00:00")
    cut = dict(alarm_id="cut", hitch_name="进缆无电故障", hitch_dic_id="htch074", alarm_sunrise="7:16",
               planned_off="07:08", last_seen_time="2026-12-29 06:43:00", occur_time="2026-11-17 05:18:14",
               lamp_post_code="乙路001", rtu_code="02", alone_lamp_id="dawn", dark_arm=False)
    samples = [dict(alone_lamp_id="dawn", cop_date="2026-12-29 06:40:00", is_switch_on=1, voltage=233.4, active_power=32.21)]
    data = dict(snapshot_at="2026-12-29 08:00:00", night_start="2026-12-28 17:55:00", night_end="2026-12-29 07:16:00",
                lamps=[offline, cut, dict(offline, alarm_id="unsafe", lamp_post_code="甲路002"),
                       dict(offline, alarm_id="recent", lamp_post_code="甲路003", sample_at="2026-12-22 08:00:01"),
                       dict(offline, alarm_id="leak", lamp_post_code="甲路002", bucket="active",
                            hitch_name="灯杆漏电", hitch_dic_id="htch050")],
                cabinets=[], recovered=[], recovered_cabinets=[], observations=[], underload=[])

    def sql(req: httpx.Request) -> httpx.Response:
        params = json.loads(req.content)
        if params["request_id"] == "alarm-cut":
            assert "TIMESTAMP '" in params["sql"] and "NOW()" not in params["sql"]
            return httpx.Response(200, json={"ok": True, "rows": [{"samples": samples}]})
        return httpx.Response(200, json={"ok": True, "rows": [data]})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql))
    initial = await svc.calibrate_canvas_alarms(action="calibrate", rule_key="all")
    assert not initial["funnel"]["maintenance_enabled"]
    assert initial["funnel"]["maintenance_eligible"] == 1
    assert initial["funnel"]["actionable_events"] == 4
    dawn = next(c for c in initial["clusters"] if c.get("rule_key") == "contactor_timing")
    assert "06:40:00" in dawn["evidence"] and "233.4V / 32.21W" in dawn["evidence"]
    moved = await svc.calibrate_canvas_alarms(action="calibrate", rule_key=OFFLINE_RULE)
    assert moved["funnel"]["maintenance_count"] == 1 and moved["funnel"]["actionable_events"] == 3
    restored = await svc.calibrate_canvas_alarms(action="restore", rule_key="all", noise_only=True)
    assert restored["funnel"]["maintenance_enabled"] and restored["funnel"]["actionable_events"] == 3
    moved = await svc.calibrate_canvas_alarms(action="calibrate", rule_key="all")
    sheet = await svc.export_canvas_xlsx(kind="repair_sheet", snapshot_id=moved["snapshot_id"])
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(sheet["base64"])))
    assert "灯杆漏电" in str(list(wb.worksheets[0].values))
    assert "甲路001" in str(list(wb["长期离线单独跟进"].values))
    assert (await svc.calibrate_canvas_alarms(action="restore", rule_key=OFFLINE_RULE))["funnel"] == initial["funnel"]
    cut["last_seen_time"] = "2026-12-29 06:42:59"
    assert (await svc.get_canvas_alarms())["funnel"]["plan_total"] == 0
    cut["last_seen_time"] = "2026-12-29 06:43:00"
    samples[0]["active_power"] = 0
    assert (await svc.get_canvas_alarms())["funnel"]["plan_total"] == 0
    samples[0]["active_power"] = 32
    data.update(snapshot_at="2026-12-29 21:00:00", night_start="2026-12-29 17:55:00", night_end="2026-12-29 21:00:00")
    cut.update(voltage=220, active_power=32, sample_at="2026-12-29 20:50:00", is_switch_on=1, origin_tbl="report")
    samples.append(dict(samples[0], cop_date="2026-12-29 20:30:00", active_power=0))
    assert (await svc.get_canvas_alarms())["funnel"]["plan_total"] == 0


async def test_governance_checks_reuse_health_until_configuration_changes(tmp_path: Path) -> None:
    from nanobot.smartlight.governance_center import GovernanceAction

    sql, calls = _make_sql_mock()
    diag, probes = _make_diag_mock()
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=sql, diagnosis_transport=diag)
    first, summary = await svc._governance_checks()
    cold = len(calls), len(probes)
    second, repeated = await svc._governance_checks()
    assert first["snapshot_id"] == second["snapshot_id"] and summary == repeated
    assert cold == (len(calls), len(probes))
    assert (await svc.act_canvas_governance(GovernanceAction(action="apply_all_recommended", domain="alarms")))["changed"]
    updated, _ = await svc._governance_checks()
    assert updated["snapshot_id"] != first["snapshot_id"] and len(probes) > cold[1]
    assert all(rule["calibrated"] for rule in updated["plan_rules"])
    svc.ledger.close()


async def test_governance_candidate_cache_lifetimes_and_write_refresh(tmp_path: Path) -> None:
    from time import monotonic

    from nanobot.smartlight.governance_center import GovernanceAction

    calls: list[str] = []

    def sql(request: httpx.Request) -> httpx.Response:
        key = json.loads(request.content)["request_id"]
        calls.append(key)
        if key == "power-clock":
            row = dict(starts="2026-12-29 18:00:00", ends="2026-12-29 21:00:00")
        elif key == "lamp-power":
            row = {"items": [dict(alone_lamp_id="lamp", pole_code="P001", effect="主道灯", catalog_w=120,
                                  samples=[[f"2026-12-29 20:{m}:00", 230, 180, 0.9, 50, 1] for m in ("30", "15", "00")])]}
        else:
            assert key == "circuit-governance"
            row = dict(rtu_code="box", heads=[], lines=[])
        return httpx.Response(200, json={"ok": True, "rows": [row]})

    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql))
    power = await svc._power_candidates()
    lines = await svc._circuit_rows()
    svc._power_cache = (monotonic() - 175, power)
    svc._line_cache = (monotonic() - 115, lines)
    assert await svc._power_candidates() == power and await svc._circuit_rows() == lines
    assert calls == ["power-clock", "lamp-power", "circuit-governance"]
    svc._power_cache = (monotonic() - 181, power)
    svc._line_cache = (monotonic() - 121, lines)
    await svc._power_candidates()
    await svc._circuit_rows()
    assert calls.count("lamp-power") == calls.count("circuit-governance") == 2
    assert (await svc.act_canvas_governance(GovernanceAction(action="apply_all_recommended", domain="power")))["changed"]
    assert calls.count("lamp-power") == 3
    await svc._circuit_rows()
    assert calls.count("circuit-governance") == 3
    svc.ledger.close()


def test_power_requires_stable_electrical_samples_and_unambiguous_standard() -> None:
    from nanobot.smartlight.lamp_power import power_sql, recommend

    stamps = [f"2026-12-29 20:{m}:00" for m in ("30", "15", "00")]
    row: dict[str, Any] = dict(alone_lamp_id="a", pole_code="高杆三G001", effect="主道灯", catalog_w=120,
                               samples=[[t, 230, 180, 0.9, 50, 1] for t in stamps])
    assert (recommend(row) or {})["calibrated_w"] == 360
    for index, bad in [(0, stamps[-1]), (1, 194), (1, 256), (2, 0), (2, 201), (3, 0.84), (4, None), (4, 49), (5, 0)]:
        invalid = [s.copy() for s in row["samples"]]
        invalid[0][index] = bad
        assert recommend(dict(row, samples=invalid)) is None
    assert recommend(dict(row, catalog_w=300)) is None
    assert recommend(dict(row, samples=row["samples"][:2])) is None
    query = power_sql(datetime(2026, 12, 29, 18), datetime(2026, 12, 30, 2))
    assert "TIMESTAMP '2026-12-29 18:00:00'" in query and "htch050" in query
    samples = query.split("samples AS MATERIALIZED (")[1].split("), evidence AS")[0]
    assert "h.alone_lamp_id IN (SELECT alone_lamp_id FROM sl.l_alonelamp)" in samples
    assert "FROM heads" not in samples


def test_cross_street_road_scope_aligns_causal_chain_equipment_and_pole_lamps() -> None:
    svc = HezhouSmartLightService(_hezhou_config())
    baoquan_poles = [f"宝泉巷00{i}" for i in range(1, 6)]
    wanbao_c1 = [f"万宝街{i:03d}" for i in range(1, 24)]
    wanbao_c3 = ["万宝街三G006", "万宝街三G007"]
    rows = [
        dict(
            relay_no=1, circuit_no=1, phase="A", road_switch_id="sw-0079-1", lamp_count=28, rated_a=13.59,
            current_a=0.0, has_lamps=True, pole_codes=baoquan_poles + wanbao_c1,
            lamp_poles=[
                f'{p}:L-{p}'
                for p in baoquan_poles + wanbao_c1
            ],
        ),
        dict(
            relay_no=1, circuit_no=2, phase="A", road_switch_id="sw-0079-1", lamp_count=0, rated_a=1.6,
            current_a=0.0, peak_a=1.83, has_lamps=False, pole_codes=[], lamp_poles=[],
        ),
        dict(
            relay_no=1, circuit_no=3, phase="A", road_switch_id="sw-0079-1", lamp_count=2, rated_a=0.0,
            current_a=0.0, has_lamps=True, pole_codes=wanbao_c3,
            lamp_poles=[
                f'{p}:L-{p}'
                for p in wanbao_c3
            ],
        ),
    ]
    wiring = cabinet_wiring({"u_a": 226.5, "u_b": 0.0, "u_c": 0.0}, rows)
    assert wiring["relays"][0]["circuits"][0]["pole_lamps"]["宝泉巷001"] == 1
    cab = dict(
        cabinet_code="0079", rtu_code="07740079", name="万宝街", status="online", is_cross_street=True,
        street_breakdown=[
            dict(road="万宝街", poles=25),
            dict(road="宝泉巷", poles=5),
        ],
        wiring=wiring,
    )
    road_poles = [
        {"pole_code": p, "status": "lit", "is_lit": True, "arms": [{"effect": "主道灯"}]}
        for p in baoquan_poles
    ]
    road_chain = svc._build_9_layer_causal_chain(
        road_name="宝泉巷",
        cabinets=[cab],
        poles=road_poles,
        is_daytime_cut=True,
        scope_mode="road",
        causal_rows=[],
    )
    assert road_chain["nodes"][3]["subtitle"] == "本路 1 路挂灯"
    assert road_chain["nodes"][4]["subtitle"] == "本路 1 组挂灯 / 接三相出线回路"
    assert road_chain["nodes"][5]["subtitle"] == "本路 1 条挂灯（全箱 2 条）"
    assert road_chain["nodes"][6]["title"] == "下游灯杆 5 杆"

    all_poles = road_poles + [
        {"pole_code": p, "status": "lit", "is_lit": True, "arms": [{"effect": "主道灯"}]}
        for p in wanbao_c1 + wanbao_c3
    ]
    cab_chain = svc._build_9_layer_causal_chain(
        road_name="宝泉巷",
        cabinets=[cab],
        poles=all_poles,
        is_daytime_cut=True,
        scoped_to_cabinet=True,
        scope_mode="cabinet",
        causal_rows=[],
    )
    assert cab_chain["nodes"][5]["subtitle"] == "2 条挂灯"
    assert cab_chain["nodes"][6]["title"] == "下游灯杆 30 杆"


async def test_dynamic_undercurrent_thresholds_and_historical_clear_snapshot(tmp_path: Path) -> None:
    """Verify dynamic dictionary undercurrent thresholds and 潇贺大道611 auto-clear explanation."""
    from nanobot.smartlight.electrical import parse_undercurrent_params, undercurrent_threshold
    from nanobot.smartlight.pole_patrol import assemble_patrol, patrol_report

    live_params = parse_undercurrent_params([
        {"param_code": "htch003-ledHid-1-lampPower", "param_value": "100"},
        {"param_code": "htch003-ledHid-1-current", "param_value": "0.15"},
        {"param_code": "htch003-ledHid-2-lampPower", "param_value": "100"},
        {"param_code": "htch003-ledHid-2-current", "param_value": "0.2"},
        {"param_code": "htch003-other-current", "param_value": "0.2"},
        {"param_code": "htch003-cosmoPolis-current", "param_value": "0.05"},
        {"param_code": "htch003-sodium-1-lampPower", "param_value": "250"},
        {"param_code": "htch003-sodium-1-current", "param_value": "0.2"},
        {"param_code": "htch003-sodium-2-minLampPower", "param_value": "300"},
        {"param_code": "htch003-sodium-2-maxLampPower", "param_value": "250"},
        {"param_code": "htch003-sodium-2-current", "param_value": "0.4"},
        {"param_code": "htch003-sodium-3-lampPower", "param_value": "300"},
        {"param_code": "htch003-sodium-3-current", "param_value": "0.6"},
    ])
    assert undercurrent_threshold("LED灯", 90, live_params) == 0.15
    assert undercurrent_threshold("LED灯", 220, live_params) == 0.2
    assert undercurrent_threshold("节能灯", 30, live_params) == 0.2
    assert undercurrent_threshold("白钠灯", 90, live_params) == 0.05
    assert undercurrent_threshold("钠灯", 250, live_params) == 0.2
    assert undercurrent_threshold("钠灯", 280, live_params) == 0.4
    assert undercurrent_threshold("钠灯", 400, live_params) == 0.6

    # Verify dictionary updates take effect dynamically without hardcoded constants
    tuned_params = parse_undercurrent_params({'htch003-ledHid-1-lampPower': '120', 'htch003-ledHid-1-current': '0.08', 'htch003-ledHid-2-current': '0.25'})
    assert undercurrent_threshold("LED灯", 110, tuned_params) == 0.08
    assert undercurrent_threshold("LED灯", 150, tuned_params) == 0.25

    # Exact 潇贺大道611 scenario: 辅道灯 90W triggers at 30% dimming (0.14A <= 0.15A)
    # and auto-clears at 04:00:07 when dimming returns to 50% (0.16A > 0.15A).
    arms = [
        {"alone_lamp_id": "main", "lamp_effect_name": "主道灯", "lamp_type_name": "LED灯", "rated_w": 220},
        {"alone_lamp_id": "aux", "lamp_effect_name": "辅道灯", "lamp_type_name": "LED灯", "rated_w": 90},
    ]
    samples = [
        {"alone_lamp_id": "aux", "cop_date": "2026-12-29 22:00:07", "switch_on": True,
         "voltage_v": 235.1, "current_a": 0.20, "active_w": 44.4, "dimming": 50},
        {"alone_lamp_id": "aux", "cop_date": "2026-12-30 00:10:35", "switch_on": True,
         "voltage_v": 236.2, "current_a": 0.14, "active_w": 26.79, "dimming": 30},
        {"alone_lamp_id": "aux", "cop_date": "2026-12-30 03:52:51", "switch_on": True,
         "voltage_v": 237.3, "current_a": 0.14, "active_w": 26.91, "dimming": 30},
        {"alone_lamp_id": "aux", "cop_date": "2026-12-30 04:00:07", "switch_on": True,
         "voltage_v": 237.2, "current_a": 0.16, "active_w": 32.64, "dimming": 50},
    ]
    past_alarm = dict(
        alarm_id="07d6360a", alone_lamp_id="aux", hitch_name="欠流报警", lamp_effect_name="辅道灯",
        occur_time="2026-12-30 00:10:35", last_seen_time="2026-12-30 03:52:51",
        cleared_time="2026-12-30 04:00:07",
        conduct_elecparam=json.dumps({'voltage': 237.2, 'dimmingValue': 50, 'lampIsp': 0.16, 'activePower': 32.64, 'isSwitchOn': 100}),
        historical=True,
    )
    patrol = assemble_patrol(
        {"pole_code": "潇贺大道611"}, arms, [past_alarm], samples,
        datetime(2026, 12, 29, 12, 0), datetime(2026, 12, 30, 12, 0),
        undercurrent_params=live_params,
    )
    assert "0.5A" not in patrol["verdict_text"]
    assert len(patrol["past_alarms"]) == 1
    ev = patrol["past_alarms"][0]
    assert ev["cleared_at"] == "2026-12-30 04:00:07"
    assert "0.16A" in ev["clear_snapshot"] and "调光 50%" in ev["clear_snapshot"]
    assert ev["threshold_a"] == 0.15
    assert "额定 90W" in ev["reason"] and "触发现行欠流阈值 0.15A" in ev["reason"]
    assert "04:00 调光至 50% 后电流回升至 0.16A（高于阈值 0.15A），已自动消警" in ev["reason"]
    rep = patrol_report(patrol)
    assert rep["records"][0]["解除时间"] == "2026-12-30 04:00:07"

    # End-to-end service alarm triage also exposes dynamic threshold_note without 0.5A
    data = dict(
        snapshot_at="2026-12-30 08:00:00", undercurrent_params=tuned_params, observations=[], underload=[],
        cabinets=[], recovered=[], recovered_cabinets=[],
        lamps=[
            dict(
                alarm_id="u1", hitch_name="欠流报警", hitch_dic_id="htch003", rtu_code="07740075",
                lamp_post_code="潇贺大道611", lamp_effect_name="辅道灯", lamp_type_name="LED灯", rated_w=90,
                voltage=236.2, active_power=26.79, lamp_isp=0.08, is_switch_on=100,
                occur_time="2026-12-30 00:10:35", sample_at="2026-12-30 03:52:51",
            ),
        ],
    )
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "rows": [data]})
    ))
    alarms_view = await svc.get_canvas_alarms(filter="plan_false")
    u_rule = next(r for r in alarms_view["plan_rules"] if r["rule_key"] == "under05")
    assert "LED ≤120W 为 0.08A、>120W 为 0.25A" in u_rule["threshold_note"]
    assert "0.5A" not in alarms_view["clusters"][0]["evidence"]
    assert "触发现行欠流阈值 0.08A" in alarms_view["clusters"][0]["evidence"]


@pytest.mark.asyncio
async def test_xinxing_beilu_055_surfaces_all_unresolved_alarms_across_search_patrol_and_topology(tmp_path: Path) -> None:
    """新兴北路055 regression: surface both active (alarm_state=0) and non-current unresolved (alarm_state=1) alarms,
    while keeping truly cleared (alarm_state=2) episodes strictly in past_alarms.
    """
    from nanobot.smartlight.directory import search_results
    from nanobot.smartlight.pole_patrol import patrol_report

    clusters = [
        dict(
            event_id="REC-other", kind="recovered", recovered=True, disposed=False, title="新兴北路055 辅道灯 / 进缆无电故障",
            road="新兴北路", device_code="新兴北路055", rtu_code="07740046", raw_count=1,
            evidence="首次告警 2026-12-30 01:00:00。",
        ),
        dict(
            event_id="PLAN-b1ad17af", kind="plan_false", rule_key="under05", periodic=True, recovered=False,
            disposed=False, title="新兴北路055 主道灯（07740046）· 欠流报警", road="新兴北路", device_code="新兴北路055",
            rtu_code="07740046", raw_count=1, evidence="额定 60W，调光 50% 时实测 0.15A（32.2W），触发现行欠流阈值 0.15A。",
        ),
        dict(
            event_id="LAMP-8eb3f87e", kind="lamp", recovered=False, disposed=False, title="新兴北路055 主道灯 / 灯杆漏电",
            road="新兴北路", device_code="新兴北路055", rtu_code="07740046", raw_count=1,
            evidence="首次告警 2026-12-30 04:00:07。配电箱 07740046。",
        ),
    ]
    res = search_results(
        "新兴北路055", 8, [], [],
        [{"pole_code": "新兴北路055", "road": "新兴北路", "status": "lit_alarm",
          "alarms": "灯杆漏电", "non_current_alarms": "欠流报警"}],
        clusters,
    )
    assert [a["event_id"] for a in res["alarms"]] == ["LAMP-8eb3f87e", "REC-other", "PLAN-b1ad17af"] or (
        res["alarms"][0]["event_id"] == "LAMP-8eb3f87e"
        and {a["event_id"] for a in res["alarms"]} == {"LAMP-8eb3f87e", "PLAN-b1ad17af", "REC-other"}
    )
    plan_hit = next(a for a in res["alarms"] if a["event_id"] == "PLAN-b1ad17af")
    assert plan_hit["kind"] == "plan_false" and plan_hit["periodic"] is True
    assert "0.15A" in plan_hit["detail"]

    pole_row = dict(
        lamp_post_id="lp055", lamp_post_code="新兴北路055", street_name="新兴北路", rtu_code="07740046",
        control_cabinet_code="0046", control_cabinet_name="前进路", pole_status="lit_alarm", sub_status="hw_alarm",
        active_hw_alarms=1, active_alarm_names="灯杆漏电", non_current_alarm_names="欠流报警",
        arms=[
            dict(
                alone_lamp_id="arm055", lamp_effect_name="主道灯", lamp_type_name="LED灯", rated_w=60,
                is_switch_on=100, dimming_value=100, measured_dimming=100, voltage_v=212.4, current_a=0.28,
                active_power_w=58.88, alarm_names="灯杆漏电", non_current_alarms="欠流报警",
                cop_date="2026-12-30 07:00:26",
            ),
        ],
    )
    alarm_snapshot = {**_alarm_data(), 'snapshot_at': '2026-12-30 12:00:00', 'undercurrent_params': [{'lamp_type_name': 'LED灯', 'power_max': 100, 'isp_min': 0.15}], 'cabinets': [], 'lamps': [{'alarm_id': '8eb3f87e', 'origin_tbl': 'live', 'lamp_post_code': '新兴北路055', 'alone_lamp_id': 'arm055', 'lamp_effect_name': '主道灯', 'rtu_code': '07740046', 'hitch_name': '灯杆漏电', 'occur_time': '2026-12-30 04:00:07', 'last_seen_time': '2026-12-30 07:00:26'}], 'recovered': [{'alarm_id': 'b1ad17af', 'origin_tbl': 'live', 'lamp_post_code': '新兴北路055', 'alone_lamp_id': 'arm055', 'lamp_effect_name': '主道灯', 'lamp_type_name': 'LED灯', 'rtu_code': '07740046', 'hitch_name': '欠流报警', 'hitch_dic_id': 'htch003', 'rated_w': 60, 'voltage': 212.4, 'active_power': 58.88, 'lamp_isp': 0.28, 'is_switch_on': 100, 'occur_time': '2026-12-30 04:00:07', 'last_seen_time': '2026-12-30 06:36:59', 'sample_at': '2026-12-30 07:00:26'}]}
    patrol_samples = [
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-29 00:10:07", "switch_on": True,
         "voltage_v": 221.1, "current_a": 0.15, "active_w": 31.51, "dimming": 50},
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-29 06:48:43", "switch_on": True,
         "voltage_v": 220.6, "current_a": 0.15, "active_w": 31.44, "dimming": 50},
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-29 18:05:18", "switch_on": True,
         "voltage_v": 208.9, "current_a": 0.24, "active_w": 48.63, "dimming": 80},
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-30 04:00:07", "switch_on": True,
         "voltage_v": 223.6, "current_a": 0.15, "active_w": 32.2, "dimming": 50},
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-30 06:36:59", "switch_on": True,
         "voltage_v": 220.1, "current_a": 0.15, "active_w": 31.36, "dimming": 50},
        {"alone_lamp_id": "arm055", "cop_date": "2026-12-30 07:00:26", "switch_on": True,
         "voltage_v": 212.4, "current_a": 0.28, "active_w": 58.88, "dimming": 100},
    ]
    cleared_history = [dict(
        alarm_id="34dc4d12", alone_lamp_id="arm055", lamp_effect_name="主道灯", lamp_type_name="LED灯", rated_w=60,
        hitch_name="欠流报警", occur_time="2026-12-29 00:10:07", last_seen_time="2026-12-29 06:48:43",
        cleared_time="2026-12-29 18:05:18",
        conduct_elecparam=json.dumps({'voltage': 208.9, 'dimmingValue': 80, 'lampIsp': 0.24, 'activePower': 48.63, 'isSwitchOn': 100}),
    )]

    def sql(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        rid = body["request_id"]
        rows: list[dict[str, Any]] = []
        if rid == "patrol-pole" or ("canvas-topo" in rid and "pole" in rid):
            assert "non_current_alarm_names" in body["sql"]
            rows = [pole_row]
        elif rid == "search-assets":
            assert "AS non_current_alarms" in body["sql"]
            rows = [dict(
                cabinets=[], streets=[],
                poles=[
                    dict(
                        pole_code="新兴北路055", road="新兴北路", cabinet_code="0046", lng=111.55, lat=24.41,
                        status="lit_alarm", alarms="灯杆漏电", non_current_alarms="欠流报警",
                    ),
                ],
            )]
        elif rid.endswith("alarms"):
            rows = [alarm_snapshot]
        elif rid == "patrol-history":
            rows = [{"samples": patrol_samples}]
        elif rid == "patrol-past":
            rows = cleared_history
        elif rid == "patrol-alarm-params":
            rows = [{"param_code": "htch003-ledHid-1-lampPower", "param_value": "100"},
                    {"param_code": "htch003-ledHid-1-current", "param_value": "0.15"}]
        elif rid == "canvas-topo-sun":
            rows = [{"is_daytime_cut": True}]
        return _sql_rows(rows)

    svc = HezhouSmartLightService(
        _hezhou_config(), data_dir=tmp_path, sql_transport=httpx.MockTransport(sql),
        clock=lambda: datetime.fromisoformat("2026-12-30T04:00:00+00:00"),
    )
    gsearch = await svc.get_canvas_global_search(query="新兴北路055", limit=8)
    assert gsearch["poles"][0]["non_current_alarms"] == "欠流报警"
    assert [a["event_id"] for a in gsearch["alarms"]] == ["LAMP-8eb3f87e", "PLAN-b1ad17af"]

    patrol_48 = await svc.get_canvas_pole_patrol(pole_code="新兴北路055", hours=48)
    assert [a["alarm_id"] for a in patrol_48["alarms"]] == ["8eb3f87e", "b1ad17af"]
    nc_ev = next(a for a in patrol_48["alarms"] if a["alarm_id"] == "b1ad17af")
    assert nc_ev["non_current"] is True and nc_ev["historical"] is False and nc_ev["cleared_at"] == ""
    assert "当前无新上报（仍未解除）" in nc_ev["reason"]
    assert [a["alarm_id"] for a in patrol_48["past_alarms"]] == ["34dc4d12"]
    assert patrol_48["past_alarms"][0]["cleared_at"] == "2026-12-29 18:05:18"
    assert "12-30 04:00 历史未解除欠流报警" in patrol_48["verdict_text"]
    assert "12-29 00:10 已解除历史欠流报警" in patrol_48["verdict_text"]
    rep_48 = patrol_report(patrol_48)
    assert [r["状态"] for r in rep_48["records"]] == ["未消告警", "当前无新上报（仍未解除）", "已解除历史记录"]

    topo = await svc.get_canvas_topology(pole_code="新兴北路055")
    assert topo["poles"][0]["non_current_alarm_names"] == ["欠流报警"]
    assert topo["poles"][0]["arms"][0]["non_current_alarms"] == "欠流报警"


@pytest.mark.asyncio
async def test_diagnosis_client_short_ttl_cache_and_defensive_copy() -> None:
    from nanobot.smartlight.diagnosis_client import HezhouDiagnosisClient

    calls: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.url.path, req.url.params.get("pageSize", "")))
        return httpx.Response(
            200,
            json={"pageNum": 1, "total": 1, "data": [{"灯杆编号": "光明大道001", "额定功率(W)": 150, "实测功率(W)": 20}]},
        )

    diag = HezhouDiagnosisClient(
        base_url="http://10.10.50.138:5100",
        transport=httpx.MockTransport(handler),
        cache_ttl_seconds=30.0,
    )
    first = await diag.get_live_node_pages(audit=True)
    initial_calls = len(calls)
    assert initial_calls == 24
    # Mutating returned dict/list in-place must never corrupt cached base pages
    first["power_deviation"][0][0]["所属道路"] = "光明大道"  # type: ignore[index]
    first["rating_isp"] = ([], 0)

    second = await diag.get_live_node_pages(audit=True)
    assert len(calls) == initial_calls
    assert "所属道路" not in second["power_deviation"][0][0]  # type: ignore[index]
    assert second["rating_isp"] != ([], 0)

    # Selecting one non-meter node fetches ONLY that 1 node at pageSize=50
    focused = await diag.get_live_node_pages(audit=True, selected="power_deviation")
    assert len(calls) == initial_calls + 1
    assert calls[-1] == ("/api/v0/light/power/deviation", "50")
    assert focused["power_deviation"] is not None

    diag.invalidate_cache()
    await diag.get_live_node_pages(audit=True)
    assert len(calls) == initial_calls + 1 + 24


def test_detail_columns_places_road_second_and_pole_last_lit_detail_uses_id_in() -> None:
    from nanobot.smartlight.hezhou_service import _detail_columns
    from nanobot.smartlight.hezhou_sql import build_pole_last_lit_detail_sql, build_trend_days_sql

    cols = _detail_columns([{"灯杆编号": "光明大道001", "灯源用途": "主道灯", "实测功率(W)": 20, "所属道路": "光明大道"}])
    assert cols == ["灯杆编号", "所属道路", "灯源用途", "实测功率(W)"]

    detail_sql = build_pole_last_lit_detail_sql([("al1", "2027-01-01 23:00:00"), ("al2", "2026-12-10 20:00:00")])
    assert "h.alone_lamp_id IN ('al1', 'al2')" in detail_sql
    assert "INTERVAL '1 hour'" in build_trend_days_sql("07740065")


@pytest.mark.asyncio
async def test_coordinate_rows_cache_reuses_catalog_and_clears_on_refresh(tmp_path: Path) -> None:
    calls = 0

    def sql(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        rid = json.loads(req.content)["request_id"]
        if rid == "coordinate-roads":
            calls += 1
            return httpx.Response(200, json={"ok": True, "rows": [{"entries": [
                {"pole_code": "江北路001", "road": "江北路", "cabinet_code": "0085", "lng": 111.5, "lat": 24.4},
                {"pole_code": "江北路003", "road": "江北路", "cabinet_code": "0085", "lng": None, "lat": None},
                {"pole_code": "江北路005", "road": "江北路", "cabinet_code": "0085", "lng": 111.502, "lat": 24.4},
            ]}]})
        return httpx.Response(200, json={"ok": True, "rows": []})

    svc = HezhouSmartLightService(
        _hezhou_config(),
        data_dir=tmp_path,
        sql_transport=httpx.MockTransport(sql),
        diagnosis_transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    await svc.get_canvas_coords_preview()
    await svc.get_canvas_coords_preview(road="江北路")
    await svc.act_canvas_coords(action="apply_suggested", scope="all")
    assert calls == 1
    svc.refresh_sources("topology")
    await svc.get_canvas_coords_preview()
    assert calls == 2


def test_causal_chain_distinguishes_sunset_patrol_pending_from_missing_telemetry(tmp_path: Path) -> None:
    svc = HezhouSmartLightService(
        _hezhou_config(),
        data_dir=tmp_path,
        sql_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True, "rows": []})),
        diagnosis_transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    cabs = [
        {"rtu_code": "07740050", "cabinet_code": "0050", "name": "一号箱", "status": "online", "total_current_a": 0.0, "wiring": {"relays": []}},
        {"rtu_code": "07740051", "cabinet_code": "0051", "name": "二号箱", "status": "online", "total_current_a": 0.0, "wiring": {"relays": []}},
    ]
    poles_healthy = [
        {"pole_code": "新惠街001", "cabinet_code": "07740050", "status": "unmonitored", "sub_status": "patrol_pending", "has_coplog": True, "arms": [{}], "alarm_count": 0},
        {"pole_code": "新惠街002", "cabinet_code": "07740051", "status": "unmonitored", "sub_status": "no_controller", "has_coplog": False, "arms": [], "alarm_count": 0},
    ]
    diag = svc._build_9_layer_causal_chain(
        road_name="新惠街",
        cabinets=cabs,
        poles=poles_healthy,
        causal_rows=[],
        is_daytime_cut=False,
    )
    assert diag["verdict_level"] == "healthy"
    assert "日落开灯首轮回传中" in diag["verdict_title"]
    assert "1 杆等待首轮上报" in diag["verdict_title"]
    assert "另 1 杆未接监测" in diag["verdict_title"]
    chain_sub = " | ".join(str(layer.get("subtitle") or "") for layer in diag["nodes"])
    assert "首轮回传中 1 杆" in chain_sub
    assert "未装单控或暂未上报 1 杆" in chain_sub

    poles_mixed = poles_healthy + [
        {"pole_code": "新惠街003", "cabinet_code": "07740050", "status": "unlit", "sub_status": "coplog_off", "has_coplog": True, "arms": [{}], "alarm_count": 1},
    ]
    diag_mixed = svc._build_9_layer_causal_chain(
        road_name="新惠街",
        cabinets=cabs,
        poles=poles_mixed,
        causal_rows=[],
        is_daytime_cut=False,
    )
    assert diag_mixed["verdict_level"] == "isolated_lamp"
    assert "另有 1 杆处于开灯首轮数据回传窗口" in diag_mixed["verdict_detail"]


def test_schedule_expiring_focuses_expired_plans_tab_when_only_expired_rows_exist() -> None:
    focus_only_expired = canvas_focus_from_tool_call(
        "smartlight_schedule",
        {"view": "expiring"},
        json.dumps({"summary": "31 套已过期", "records": [{"方案": "旧方案1", "状态": "已过期，待续期"}]}, ensure_ascii=False),
    )
    assert focus_only_expired == ("control", {"category": "expired_plans", "summary": "31 套已过期"})

    focus_mixed = canvas_focus_from_tool_call(
        "smartlight_schedule",
        {"view": "expiring"},
        json.dumps({"summary": "含即将到期", "records": [{"方案": "新方案", "状态": "即将到期"}, {"方案": "旧方案1", "状态": "已过期，待续期"}]}, ensure_ascii=False),
    )
    assert focus_mixed == ("control", {"category": "plans_overview", "summary": "含即将到期"})


def test_causal_chain_distinguishes_pre_closure_0a_and_incoming_only_0a(tmp_path: Path) -> None:
    svc = HezhouSmartLightService(
        _hezhou_config(),
        data_dir=tmp_path,
        sql_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True, "rows": []})),
        diagnosis_transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    poles = [
        {"pole_code": f"测试路00{i}", "cabinet_code": "0050", "status": "lit", "sub_status": "normal",
         "historical_reading": False, "last_report_at": "2027-01-02 18:08:15", "arms": [{}], "alarm_count": 0}
        for i in range(1, 5)
    ]
    # 1) Pre-closure RTU snapshot (18:00:01) older than downstream lit poles (18:08:15)
    pre_closure_cab = {
        "rtu_code": "07740050", "cabinet_code": "0050", "name": "一号箱", "status": "online",
        "cop_date": "2027-01-02 18:00:01", "total_current_a": 0.0, "outgoing_a": 0.0, "total_poles": 4,
        "wiring": {"relays": []},
    }
    res_pending = svc._build_9_layer_causal_chain(
        road_name="测试路", cabinets=[pre_closure_cab], poles=poles, causal_rows=[], is_daytime_cut=False,
    )
    assert "箱体末次抄表早于本轮开灯回传（暂显合闸前 0A）" in res_pending["verdict_detail"]
    assert "箱体电流采样为 0A 但下游多数灯杆实测亮灯" not in res_pending["verdict_detail"]

    # 2) Outgoing branch CTs report 78.9A while main incoming CT is 0A
    incoming_zero_cab = {
        **pre_closure_cab, "cop_date": "2027-01-02 18:15:01", "outgoing_a": 78.9,
    }
    res_inc = svc._build_9_layer_causal_chain(
        road_name="测试路", cabinets=[incoming_zero_cab], poles=poles, causal_rows=[], is_daytime_cut=False,
    )
    assert "箱体总进线采样为 0A（支路出线已有电流" in res_inc["verdict_detail"]

    # 3) Single-cabinet scope with unmonitored poles and outgoing-only current reports outgoing load
    unmon_poles = [
        {"pole_code": "测试路001", "cabinet_code": "0050", "status": "lit", "sub_status": "normal",
         "historical_reading": False, "last_report_at": "2027-01-02 18:20:00", "arms": [{}], "alarm_count": 0},
        {"pole_code": "测试路002", "cabinet_code": "0050", "status": "unmonitored", "sub_status": "no_controller",
         "historical_reading": False, "last_report_at": "", "arms": [{}], "alarm_count": 0},
    ]
    res_unmon = svc._build_9_layer_causal_chain(
        road_name="测试路",
        cabinets=[{**incoming_zero_cab, "total_poles": 2}],
        poles=unmon_poles,
        causal_rows=[],
        is_daytime_cut=False,
        scope_mode="cabinet",
        scoped_to_cabinet=True,
    )
    assert "出线 78.9A，不能仅凭电流确认亮灯" in res_unmon["verdict_detail"]


def test_beijing_default_clock_partial_arm_dark_title_and_layer7_zero_suppression(tmp_path: Path) -> None:
    svc = HezhouSmartLightService(
        _hezhou_config(),
        data_dir=tmp_path,
        sql_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"ok": True, "rows": []})),
        diagnosis_transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    now_bj = svc._now()
    assert now_bj.tzinfo is not None
    assert now_bj.utcoffset() == timedelta(hours=8)

    # _convert_pole_row handles timezone-aware +08:00 now_dt cleanly when SQL pole_status is absent
    converted = _convert_pole_row(
        {
            "lamp_post_code": "新惠街001",
            "street_name": "新惠街",
            "arm_count": 1,
            "last_lit_arms": 1,
            "live_online_arms": 1,
            "last_telemetry_time": "2027-01-02 18:10:00",
        },
        fallback_road="新惠街",
        is_daytime=False,
        now_dt=datetime(2027, 1, 2, 18, 20, 0, tzinfo=timezone(timedelta(hours=8))),
        sunset_hhmm="17:58",
        sunrise_hhmm="07:18",
    )
    assert converted["status"] == "lit"

    # Partial arm dark with 0 alarms reports '部分灯臂关灯 1 杆' instead of '亮灯有告警 1 杆'
    cab = {
        "rtu_code": "07740037", "cabinet_code": "0037", "name": "新风街", "status": "online",
        "cop_date": "2027-01-02 18:30:01", "total_current_a": 14.2, "outgoing_a": 14.0, "total_poles": 2,
        "wiring": {"relays": []},
    }
    chain = svc._build_9_layer_causal_chain(
        road_name="新惠街",
        cabinets=[cab],
        poles=[
            {"pole_code": "新惠街001", "cabinet_code": "0037", "status": "lit", "sub_status": "normal",
             "has_coplog": True, "recent_controllers": 1, "arms": [{}], "alarm_count": 0},
            {"pole_code": "新惠街002", "cabinet_code": "0037", "status": "lit_alarm", "sub_status": "partial_arm_dark",
             "has_coplog": True, "recent_controllers": 0, "arms": [{}, {}], "alarm_count": 0},
        ],
        causal_rows=[],
        is_daytime_cut=False,
    )
    assert "部分灯臂关灯 1 杆" in chain["verdict_title"]
    assert "亮灯有告警" not in chain["verdict_title"]
    assert "无巡测 0 杆" not in chain["nodes"][6]["subtitle"]
    assert "其中仅旧记录 1 杆，亮灭待核实" in chain["nodes"][6]["subtitle"]


def test_alarm_evidence_overvoltage_398v_leakage_ma_unit_and_multi_circuit_summary() -> None:
    from nanobot.smartlight.alarm_evidence import cabinet_description, correlate, lamp_evidence

    now = datetime(2027, 1, 2, 19, 20, 0)
    # 1) 398.1V single-lamp overvoltage diagnoses neutral break / 380V line voltage risk
    ev_398 = lamp_evidence(
        {
            "hitch_name": "单灯过压",
            "lamp_post_code": "八达路163",
            "rtu_code": "07740053",
            "occur_time": "2027-01-02 18:49:35",
            "sample_at": "2027-01-02 18:49:35",
            "voltage": 398.1,
            "lamp_isp": 0.34,
            "active_power": 59.56,
            "power_factor": 0.44,
            "rated_w": 90,
        },
        now,
        recovered=False,
    )
    assert "398.1V" in ev_398["evidence_detail"]["verdict"]
    assert "接近 380V 线电压" in ev_398["evidence_detail"]["verdict"]
    assert "零线断线" in ev_398["evidence_detail"]["advice"]

    # Companion non-voltage alarm on a >=300V pole also warns about 380V line-voltage hazard
    ev_companion = lamp_evidence(
        {
            "hitch_name": "灯源异常灭灯",
            "lamp_post_code": "八达路163",
            "rtu_code": "07740053",
            "occur_time": "2027-01-02 18:49:35",
            "sample_at": "2027-01-02 18:49:35",
            "voltage": 398.1,
            "lamp_isp": 0.34,
            "active_power": 59.56,
            "rated_w": 90,
        },
        now,
        recovered=False,
    )
    assert "接近 380V 线电压" in ev_companion["evidence_detail"]["verdict"]

    # 2) Branch leakage alarm includes mA units
    leak_name, leak_detail = cabinet_description({"hitch_intro": "支路漏电报警(1|1.74/0.5,2|1.40/0.5)"})
    assert leak_name == "支路漏电报警"
    assert "告警时1.74mA，基准0.5mA" in leak_detail

    # 3) Multi-circuit status alarm groups >3 bare circuit addresses cleanly instead of 11 period-separated fragments
    cabs, _ = correlate(
        [
            {
                "alarm_id": "cab-86",
                "rtu_id": "rtu-86",
                "rtu_code": "07740086",
                "hitch_name": "异常亮灯",
                "hitch_intro": "异常亮灯(1-A-1,1-B-2,1-C-3,2-A-4,2-B-5,2-C-6)",
                "occur_date": "2027-01-02 18:00:01",
                "last_date": "2027-01-02 18:00:01",
                "patrol_at": "2027-01-02 19:15:01",
                "relay_patrol_fresh": True,
                "incoming_a": 57.53,
                "outgoing_a": 57.14,
            }
        ],
        [],
        [],
        set(),
        now=now,
        recovered=True,
    )
    assert "涉及第1支路A相第1回路、第1支路B相第2回路、第1支路C相第3回路等 6 条回路。" in cabs[0]["evidence_detail"]["verdict"]


def test_replay_verdict_title_distinguishes_tonight_vs_last_night() -> None:
    from nanobot.smartlight.hezhou_sql import ReplayWindow

    # Evening 19:50 on 2027-01-02 -> ReplayWindow starts on 2027-01-02 -> 今晚回看
    evening_now = datetime.fromisoformat("2027-01-02T19:50:00+08:00")
    win_evening = ReplayWindow.at(evening_now, sunset_minutes=17 * 60 + 58)
    assert win_evening.start.date() == evening_now.date()

    # Post-midnight 01:20 on 2027-01-03 -> ReplayWindow starts on 2027-01-02 -> 昨夜回看
    late_now = datetime.fromisoformat("2027-01-03T01:20:00+08:00")
    win_late = ReplayWindow.at(late_now, sunset_minutes=17 * 60 + 58)
    assert win_late.start.date() != late_now.date()

    # Daytime 14:00 on 2027-01-02 -> ReplayWindow starts on 2027-01-01 -> 昨夜回看
    day_now = datetime.fromisoformat("2027-01-02T14:00:00+08:00")
    win_day = ReplayWindow.at(day_now, sunset_minutes=17 * 60 + 58)
    assert win_day.start.date() != day_now.date()


def test_pole_patrol_diagnoses_380v_hazard_companion_pf_and_borderline_undervoltage() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    when = datetime(2027, 1, 2, 18, 49, 35)
    arm = dict(alone_lamp_id="main", lamp_type_name="LED灯", lamp_effect_name="主道灯", rated_w=90)
    params = [
        {"param_code": "htch041-maxVoltage", "param_value": "265"},
        {"param_code": "htch042-minVoltage", "param_value": "176"},
        {"param_code": "htch006-ledHidLamp-lampPower-1", "param_value": "100"},
        {"param_code": "htch006-ledHidLamp-voltage-1", "param_value": "80"},
        {"param_code": "htch006-ledHidLamp-lampIsp-1", "param_value": "0.05"},
        {"param_code": "htch006-ledHidLamp-powerFactor-1", "param_value": "0.50"},
    ]

    # 1) 398.1V line-voltage overvoltage + companion low-PF dark alarm on 八达路163
    sample_398 = dict(
        alone_lamp_id="main", cop_date=when, voltage_v=398.1, current_a=0.34,
        active_w=59.56, power_factor=0.44, switch_on=0, dimming=100,
    )
    alarms_398 = [
        dict(alarm_id="a1", alone_lamp_id="main", hitch_dic_id="htch007", hitch_name="灯源异常灭灯", occur_time=when, last_seen_time=when),
        dict(alarm_id="a2", alone_lamp_id="main", hitch_dic_id="htch041", hitch_name="单灯过压", occur_time=when, last_seen_time=when),
    ]
    res_398 = assemble_patrol({"pole_code": "八达路163"}, [arm], alarms_398, [sample_398], when - timedelta(hours=1), when + timedelta(hours=1), alarm_params=params)
    assert res_398["verdict_tone"] == "err"
    assert "存在安全告警" in res_398["verdict_text"]
    # Safety hazard sorts to index 0 ahead of companion low-PF alarm
    ov_ev, pf_ev = res_398["alarms"]
    assert ov_ev["name"] == "单灯过压" and ov_ev["tag"] == "安全隐患" and "380V" in ov_ev["reason"]
    assert pf_ev["name"] == "灯源异常灭灯" and pf_ev["tag"] == "功率因数偏低" and "380V" in pf_ev["reason"]

    # 2) Borderline undervoltage (175.9V vs < 176V threshold on 灵峰北路012)
    sample_uv = dict(
        alone_lamp_id="main", cop_date=when, voltage_v=175.9, current_a=0.33,
        active_w=57.47, power_factor=0.99, switch_on=1, dimming=100,
    )
    alarms_uv = [dict(alarm_id="u1", alone_lamp_id="main", hitch_dic_id="htch042", hitch_name="单灯欠压", occur_time=when, last_seen_time=when)]
    res_uv = assemble_patrol({"pole_code": "灵峰北路012"}, [arm], alarms_uv, [sample_uv], when - timedelta(hours=1), when + timedelta(hours=1), alarm_params=params)
    assert res_uv["alarms"][0]["tag"] == "压线触发欠压"
    assert "紧贴欠压下限 176V" in res_uv["alarms"][0]["reason"]


def test_wave22_subhealth_xlsx_headers_and_skewed_ct_trends_notes() -> None:
    import html
    import io
    import zipfile

    from nanobot.smartlight.trends import cabinet_history
    from nanobot.smartlight.xlsx_export import build_xlsx_bytes

    xlsx_bytes = build_xlsx_bytes(
        sheet_title="道路亮灯率与回路突变",
        columns=[
            "名称", "报表日期", "今日亮灯率", "昨日亮灯率", "今日在线率", "昨日在线率",
            "回路额定电流", "突变比例", "当前电流", "前一天电流", "前两天电流",
            "灯源1额定功率", "灯源1实际功率", "灯源2额定功率", "灯源2实际功率",
        ],
        rows=[{"名称": "光明路", "报表日期": "2026-12-31", "今日亮灯率": 91.08, "昨日亮灯率": 98.42}],
        force_stdlib=True,
    )
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        sheet_xml = html.unescape(zf.read("xl/worksheets/sheet1.xml").decode("utf-8"))
    for expected in (
        "道路名称", "报表日亮灯率", "前一日亮灯率", "报表日在线率", "前一日在线率",
        "回路额定电流(A)", "突变比例", "当前电流(A)", "前一天电流(A)", "前两天电流(A)",
        "灯源1额定功率(W)", "灯源1实际功率(W)", "灯源2额定功率(W)", "灯源2实际功率(W)",
    ):
        assert expected in sheet_xml

    day_rows = [
        {"day": f"2026-12-{20 + i}", "name": "四号箱", "rtu_code": "07740004", "cabinet_state": "online", "kwh": 120.0}
        for i in range(8)
    ]
    patrol = [
        {
            "hour": "2027-01-02 22:00",
            "a": 0.0, "b": 0.0, "c": 1.27, "total": 1.27, "outgoing": 101.15,
            "leak_ma": 0.0, "feedback_mismatch": False, "over_limit": False,
        }
    ]
    box = cabinet_history(day_rows, patrol, datetime(2027, 1, 2, 23, 0))
    assert any("支路出线电流远大于进线总电流" in note for note in box["notes"])


def test_wave23_shift_handover_includes_invalid_meter_readings_and_tonight_interruption() -> None:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
    from nanobot.smartlight.shift_handover import export_shift_handover

    ledger = SmartLightOpsLedger()
    try:
        exported = export_shift_handover(
            day="2027-01-02",
            briefing=dict(
                clock=dict(sunrise="07:18", sunset="17:58"),
                kpis={},
                insights=[],
                live_control=False,
                scale=dict(rtus_total=131, rtus_online=121, rtus_offline=2, rtus_disabled=8),
            ),
            repair_columns=["故障标题"],
            repairs=[],
            readings=[
                dict(
                    flag="normal",
                    status_code="INVALID_METER_READING",
                    rtu_code="07740099",
                    name="测试配电箱",
                    road="光明路",
                    target_date="2027-01-01",
                    prev_avg_kwh=42.5,
                    latest_kwh=0.0,
                    delta_pct=0.0,
                ),
            ],
            ledger=ledger,
        )
    finally:
        ledger.close()
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(exported["base64"])))
    overview = dict(book["值班总览与研判"].values)
    assert overview["电表读数异常待查（台）"] == 1
    energy_rows = list(book["用电异常与未抄表"].values)
    assert len(energy_rows) == 2
    assert energy_rows[1][0] == "电表读数异常，需现场核实"
    assert energy_rows[1][1] == "07740099"
    assert energy_rows[1][6] is None and energy_rows[1][7] is None

    svc = HezhouSmartLightService(
        _hezhou_config(),
        clock=lambda: datetime(2027, 1, 2, 23, 25, tzinfo=timezone(timedelta(hours=8))),
    )
    cc_tonight = svc._build_9_layer_causal_chain(
        road_name="光明路",
        cabinets=[dict(cabinet_code="0004", rtu_code="07740004", name="一号箱", status="healthy", total_poles=2)],
        poles=[
            dict(
                pole_code="光明路002",
                cabinet_code="0004",
                status="lit",
                sub_status="night_interrupted",
                last_report_at="2027-01-02 20:20:07",
                arms=[],
            ),
        ],
        causal_rows=[],
        is_daytime_cut=False,
    )
    assert "今晚前段正常亮灯、随后巡测无响应" in cc_tonight["verdict_detail"]


def test_wave25_patrol_microseconds_missed_poll_tags_and_unreported_380v_verdict() -> None:
    from nanobot.smartlight.pole_patrol import assemble_patrol

    start = datetime(2027, 1, 2, 20, 0)
    end = datetime(2027, 1, 3, 1, 0)
    arm = dict(alone_lamp_id="m1", lamp_type_name="LED灯", lamp_effect_name="主道灯", rated_w=150)

    # 1) Fractional microseconds stripped + missed poll (-1 readings) does not become false switch_on=False / 开关切换
    samples_interrupted = [
        dict(arm, cop_date="2027-01-02 21:20:03.512000", voltage_v=230.2, current_a=0.63, active_w=143.5, power_factor=0.99, switch_on=True),
        dict(arm, cop_date="2027-01-02 22:00:03.539000", voltage_v=-1, current_a=-1, active_w=-1, power_factor=-1, dimming=-1, switch_on=False),
        dict(arm, cop_date="2027-01-03 00:02:12.108000", voltage_v=229.4, current_a=0.49, active_w=111.28, power_factor=0.99, switch_on=True),
    ]
    res_int = assemble_patrol({"pole_code": "景观路122"}, [arm], [], samples_interrupted, start, end)
    pts = res_int["arms"][0]["points"]
    assert [p["cop_date"] for p in pts] == [
        "2027-01-02 21:20:03",
        "2027-01-02 22:00:03",
        "2027-01-03 00:02:12",
    ]
    assert pts[1]["switch_on"] is None
    assert pts[1]["event_tag"] == "巡测无响应"
    assert pts[2]["event_tag"] == "恢复回传"

    # 2) Unreported >=300V line-voltage pole with low-PF switch_on=False escalates verdict_tone="err"
    samples_375 = [
        dict(arm, cop_date="2027-01-02 18:08:15", voltage_v=375.7, current_a=0.49, active_w=88.36, power_factor=0.48, dimming=100, switch_on=False),
    ]
    res_375 = assemble_patrol({"pole_code": "建设路009"}, [arm], [], samples_375, start - timedelta(hours=3), end)
    assert res_375["verdict_tone"] == "err"
    assert "380V 线电压" in res_375["verdict_text"]
    assert "开关位为关但实测带载最高 88.36W" in res_375["verdict_text"]


def test_wave26_early_shutoff_blocking_box_reason_sunset_distance_and_alarm_time_truncation() -> None:
    from nanobot.smartlight.alarm_evidence import clock_distance
    from nanobot.smartlight.alarm_triage import retention_reason, separate_plan_alarms
    from nanobot.smartlight.hezhou_service import _alarm_times

    # 1) Evening switch_window alarm compares against sunset instead of "12h 55m after sunrise"
    evening_row = dict(
        occur_time="2027-01-01 20:12:04",
        last_seen_time="2027-01-01 20:12:04",
        alarm_sunrise="07:17",
        alarm_sunset="17:57",
        planned_off="07:09",
    )
    label, delta = clock_distance(evening_row)
    assert "晚于日落 17:57" in label
    assert delta is not None and 130 < delta < 140

    # 2) early_shutoff batch blocked by co-occurring cabinet alarm cites the cabinet alarm instead of self-contradiction
    now = datetime(2027, 1, 3, 0, 50)
    batch_rows = [
        dict(
            alarm_id=f"a{i}",
            rtu_code="88010054",
            has_pole=True,
            alone_lamp_id=f"al{i}",
            lamp_post_code=f"八达路20{i}",
            hitch_dic_id="htch074",
            hitch_name="进缆无电故障",
            occur_time="2026-12-29 20:30:43",
            last_seen_time="2027-01-02 07:09:00",
            alarm_sunrise="07:18",
            alarm_sunset="17:58",
            planned_off="07:10",
            voltage=202.5,
            active_power=88.2,
            lamp_isp=0.44,
        )
        for i in range(5)
    ]
    outages = {
        "88010054": [
            dict(alarm_id="cab1", hitch_name="回路断路", occur_date="2027-01-01 18:15:00"),
            dict(alarm_id="cab2", hitch_name="相欠电流", occur_date="2027-01-01 18:15:00"),
        ]
    }
    matches: list[dict[str, Any]] = []
    rem = separate_plan_alarms(
        batch_rows,
        cabinet=False,
        periodic=False,
        snapshot_at=now,
        loads={},
        archived=set(),
        outages=outages,
        matches=matches,
    )
    assert len(rem) == 5 and not matches
    reason = retention_reason(rem[0], now)
    assert "早于计划关灯 07:10 约 1 分钟" in reason
    assert "同一配电箱同时存在箱体告警（回路断路、相欠电流）" in reason
    assert "缺少早于计划关灯或日出的可靠证据" not in reason

    # 3) Evening early_shutoff batch uses night_lighting_label instead of "晚于日出 12 小时"
    night_batch = dict(
        noise_keep="early_shutoff",
        hitch_name="进缆无电故障",
        occur_time="2027-01-01 20:12:05",
        last_seen_time="2027-01-01 20:12:05",
        alarm_sunrise="07:17",
        alarm_sunset="17:57",
        planned_off="07:09",
        voltage=235.2,
        active_power=92.2,
    )
    night_reason = retention_reason(night_batch, now)
    assert "夜间亮灯时段" in night_reason
    assert "晚于日出" not in night_reason

    # 4) _alarm_times strips fractional microseconds
    times = _alarm_times(dict(occur_time="2026-03-30 22:51:29.816000", last_seen_time="2027-01-02 07:09:00.125000"))
    assert times == {"alarm_first_at": "2026-03-30 22:51:29", "alarm_last_at": "2027-01-02 07:09:00"}


def test_severe_undervoltage_dark_and_overcurrent_evidence_and_patrol() -> None:
    from nanobot.smartlight.alarm_evidence import correlate, lamp_evidence
    from nanobot.smartlight.pole_patrol import assemble_patrol

    now = datetime(2027, 1, 3, 1, 50, 0)
    # 1) 19.9V / 7.18W on 灯源异常灭灯 must NOT say "与灭灯告警不一致"
    ev_dark_19v = lamp_evidence(
        dict(
            occur_time="2027-01-02 18:50:54",
            last_seen_time="2027-01-02 18:56:52",
            sample_at="2027-01-02 18:56:52",
            hitch_name="灯源异常灭灯",
            voltage=19.9,
            lamp_isp=0.38,
            active_power=7.18,
            rated_w=90,
            rtu_code="07740053",
            lamp_post_code="八达路147",
        ),
        now,
        recovered=False,
    )
    assert "末次电压严重偏低（仅 19.9V，残余功率 7.18W）" in ev_dark_19v["evidence"]
    assert "（仅 19.9V）（" not in ev_dark_19v["evidence"]
    assert "与灭灯告警不一致" not in ev_dark_19v["evidence"]

    # 2) 25.7V / 1.01A / 25.7W on 过流报警 identifies voltage-collapse overcurrent
    ev_oc_25v = lamp_evidence(
        dict(
            occur_time="2027-01-03 01:37:33",
            last_seen_time="2027-01-03 01:37:33",
            sample_at="2027-01-03 01:37:33",
            hitch_name="过流报警",
            voltage=25.7,
            lamp_isp=1.01,
            active_power=25.7,
            rated_w=50,
            rtu_code="07740033",
            lamp_post_code="建设路255",
        ),
        now,
        recovered=False,
    )
    assert "末次电压严重偏低（仅 25.7V）但电流达 1.01A" in ev_oc_25v["evidence"]

    # 3) Single bare circuit in correlate uses "涉及第5支路B相第14回路。"
    cabs, _ = correlate(
        [
            dict(
                alarm_id="c102",
                rtu_id="r102",
                rtu_code="07740102",
                hitch_name="回路断路",
                hitch_intro="回路断路(5-B-14)",
                occur_date="2026-12-31 18:15:02",
                last_date="2027-01-03 01:30:01",
            )
        ],
        [],
        [],
        set(),
        now=now,
    )
    assert "涉及第5支路B相第14回路。" in cabs[0]["evidence"]

    # 4) assemble_patrol on <85V dark + overcurrent poles
    stamp = datetime(2027, 1, 3, 1, 37, 33)
    arm = dict(alone_lamp_id="aux", lamp_effect_name="辅道灯", rated_w=50)
    sample = dict(alone_lamp_id="aux", cop_date=stamp, voltage_v=25.7, current_a=1.01, active_w=25.7, switch_on=False)
    alarms = [
        dict(alarm_id="a1", alone_lamp_id="aux", hitch_dic_id="htch002", hitch_name="过流报警", occur_time=stamp, last_seen_time=stamp),
        dict(alarm_id="a2", alone_lamp_id="aux", hitch_dic_id="htch007", hitch_name="灯源异常灭灯", occur_time=stamp, last_seen_time=stamp),
        dict(alarm_id="a3", alone_lamp_id="aux", hitch_dic_id="htch042", hitch_name="单灯欠压", occur_time=stamp, last_seen_time=stamp),
    ]
    patrol = assemble_patrol({}, [arm], alarms, [sample], stamp - timedelta(hours=1), stamp + timedelta(minutes=10))
    by_name = {a["name"]: a for a in patrol["alarms"]}
    assert by_name["过流报警"]["tag"] == "安全隐患"
    assert "即使有亮灯记录" not in by_name["过流报警"]["reason"]
    assert "25.7V" in by_name["过流报警"]["reason"]
    assert by_name["灯源异常灭灯"]["tag"] == "供电严重欠压"
    assert by_name["单灯欠压"]["tag"] == "供电严重欠压"


@pytest.mark.asyncio
async def test_global_search_strips_fractional_timestamps_and_syncs_interrupted_pole(tmp_path):
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path)

    async def fake_query_one(sql: str, *, request_id: str = ""):
        assert request_id == "search-assets"
        return {
            "is_daytime_cut": False,
            "sunrise_time": "07:18",
            "sunset_time": "17:58",
            "streets": [],
            "cabinets": [],
            "poles": [
                {
                    "pole_code": "光明大道002",
                    "road": "光明大道",
                    "cabinet_code": "0004",
                    "status": "lit",
                    "sub_status": "normal",
                    "last_report_at": "2027-01-03 00:20:07.838",
                    "alone_lamp_ids": ["al1"],
                },
                {
                    "pole_code": "景观大道122",
                    "road": "景观大道",
                    "cabinet_code": "0002",
                    "status": "unlit",
                    "sub_status": "controller_offline",
                    "last_report_at": "2027-01-02 22:00:03.543",
                    "alone_lamp_ids": ["al2"],
                },
            ],
        }

    async def fake_query(sql: str, *, max_rows: int = 500, request_id: str = ""):
        if request_id == "topology-night-interrupted":
            return [
                {
                    "alone_lamp_id": "al2",
                    "valid_at": "2027-01-02 21:20:10.412",
                    "first_missed_at": "2027-01-02 22:00:03.543",
                    "last_missed_at": "2027-01-02 22:00:03.543",
                    "missed_polls": 1,
                }
            ]
        return []

    async def fake_clusters():
        return []

    async def fake_locate(_poles):
        return None

    svc._sql.query_one = fake_query_one  # type: ignore[method-assign]
    svc._sql.query = fake_query  # type: ignore[method-assign]
    svc._active_search_clusters = fake_clusters  # type: ignore[method-assign]
    svc._locate_poles = fake_locate  # type: ignore[method-assign]
    svc._clock = lambda: datetime(2027, 1, 3, 2, 30, tzinfo=timezone(timedelta(hours=8)))

    res = await svc.get_canvas_global_search(query="大道", limit=8)
    poles = {p["pole_code"]: p for p in res["poles"]}
    assert poles["光明大道002"]["last_report_at"] == "2027-01-03 00:20:07"
    assert poles["景观大道122"]["sub_status"] == "night_interrupted"
    assert poles["景观大道122"]["last_report_at"] == "2027-01-02 21:20:10"
    assert poles["景观大道122"]["patrol_interruption"] == {
        "last_valid_at": "2027-01-02 21:20:10",
        "first_missed_at": "2027-01-02 22:00:03",
        "last_missed_at": "2027-01-02 22:00:03",
        "missed_polls": 1,
    }


def test_wave34_clock_distance_rounds_multi_hour_offsets_to_whole_minutes() -> None:
    from nanobot.smartlight.alarm_evidence import clock_distance

    label_1h11m, _ = clock_distance({
        "occur_time": "2027-01-02 05:59:20",
        "planned_off": "07:10",
        "alarm_sunrise": "07:18",
        "alarm_sunset": "17:58",
    })
    assert label_1h11m == "告警于 05:59，早于计划关灯 07:10 约 1 小时 11 分钟"

    label_exact_2h, _ = clock_distance({
        "occur_time": "2027-01-02 05:10:00",
        "planned_off": "07:10",
        "alarm_sunrise": "07:18",
        "alarm_sunset": "17:58",
    })
    assert label_exact_2h == "告警于 05:10，早于计划关灯 07:10 约 2 小时"

    label_sub_hour, _ = clock_distance({
        "occur_time": "2027-01-02 06:57:30",
        "planned_off": "07:10",
        "alarm_sunrise": "07:18",
        "alarm_sunset": "17:58",
    })
    assert label_sub_hour == "告警于 06:57，早于计划关灯 07:10 约 12.5 分钟"


@pytest.mark.asyncio
async def test_wave35_query_poles_recovers_night_interrupted_poles_matching_topology(tmp_path: Path) -> None:
    svc = HezhouSmartLightService(_hezhou_config(), data_dir=tmp_path)
    svc._clock = lambda: datetime(2027, 1, 3, 3, 15, tzinfo=timezone(timedelta(hours=8)))

    async def fake_query_one(_sql: str, **_kw):
        return {"is_daytime_cut": False, "sunrise_time": "07:18", "sunset_time": "17:59"}

    async def fake_poles_q22(**_kw):
        return [
            {
                "lamp_post_id": "lp-jg122",
                "lamp_post_code": "景观大道122",
                "street_name": "景观大道",
                "control_cabinet_code": "0002",
                "rtu_code": "88010002",
                "lng": 111.51,
                "lat": 24.38,
                "pole_status": "unlit",
                "sub_status": "controller_offline",
                "has_coplog": True,
                "fresh_tonight": True,
                "recent_controllers": 0,
                "last_report_at": "2027-01-02 22:00:03",
                "active_alarms": 0,
                "arms": [
                    {
                        "alone_lamp_id": "al-jg122-1",
                        "lamp_effect_name": "主道灯",
                        "rated_w": 150,
                        "is_online": 0,
                        "is_switch_on": 0,
                        "active_power_w": 0,
                        "has_power": False,
                        "cop_date": "2027-01-02 22:00:03",
                    }
                ],
            }
        ]

    async def fake_query(sql: str, **kw):
        if kw.get("request_id") == "topology-night-interrupted" and "al-jg122-1" in sql:
            return [
                {
                    "alone_lamp_id": "al-jg122-1",
                    "valid_at": "2027-01-02 21:20:10",
                    "first_missed_at": "2027-01-02 22:00:03",
                    "last_missed_at": "2027-01-02 22:00:03",
                    "missed_polls": 1,
                    "voltage_v": 224.9,
                    "current_a": 0.32,
                    "active_w": 72.0,
                    "power_factor": 1.0,
                    "dimming": None,
                }
            ]
        return []

    svc._sql.query_one = fake_query_one  # type: ignore[method-assign]
    svc._query_all_poles_q2_2 = fake_poles_q22  # type: ignore[method-assign]
    svc._sql.query = fake_query  # type: ignore[method-assign]

    res = await svc.query_poles(pole_code="景观大道122")
    assert "其中异常0杆（另有1杆亮灯后半夜失联，不计入异常杆）" in res.summary
    assert len(res.records) == 1
    rec = res.records[0]
    assert rec["在线状态"] == "亮灯后半夜失联"
    assert rec["开关状态"] == "开（21:20正常亮灯，22:00无响应）"
    assert rec["功率(W)"] == 72.0
    assert rec["调光值(%)"] is None
    assert rec["末次上报时间"] == "2027-01-02 21:20:10"


def test_wave36_unmonitored_zero_load_cabinet_causal_verdict_night_and_daytime() -> None:
    svc = HezhouSmartLightService(_hezhou_config())
    cab = {
        "cabinet_id": "1069801997585620992",
        "cabinet_code": "0117",
        "rtu_code": "07740117",
        "name": "公园2#配电箱",
        "status": "online",
        "alarm_count": 0,
        "u_a": 241.1,
        "u_b": 240.9,
        "u_c": 240.1,
        "total_current_a": 0.0,
        "outgoing_a": 0.0,
        "cop_date": "2027-01-03 03:15:01",
    }
    poles = [
        {
            "pole_id": f"p-{i}",
            "pole_code": f"永丰路{i:03d}",
            "road": "永丰路",
            "cabinet_code": "07740117",
            "status": "unmonitored",
            "sub_status": "no_controller",
            "is_fault": False,
            "is_lit": False,
            "has_coplog": False,
            "arms": [],
        }
        for i in range(1, 5)
    ]
    night_chain = svc._build_9_layer_causal_chain(
        road_name="永丰路",
        cabinets=[cab],
        poles=poles,
        causal_rows=[],
        is_daytime_cut=False,
        scoped_to_cabinet=True,
    )
    assert night_chain["verdict_level"] == "unknown"
    assert night_chain["verdict_title"] == "0117 公园2#配电箱，当前支路空载且 4 杆缺少单灯巡测"
    assert "支路分闸或半夜关灯" in night_chain["verdict_detail"]

    day_chain = svc._build_9_layer_causal_chain(
        road_name="永丰路",
        cabinets=[cab],
        poles=poles,
        causal_rows=[],
        is_daytime_cut=True,
        scoped_to_cabinet=False,
    )
    assert day_chain["verdict_level"] == "daytime_cut"
    assert day_chain["verdict_title"] == "白天关灯时段，0117 公园2#配电箱 支路已空载（下游 4 杆无单灯巡测）"


def test_wave38_shift_handover_reconciles_noise_plan_total_and_maintenance(tmp_path: Path) -> None:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
    from nanobot.smartlight.shift_handover import export_shift_handover

    ledger = SmartLightOpsLedger(tmp_path / "ops.db")
    briefing = {
        "live_control": False,
        "clock": {"sunrise": "07:18", "sunset": "17:59"},
        "scale": {"roads": 96, "cabinets": 131, "rtus_total": 131, "rtus_online": 127, "rtus_offline": 2, "rtus_disabled": 2, "poles": 6276, "lamps": 11454},
        "kpis": {
            "report_date": "2027-01-01",
            "open_rate_pct": 91.08,
            "online_report_date": "2027-01-01",
            "online_rate_pct": 92.28,
            "alarm_funnel": {
                "raw_total": 1491,
                "self_recovered": 318,
                "disabled_excluded": 23,
                "recent_offline": 3,
                "chronic_comm_offline": 152,
                "archived_active": 0,
                "clustered_lamp_alarms": 0,
                "plan_total": 173,
                "maintenance_count": 12,
                "active_clusters": 33,
                "isolated_faults": 930,
            },
        },
        "insights": [],
    }
    exported = export_shift_handover(
        day="2027-01-03",
        briefing=briefing,
        repair_columns=["待办序号"],
        repairs=[[1]],
        readings=[],
        ledger=ledger,
    )
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(exported["base64"])))
    overview = dict(wb["值班总览与研判"].values)
    assert overview["配置与阈值降噪（条）"] == 173
    assert overview["已转通信维保专账（条）"] == 12


def test_wave39_preview_state_eliminates_contradictory_on_zero_off_100_and_bare_relay_digits() -> None:
    from nanobot.smartlight.electrical import relay_label
    from nanobot.smartlight.hezhou_service import (
        _format_lamp_preview_state,
        _format_relay_preview_state,
    )

    # 1. Lit lamp whose controller omits dimming_value while catalog dimming_value=0 -> 开（调光未上报） (never 开 0%!)
    assert _format_lamp_preview_state({
        "is_online": 1, "restored": False, "is_switch_on": 1,
        "live_dimming": None, "live_active_w": 146.7, "dimming_value": 0,
    }) == "开（调光未上报）"
    # 2. Lit lamp with reported dimming 70% -> 开 70%
    assert _format_lamp_preview_state({
        "is_online": 1, "restored": False, "is_switch_on": 1,
        "live_dimming": 70, "live_active_w": 98.2, "dimming_value": 70,
    }) == "开 70%"
    # 3. Offline / unreported lamp -> 离线/待核 (never 关 100%!)
    assert _format_lamp_preview_state({
        "is_online": 0, "restored": False, "is_switch_on": 0,
        "live_dimming": None, "live_active_w": None, "dimming_value": 100,
    }) == "离线/待核"
    # 4. Online switched-off lamp -> 关 (never 关 100%!)
    assert _format_lamp_preview_state({
        "is_online": 1, "restored": False, "is_switch_on": 0,
        "live_dimming": 0, "live_active_w": 0.0, "dimming_value": 100,
    }) == "关"
    # 5. Relay label and live contactor state
    assert relay_label(1, "1") == "支路1"
    assert _format_relay_preview_state({
        "rturelay_number": 1, "is_enabled": 1, "relay_patrol_fresh": True,
        "on_relay_ids": "1,2", "off_relay_ids": "3", "relay_ids": "1,2,3", "relay_isps": "45.53,0,0",
    }) == "当前合闸（45.53A）"
    assert _format_relay_preview_state({
        "rturelay_number": 1, "is_enabled": 1, "relay_patrol_fresh": True,
        "on_relay_ids": "", "off_relay_ids": "1", "relay_ids": "1", "relay_isps": "33.99",
    }) == "分闸反馈待核（33.99A）"



















"""Comprehensive MockTransport tests for HezhouSmartLightService, SQL rules, `:5100`, XLSX, OpsLedger & Events."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import datetime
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
    build_xlsx_bytes,
    canvas_focus_from_tool_call,
    sql_ilike_contains,
    sql_quote,
)
from nanobot.smartlight.hezhou_service import _resolve_coord
from nanobot.smartlight.hezhou_sql import Q2_1_ALL_CABINETS, build_q2_3_causal_topology_sql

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
        max_rows = int(body["max_rows"])
        assert 1 <= max_rows <= 500
        assert "sl." in sql
        # Guard against unprefixed tables or forbidden date cast trap
        assert "read_date_time::date" not in sql
        recorded.append(body)

        req_id = str(body.get("request_id") or "")

        # Q1.1 Unified Cockpit Summary
        if "yesterday_total_kwh" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rowcount": 1,
                    "rows": [
                        {
                            "sun_date": "2026-12-26",
                            "sunrise_time": "7:15",
                            "sunset_time": "17:53",
                            "is_daytime_cut": True,
                            "cabinet_total": 131,
                            "rtu_total": 131,
                            "rtu_disabled": 2,
                            "rtu_online": 128,
                            "rtu_offline": 1,
                            "street_total": 99,
                            "pole_total": 6276,
                            "controller_total": 6276,
                            "lamp_total": 11454,
                            "total_rated_kw": 1227.05,
                            "main_road_lamps": 6276,
                            "aux_road_lamps": 4615,
                            "sidewalk_lamps": 375,
                            "landscape_lamps": 188,
                            "open_rate_date": "2026-12-25",
                            "open_rate_pct": 98.52,
                            "lamp_count": 11454,
                            "plan_open_count": 11432,
                            "open_count": 8393,
                            "abnormal_close_count": 126,
                            "non_calc_count": 2913,
                            "online_rate_date": "2026-12-25",
                            "online_rate_pct": 91.1,
                            "alone_lamp_control_count": 6276,
                            "online_count": 5330,
                            "online_lamp_count": 8854,
                            "total_plans": 31,
                            "active_plans": 31,
                            "raw_rtu_alarms": 76,
                            "active_rtu_alarms": 74,
                            "recovered_rtu_alarms": 2,
                            "raw_lamp_report_alarms": 1015,
                            "lamp_offline_noise": 447,
                            "actionable_lamp_report_alarms": 568,
                            "self_recovered_lamp_alarms": 118,
                            "fault_rtu_clusters": 53,
                            "yesterday_total_kwh": 6842.5,
                            "latest_energy_date": "2026-12-25",
                        }
                    ],
                },
            )

        # Q1.2 & Q5.1 Street Rates & Q_STREETS_CATALOG
        if "prev_7d_open_pct" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_id": "st1061681277387153408",
                            "street_name": "桃源路",
                            "pole_count": 61,
                            "report_date": "2026-12-25",
                            "lamp_count": 124,
                            "open_count": 0,
                            "abnormal_close_count": 111,
                            "latest_open_pct": 0.0,
                            "prev_7d_open_pct": 96.4,
                            "open_delta_pct": -96.4,
                            "latest_online_pct": 95.08,
                            "prev_7d_online_pct": 95.5,
                            "online_delta_pct": -0.42,
                        },
                        {
                            "street_id": "st-xhw",
                            "street_name": "潇贺大道西段",
                            "pole_count": 452,
                            "report_date": "2026-12-25",
                            "lamp_count": 769,
                            "open_count": 762,
                            "abnormal_close_count": 2,
                            "latest_open_pct": 99.1,
                            "prev_7d_open_pct": 99.0,
                            "open_delta_pct": 0.1,
                            "latest_online_pct": 97.2,
                            "prev_7d_online_pct": 97.0,
                            "online_delta_pct": 0.2,
                        },
                    ],
                },
            )

        if "effective_eval_lamps" in sql or "st_assets" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_id": "st1061681277387153408",
                            "street_name": "桃源路",
                            "pole_count": 61,
                            "lamp_count": 124,
                            "plan_open_count": 124,
                            "open_count": 0,
                            "abnormal_close_count": 111,
                            "non_calc_count": 13,
                            "open_rate_pct": 0.0,
                            "online_rate_pct": 95.08,
                        },
                        {
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "pole_count": 262,
                            "lamp_count": 578,
                            "plan_open_count": 578,
                            "open_count": 570,
                            "abnormal_close_count": 3,
                            "non_calc_count": 5,
                            "open_rate_pct": 99.48,
                            "online_rate_pct": 98.1,
                        },
                        {
                            "street_id": "st-xhw",
                            "street_name": "潇贺大道西段",
                            "pole_count": 452,
                            "lamp_count": 769,
                            "plan_open_count": 769,
                            "open_count": 762,
                            "abnormal_close_count": 2,
                            "non_calc_count": 5,
                            "open_rate_pct": 99.1,
                            "online_rate_pct": 97.2,
                        },
                    ],
                },
            )

        # Q2.1 All Cabinets
        if "coord_anomaly" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_id": "cab-0084",
                            "control_cabinet_code": "0084",
                            "control_cabinet_name": "桃源路1#箱变",
                            "rtu_id": "rtu-0084",
                            "rtu_code": "07740084",
                            "rtu_name": "桃源路1#箱变",
                            "street_id": "st1061681277387153408",
                            "street_name": "桃源路",
                            "gcj_lng": 111.5542,
                            "gcj_lat": 24.4126,
                            "coord_anomaly": False,
                            "online_state": "online",
                            "u_a": 228.1,
                            "u_b": 229.0,
                            "u_c": 227.5,
                            "i_a": 0.0,
                            "i_b": 0.0,
                            "i_c": 0.0,
                            "total_current_a": 0.0,
                            "last_patrol_time": "2026-12-26 13:15:00",
                            "pole_count": 61,
                            "lamp_count": 124,
                            "active_rtu_alarms": 2,
                            "rtu_alarm_names": "回路欠电流",
                            "downstream_lamp_faults": 55,
                            "relay_total": 3,
                            "relay_enabled_cnt": 1,
                            "ext_power_cnt": 0,
                        },
                        {
                            "control_cabinet_id": "cab-0001",
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "rtu_id": "rtu-0001",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "gcj_lng": 0.0,  # Anomaly coordinate -> should normalize safely!
                            "gcj_lat": 0.0,
                            "coord_anomaly": True,
                            "online_state": "online",
                            "u_a": 222.8,
                            "u_b": 223.1,
                            "u_c": 222.5,
                            "i_a": 14.2,
                            "i_b": 13.8,
                            "i_c": 14.0,
                            "total_current_a": 42.0,
                            "last_patrol_time": "2026-12-26 13:20:00",
                            "pole_count": 68,
                            "lamp_count": 136,
                            "active_rtu_alarms": 0,
                            "rtu_alarm_names": "",
                            "downstream_lamp_faults": 0,
                            "relay_total": 4,
                            "relay_enabled_cnt": 4,
                            "ext_power_cnt": 1,
                        },
                    ],
                },
            )

        # Q2.2 Poles with JSON_AGG arms
        if "JSON_AGG" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "lamp_post_id": "lp-ty-001",
                            "lamp_post_code": "桃源路001",
                            "lamp_post_number": 1,
                            "street_id": "st1061681277387153408",
                            "street_name": "桃源路",
                            "control_cabinet_id": "cab-0084",
                            "control_cabinet_code": "0084",
                            "control_cabinet_name": "桃源路1#箱变",
                            "rtu_id": "rtu-0084",
                            "rtu_code": "07740084",
                            "gcj_lng": 111.5548,
                            "gcj_lat": 24.4129,
                            "arm_count": 2,
                            "live_online_arms": 0,
                            "last_lit_arms": 0,
                            "total_rated_w": 200.0,
                            "last_energized_v": 0.0,
                            "last_energized_i": 0.0,
                            "last_energized_w": 0.0,
                            "last_telemetry_time": "2026-12-25 23:40:00",
                            "active_alarm_count": 1,
                            "active_alarm_names": "进缆无电故障",
                            "arms": [
                                {
                                    "alone_lamp_id": "al-ty-1",
                                    "arm_no": 1,
                                    "lamp_effect_id": "le934271148199780353",
                                    "lamp_effect_name": "主道灯",
                                    "rated_w": 140.0,
                                    "is_online": 0,
                                    "is_switch_on": 0,
                                    "dimming_value": 0,
                                    "voltage_v": 0.0,
                                    "current_a": 0.0,
                                    "active_power_w": 0.0,
                                    "cop_date": "2026-12-25 23:40:00",
                                },
                                {
                                    "alone_lamp_id": "al-ty-2",
                                    "arm_no": 2,
                                    "lamp_effect_id": "le934271148199780354",
                                    "lamp_effect_name": "辅道灯",
                                    "rated_w": 60.0,
                                    "is_online": 0,
                                    "is_switch_on": 0,
                                    "dimming_value": 0,
                                    "voltage_v": 0.0,
                                    "current_a": 0.0,
                                    "active_power_w": 0.0,
                                    "cop_date": "2026-12-25 23:40:00",
                                },
                            ],
                        },
                        {
                            "lamp_post_id": "lp-pa-002",
                            "lamp_post_code": "平安西路002",
                            "lamp_post_number": 2,
                            "street_id": "st-pa",
                            "street_name": "平安西路",
                            "control_cabinet_id": "cab-0065",
                            "control_cabinet_code": "0065",
                            "control_cabinet_name": "平安西路2#明华酒店",
                            "rtu_id": "rtu-0065",
                            "rtu_code": "07740065",
                            "gcj_lng": 111.567237,
                            "gcj_lat": 24.400836,
                            "arm_count": 2,
                            "live_online_arms": 0,
                            "last_lit_arms": 2,
                            "total_rated_w": 140.0,
                            "last_energized_v": 239.1,
                            "last_energized_i": 0.63,
                            "last_energized_w": 138.4,
                            "last_telemetry_time": "2026-12-25 23:55:00",
                            "active_alarm_count": 0,
                            "active_alarm_names": "",
                            "arms": [
                                {
                                    "alone_lamp_id": "al-pa-1",
                                    "arm_no": 1,
                                    "lamp_effect_id": "le934271148199780353",
                                    "lamp_effect_name": "主道灯",
                                    "rated_w": 90.0,
                                    "is_online": 0,
                                    "is_switch_on": 100,
                                    "dimming_value": 100,
                                    "voltage_v": 239.1,
                                    "current_a": 0.41,
                                    "active_power_w": 89.2,
                                    "cop_date": "2026-12-25 23:55:00",
                                },
                                {
                                    "alone_lamp_id": "al-pa-2",
                                    "arm_no": 2,
                                    "lamp_effect_id": "le934271148199780354",
                                    "lamp_effect_name": "辅道灯",
                                    "rated_w": 50.0,
                                    "is_online": 0,
                                    "is_switch_on": 100,
                                    "dimming_value": 100,
                                    "voltage_v": 239.1,
                                    "current_a": 0.22,
                                    "active_power_w": 49.2,
                                    "cop_date": "2026-12-25 23:55:00",
                                },
                            ],
                        },
                    ],
                },
            )

        # Q2.3 9-Layer Causal Topology
        if "diagnosis_verdict" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "cabinet_street_name": "桃源路",
                            "control_cabinet_id": "cab-0084",
                            "control_cabinet_code": "0084",
                            "control_cabinet_name": "桃源路1#箱变",
                            "rtu_id": "rtu-0084",
                            "rtu_code": "07740084",
                            "rtu_name": "桃源路1#箱变",
                            "rtu_state": "online",
                            "u_a": 228.1,
                            "u_b": 229.0,
                            "u_c": 227.5,
                            "rtu_alarm_cnt": 2,
                            "active_rtu_alarms": "回路欠电流",
                            "rturelay_id": "rel-0084-1",
                            "rturelay_number": 1,
                            "rturelay_name": "支路1",
                            "relay_enabled": 0,
                            "external_power_flag": 0,
                            "road_switch_id": "rs-0084-1",
                            "road_switch_number": 1,
                            "rturoad_id": "rd-0084-1",
                            "rturoad_number": 1,
                            "rturoad_name": "回路1",
                            "phase": "A相",
                            "rated_current_a": 25.0,
                            "live_loop_current_a": 0.0,
                            "live_relay_on": 0,
                            "leak_current_ma": 2.1,
                            "downstream_poles": 55,
                            "downstream_controllers": 55,
                            "downstream_lamps": 111,
                            "loop_rated_w": 15540.0,
                            "unlit_lamps": 111,
                            "alarm_lamps": 55,
                            "power_or_dark_alarm_lamps": 55,
                            "hw_fault_lamps": 0,
                            "diagnosis_verdict": "RELAY_DISABLED_UNLIT",
                        }
                    ],
                },
            )

        # Q3.1 Dual-arm effects on target street/pole
        if "last_measured_kw" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "lamp_effect_id": "le934271148199780353",
                            "lamp_effect_name": "主道灯",
                            "pole_count": 262,
                            "controller_count": 262,
                            "lamp_count": 262,
                            "total_rated_w": 39030.0,
                            "total_rated_kw": 39.03,
                            "avg_lamp_w": 149.0,
                            "last_lit_lamps": 260,
                            "last_measured_kw": 38.5,
                        },
                        {
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "lamp_effect_id": "le934271148199780354",
                            "lamp_effect_name": "辅道灯",
                            "pole_count": 262,
                            "controller_count": 262,
                            "lamp_count": 262,
                            "total_rated_w": 38970.0,
                            "total_rated_kw": 38.97,
                            "avg_lamp_w": 148.7,
                            "last_lit_lamps": 259,
                            "last_measured_kw": 38.1,
                        },
                        {
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "lamp_effect_id": "le934271148203974656",
                            "lamp_effect_name": "人行道",
                            "pole_count": 54,
                            "controller_count": 54,
                            "lamp_count": 54,
                            "total_rated_w": 8040.0,
                            "total_rated_kw": 8.04,
                            "avg_lamp_w": 148.9,
                            "last_lit_lamps": 54,
                            "last_measured_kw": 7.9,
                        },
                    ],
                },
            )

        # Q3.2 Associated relays & blast radius
        if "cross_street_poles" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "rtu_id": "rtu-0001",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "control_cabinet_id": "cab-0001",
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "rturelay_id": "rel-1",
                            "rturelay_number": 1,
                            "rturelay_name": "支路1",
                            "is_enabled": 1,
                            "external_power_flag": 0,
                            "target_street_poles": 130,
                            "target_street_lamps": 260,
                            "cross_street_poles": 0,
                            "cross_street_names": None,
                            "target_rated_w": 39000.0,
                        },
                        {
                            "rtu_id": "rtu-0001",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "control_cabinet_id": "cab-0001",
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "rturelay_id": "rel-4",
                            "rturelay_number": 4,
                            "rturelay_name": "支路4(智慧合杆常电)",
                            "is_enabled": 1,
                            "external_power_flag": 1,
                            "target_street_poles": 12,
                            "target_street_lamps": 24,
                            "cross_street_poles": 0,
                            "cross_street_names": None,
                            "target_rated_w": 3600.0,
                        },
                    ],
                },
            )

        # Q3.3 Street plans via control_unit_filter & strat_time_type
        if "strat_time_type" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_name": "景观大道",
                            "onoff_plan_id": "plan-jg-4",
                            "onoff_plan_name": "4景观大道22点关辅道",
                            "is_enable": 1,
                            "step_index": 1,
                            "start_time": "22:00",
                            "strat_time_type": 0,
                            "dimming_pct": 80,
                            "action_label": "调光 80%",
                            "target_effects": "主道灯",
                        },
                        {
                            "street_name": "景观大道",
                            "onoff_plan_id": "plan-jg-4",
                            "onoff_plan_name": "4景观大道22点关辅道",
                            "is_enable": 1,
                            "step_index": 2,
                            "start_time": "22:30",
                            "strat_time_type": 0,
                            "dimming_pct": 50,
                            "action_label": "调光 50%",
                            "target_effects": "辅道灯",
                        },
                    ],
                },
            )

        # Q4.1 3-Stage Alarm Noise-Reduction Funnel
        if "stage1_combined_raw_total" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "rtu_raw_total": 76,
                            "rtu_self_recovered": 2,
                            "rtu_active_alarms": 74,
                            "lamp_live_self_recovered": 118,
                            "lamp_report_raw_total": 1015,
                            "stage1_combined_raw_total": 1209,
                            "stage2_disabled_cabinet_noise": 22,
                            "stage2_daytime_offline_filtered": 49,
                            "stage2_chronic_offline_batch": 398,
                            "stage3_lamps_absorbed_into_cabinet_clusters": 446,
                            "stage3_cabinet_root_cause_clusters": 66,
                            "stage3_isolated_single_lamp_faults": 100,
                        }
                    ],
                },
            )

        # Q4.2 Cabinet Root-Cause Clusters
        if "cluster_severity" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_id": "cab-0085",
                            "control_cabinet_code": "0085",
                            "control_cabinet_name": "江北路2#贺州税务局",
                            "rtu_id": "rtu-0085",
                            "rtu_code": "07740085",
                            "rtu_name": "江北路2#贺州税务局",
                            "street_name": "江北路",
                            "cluster_severity": "HIGH_LOOP_OPEN_OUTAGE",
                            "rtu_alarm_count": 1,
                            "rtu_alarm_types": "回路断路",
                            "correlated_lamp_alarms": 52,
                            "affected_poles": 27,
                            "correlated_lamp_fault_types": "进缆无电故障、灯源异常灭灯",
                            "sample_poles": "江北路001, 江北路002, 江北路003",
                            "first_occur_time": "2026-12-25 20:15:00",
                            "latest_seen_time": "2026-12-25 23:50:00",
                        },
                        {
                            "control_cabinet_id": "cab-0072",
                            "control_cabinet_code": "0072",
                            "control_cabinet_name": "潇贺大道5#半角山",
                            "rtu_id": "rtu-0072",
                            "rtu_code": "07740072",
                            "rtu_name": "潇贺大道5#半角山",
                            "street_name": "潇贺大道",
                            "cluster_severity": "CRITICAL_LEAKAGE",
                            "rtu_alarm_count": 2,
                            "rtu_alarm_types": "支路漏电报警、回路欠电流",
                            "correlated_lamp_alarms": 8,
                            "affected_poles": 5,
                            "correlated_lamp_fault_types": "灯源异常灭灯",
                            "sample_poles": "潇贺大道101, 潇贺大道102",
                            "first_occur_time": "2026-12-25 21:00:00",
                            "latest_seen_time": "2026-12-25 23:58:00",
                        },
                    ],
                },
            )

        # Q4.3 Isolated & Self-Recovered Alarms
        if "ACTIVE_ISOLATED_FAULT" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "alarm_id": "LR-5001",
                            "item_category": "ACTIVE_ISOLATED_FAULT",
                            "hitch_dic_id": "htch019",
                            "hitch_name": "灯源故障",
                            "street_name": "建设路",
                            "lamp_post_code": "建设路018",
                            "lamp_effect_name": "主道灯",
                            "rtu_name": "建设路2#控制箱",
                            "occur_time": "2026-12-25 21:10:00",
                            "last_seen_time": "2026-12-25 23:45:00",
                        },
                        {
                            "alarm_id": "LA-8001",
                            "item_category": "SELF_RECOVERED",
                            "hitch_dic_id": "htch042",
                            "hitch_name": "单灯欠压",
                            "street_name": "八达路",
                            "lamp_post_code": "八达路009",
                            "lamp_effect_name": "辅道灯",
                            "rtu_name": "八达路1#控制箱",
                            "occur_time": "2026-12-24 22:00:00",
                            "last_seen_time": "2026-12-25 19:10:00",
                        },
                    ],
                },
            )

        # Q5.2 Deduplicated Energy Anomalies
        if "energy_anomaly_type" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_code": "0046",
                            "control_cabinet_name": "前进路控制箱",
                            "rtu_id": "rtu-0046",
                            "rtu_code": "07740046",
                            "rtu_name": "前进路控制箱",
                            "street_name": "前进路",
                            "target_date": "2026-12-25",
                            "yesterday_kwh": 18.8,
                            "prior_7d_avg_kwh": 70.0,
                            "delta_kwh": -51.2,
                            "delta_pct": -73.1,
                            "energy_anomaly_type": "DROP_GT_50PCT",
                        },
                        {
                            "control_cabinet_code": "0035",
                            "control_cabinet_name": "建设路11#金泰花园",
                            "rtu_id": "rtu-0035",
                            "rtu_code": "07740035",
                            "rtu_name": "建设路11#金泰花园",
                            "street_name": "建设路",
                            "target_date": "2026-12-25",
                            "yesterday_kwh": 132.4,
                            "prior_7d_avg_kwh": 76.23,
                            "delta_kwh": 56.17,
                            "delta_pct": 73.7,
                            "energy_anomaly_type": "SPIKE_GT_50PCT",
                        },
                    ],
                },
            )

        # Period energy tool query
        if "period_kwh" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "street_name": "景观大道",
                            "period_kwh": 612.4,
                            "days_reported": 7,
                        }
                    ],
                },
            )

        # Daily energy tool query
        if "avg_nonzero_kwh" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "report_date": "2026-12-25",
                            "rtu_code": "07740046",
                            "control_cabinet_code": "0046",
                            "control_cabinet_name": "前进路控制箱",
                            "daily_kwh": 18.8,
                            "avg_kwh": 70.0,
                        }
                    ],
                },
            )

        # Unified raw alarms tool query
        if "db_disposed_or_recovered" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "alarm_id": "RA-101",
                            "source": "rtu",
                            "hitch_dic_id": "htch012",
                            "alarm_type": "回路断路",
                            "device_code": "07740085",
                            "device_name": "江北路2#贺州税务局",
                            "road_name": "江北路",
                            "occur_time": "2026-12-25 20:15:00",
                            "db_disposed_or_recovered": 0,
                            "alarm_info": "支路1回路断路",
                        },
                        {
                            "alarm_id": "LR-5001",
                            "source": "lamp",
                            "hitch_dic_id": "htch019",
                            "alarm_type": "灯源故障",
                            "device_code": "建设路018",
                            "device_name": "建设路2#控制箱",
                            "road_name": "建设路",
                            "occur_time": "2026-12-25 21:10:00",
                            "db_disposed_or_recovered": 0,
                            "alarm_info": "主道灯功率0W",
                        },
                    ],
                },
            )

        # Resolve lamps for propose_operation / act_canvas_control
        if "AS post_code" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "lamp_id": "al-jg-001-m",
                            "post_id": "lp-jg-001",
                            "post_code": "景观大道001",
                            "post_number": 1,
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "effect_id": "le934271148199780353",
                            "effect_name": "主道灯",
                            "rated_w": 150.0,
                            "is_online": 0,
                            "is_switch_on": 100,
                            "dimming_value": 100,
                            "power_curb": 0,
                        },
                        {
                            "lamp_id": "al-jg-001-a",
                            "post_id": "lp-jg-001",
                            "post_code": "景观大道001",
                            "post_number": 1,
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "effect_id": "le934271148199780354",
                            "effect_name": "辅道灯",
                            "rated_w": 150.0,
                            "is_online": 0,
                            "is_switch_on": 100,
                            "dimming_value": 100,
                            "power_curb": 0,
                        },
                        {
                            "lamp_id": "al-jg-001-s",
                            "post_id": "lp-jg-001",
                            "post_code": "景观大道001",
                            "post_number": 1,
                            "street_id": "st-jg",
                            "street_name": "景观大道",
                            "effect_id": "le934271148203974656",
                            "effect_name": "人行道",
                            "rated_w": 60.0,
                            "is_online": 0,
                            "is_switch_on": 100,
                            "dimming_value": 100,
                            "power_curb": 0,
                        },
                    ],
                },
            )

        # Resolve RTU relays for rtu.switch
        if "rl.external_power_flag" in sql and "on_relay_ids" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "rtu_id": "rtu-0001",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "control_cabinet_id": "cab-0001",
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "online_state": "online",
                            "on_relay_ids": "1,4",
                            "rturelay_id": "rel-1",
                            "rturelay_number": 1,
                            "rturelay_name": "支路1",
                            "is_enabled": 1,
                            "external_power_flag": 0,
                        },
                        {
                            "rtu_id": "rtu-0001",
                            "rtu_code": "07740001",
                            "rtu_name": "景观大道1#49号杆",
                            "control_cabinet_id": "cab-0001",
                            "control_cabinet_code": "0001",
                            "control_cabinet_name": "景观大道1#49号杆",
                            "online_state": "online",
                            "on_relay_ids": "1,4",
                            "rturelay_id": "rel-4",
                            "rturelay_number": 4,
                            "rturelay_name": "支路4(24h常电)",
                            "is_enabled": 1,
                            "external_power_flag": 1,
                        },
                    ],
                },
            )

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
                    "total": 1241,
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
    res_exec = await svc.execute_operation(prop_lamp)
    assert res_exec.status == "applied"
    assert res_exec.receipt_code is not None and res_exec.receipt_code.startswith("REHEARSAL-")
    assert "预演回执（实控开关未开启，未动现场电闸）" in res_exec.message

    # RTU switch protects 24h external_power_flag relay 4
    prop_rtu = await svc.propose_operation(
        "rtu.switch",
        {"rtu_code": "07740001", "action": "off", "exclude_ext_power": True},
    )
    assert prop_rtu.params["relays"] == [1]
    assert any("24小时外接电" in w for w in prop_rtu.warnings)

    assert len(sql_calls) > 10


async def test_hezhou_all_8_canvas_rpcs_ops_ledger_persistence_and_live_dispatch(tmp_path: Path) -> None:
    sql_transport, _ = _make_sql_mock()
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
    assert brief["source_mode"] == "live"
    assert brief["live_control"] is False
    assert brief["clock"] == {"date": "2026-12-26", "sunrise": "07:15", "sunset": "17:53", "is_daytime_cut": True}
    assert brief["scale"]["roads"] == 99
    assert brief["scale"]["cabinets"] == 131
    assert brief["scale"]["rtus_online"] == 128
    assert brief["scale"]["poles"] == 6276
    assert brief["scale"]["lamps"] == 11454
    assert brief["kpis"]["open_rate_pct"] == 98.52
    assert brief["kpis"]["raw_alarms"] == 1209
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
    assert any(r["protected_24h"] is True for r in sim["relays"])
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
    assert "预演回执（实控开关未开启，未动现场电闸）" in conf["result"]["message"]
    assert smartweb_writes == []  # Hardware untouched!

    with pytest.raises(SmartLightConflictError):
        await svc.act_canvas_control(step="confirm", operation_id=op_id, target="景观大道")

    rev = await svc.act_canvas_control(step="revert", operation_id=op_id, target="景观大道")
    assert rev["stage"] == "reverted"
    assert rev["rehearsal"] is True

    # 5 & 6. Alarms Funnel & Disposal Persistence across restarts!
    alarms_before = await svc.get_canvas_alarms(filter="all")
    assert alarms_before["funnel"]["raw_total"] == 1209
    assert alarms_before["funnel"]["daytime_or_transient_filtered"] == 71
    assert alarms_before["funnel"]["chronic_comm_offline"] == 398
    assert alarms_before["funnel"]["self_recovered"] == 120
    assert alarms_before["funnel"]["clustered_lamp_alarms"] == 446
    assert alarms_before["funnel"]["active_clusters"] == 2  # 2 sample rows in Q4.2 mock

    disp_rec = await svc.dispose_canvas_alarms(recovered_only=True)
    assert disp_rec["disposed_count"] == 1
    disp_cab = await svc.dispose_canvas_alarms(event_ids=["CAB-07740085"])
    assert disp_cab["disposed_count"] == 1
    assert disp_cab["raw_archived"] == 53
    svc.ledger.close()

    # Reopen a fresh HezhouSmartLightService on the same tmp_path -> disposals survived!
    svc_reopened = HezhouSmartLightService(
        _hezhou_config(allow_live_control=True),
        data_dir=tmp_path,
        sql_transport=sql_transport,
        diagnosis_transport=diag_transport,
        smartweb_transport=httpx.MockTransport(smartweb_handler),
        clock=lambda: NOW_HEZHOU,
    )
    alarms_after = await svc_reopened.get_canvas_alarms(filter="cabinet")
    cab_0085 = next(c for c in alarms_after["clusters"] if c["event_id"] == "CAB-07740085")
    assert cab_0085["disposed"] is True
    assert cab_0085["disposed_at"] is not None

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
    assert live_conf["result"]["receipt_code"].startswith("LIVE-")
    assert smartweb_writes[-1][0] == "/singlelamp/switch"
    sent_params = json.loads(smartweb_writes[-1][1]["paramList"])
    assert sent_params == [
        {
            "lampPostLampEffectId": "le934271148199780354",
            "lampPostOperationMode": "ON",
            "lampPostEnergyMode": "DIMMING",
            "lampPostDimmingValue": "50",
        }
    ]

    # 7. Audit RPC & `:5100` graceful fallback on timeout
    audit = await svc_reopened.get_canvas_audit(chart_mode="energy", health_node="power_deviation")
    assert len(audit["rate_ranking"]) == 2
    assert audit["rate_ranking"][0]["road"] == "桃源路"
    assert audit["energy_anomalies"][0]["flag"] == "drop"
    assert audit["energy_anomalies"][1]["flag"] == "spike"
    assert audit["health_detail"] is not None
    assert audit["health_detail"]["node"] == "power_deviation"
    assert audit["health_detail"]["rows"][0]["灯杆编号"] == "爱莲西路001"
    assert any("pageNum=1" in u and "pageSize=" in u for u in diag_urls)

    timeout_diag, _ = _make_diag_mock(fail_timeout=True)
    svc_fallback = HezhouSmartLightService(
        _hezhou_config(),
        sql_transport=sql_transport,
        diagnosis_transport=timeout_diag,
        clock=lambda: NOW_HEZHOU,
    )
    audit_fb = await svc_fallback.get_canvas_audit(chart_mode="energy", health_node="rtu_energy")
    assert len(audit_fb["energy_anomalies"]) == 2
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
        ("smartlight_schedule", {"road": "景观大道"}, {"summary": "时间表", "records": []}, "briefing"),
        ("smartlight_query_poles", {"pole_code": "平安西路002"}, {"summary": "单灯", "records": [{"道路": "平安西路", "灯杆编号": "平安西路002"}]}, "topology"),
        ("smartlight_rtu_status", {"rtu_code": "07740084"}, {"summary": "RTU", "records": []}, "topology"),
        ("smartlight_diagnose_dark_area", {}, {"summary": "已完成「桃源路」9层供电拓扑黑灯根因诊断", "records": []}, "topology"),
        ("smartlight_propose_operation", {"kind": "lamp.control", "street": "景观大道"}, {"summary": "控灯预览", "records": []}, "control"),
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
    assert "downstream_pole_count" in Q2_1_ALL_CABINETS
    assert "downstream_fault_poles" in Q2_1_ALL_CABINETS

    # build_q2_3_causal_topology_sql must use AND (never OR) when both cabinet_codes and road are supplied!
    both_sql = build_q2_3_causal_topology_sql(cabinet_codes=["07740120"], road="江北路")
    assert " AND " in both_sql
    assert ") OR (s.street_name" not in both_sql

    recorded_q23_sqls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])

        if "yesterday_total_kwh" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "sun_date": "2026-12-26",
                            "sunrise_time": "07:15",
                            "sunset_time": "17:53",
                            "is_daytime_cut": True,
                        }
                    ],
                },
            )

        if "st_assets" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_id": "st-jb",
                            "street_name": "江北路",
                            "pole_count": 81,
                            "lamp_count": 152,
                            "open_rate_pct": 62.5,
                            "abnormal_close_count": 60,
                        }
                    ],
                },
            )

        if "coord_anomaly" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_id": "cab-0021",
                            "control_cabinet_code": "0021",
                            "control_cabinet_name": "贺州大道3#土地局门口",
                            "rtu_id": "rtu-0021",
                            "rtu_code": "07740021",
                            "rtu_name": "贺州大道3#土地局门口",
                            "street_id": "st-hzdd",
                            "street_name": "贺州大道",
                            "gcj_lng": 111.5512,
                            "gcj_lat": 24.4118,
                            "coord_anomaly": False,
                            "online_state": "online",
                            "u_a": 229.4,
                            "u_b": 228.9,
                            "u_c": 229.1,
                            "i_a": 8.4,
                            "i_b": 7.9,
                            "i_c": 8.1,
                            "total_current_a": 24.4,
                            "last_patrol_time": "2026-12-26 13:20:00",
                            "pole_count": 67,
                            "downstream_pole_count": 67,
                            "downstream_fault_poles": 6,
                            "lamp_count": 128,
                            "active_rtu_alarms": 0,
                            "rtu_alarm_names": "",
                            "downstream_lamp_faults": 6,
                            "relay_total": 3,
                            "relay_enabled_cnt": 3,
                            "ext_power_cnt": 0,
                        },
                        {
                            "control_cabinet_id": "cab-0085",
                            "control_cabinet_code": "0085",
                            "control_cabinet_name": "江北路2#贺州税务局",
                            "rtu_id": "rtu-0085",
                            "rtu_code": "07740085",
                            "rtu_name": "江北路2#贺州税务局",
                            "street_id": "st-jb",
                            "street_name": "江北路",
                            "gcj_lng": 111.5535,
                            "gcj_lat": 24.4132,
                            "coord_anomaly": False,
                            "online_state": "online",
                            "u_a": 228.7,
                            "u_b": 228.5,
                            "u_c": 228.4,
                            "i_a": 0.0,
                            "i_b": 6.2,
                            "i_c": 0.0,
                            "total_current_a": 6.2,
                            "last_patrol_time": "2026-12-26 13:21:00",
                            "pole_count": 93,
                            "downstream_pole_count": 93,
                            "downstream_fault_poles": 60,
                            "lamp_count": 155,
                            "active_rtu_alarms": 1,
                            "rtu_alarm_names": "回路断路",
                            "downstream_lamp_faults": 52,
                            "relay_total": 3,
                            "relay_enabled_cnt": 3,
                            "ext_power_cnt": 0,
                        },
                        {
                            "control_cabinet_id": "cab-0120",
                            "control_cabinet_code": "0120",
                            "control_cabinet_name": "利群巷（人民路交口）",
                            "rtu_id": "rtu-0120",
                            "rtu_code": "07740120",
                            "rtu_name": "利群巷（人民路交口）",
                            "street_id": "st-jb",
                            "street_name": "江北路",
                            "gcj_lng": 111.5561,
                            "gcj_lat": 24.4148,
                            "coord_anomaly": False,
                            "online_state": "online",
                            "u_a": 238.0,
                            "u_b": 237.0,
                            "u_c": 237.4,
                            "i_a": 0.0,
                            "i_b": 0.0,
                            "i_c": 0.0,
                            "total_current_a": 0.0,
                            "last_patrol_time": "2026-12-26 13:22:00",
                            "pole_count": 0,
                            "downstream_pole_count": 0,
                            "downstream_fault_poles": 0,
                            "lamp_count": 0,
                            "active_rtu_alarms": 0,
                            "rtu_alarm_names": "",
                            "downstream_lamp_faults": 0,
                            "relay_total": 3,
                            "relay_enabled_cnt": 3,
                            "ext_power_cnt": 0,
                        },
                    ],
                },
            )

        if "JSON_AGG" in sql:
            all_jb_poles = [
                {
                    "lamp_post_id": "lp-jb-021",
                    "lamp_post_code": "江北路021",
                    "lamp_post_number": 21,
                    "street_id": "st-jb",
                    "street_name": "江北路",
                    "control_cabinet_id": "cab-0021",
                    "control_cabinet_code": "0021",
                    "control_cabinet_name": "贺州大道3#土地局门口",
                    "rtu_id": "rtu-0021",
                    "rtu_code": "07740021",
                    "gcj_lng": 111.5515,
                    "gcj_lat": 24.4120,
                    "arm_count": 1,
                    "live_online_arms": 0,
                    "last_lit_arms": 0,
                    "total_rated_w": 120.0,
                    "last_energized_v": 225.0,
                    "last_energized_i": 0.0,
                    "last_energized_w": 0.0,
                    "last_telemetry_time": "2026-12-25 23:40:00",
                    "active_alarm_count": 1,
                    "active_alarm_names": "灯源故障",
                    "arms": [
                        {
                            "alone_lamp_id": "al-jb-021-1",
                            "arm_no": 1,
                            "lamp_effect_name": "主道灯",
                            "rated_w": 120.0,
                            "is_online": 0,
                            "is_switch_on": 0,
                            "dimming_value": 100,
                            "active_power_w": 0.0,
                        }
                    ],
                },
                {
                    "lamp_post_id": "lp-jb-085",
                    "lamp_post_code": "江北路085",
                    "lamp_post_number": 85,
                    "street_id": "st-jb",
                    "street_name": "江北路",
                    "control_cabinet_id": "cab-0085",
                    "control_cabinet_code": "0085",
                    "control_cabinet_name": "江北路2#贺州税务局",
                    "rtu_id": "rtu-0085",
                    "rtu_code": "07740085",
                    "gcj_lng": 111.5539,
                    "gcj_lat": 24.4135,
                    "arm_count": 1,
                    "live_online_arms": 0,
                    "last_lit_arms": 0,
                    "total_rated_w": 120.0,
                    "last_energized_v": 0.0,
                    "last_energized_i": 0.0,
                    "last_energized_w": 0.0,
                    "last_telemetry_time": "2026-12-25 23:40:00",
                    "active_alarm_count": 1,
                    "active_alarm_names": "进缆无电故障",
                    "arms": [
                        {
                            "alone_lamp_id": "al-jb-085-1",
                            "arm_no": 1,
                            "lamp_effect_name": "主道灯",
                            "rated_w": 120.0,
                            "is_online": 0,
                            "is_switch_on": 0,
                            "dimming_value": 0,
                            "active_power_w": 0.0,
                        }
                    ],
                },
            ]
            if "'07740120'" in sql:
                return httpx.Response(200, json={"ok": True, "rows": []})
            return httpx.Response(200, json={"ok": True, "rows": all_jb_poles})

        if "diagnosis_verdict" in sql:
            recorded_q23_sqls.append(sql)
            all_q23 = [
                {
                    "cabinet_street_name": "贺州大道",
                    "control_cabinet_id": "cab-0021",
                    "control_cabinet_code": "0021",
                    "control_cabinet_name": "贺州大道3#土地局门口",
                    "rtu_id": "rtu-0021",
                    "rtu_code": "07740021",
                    "rtu_name": "贺州大道3#土地局门口",
                    "rtu_state": "online",
                    "u_a": 229.4,
                    "u_b": 228.9,
                    "u_c": 229.1,
                    "rtu_alarm_cnt": 0,
                    "active_rtu_alarms": "",
                    "rturelay_id": "rel-0021-1",
                    "rturelay_number": 1,
                    "relay_enabled": 1,
                    "road_switch_id": "rs-0021-1",
                    "rturoad_id": "rd-0021-1",
                    "downstream_poles": 67,
                    "downstream_lamps": 128,
                    "unlit_lamps": 1,
                    "alarm_lamps": 1,
                    "diagnosis_verdict": "ISOLATED_LAMP_FAULTS",
                },
                {
                    "cabinet_street_name": "江北路",
                    "control_cabinet_id": "cab-0085",
                    "control_cabinet_code": "0085",
                    "control_cabinet_name": "江北路2#贺州税务局",
                    "rtu_id": "rtu-0085",
                    "rtu_code": "07740085",
                    "rtu_name": "江北路2#贺州税务局",
                    "rtu_state": "online",
                    "u_a": 228.7,
                    "u_b": 228.5,
                    "u_c": 228.4,
                    "rtu_alarm_cnt": 1,
                    "active_rtu_alarms": "回路断路",
                    "rturelay_id": "rel-0085-1",
                    "rturelay_number": 1,
                    "relay_enabled": 1,
                    "road_switch_id": "rs-0085-1",
                    "rturoad_id": "rd-0085-3",
                    "downstream_poles": 23,
                    "downstream_lamps": 23,
                    "unlit_lamps": 10,
                    "alarm_lamps": 10,
                    "diagnosis_verdict": "BRANCH_OR_LOOP_OUTAGE",
                },
                {
                    "cabinet_street_name": "江北路",
                    "control_cabinet_id": "cab-0120",
                    "control_cabinet_code": "0120",
                    "control_cabinet_name": "利群巷（人民路交口）",
                    "rtu_id": "rtu-0120",
                    "rtu_code": "07740120",
                    "rtu_name": "利群巷（人民路交口）",
                    "rtu_state": "online",
                    "u_a": 238.0,
                    "u_b": 237.0,
                    "u_c": 237.4,
                    "rtu_alarm_cnt": 0,
                    "active_rtu_alarms": "",
                    "rturelay_id": "rel-0120-1",
                    "rturelay_number": 1,
                    "relay_enabled": 1,
                    "road_switch_id": "rs-0120-1",
                    "rturoad_id": "rd-0120-1",
                    "downstream_poles": 0,
                    "downstream_lamps": 0,
                    "unlit_lamps": 0,
                    "alarm_lamps": 0,
                    "diagnosis_verdict": "NORMAL",
                },
            ]
            # Filter rows according to the exact SQL WHERE clause just like PostgreSQL!
            matched = [r for r in all_q23 if f"'{r['rtu_code']}'" in sql or "'江北路'" in sql]
            return httpx.Response(200, json={"ok": True, "rows": matched})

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
    assert road_topo["selected"] == {"road": "江北路", "cabinet_code": "", "search": ""}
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

    assert cab_0120_topo["selected"] == {"road": "江北路", "cabinet_code": "07740120", "search": ""}
    assert {c["rtu_code"] for c in cab_0120_topo["cabinets"]} == {"07740021", "07740085", "07740120"}
    assert len(cab_0120_topo["poles"]) == 2  # Sibling poles remain visible on the street map!

    chain_0120 = cab_0120_topo["causal_chain"]
    assert chain_0120["scope"] == "cabinet"
    assert chain_0120["focus_cabinet_code"] == "07740120"
    assert chain_0120["verdict_level"] == "healthy"
    assert "0120" in chain_0120["verdict_title"]
    assert "台账未挂载单灯控制器灯杆" in chain_0120["verdict_detail"]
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
            {
                "cabinet_id": "cab-0001",
                "cabinet_code": "0001",
                "rtu_code": "07740001",
                "name": "景观大道1#49号杆",
                "status": "online",
                "alarm_count": 0,
                "u_a": 223.0,
                "u_b": 223.1,
                "u_c": 222.8,
            }
        ],
        poles=[
            {
                "pole_id": "p1",
                "pole_code": "景观大道001",
                "road": "景观大道",
                "cabinet_code": "07740001",
                "status": "daytime_off",
                "arms": [{"effect": "主道灯", "rated_w": 150, "active_w": 0, "switch_on": False, "dimming": 100}],
            }
        ],
        causal_rows=[
            {
                "rtu_code": "07740001",
                "diagnosis_verdict": "NORMAL",
                "active_rtu_alarms": "",
                "rturelay_id": "rel-1",
                "relay_enabled": 1,
                "downstream_lamps": 2,
                "road_switch_id": "rs-1",
                "rturoad_id": "rd-1",
            }
        ],
        is_daytime_cut=True,
        scoped_to_cabinet=True,
    )
    assert healthy_with_poles["verdict_level"] == "healthy"
    assert "该配电箱及下游 1 杆供电全部正常" in healthy_with_poles["verdict_title"]
    assert all(node["status"] == "ok" for node in healthy_with_poles["nodes"])


async def test_honest_missing_coord_returns_zero_without_fake_hezhou_center_offsets() -> None:
    """Missing/zero/out-of-bounds DB coords must return (0.0, 0.0) instead of fabricated grid offsets."""
    assert _resolve_coord({}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 0.0, "gcj_lat": 0.0}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": None, "gcj_lat": None, "wgs84_lng": "", "wgs84_lat": ""}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 121.47, "gcj_lat": 31.23}) == (0.0, 0.0)
    assert _resolve_coord({"gcj_lng": 0.0, "gcj_lat": 0.0, "wgs84_lng": 111.545018, "wgs84_lat": 24.430646}) == (
        111.545018,
        24.430646,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sql = str(body["sql"])
        if "yesterday_total_kwh" in sql:
            return httpx.Response(
                200,
                json={"ok": True, "rows": [{"sun_date": "2026-12-26", "is_daytime_cut": True}]},
            )
        if "st_assets" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "street_id": "st-jb",
                            "street_name": "江北路",
                            "pole_count": 3,
                            "lamp_count": 6,
                            "open_rate_pct": 100.0,
                        }
                    ],
                },
            )
        if "coord_anomaly" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "control_cabinet_id": "cab-0087",
                            "control_cabinet_code": "0087",
                            "control_cabinet_name": "灵峰巷（变电房）",
                            "rtu_id": "rtu-0087",
                            "rtu_code": "07740087",
                            "street_name": "江北路",
                            "gcj_lng": 111.549538,
                            "gcj_lat": 24.409234,
                            "online_state": "online",
                        }
                    ],
                },
            )
        if "JSON_AGG" in sql:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "rows": [
                        {
                            "lamp_post_id": "lp-jb-1",
                            "lamp_post_code": "江北路001",
                            "street_name": "江北路",
                            "rtu_code": "07740087",
                            "gcj_lng": 111.549612,
                            "gcj_lat": 24.409301,
                            "last_lit_arms": 1,
                            "arms": [],
                        },
                        {
                            "lamp_post_id": "lp-jb-missing",
                            "lamp_post_code": "江北路景观灯001",
                            "street_name": "江北路",
                            "rtu_code": "07740087",
                            "gcj_lng": None,
                            "gcj_lat": None,
                            "wgs84_lng": 0.0,
                            "wgs84_lat": 0.0,
                            "last_lit_arms": 1,
                            "arms": [],
                        },
                    ],
                },
            )
        if "diagnosis_verdict" in sql:
            return httpx.Response(200, json={"ok": True, "rows": []})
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

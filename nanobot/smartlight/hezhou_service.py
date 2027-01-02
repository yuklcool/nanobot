"""Live Hezhou PostgreSQL + `:5100` Diagnosis + SQLite Ops Ledger SmartLightService."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, cast

import httpx
from pydantic import JsonValue

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.alarm_evidence import (
    alarm_stamp,
    cabinet_description,
    circuit_location,
    correlate,
    lamp_evidence,
    raw_alarm_breakdown,
)
from nanobot.smartlight.alarm_triage import (
    NOISE_GROUPS,
    OFFLINE_RULE,
    RULES,
    build_dimming_analysis,
    cut_window,
    is_plan_record_resolved,
    maintenance_eligible,
    noise_fix_rows,
    noise_groups,
    retention_reason,
    rule_changes,
    separate_plan_alarms,
    validate_dimming_config,
)
from nanobot.smartlight.circuit_governance import configured_alarms
from nanobot.smartlight.client import SmartWebClient
from nanobot.smartlight.coord_governance import overlay, valid_point
from nanobot.smartlight.diagnosis_client import (
    DIAGNOSIS_NODE_BY_KEY,
    FAST_DIAGNOSIS_NODES,
    METER_CHECKS,
    DiagnosisNodeSpec,
    HezhouDiagnosisClient,
    health_summary,
)
from nanobot.smartlight.directory import cabinet_matrix, cabinet_state, search_results
from nanobot.smartlight.directory import resolve_coord as _resolve_coord
from nanobot.smartlight.directory import valid_hezhou_coord as _valid_hezhou_coord
from nanobot.smartlight.electrical import (
    arm_readings,
    cabinet_wiring,
    parse_undercurrent_params,
    reading,
    relay_current,
    relay_label,
    relay_position,
    undercurrent_rule_note,
)
from nanobot.smartlight.errors import (
    SmartLightConfigError,
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
    SmartLightUnavailableError,
)
from nanobot.smartlight.governance_center import GovernanceCenter
from nanobot.smartlight.hezhou_sql import (
    ALARM_PARAMS_SQL,
    COORDINATE_ROADS,
    NIGHT_CLOCK_SQL,
    Q1_2_STREET_RATES,
    Q2_1_ALL_CABINETS,
    Q4_ALARM_SNAPSHOT,
    Q5_1_MULTI_DAY_RATES,
    Q5_2_DEDUP_ENERGY_ANOMALIES,
    SQL_MAX_ROWS_CEILING,
    SUN_CLOCK_SQL,
    TOPOLOGY_CLOCK_SQL,
    HezhouSqlClient,
    ReplayWindow,
    build_alarm_patrol_sql,
    build_alarm_snapshot_sql,
    build_alarm_summary_sql,
    build_circuit_governance_sql,
    build_cut_samples_sql,
    build_daily_energy_sql,
    build_dimming_lookup_sql,
    build_directory_sql,
    build_energy_period_sql,
    build_hourly_current_sql,
    build_night_interrupted_recovery_sql,
    build_past_undercurrent_sql,
    build_plans_overview_sql,
    build_pole_arms_meta_sql,
    build_pole_last_lit_detail_sql,
    build_pole_last_lit_window_sql,
    build_pole_live_alarms_sql,
    build_pole_patrol_sql,
    build_q1_1_cockpit_summary_sql,
    build_q2_1_cabinets_sql,
    build_q2_2_poles_sql,
    build_q2_3_causal_topology_sql,
    build_q3_1_target_effects_sql,
    build_q3_2_relays_blast_sql,
    build_q3_3_street_plans_sql,
    build_q_streets_catalog_sql,
    build_rating_check_sql,
    build_raw_alarms_sql,
    build_resolve_lamps_sql,
    build_resolve_rtu_relays_sql,
    build_trend_days_sql,
    build_wiring_sql,
    include_renewed,
    sql_cabinet_match_expr,
    sql_quote,
)
from nanobot.smartlight.lamp_power import power_expr, power_sql, recommend
from nanobot.smartlight.models import MAX_RECORDS, SmartLightReadResult, make_record
from nanobot.smartlight.operations import (
    OperationKind,
    OperationProposal,
    OperationResult,
    OperationTarget,
    SourceMode,
    clip,
    compute_revision,
    lamp_command,
    lamp_revision,
    selected_arms,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger, extract_disposed_raw_alarm_ids
from nanobot.smartlight.plan_governance import apply_steps, road_steps
from nanobot.smartlight.plans import TARIFF_CNY_PER_KWH, night_minute, schedule_baseline
from nanobot.smartlight.pole_patrol import assemble_patrol, merge_patrol_alarms, patrol_windows
from nanobot.smartlight.shift_handover import export_shift_handover
from nanobot.smartlight.snapshot_cache import SnapshotCache
from nanobot.smartlight.strategy_engine import StrategyRequest, active_ratings, aligned_underload
from nanobot.smartlight.strategy_service import strategy
from nanobot.smartlight.trends import cabinet_history, city_trends
from nanobot.smartlight.work_orders import LocalMaintenance
from nanobot.smartlight.xlsx_export import encode_workbook, encode_xlsx_export_payload

PoleStatus = Literal["lit", "lit_alarm", "unlit", "unmonitored", "daytime_off"]
NightPoleStatus = Literal["lit", "lit_alarm", "unlit", "unmonitored"]


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _fmt_hhmm(raw: Any, fallback: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return fallback
    parts = text.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1][:2].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1][:2]):02d}"
    return text[:5]


def _hhmm_to_minutes(hhmm: str, fallback: int) -> int:
    parts = hhmm.strip().split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1][:2].isdigit():
        return int(parts[0]) * 60 + int(parts[1][:2])
    return fallback


def _calc_midnight_hours(sunrise_hhmm: str, dim_start_hhmm: str = "22:30") -> float:
    """Compute real midnight dimming window hours from ``dim_start_hhmm`` until next-morning ``sunrise_hhmm``."""
    start_min = _hhmm_to_minutes(dim_start_hhmm, 22 * 60 + 30)
    end_min = _hhmm_to_minutes(sunrise_hhmm, 7 * 60 + 15)
    span_min = (24 * 60 - start_min + end_min) if end_min <= start_min else (end_min - start_min)
    return span_min / 60.0


def _parse_json_list(raw_val: Any) -> list[dict[str, Any]]:
    if isinstance(raw_val, list):
        return [cast(dict[str, Any], x) for x in cast(list[Any], raw_val) if isinstance(x, dict)]
    if isinstance(raw_val, str) and raw_val.strip().startswith("["):
        try:
            decoded = json.loads(raw_val)
            if isinstance(decoded, list):
                return [cast(dict[str, Any], x) for x in cast(list[Any], decoded) if isinstance(x, dict)]
        except ValueError:
            return []
    return []


def _daylit_settings(result: dict[str, Any]) -> tuple[dict[str, int | bool | None], str]:
    """The SQL bridge can return JSON objects as text. Preserve missing settings and real zeroes."""
    raw = result.get("daylit_delay_cfg")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    cfg = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}

    def minutes(value: Any) -> int | None:
        text = str(value).strip()
        return int(text) if text.isdecimal() else None

    grey = minutes(result.get("grey_zone_min"))
    delay = minutes(cfg.get("delay_time"))
    enabled = {"true": True, "false": False, "1": True, "0": False}.get(str(cfg.get("delay_time_enable")).strip().lower())
    state = "启用状态待核" if enabled is None else "已启用" if enabled else "未启用"
    note = ("关灯前后免报时段" + (f" {grey} 分钟" if grey is not None else "待核")
            + "，异常亮灯延时" + (f" {delay} 分钟" if delay is not None else "待核") + f"（{state}）")
    return {"grey_zone_min": grey, "daylit_delay_min": delay, "daylit_delay_enabled": enabled}, note


def _parse_arms(raw_arms: Any) -> list[dict[str, Any]]:
    return _parse_json_list(raw_arms)


def _alarm_times(row: dict[str, Any]) -> dict[str, str]:
    first = alarm_stamp(row.get("occur_time") or row.get("occur_date"))
    last = alarm_stamp(row.get("last_seen_time") or row.get("last_date"))
    return {"alarm_first_at": str(first or "")[:19], "alarm_last_at": str(last or "")[:19]}


def _parse_timestamp(raw_ts: Any) -> datetime | None:
    text = str(raw_ts or "").strip()
    if not text:
        return None
    normalized = text[:19].replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(normalized, fmt)
        except ValueError:
            continue
    return None


def classify_pole_state(
    *,
    arm_count: int,
    has_coplog: bool,
    lit_arms: int,
    live_online_arms: int = 0,
    active_hw_alarms: int = 0,
    has_dark_alarm: bool = False,
    has_daytime_fault: bool = False,
    upstream_energized: bool = True,
    box_offline: bool = False,
    is_daytime_cut: bool = False,
    fresh_tonight: bool = False,
    daytime_sample: bool = False,
    daytime_live_sample: bool = False,
    in_patrol_window: bool = False,
    partial_arm_dark: bool = False,
) -> tuple[PoleStatus, bool, bool, str, NightPoleStatus]:
    """Canonical 5-state orthogonal pole classifier matching ``build_pole_classified_cte_sql`` 1:1.

    Returns ``(status, is_lit, is_fault, sub_status, last_night_status)``.
    """
    no_alarm = not active_hw_alarms and not has_dark_alarm and not has_daytime_fault
    stale_day_alarm = is_daytime_cut and has_coplog and not fresh_tonight and not daytime_sample and not no_alarm
    daytime_report = (
        is_daytime_cut and no_alarm and has_coplog and daytime_sample
        and (daytime_live_sample or not fresh_tonight)
    )
    if daytime_report:
        # Keep daytime reports in the normal bucket without claiming a night outage.
        last_night: NightPoleStatus = "lit"
        base_sub = "normal"
    elif no_alarm and (not has_coplog or (is_daytime_cut and not fresh_tonight)):
        last_night = "unmonitored"
        base_sub = "no_controller"
    elif (
        in_patrol_window and not is_daytime_cut and not fresh_tonight and has_coplog
        and not active_hw_alarms and not has_dark_alarm and (lit_arms > 0 or upstream_energized)
    ):
        last_night = "unmonitored"
        base_sub = "patrol_pending"
    elif stale_day_alarm or (not is_daytime_cut and not fresh_tonight and not in_patrol_window and has_coplog):
        last_night = "unlit"
        if not upstream_energized:
            base_sub = "box_offline" if box_offline else "upstream_deenergized"
        elif has_dark_alarm:
            base_sub = "dark_alarm"
        else:
            base_sub = "controller_offline" if live_online_arms == 0 else "old_record"
    elif lit_arms > 0 and (fresh_tonight or (is_daytime_cut and upstream_energized)):
        if active_hw_alarms > 0 or (is_daytime_cut and (has_dark_alarm or has_daytime_fault)):
            last_night = "lit_alarm"
            base_sub = "hw_alarm"
        elif partial_arm_dark:
            last_night = "lit_alarm"
            base_sub = "partial_arm_dark"
        else:
            last_night = "lit"
            base_sub = "normal"
    elif not has_coplog and active_hw_alarms > 0:
        last_night = "unlit"
        base_sub = "no_coplog_alarm"
    elif fresh_tonight and has_coplog and lit_arms == 0:
        last_night = "unlit"
        base_sub = "night_off" if is_daytime_cut else "coplog_off"
    elif not upstream_energized:
        last_night = "unlit"
        base_sub = "box_offline" if box_offline else "upstream_deenergized"
    elif has_dark_alarm:
        last_night = "unlit"
        base_sub = "dark_alarm"
    elif in_patrol_window and active_hw_alarms > 0:
        last_night = "unlit"
        base_sub = "hw_alarm"
    elif has_coplog and lit_arms == 0:
        last_night = "unlit"
        base_sub = "coplog_off"
    else:
        last_night = "unmonitored"
        base_sub = "no_controller"

    if is_daytime_cut:
        if has_daytime_fault and not stale_day_alarm:
            status: PoleStatus = "lit_alarm" if lit_arms > 0 else "unlit"
            sub_status = base_sub
        elif last_night in ("unlit", "lit_alarm"):
            status = last_night
            sub_status = base_sub
        else:
            status = "daytime_off"
            if daytime_report:
                sub_status = "daytime_energized" if daytime_live_sample and lit_arms > 0 else "daytime_off"
            else:
                sub_status = f"daytime_{last_night}"
        is_lit = not stale_day_alarm and lit_arms > 0 and (live_online_arms > 0 or has_daytime_fault)
    else:
        status = last_night
        sub_status = base_sub
        is_lit = status in ("lit", "lit_alarm")

    is_fault = status in ("unlit", "lit_alarm")
    return status, is_lit, is_fault, sub_status, last_night


def _match_focused_cabinet(cabinets: list[dict[str, Any]], sel_cab: str) -> dict[str, Any] | None:
    """Resolve a single focused cabinet from ``cabinets`` by exact code/ID first, then name/substring."""
    q = sel_cab.strip().lower()
    if not q:
        return None
    for cab in cabinets:
        exact_keys = {
            str(cab.get("rtu_code") or "").strip().lower(),
            str(cab.get("cabinet_code") or "").strip().lower(),
            str(cab.get("control_cabinet_code") or "").strip().lower(),
            str(cab.get("cabinet_id") or "").strip().lower(),
            str(cab.get("control_cabinet_id") or "").strip().lower(),
            str(cab.get("name") or "").strip().lower(),
            str(cab.get("control_cabinet_name") or "").strip().lower(),
        }
        exact_keys.discard("")
        if q in exact_keys:
            return cab
    for cab in cabinets:
        rcode = str(cab.get("rtu_code") or "").lower()
        ccode = str(cab.get("cabinet_code") or cab.get("control_cabinet_code") or "").lower()
        cname = str(cab.get("name") or cab.get("control_cabinet_name") or cab.get("rtu_name") or "").lower()
        if (rcode and q in rcode) or (ccode and q in ccode) or (cname and q in cname):
            return cab
    return None


def _filter_rows_by_exact_or_fuzzy_road(
    rows: list[dict[str, Any]],
    road: str | None,
    *,
    key: str = "street_name",
    secondary_key: str | None = None,
) -> list[dict[str, Any]]:
    """Exact street-name match precedence in Python; falls back to substring ONLY if exact match yields 0 rows."""
    if not road or not road.strip():
        return rows
    rd = road.strip()
    exact = [r for r in rows if str(r.get(key) or "").strip() == rd]
    if exact:
        return exact
    return [
        r
        for r in rows
        if rd in str(r.get(key) or "")
        or (secondary_key is not None and rd in str(r.get(secondary_key) or ""))
    ]


def _convert_pole_row(
    p: dict[str, Any],
    *,
    fallback_road: str,
    is_daytime: bool,
    now_dt: datetime | None = None,
    sunset_hhmm: str = "17:53",
    sunrise_hhmm: str = "07:15",
) -> dict[str, Any]:
    lng, lat = _resolve_coord(p)
    raw_arms = _parse_arms(p.get("arms"))
    arm_count = max(_to_int(p.get("arm_count")), len(raw_arms))
    last_lit = _to_int(p.get("last_lit_arms"))
    if "last_lit_arms" not in p and raw_arms:
        last_lit = sum(1 for a in raw_arms if _to_int(a.get("is_switch_on")) > 0)
    live_online = _to_int(p.get("live_online_arms"))
    if p.get("live_online_arms") is None and raw_arms:
        live_online = sum(1 for a in raw_arms if _to_int(a.get("is_online")) == 1)

    active_alarms = _to_int(
        p["active_hw_alarms"] if "active_hw_alarms" in p else p.get("active_alarm_count")
    )
    alarm_names = str(p.get("active_alarm_names") or "")

    if "has_coplog" in p and p["has_coplog"] is not None:
        has_coplog = bool(p["has_coplog"])
    else:
        has_coplog = bool(
            last_lit > 0
            or str(p.get("last_telemetry_time") or p.get("last_report_at") or "").strip()
            or any(str(a.get("cop_date") or "").strip() or _to_int(a.get("is_switch_on")) > 0 for a in raw_arms)
        )

    upstream_energized = bool(p.get("upstream_energized", True))
    has_dark_alarm = (
        bool(p["has_dark_alarm"])
        if "has_dark_alarm" in p and p["has_dark_alarm"] is not None
        else any(tok in alarm_names for tok in ("异常灭灯", "无电"))
    )
    has_daytime_fault = (
        bool(p["has_daytime_fault"])
        if "has_daytime_fault" in p and p["has_daytime_fault"] is not None
        else any(tok in alarm_names for tok in ("异常亮灯", "漏电"))
    )

    fresh_tonight = bool(p.get("fresh_tonight", False))
    in_patrol_window = bool(p.get("in_patrol_window", False))
    partial_arm_dark = bool(p.get("partial_arm_dark", False))

    is_daytime = bool(p.get("is_daytime_cut", is_daytime))
    daytime_sample = bool(p.get("daytime_sample"))
    daytime_live_sample = bool(p.get("daytime_live_sample"))
    if now_dt is not None and "pole_status" not in p:
        now_local = (
            now_dt.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
            if now_dt.tzinfo is not None
            else now_dt
        )
        sunrise_min = _hhmm_to_minutes(sunrise_hhmm, 7 * 60 + 15)
        sunrise_dt = now_local.replace(hour=sunrise_min // 60, minute=sunrise_min % 60, second=0, microsecond=0)
        sunset_min = _hhmm_to_minutes(sunset_hhmm, 17 * 60 + 53)
        sunset_dt = now_local.replace(hour=sunset_min // 60, minute=sunset_min % 60, second=0, microsecond=0)
        if now_local < sunset_dt:
            sunset_dt -= timedelta(days=1)
        cop_ts = _parse_timestamp(p.get("last_telemetry_time") or p.get("last_report_at"))
        if cop_ts is not None:
            daytime_sample = is_daytime and sunrise_dt <= cop_ts <= now_local
            daytime_live_sample = daytime_sample and cop_ts > sunrise_dt + timedelta(minutes=60)
            fresh_tonight = sunset_dt <= cop_ts <= now_local and (
                not daytime_sample or (last_lit > 0 and not daytime_live_sample)
            )
        if (
            sunset_dt <= now_local <= sunset_dt + timedelta(minutes=45) and has_coplog
            and cop_ts is not None and now_local - timedelta(hours=24) <= cop_ts < sunset_dt
        ):
            in_patrol_window = True
        cur_min = now_local.hour * 60 + now_local.minute
        if fresh_tonight and sunset_min <= cur_min < 22 * 60 and 0 < last_lit < arm_count:
            partial_arm_dark = True

    p_status, is_lit, is_fault, sub_status, last_night_status = classify_pole_state(
        arm_count=arm_count,
        has_coplog=has_coplog,
        lit_arms=last_lit,
        live_online_arms=live_online,
        active_hw_alarms=active_alarms,
        has_dark_alarm=has_dark_alarm,
        has_daytime_fault=has_daytime_fault,
        upstream_energized=upstream_energized,
        box_offline=bool(p.get("box_offline")),
        is_daytime_cut=is_daytime,
        fresh_tonight=fresh_tonight,
        daytime_sample=daytime_sample,
        daytime_live_sample=daytime_live_sample,
        in_patrol_window=in_patrol_window,
        partial_arm_dark=partial_arm_dark,
    )

    # SQL compares only arms observed this night, before rounding or mixing in older readings.
    if sub_status in {"coplog_off", "night_off"} and fresh_tonight and p.get("sub_status") in {
        "controller_offline", "invalid_reading", "off_with_power", "no_voltage",
    }:
        sub_status = str(p["sub_status"])

    last_v = round(_to_float(p.get("last_energized_v")), 1)
    arms_out: list[dict[str, Any]] = []
    for arm in raw_arms:
        nc_arm = str(arm.get("non_current_alarms") or "").strip()
        arms_out.append(
            {
                "effect": str(arm.get("lamp_effect_name") or "未分类"),
                **({"historical_at": str(arm["cop_date"])[:19]}
                   if not is_daytime and not fresh_tonight and arm.get("cop_date") else {}),
                **arm_readings(
                    rated=arm.get("reference_w", arm.get("rated_w")),
                    power=arm.get("active_power_w") if arm.get("has_power", True) else None,
                    voltage=arm.get("measured_v", arm.get("voltage_v")),
                    current=arm.get("measured_a", arm.get("current_a")), factor=arm.get("power_factor"),
                    last_at=arm.get("last_energized_at"), alarms=str(arm.get("alarm_names") or ""),
                    last_lit_at=arm.get("last_lit_at"),
                    legacy_at=arm.get("legacy_elecparam_at"),
                    legacy_v=arm.get("legacy_elecparam_v"),
                    legacy_a=arm.get("legacy_elecparam_a"),
                    legacy_pf=arm.get("legacy_elecparam_pf"),
                ),
                **({"non_current_alarms": nc_arm} if nc_arm else {}),
                "rated_w": round(_to_float(arm.get("rated_w")), 1),
                "reference_w": arm.get("reference_w"),
                "alone_lamp_id": arm.get("alone_lamp_id"),
                "power_config": arm.get("power_config"),
                "active_w": round(_to_float(arm.get("active_power_w")), 1),
                "switch_on": _to_int(arm.get("is_switch_on")) > 0,
                "restored": bool(arm.get("restored")),
                "scheduled_off": bool(arm.get("scheduled_off")),
                "dimming_measured": arm.get("measured_dimming", arm.get("dimming_value")) is not None,
                "dimming": _to_int(arm.get("dimming_value")),
            }
        )
    alarm_names_list = [
        part.strip()
        for part in alarm_names.replace(",", "、").replace(";", "、").split("、")
        if part.strip()
    ]
    non_current_raw = str(p.get("non_current_alarm_names") or "")
    non_current_list = [
        part.strip()
        for part in non_current_raw.replace(",", "、").replace(";", "、").split("、")
        if part.strip()
    ]
    return {
        "pole_id": str(p.get("lamp_post_id") or ""),
        "pole_code": str(p.get("lamp_post_code") or ""),
        "road": str(p.get("street_name") or fallback_road or ""),
        "cabinet_code": str(p.get("rtu_code") or p.get("control_cabinet_code") or ""),
        "lng": lng,
        "lat": lat,
        "status": p_status,
        "is_lit": is_lit,
        "is_fault": is_fault,
        "sub_status": sub_status,
        "last_night_status": last_night_status,
        "has_coplog": has_coplog,
        "historical_reading": (
            has_coplog and sub_status not in {"daytime_energized", "daytime_off"}
            and (is_daytime or not fresh_tonight)
        ),
        "last_report_at": str(p.get("last_report_at") or p.get("last_telemetry_time") or "")[:19] if has_coplog else "",
        "registered_controllers": p.get("registered_controllers"),
        "reporting_controllers": p.get("reporting_controllers"),
        "recent_controllers": p.get("recent_controllers"),
        "live_online": live_online > 0,
        "alarm_count": active_alarms,
        "alarm_names": alarm_names_list,
        **({"non_current_alarm_names": non_current_list} if non_current_list else {}),
        "voltage": last_v,
        "current_a": round(_to_float(p.get("last_energized_i")), 2),
        "power_w": round(_to_float(p.get("last_energized_w")), 1),
        "arms": arms_out,
    }


def _mark_interrupted(pole: dict[str, Any], *, daytime: bool) -> None:
    alarm = _to_int(pole.get("alarm_count")) > 0
    night_status = "lit_alarm" if alarm else "lit"
    pole.update(
        sub_status="night_interrupted", status="daytime_off" if daytime and not alarm else night_status,
        last_night_status=night_status, is_fault=alarm, is_lit=not daytime, historical_reading=True,
    )


def _restore_interrupted_pole(pole: dict[str, Any], samples: dict[str, dict[str, Any]], *, daytime: bool) -> None:
    restored = []
    for arm in pole["arms"]:
        sample = samples.get(str(arm["alone_lamp_id"]))
        if not sample:
            continue
        arm.update(arm_readings(
            rated=arm["reference_w"] or arm["rated_w"], power=sample.get("active_w"),
            voltage=sample["voltage_v"], current=sample["current_a"], factor=sample.get("power_factor"),
            last_at=sample["valid_at"], last_lit_at=sample["valid_at"], alarms=arm["alarm_names"],
        ))
        first_missed = str(sample["first_missed_at"])[:19] if sample.get("first_missed_at") else None
        last_missed = str(sample["last_missed_at"])[:19] if sample.get("last_missed_at") else None
        arm.update(
            active_w=_to_float(sample.get("active_w")), restored=True, switch_on=True,
            dimming=_to_int(sample.get("dimming")), dimming_measured=sample.get("dimming") is not None,
            missed_polls=_to_int(sample.get("missed_polls")), first_missed_at=first_missed,
            missed_poll_at=last_missed,
        )
        restored.append(arm)
    if not restored:
        return
    # Use one polling sequence anchored to the latest valid arm. Shared polls aren't two failures.
    latest = max(restored, key=lambda a: (a["last_lit_at"], a["missed_polls"]))
    _mark_interrupted(pole, daytime=daytime)
    pole.update(
        voltage=max(a["voltage_v"] for a in restored), current_a=round(sum(a["current_a"] for a in restored), 3),
        power_w=round(sum(a["active_w"] for a in restored), 1), last_report_at=latest["last_lit_at"],
        patrol_interruption={
            "last_valid_at": latest["last_lit_at"], "first_missed_at": latest["first_missed_at"],
            "last_missed_at": latest["missed_poll_at"], "missed_polls": latest["missed_polls"],
        },
    )


def _normalize_effect_filter(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if v in {"", "全部", "所有", "all", "ALL"}:
        return None
    mapping = {
        "主道": "主道灯",
        "主路灯": "主道灯",
        "快车道": "主道灯",
        "主道灯": "主道灯",
        "辅道": "辅道灯",
        "慢车道": "辅道灯",
        "辅道灯": "辅道灯",
        "人行道灯": "人行道",
    }
    return mapping.get(v, v)


def _format_fault_breakdown(
    unlit_cnt: int, lit_alarm_cnt: int, *, needs_check: bool, partial_dark_cnt: int = 0
) -> str:
    parts: list[str] = []
    if unlit_cnt > 0:
        label = "未亮或待核" if needs_check else "未亮"
        parts.append(f"{label} {unlit_cnt} 杆")
    pure_lit_alarm = max(0, lit_alarm_cnt - partial_dark_cnt)
    if pure_lit_alarm > 0:
        parts.append(f"亮灯有告警 {pure_lit_alarm} 杆")
    if partial_dark_cnt > 0:
        parts.append(f"部分灯臂关灯 {partial_dark_cnt} 杆")
    return " / ".join(parts) if parts else "0 杆异常"


def _relay_revision(rows: list[dict[str, Any]]) -> str:
    return compute_revision([
        [r.get("rtu_id"), r.get("rturelay_id"), r.get("rturelay_number"), r.get("is_enabled"),
         r.get("external_power_flag"), r.get("on_relay_ids")] for r in rows
    ])


def _format_lamp_preview_state(row: dict[str, Any]) -> str:
    has_live = "live_dimming" in row or "live_active_w" in row or "restored" in row
    active_w = reading(row.get("live_active_w"))
    switch_on = _to_int(row.get("is_switch_on")) > 0 or (active_w is not None and active_w > 1.0)
    if switch_on:
        if has_live:
            live_dim = reading(row.get("live_dimming"))
            if live_dim is not None and 1 <= int(round(live_dim)) <= 100:
                return f"开 {int(round(live_dim))}%"
            return "开（调光未上报）"
        dim = _to_int(row.get("dimming_value"))
        return f"开 {dim}%" if 1 <= dim <= 100 else "开（调光未上报）"
    if has_live:
        return "关" if (_to_int(row.get("is_online")) > 0 or bool(row.get("restored"))) else "离线/待核"
    return "关" if _to_int(row.get("is_online"), 1) > 0 else "离线/待核"


def _format_relay_preview_state(row: dict[str, Any]) -> str:
    if _to_int(row.get("is_enabled"), 1) != 1:
        return "台账停用"
    num_str = str(_to_int(row.get("rturelay_number")))
    pos = relay_position(row, num_str)
    amps = relay_current(row, num_str)
    if pos == "分闸" and (amps or 0) > 0.5:
        return f"分闸反馈待核（{amps:.2f}A）"
    if pos == "合闸":
        return f"当前合闸（{amps:.2f}A）" if amps is not None else "当前合闸"
    if pos == "分闸":
        return "当前分闸"
    return "启用"


class HezhouSmartLightService(LocalMaintenance, GovernanceCenter):
    """100% live Hezhou PostgreSQL + `:5100` diagnosis + SQLite rehearsal/live ledger service."""

    source_mode: SourceMode = "live"
    _POWER_CACHE_SECONDS = 180
    _LINE_CACHE_SECONDS = 120
    _COORD_CACHE_SECONDS = 120

    def __init__(
        self,
        config: SmartLightToolsConfig,
        *,
        data_dir: Path | None = None,
        sql_transport: httpx.AsyncBaseTransport | None = None,
        diagnosis_transport: httpx.AsyncBaseTransport | None = None,
        smartweb_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        err = config.hezhou_config_error()
        if err is not None:
            raise SmartLightConfigError("照明服务配置不完整，请联系管理员。")
        self._config = config
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone(timedelta(hours=8))))
        self._sql = HezhouSqlClient(
            query_url=config.sql_query_url,
            login_id=config.sql_login_id,
            api_token=config.sql_api_token,
            timeout_seconds=config.timeout_seconds,
            transport=sql_transport,
        )
        self._diag = HezhouDiagnosisClient(
            base_url=config.diagnosis_base_url,
            timeout_seconds=min(config.timeout_seconds, 8.0),
            transport=diagnosis_transport,
        )
        self._alarm_read_cache: tuple[float, set[str], dict[str, Any]] | None = None
        self._alarm_inflight: tuple[asyncio.AbstractEventLoop, int, asyncio.Task[dict[str, Any]]] | None = None
        self._dispatch_sheets: dict[str, tuple[float, set[str], dict[str, Any]]] = {}
        self._is_live_http = sql_transport is None
        self._line_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._line_read_lock = asyncio.Lock()
        self._coord_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._coord_lock = asyncio.Lock()
        self._power_lock = asyncio.Lock()
        self._power_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._pole_last_lit_cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
        self._smartweb_transport = smartweb_transport
        self._ledger = SmartLightOpsLedger(data_dir, display_zone=timezone(timedelta(hours=8)))

        self.snapshots = SnapshotCache(self._ledger.revision)
        self._interrupted_samples = SnapshotCache(self._ledger.revision, ttl=300)

    def refresh_sources(self, action: str) -> None:
        if action in {"briefing", "alarms", "audit", "governance_overview"}:
            self._alarm_read_cache = None
            self._brief_health = None
            self._diag.invalidate_cache()
        if action in {"governance_overview", "topology", "briefing", "audit", "alarms"}:
            self._line_cache = None
            self._coord_cache = None
        if action in {"topology", "briefing"}:
            self._pole_last_lit_cache.clear()
            self._interrupted_samples.invalidate("night")
        if action in {"governance_overview", "briefing"}:
            self._power_cache = None

    @property
    def ledger(self) -> SmartLightOpsLedger:
        return self._ledger

    def _now(self) -> datetime:
        dt = self._clock()
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone(timedelta(hours=8)))

    def _disposed_raw_ids(self) -> set[str]:
        return extract_disposed_raw_alarm_ids(self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control))

    def _smartweb_client(self) -> SmartWebClient:
        err = self._config.live_config_error()
        if err is not None:
            raise SmartLightConfigError(
                "现场控制尚未配置完成，请联系管理员。"
            )
        return SmartWebClient(self._config, transport=self._smartweb_transport)

    async def _query_all_poles_q2_2(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        pole_code: str | None = None,
        search: str | None = None,
        disposed_alarm_ids: set[str] | None = None,
        replay: ReplayWindow | None = None,
        request_prefix: str = "canvas-topo-poles",
    ) -> list[dict[str, Any]]:
        """Paginate Q2.2 past the 500-row HTTP ceiling via ``OFFSET`` so large roads are never truncated."""
        disp = disposed_alarm_ids if disposed_alarm_ids is not None else self._disposed_raw_ids()
        all_rows: list[dict[str, Any]] = []
        while True:
            offset = len(all_rows)
            chunk = await self._sql.query(
                build_q2_2_poles_sql(
                    road=road,
                    cabinet_code=cabinet_code,
                    pole_code=pole_code,
                    search=search,
                    disposed_alarm_ids=disp,
                    replay=replay,
                    limit=SQL_MAX_ROWS_CEILING,
                    offset=offset,
                ),
                max_rows=SQL_MAX_ROWS_CEILING,
                request_id=f"{request_prefix}-p{offset // SQL_MAX_ROWS_CEILING + 1}",
            )
            if all_rows and chunk and chunk[0].get("lamp_post_id") == all_rows[-SQL_MAX_ROWS_CEILING].get("lamp_post_id"):
                raise SmartLightError("灯杆记录重复，请重新查询。")
            all_rows.extend(chunk)
            if len(chunk) < SQL_MAX_ROWS_CEILING:
                break
        return all_rows

    async def _backfill_dimming(self, poles: list[dict[str, Any]]) -> None:
        # Stale arms on one road can span weeks. Bound each timestamp index scan to one day.
        batches: dict[int, dict[tuple[str, datetime], dict[str, Any]]] = {}
        for pole in poles:
            arms = _parse_arms(pole.get("arms"))
            for arm in arms:
                measured = arm.get("measured_dimming", arm.get("dimming_value"))
                if measured not in (None, -1) or not arm.get("alone_lamp_id") or not arm.get("cop_date"):
                    continue
                stamp = datetime.fromisoformat(str(arm["cop_date"]))
                pole["arms"] = arms
                batches.setdefault(stamp.toordinal(), {})[(str(arm["alone_lamp_id"]), stamp)] = arm

        async def fill(batch: dict[tuple[str, datetime], dict[str, Any]]) -> None:
            keys = list(batch)
            for i in range(0, len(keys), SQL_MAX_ROWS_CEILING):
                rows = await self._sql.query(
                    build_dimming_lookup_sql(keys[i:i + SQL_MAX_ROWS_CEILING]), request_id="topology-dimming",
                )
                for row in rows:
                    arm = batch.get((str(row["alone_lamp_id"]), datetime.fromisoformat(row["cop_date"])))
                    if arm is not None:
                        arm["measured_dimming"] = arm["dimming_value"] = row["dimming"]

        await asyncio.gather(*(fill(batch) for batch in batches.values()))

    async def _resolve_all_target_lamps(
        self,
        *,
        scope: str,
        street: str | None = None,
        cabinet_code: str | None = None,
        pole_codes: list[str] | None = None,
        lamp_effect: str | None = None,
        main_enabled: bool | None = None,
        aux_enabled: bool | None = None,
        switch_on_mode: str = "all",
        request_prefix: str = "resolve-lamps",
    ) -> list[dict[str, Any]]:
        """Paginate ``build_resolve_lamps_sql`` across 500-row pages so >500-lamp roads resolve 100% of lamps."""
        all_lamps: list[dict[str, Any]] = []
        while True:
            offset = len(all_lamps)
            chunk = await self._sql.query(
                build_resolve_lamps_sql(
                    scope=scope,
                    street=street,
                    cabinet_code=cabinet_code,
                    pole_codes=pole_codes,
                    lamp_effect=lamp_effect,
                    main_enabled=main_enabled,
                    aux_enabled=aux_enabled,
                    limit=SQL_MAX_ROWS_CEILING,
                    offset=offset,
                ),
                max_rows=SQL_MAX_ROWS_CEILING,
                request_id=f"{request_prefix}-p{offset // SQL_MAX_ROWS_CEILING + 1}",
            )
            if all_lamps and chunk and chunk[0].get("lamp_id") == all_lamps[-SQL_MAX_ROWS_CEILING].get("lamp_id"):
                raise SmartLightError("灯具记录重复，无法确认影响范围。")
            all_lamps.extend(chunk)
            if len(chunk) < SQL_MAX_ROWS_CEILING:
                break
        if scope == "street" and len({r.get("street_id") for r in all_lamps}) > 1:
            raise SmartLightConflictError("存在同名道路，请改用明确的配电箱或灯杆编号。")
        if scope == "cabinet" and len({r.get("rtu_code") for r in all_lamps}) > 1:
            raise SmartLightConflictError("编号对应多个控制箱，请确认唯一 RTU 编号。")
        if lamp_effect:
            all_lamps = [r for r in all_lamps if r.get("effect_name") == lamp_effect]
        if scope == "pole" and all_lamps:
            if ({r.get("post_code") for r in all_lamps} != set(pole_codes or [])
                    or len({r.get("post_id") for r in all_lamps}) != len(set(pole_codes or []))):
                raise SmartLightConflictError("灯杆编号缺失或不唯一，请核对。")
        if switch_on_mode != "all":
            if switch_on_mode not in {"half_odd", "half_even"} or any(
                _to_int(r.get("post_number")) <= 0 for r in all_lamps
            ):
                raise SmartLightError("无法确定灯杆单双号，请核对杆序号。")
            parity = 1 if switch_on_mode == "half_odd" else 0
            all_lamps = [r for r in all_lamps if _to_int(r["post_number"]) % 2 == parity]
        if any(not r.get("lamp_id") or not r.get("post_id") or not r.get("effect_id") for r in all_lamps):
            raise SmartLightError("灯杆、灯头或灯臂标识缺失，无法安全预览。")
        return all_lamps

    # ==================================================================
    # Part A: 12 Agent Tool Methods (Exact TOOL_COLUMNS Chinese keys!)
    # ==================================================================

    async def overview(self) -> SmartLightReadResult:
        disposed_map = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
        disposed_raw = extract_disposed_raw_alarm_ids(disposed_map)
        row = await self._sql.query_one(
            build_q1_1_cockpit_summary_sql(disposed_raw),
            request_id="tool-overview",
        )
        poles = _to_int(row.get("pole_total"))
        lamps = _to_int(row.get("lamp_total"))
        reg_streets = _to_int(row.get("street_total"))
        active_streets = _to_int(row.get("active_street_total")) or reg_streets
        rtu_total = _to_int(row.get("rtu_total"))
        rtu_online = _to_int(row.get("rtu_online"))
        rtu_offline = _to_int(row.get("rtu_offline"))
        rtu_disabled = _to_int(row.get("rtu_disabled"))
        active_rtu_denom = max(1, rtu_total - rtu_disabled)
        rtu_online_rate = round(rtu_online * 100.0 / active_rtu_denom, 2) if rtu_total else 0.0

        open_pct = round(_to_float(row.get("open_rate_pct")), 2)
        online_pct = round(_to_float(row.get("online_rate_pct")), 2)
        open_count = _to_int(row.get("open_count"))
        abnormal_close = _to_int(row.get("abnormal_close_count"))
        online_ctrl = _to_int(row.get("online_count"))
        total_ctrl = _to_int(row.get("alone_lamp_control_count"), poles)
        report_date = str(row.get("open_rate_date") or row.get("sun_date") or "")

        if "undisposed_active_rtu_alarms" in row and "undisposed_dedup_lamp_alarms" in row:
            active_rtu_alarms = _to_int(row.get("undisposed_active_rtu_alarms"))
            raw_lamp_alarms = _to_int(row.get("undisposed_dedup_lamp_alarms"))
            undisposed_total = active_rtu_alarms + raw_lamp_alarms
        else:
            active_rtu_alarms = _to_int(row.get("active_rtu_alarms"))
            raw_lamp_alarms = _to_int(row.get("raw_lamp_report_alarms"))
            # Strictly subtract ONLY active raw alarm IDs (never REC-* or CAB-* package keys!).
            undisposed_total = max(0, active_rtu_alarms + raw_lamp_alarms - len(disposed_raw))

        yesterday_kwh = round(_to_float(row.get("yesterday_total_kwh")), 2)
        energy_date = str(row.get("latest_energy_date") or report_date)

        sunrise = _fmt_hhmm(row.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(row.get("sunset_time"), "17:53")
        is_daytime = bool(row.get("is_daytime_cut"))
        period_note = (
            f"白天静默期（{sunrise} 至 {sunset}），末次巡测不代表当前供电，亮灯率/在线率按最新日报（{report_date}）评估"
            if is_daytime
            else "夜间巡测期，供电状态以实测为准"
        )
        road_note = (
            f"覆盖全市{active_streets}条在管有杆道路（总登记{reg_streets}条）、{rtu_total}台配电箱，共{lamps}盏灯具"
            if reg_streets > active_streets
            else f"覆盖全市{active_streets}条道路、{rtu_total}台配电箱，共{lamps}盏灯具"
        )

        raw_rows = [
            {
                "指标": "纳管灯杆总数",
                "数值": poles,
                "单位": "杆",
                "说明": road_note,
            },
            {
                "指标": "单灯亮灯率",
                "数值": open_pct,
                "单位": "%",
                "说明": f"实测亮灯{open_count}盏、异常灭灯{abnormal_close}盏（{report_date}夜间考核口径）",
            },
            {
                "指标": "单灯在线率",
                "数值": online_pct,
                "单位": "%",
                "说明": f"夜间在线控制器{online_ctrl}/{total_ctrl}台",
            },
            {
                "指标": "配电箱在线率",
                "数值": rtu_online_rate,
                "单位": "%",
                "说明": f"在用在线{rtu_online}/{active_rtu_denom}台（另停用{rtu_disabled}台，离线{rtu_offline}台）",
            },
            {
                "指标": "未处置报警总数",
                "数值": undisposed_total,
                "单位": "条",
                "说明": f"配电箱现存未消告警{active_rtu_alarms}条、单灯去重未办结告警{raw_lamp_alarms}条",
            },
            {
                "指标": "最新日结已抄电量",
                "数值": yesterday_kwh,
                "单位": "kWh",
                "说明": f"在用箱有效电量合计（{energy_date}）",
            },
        ]
        records = [make_record("smartlight_overview", r) for r in raw_rows]
        summary = (
            f"智慧照明实时总览：共纳管{active_streets}条有杆道路、{rtu_total}台配电箱（在线{rtu_online}、离线{rtu_offline}、停用{rtu_disabled}）、"
            f"{poles}杆/{lamps}盏灯具；单灯亮灯率{open_pct}%、单灯在线率{online_pct}%、"
            f"未处置告警{undisposed_total}条、日用电量{yesterday_kwh}kWh。{period_note}。"
        )
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def alarm_summary(
        self,
        *,
        source: str | None = None,
        road: str | None = None,
        only_undisposed: bool = False,
    ) -> SmartLightReadResult:
        disposed_raw = self._disposed_raw_ids()
        rows = await self._sql.query(
            build_alarm_summary_sql(
                source=source,
                road=road,
                only_undisposed=only_undisposed,
                disposed_alarm_ids=disposed_raw,
            ),
            max_rows=200,
            request_id="tool-alarm-summary",
        )
        grouped: dict[str, list[int]] = {}
        disabled_undisp = 0
        if rows and "total_count" in rows[0]:
            for r in rows:
                atype = str(r.get("alarm_type") or "未分类报警")
                tot = _to_int(r.get("total_count"))
                und = _to_int(r.get("undisposed_count"))
                if only_undisposed and und <= 0:
                    continue
                grouped[atype] = [und if only_undisposed else tot, und]
                disabled_undisp += _to_int(r.get("disabled_undisposed_count"))
        else:
            for r in rows:
                aid = str(r.get("alarm_id") or "")
                is_disp = bool(_to_int(r.get("db_disposed_or_recovered")) > 0 or aid in disposed_raw)
                if only_undisposed and is_disp:
                    continue
                atype = str(r.get("alarm_type") or "未分类报警")
                bucket = grouped.setdefault(atype, [0, 0])
                bucket[0] += 1
                if not is_disp:
                    bucket[1] += 1

        ordered = sorted(grouped.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
        records = [
            make_record("smartlight_alarm_summary", {"报警类型": k, "报警条数": v[0], "未处置条数": v[1]})
            for k, v in ordered[:MAX_RECORDS]
        ]
        total_cnt = sum(v[0] for v in grouped.values())
        undisp_cnt = sum(v[1] for v in grouped.values())
        disabled_note = (
            f"（在用设备{max(0, undisp_cnt - disabled_undisp)}条，另含停用配电箱{disabled_undisp}条）"
            if disabled_undisp > 0
            else ""
        )
        summary = f"全城共统计{len(grouped)}类报警，合计{total_cnt}条，其中未处置{undisp_cnt}条{disabled_note}。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(ordered) > MAX_RECORDS,
        )

    async def alarm_list(
        self,
        *,
        source: str | None = None,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> SmartLightReadResult:
        cap = max(1, min(int(limit), MAX_RECORDS))
        disposed_raw = self._disposed_raw_ids()
        rows = await self._sql.query(
            build_raw_alarms_sql(
                source=source,
                road=road,
                device=device,
                alarm_type=alarm_type,
                status=status if status in {"未处置", "已处置"} else None,
                disposed_alarm_ids=disposed_raw,
                limit=max(cap, 100),
            ),
            max_rows=max(cap, 100),
            request_id="tool-alarm-list",
        )
        filtered: list[dict[str, Any]] = []
        sql_total = _to_int(rows[0].get("total_matching_count")) if rows and "total_matching_count" in rows[0] else None
        for r in rows:
            aid = str(r.get("alarm_id") or "")
            is_non_current = bool(aid not in disposed_raw and _to_int(r.get("non_current_unresolved")) > 0)
            is_disp = bool(_to_int(r.get("db_disposed_or_recovered")) > 0 or aid in disposed_raw)
            filter_label = "已处置" if is_disp else "未处置"
            if status in {"未处置", "已处置"} and filter_label != status:
                continue
            st_label = "非当前（未解除）" if (is_non_current and status != "已处置") else filter_label
            raw_info = str(r.get("alarm_info") or "")
            if "(" in raw_info or "（" in raw_info:
                info_parts: list[str] = []
                for seg in re.split(r"[;；]", raw_info):
                    seg = seg.strip()
                    if not seg:
                        continue
                    cname, cdetail = cabinet_description({"hitch_intro": seg})
                    info_parts.append(f"{cname}：{cdetail.rstrip('。')}" if cdetail and cname else (cdetail.rstrip("。") or seg))
                raw_info = "；".join(info_parts)
            filtered.append(
                make_record(
                    "smartlight_alarm_list",
                    {
                        "报警编号": aid,
                        "报警类型": str(r.get("alarm_type") or "照明告警"),
                        "设备编号": str(r.get("device_code") or "-"),
                        "道路": str(r.get("road_name") or "未标注"),
                        "报警时间": str(r.get("occur_time") or "")[:19],
                        "报警状态": st_label,
                        "报警信息": raw_info,
                    },
                )
            )
        real_total = sql_total if sql_total is not None else len(filtered)
        records = filtered[:cap]
        summary = f"查询到{real_total}条照明报警明细，展示前{len(records)}条。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=real_total > len(records),
        )

    async def lighting_rate(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        days: int = 1,
    ) -> SmartLightReadResult:
        sql = Q1_2_STREET_RATES if int(days) <= 1 else Q5_1_MULTI_DAY_RATES
        rows = await self._sql.query(sql, max_rows=150, request_id="tool-lighting-rate")
        rows = _filter_rows_by_exact_or_fuzzy_road(rows, road, key="street_name")
        area_label = "全市本级"
        matched: list[dict[str, Any]] = []
        for r in rows:
            sname = str(r.get("street_name") or "")
            if district and district.strip() not in area_label and district.strip() not in sname:
                continue
            open_pct = round(
                _to_float(r.get("open_rate_pct") if "open_rate_pct" in r else r.get("latest_open_pct")),
                2,
            )
            online_pct = round(
                _to_float(r.get("online_rate_pct") if "online_rate_pct" in r else r.get("latest_online_pct")),
                2,
            )
            matched.append(
                make_record(
                    "smartlight_lighting_rate",
                    {
                        "道路": sname,
                        "区域": area_label,
                        "单灯亮灯率(%)": open_pct,
                        "单灯在线率(%)": online_pct,
                    },
                )
            )
        records = matched[:MAX_RECORDS]
        low_roads = [str(rec["道路"]) for rec in records if _to_float(rec["单灯亮灯率(%)"]) < 85.0][:5]
        low_note = f"其中重点偏低道路：{'、'.join(low_roads)}。" if low_roads else ""
        report_date = next((r["report_date"] for r in rows if r.get("report_date")), None)
        period = f"最新日报日期为{report_date}。" if report_date else "日报日期待核实。"
        summary = f"{period}查询到{len(matched)}条道路亮灯率与在线率（展示前{len(records)}条）。{low_note}"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(matched) > MAX_RECORDS,
        )

    async def energy(
        self,
        *,
        cabinet_code: str | None = None,
        road: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        span = max(1, min(int(days), 30))
        rows = await self._sql.query(
            build_energy_period_sql(days=span, cabinet_code=cabinet_code, road=road),
            max_rows=150,
            request_id="tool-energy",
        )
        records = [
            make_record(
                "smartlight_energy",
                {
                    "控制箱编号": str(r.get("rtu_code") or r.get("control_cabinet_code") or ""),
                    "道路": str(r.get("street_name") or "未标注"),
                    "期间用电量(kWh)": reading(r.get("period_kwh")),
                },
            )
            for r in rows[:MAX_RECORDS]
        ]
        valid = [kwh for r in rows if (kwh := reading(r.get("period_kwh"))) is not None]
        total = f"有效日结合计{sum(valid):.2f}kWh" if valid else "暂无有效日结"
        end_date = rows[0].get("target_date") if rows else None
        incomplete = sum(_to_int(r.get("days_reported")) < span for r in rows)
        summary = (f"截至{end_date or '最近日结'}，近{span}天{len(rows)}台在用箱{total}，"
                   f"{incomplete}台不足{span}天有效读数，无数据不代表零用电。")
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(rows) > MAX_RECORDS,
        )

    async def daily_energy(
        self,
        *,
        cabinet_code: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        span = max(1, min(int(days), 30))
        rows = await self._sql.query(
            build_daily_energy_sql(days=span, cabinet_code=cabinet_code),
            max_rows=200,
            request_id="tool-daily-energy",
        )
        records: list[dict[str, Any]] = []
        for r in rows[:MAX_RECORDS]:
            has_reading = bool(r.get("has_reading", True)) and r.get("daily_kwh") is not None
            if not has_reading:
                kwh_val: float | None = None
                st = "日结读数待核" if r.get("invalid") else "抄表未回传"
            else:
                kwh = round(_to_float(r.get("daily_kwh")), 2)
                avg_kwh = _to_float(r.get("avg_kwh"))
                kwh_val = kwh
                if avg_kwh < 5 or _to_int(r.get("positive_days"), 7) < 4:
                    st = "回传零电量" if kwh == 0 else "历史基数或样本不足"
                elif kwh <= avg_kwh * 0.5:
                    st = "骤降异常"
                elif kwh >= avg_kwh * 1.5:
                    st = "偏高异常"
                else:
                    st = "正常"
            records.append(
                make_record(
                    "smartlight_daily_energy",
                    {
                        "日期": str(r.get("report_date") or ""),
                        "控制箱编号": str(r.get("rtu_code") or r.get("control_cabinet_code") or ""),
                        "日用电量(kWh)": kwh_val,
                        "数据状态": st,
                    },
                )
            )
        summary = f"近{span}天在用箱分日用电，按日期从新到旧展示{len(records)}条，无数据不算零用电。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(rows) > MAX_RECORDS,
        )

    async def query_poles(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        pole_code: str | None = None,
        cabinet_code: str | None = None,
        lamp_effect: str | None = None,
        only_abnormal: bool = False,
        limit: int = 20,
    ) -> SmartLightReadResult:
        cap = max(1, min(int(limit), MAX_RECORDS))
        eff_filter = _normalize_effect_filter(lamp_effect)
        disposed_raw = self._disposed_raw_ids()
        sun_row, pole_rows = await asyncio.gather(
            self._sql.query_one(SUN_CLOCK_SQL, request_id="tool-poles-sun"),
            self._query_all_poles_q2_2(
                road=road, cabinet_code=cabinet_code, pole_code=pole_code,
                disposed_alarm_ids=disposed_raw, request_prefix="tool-poles",
            ),
        )
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        records: list[dict[str, Any]] = []
        total_matching = 0
        fault_poles = 0
        patrol_pending_poles = 0

        if pole_code or cabinet_code or road:
            await self._backfill_dimming(pole_rows)
        now_dt = self._now()
        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "07:15")
        converted_poles = [
            _convert_pole_row(
                pole,
                fallback_road=road or "",
                is_daytime=is_daytime,
                now_dt=now_dt,
                sunset_hhmm=sunset,
                sunrise_hhmm=sunrise,
            )
            for pole in pole_rows
        ]
        candidates = [
            p for p, raw in zip(converted_poles, pole_rows, strict=True)
            if p["sub_status"] == "controller_offline" and raw.get("fresh_tonight")
        ]
        if candidates:
            await self._recover_interrupted(candidates, sun_row, now_dt)

        interrupted_poles = 0
        for pole, converted in zip(pole_rows, converted_poles, strict=True):
            pcode = converted["pole_code"]
            sname = converted["road"]
            pole_is_fault = bool(converted["is_fault"])
            fault_poles += int(pole_is_fault)
            if converted.get("sub_status") == "patrol_pending":
                patrol_pending_poles += 1
            is_interrupted = converted.get("sub_status") == "night_interrupted"
            if is_interrupted:
                interrupted_poles += 1
                for c_arm in converted.get("arms", []):
                    eff_name = str(c_arm.get("effect") or "未分类")
                    if eff_filter and eff_filter not in eff_name:
                        continue
                    if only_abnormal and not pole_is_fault:
                        continue
                    valid_hm = str(c_arm.get("last_lit_at") or "")[11:16]
                    miss_hm = str(c_arm.get("missed_poll_at") or "")[11:16]
                    sw_note = (
                        f"开（{valid_hm}正常亮灯，{miss_hm}无响应）"
                        if valid_hm and miss_hm
                        else "开（末次有效巡测）"
                    )
                    total_matching += 1
                    if len(records) < cap:
                        records.append(
                            make_record(
                                "smartlight_query_poles",
                                {
                                    "灯杆编号": pcode,
                                    "道路": sname,
                                    "灯具": eff_name,
                                    "在线状态": "亮灯后半夜失联",
                                    "开关状态": sw_note,
                                    "调光值(%)": c_arm["dimming"] if c_arm.get("dimming_measured") is not False else None,
                                    "功率(W)": round(_to_float(c_arm.get("active_w")), 1) if c_arm.get("has_power_reading", True) else None,
                                    "末次上报时间": str(c_arm.get("last_lit_at") or converted["last_report_at"]).split(".")[0][:19],
                                },
                            )
                        )
                continue
            has_coplog = bool(converted["has_coplog"])
            arms = _parse_arms(pole.get("arms"))
            for arm in arms:
                eff_name = str(arm.get("lamp_effect_name") or "未分类")
                if eff_filter and eff_filter not in eff_name:
                    continue
                reported = has_coplog and ("cop_date" not in arm or bool(arm["cop_date"]))
                live_online = _to_int(arm.get("is_online")) == 1
                was_lit = _to_int(arm.get("is_switch_on")) > 0
                dim = _to_int(arm.get("dimming_value"))
                power_w = round(_to_float(arm.get("active_power_w")), 1)
                rated_w = _to_float(arm.get("rated_w"))
                # A reduced setpoint is not a full-power test. Never suppress a pole alarm.
                full_power = arm.get("measured_dimming", dim) == 100
                power_dev = full_power and was_lit and rated_w >= 40.0 and 0.0 < power_w < rated_w * 0.45
                unexpected_off = reported and not is_daytime and not was_lit and not arm.get("scheduled_off")
                is_abn = pole_is_fault or (converted["sub_status"] != "patrol_pending" and (unexpected_off or power_dev))
                if only_abnormal and not is_abn:
                    continue

                if not reported:
                    online_str = "暂无巡测"
                    switch_str = "亮灭待核"
                elif live_online:
                    online_str = "在线"
                    switch_str = "开" if was_lit else "关"
                elif arm.get("restored"):
                    online_str = "离线"
                    switch_str = ("开" if was_lit else "关") + "（同秒历史巡测）"
                elif is_daytime and was_lit:
                    online_str = "离线（白天时段）"
                    switch_str = "开（末次巡测）"
                else:
                    online_str = "离线"
                    switch_str = "开" if was_lit else "关"

                if not reported or arm.get("has_power") is False:
                    switch_str = "功率缺失，亮灭待核"
                elif not was_lit and power_w > 0:
                    switch_str = "关灯位有功率，待核"
                elif arm.get("scheduled_off"):
                    switch_str = "关（与方案一致）"
                if converted["sub_status"] == "patrol_pending":
                    switch_str += "（历史读数，巡测回传中）"
                elif not is_daytime and converted["historical_reading"]:
                    switch_str = "亮灭待核（仅有历史读数）"
                total_matching += 1
                if len(records) < cap:
                    records.append(
                        make_record(
                            "smartlight_query_poles",
                            {
                                "灯杆编号": pcode,
                                "道路": sname,
                                "灯具": eff_name,
                                "在线状态": online_str,
                                "开关状态": switch_str,
                                "调光值(%)": arm.get("measured_dimming", dim) if reported else None,
                                "功率(W)": power_w if reported and arm.get("has_power", True) else None,
                                "末次上报时间": str(arm.get("cop_date") or converted["last_report_at"])[:19] if reported else "",
                            },
                        )
                    )

        day_hint = (
            "（白天时段，开关与功率取末次巡测，离线读数不代表当前供电）"
            if is_daytime
            else (
                f"（日落开灯首轮数据回传窗口，其中{patrol_pending_poles}杆等待首轮上报，暂显历史读数且不计异常）"
                if patrol_pending_poles > 0
                else ""
            )
        )
        interrupted_hint = f"（另有{interrupted_poles}杆亮灯后半夜失联，不计入异常杆）" if interrupted_poles > 0 else ""
        summary = (
            f"巡测范围共{len(pole_rows)}杆，其中异常{fault_poles}杆{interrupted_hint}。"
            f"匹配{total_matching}条单灯记录，展示前{len(records)}条{day_hint}。"
        )
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=total_matching > len(records),
        )

    async def rtu_status(
        self,
        *,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        road: str | None = None,
        only_abnormal: bool = False,
    ) -> SmartLightReadResult:
        rows = await self._sql.query(
            build_q2_1_cabinets_sql(self._disposed_raw_ids()),
            max_rows=200,
            request_id="tool-rtu-status",
        )
        if road and road.strip():
            rd = road.strip()
            fed_or_exact = [
                r
                for r in rows
                if str(r.get("street_name") or "").strip() == rd
                or any(str(sb.get("road") or "") == rd for sb in _parse_json_list(r.get("street_breakdown")))
            ]
            if fed_or_exact:
                rows = fed_or_exact
            else:
                rows = [
                    r
                    for r in rows
                    if rd in str(r.get("street_name") or "")
                    or rd in str(r.get("control_cabinet_name") or r.get("rtu_name") or "")
                ]

        matched: list[dict[str, Any]] = []
        for r in rows:
            rcode = str(r.get("rtu_code") or "")
            ccode = str(r.get("control_cabinet_code") or "")
            cname = str(r.get("control_cabinet_name") or r.get("rtu_name") or "")
            if rtu_code and rtu_code.strip().lower() not in rcode.lower():
                continue
            if cabinet_code:
                q = cabinet_code.strip().lower()
                if q not in ccode.lower() and q not in cname.lower() and q not in rcode.lower():
                    continue

            state = str(r.get("online_state") or "online")
            alarm_cnt = _to_int(r.get("active_rtu_alarms"))
            alarm_names = str(r.get("rtu_alarm_names") or "")
            rel_total = _to_int(r.get("relay_total"))
            rel_en = _to_int(r.get("relay_enabled_cnt"))
            ext_cnt = _to_int(r.get("ext_power_cnt"))

            is_abn = state != "disabled" and (state == "offline" or alarm_cnt > 0)
            if only_abnormal and not is_abn:
                continue

            state_cn = {"online": "在线", "offline": "离线，暂无实时电参", "disabled": "停用"}.get(state, state)
            ext_note = f"(含{ext_cnt}路常电)" if ext_cnt > 0 else ""
            relay_desc = f"启用{rel_en}/{rel_total}路{ext_note}" if rel_total > 0 else "未配置支路"
            in_amps = reading(r.get("total_current_a")) if state == "online" else None
            out_amps = reading(r.get("outgoing_a")) if state == "online" else None
            amps_cell: float | str | None = (
                f"进线{in_amps:g} / 出线{out_amps:g}"
                if in_amps is not None and out_amps is not None and (
                    (in_amps == 0 and out_amps > 0) or (out_amps > 1 and in_amps < out_amps * 0.25)
                )
                else in_amps
            )
            matched.append(
                make_record(
                    "smartlight_rtu_status",
                    {
                        "RTU编号": rcode,
                        "控制箱": cname or ccode,
                        "在线状态": state_cn,
                        "支路状态": relay_desc,
                        "A相电压(V)": reading(r.get("u_a")) if state == "online" else None,
                        "总电流(A)": amps_cell,
                        "当前报警": alarm_names if alarm_names else "无",
                        "末次上报时间": str(r.get("last_patrol_time") or "")[:19],
                    },
                )
            )
        records = matched[:MAX_RECORDS]
        summary = f"查询到{len(matched)}台配电箱，展示前{len(records)}台。支路启用不代表合闸，离线不代表停电。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(matched) > MAX_RECORDS,
        )

    async def diagnose_dark_area(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        cabinet_code: str | None = None,
    ) -> SmartLightReadResult:
        topology = await self.get_canvas_topology(
            road=road, cabinet_code=cabinet_code, scope_mode="cabinet" if cabinet_code and not road else "road",
        )
        chain = topology["causal_chain"]
        area = cabinet_code or road or topology["selected"]["road"] or "当前范围"
        if road and cabinet_code:
            area = f"{cabinet_code}（全箱）" if topology["scope_mode"] == "cabinet" else f"{road} / {cabinet_code}"
        evidence = "；".join(
            f"{node['layer']}：{node['subtitle']}" for node in chain["nodes"] if node["status"] != "ok"
        )
        records = [make_record("smartlight_diagnose_dark_area", {
            "诊断项": f"{area} / 异常灯杆",
            "结论": "；".join(filter(None, [chain["verdict_title"], evidence])),
            "涉及数量": chain["fault_poles"] if topology["poles"] else None,
            "建议": " ".join(filter(None, [chain["verdict_detail"], chain.get("cross_street_note")])),
        })]
        summary = f"已完成「{area}」供电诊断：{chain['verdict_title']}"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def data_health(self, *, severity: str | None = None) -> SmartLightReadResult:
        energy, cabinets, pages, native = await self._health_inputs(self._disposed_raw_ids(), source="tool-health")
        cards, _ = _health_checks([_format_energy_anomaly_row(r) for r in energy], cabinets, pages, native)
        report = health_summary(cards)
        levels = {"critical": "高", "high": "高", "medium": "中", "low": "低"}
        records = [
            make_record("smartlight_data_health", {
                "体检项": card["title"], "异常数量": card["count"] if card["available"] else None,
                "严重程度": levels[card["severity"]],
                "说明": (f"本维度扣{card['deduction']}分。{card['advice']}" if card["available"] else "暂未取得数据，不能判定正常。"),
            })
            for card in cards if not severity or levels[card["severity"]] == severity
        ]
        score = "待评" if report["score"] is None else f"{report['score']}分"
        summary = (f"全城照明健康{score}（{report['grade']}），已检{report['checked']}/{report['total']}项，"
                   f"展示{len(records)}项。各项独立计数，不代表去重设备数。")
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def schedule(self, *, road: str | None = None) -> SmartLightReadResult:
        overrides, local_roads = self._ledger.plan_records()
        today = self._now().astimezone(timezone(timedelta(hours=8))).date().isoformat()
        renewed_ids = [k for k, v in overrides.items() if (v.get("renewed_end_date") or "") >= today]
        sun_row, plan_rows, cab_rows = await asyncio.gather(
            self._sql.query_one(SUN_CLOCK_SQL, request_id="tool-sched-sun"),
            self._sql.query(
                include_renewed(build_q3_3_street_plans_sql(street_name=road), renewed_ids, "p."),
                max_rows=200, request_id="tool-sched-plans",
            ),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="tool-sched-cabs"),
        )
        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "待核")
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "待核")

        by_plan: dict[str, list[str]] = {}
        for r in plan_rows:
            pname = str(r.get("onoff_plan_name") or "夜间调光方案")
            base = {1: sunset, 2: sunrise}.get(_to_int(r.get("strat_time_type")))
            st_time = "时间待核" if base == "待核" else _format_plan_step_time(r, sunrise=sunrise, sunset=sunset)
            effs = str(r.get("target_effects") or "照明灯具")
            act = str(r.get("action_label") or "")
            step_desc = f"{st_time} {effs}{act}".strip()
            steps = by_plan.setdefault(pname, [])
            if step_desc not in steps:
                steps.append(step_desc)

        if local_roads and sunrise != "待核" and sunset != "待核":
            for rname, rec in local_roads.items():
                if rec.get("end_date", "") < today:
                    continue
                if road and road.strip() and road.strip() not in rname:
                    continue
                pname = str(rec.get("plan_name") or f"{rname}工作台方案")
                for st in road_steps(rec, sunset, sunrise):
                    step_desc = f"{st['clock']} {st.get('target_effects') or '照明灯具'}{st.get('action_label') or ''}".strip()
                    steps = by_plan.setdefault(pname, [])
                    if step_desc not in steps:
                        steps.append(step_desc)

        expired_cnt = 0
        if not by_plan and self._sql._transport is None:
            try:
                exp_row = await self._sql.query_one(
                    "SELECT COUNT(*)::int AS cnt FROM sl.l_onoff_plan "
                    "WHERE is_enable = 1 AND end_date < (NOW() AT TIME ZONE 'Asia/Shanghai')::date",
                    request_id="tool-sched-expired",
                )
                expired_cnt = _to_int(exp_row.get("cnt"))
            except SmartLightError:
                expired_cnt = 0

        raw_records: list[dict[str, Any]] = []
        for pname, steps in by_plan.items():
            raw_records.append(
                {
                    "对象": pname,
                    "今日开灯": "待核",
                    "今日关灯": "待核",
                    "控制方式": clip("；".join(steps[:4]), 180) or "经纬度自动+分时调光",
                    "状态": "方案已启用，执行待核",
                }
            )

        ext_cabs = [c for c in cab_rows if _to_int(c.get("ext_power_cnt")) > 0]
        if road and road.strip():
            ext_cabs = _filter_rows_by_exact_or_fuzzy_road(
                ext_cabs,
                road,
                key="street_name",
                secondary_key="control_cabinet_name",
            )
        for c in ext_cabs:
            cname = str(c.get("control_cabinet_name") or c.get("rtu_code") or "外接电保护支路")
            raw_records.append(
                {
                    "对象": f"{cname}(24h外接电保护)",
                    "今日开灯": "不适用",
                    "今日关灯": "不适用",
                    "控制方式": "外接电支路保持保护",
                    "状态": "常电保护",
                }
            )

        if not raw_records:
            raw_records.append(
                {
                    "对象": road or "全城常规回路",
                    "今日开灯": "待核",
                    "今日关灯": "待核",
                    "控制方式": f"原系统{expired_cnt}套方案已到期，当前无在运行调光方案" if expired_cnt > 0 else "未匹配调光方案",
                    "状态": "已到期，待续期" if expired_cnt > 0 else "待核",
                }
            )

        records = [make_record("smartlight_schedule", r) for r in raw_records[:MAX_RECORDS]]
        exp_note = f"（原系统{expired_cnt}套启用方案已到期，当前无在运行调光方案）" if not by_plan and expired_cnt > 0 else ""
        summary = (f"今日当地日落{sunset}、日出{sunrise}，仅作参考。"
                   f"匹配{len(by_plan)}个方案名称{exp_note}、{len(ext_cabs)}座含外接电保护的箱。计划时刻不代表实测开关时间。")
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(raw_records) > MAX_RECORDS,
        )

    async def propose_operation(
        self,
        kind: OperationKind,
        params: dict[str, Any],
    ) -> OperationProposal:
        sun_row = await self._sql.query_one(SUN_CLOCK_SQL, request_id="tool-prop-sun")
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        warnings: list[str] = []
        if not self._config.allow_live_control:
            warnings.append("未开启现场控灯权限，确认后只生成模拟记录，不操作现场设备")

        if kind in ("lamp.control", "lamp.cancel_override"):
            raw_poles = params.get("pole_codes") or params.get("pole_code")
            pole_codes: list[str] = []
            if isinstance(raw_poles, str) and raw_poles.strip():
                pole_codes = [p.strip() for p in raw_poles.replace("，", ",").split(",") if p.strip()]
            elif isinstance(raw_poles, list):
                pole_codes = [str(p).strip() for p in cast(list[Any], raw_poles) if str(p).strip()]
            street = str(params.get("street") or params.get("road") or "").strip()
            cab_code = str(params.get("cabinet_code") or params.get("rtu_code") or "").strip()
            effect = _normalize_effect_filter(str(params.get("lamp_effect") or ""))
            default_scope = "pole" if pole_codes else ("cabinet" if cab_code and not street else "street")
            scope = str(params.get("scope") or default_scope).strip().lower()
            if scope not in {"pole", "cabinet", "street"}:
                raise SmartLightError("控灯范围仅支持灯杆、配电箱或道路。")
            if scope == "pole" and not pole_codes:
                raise SmartLightError("按灯杆控灯时必须提供灯杆编号。")
            if scope == "cabinet" and not cab_code:
                raise SmartLightError("按配电箱控灯时必须提供控制箱/RTU编号。")
            if scope == "street" and not street:
                raise SmartLightError("按道路控灯时必须提供道路名称。")

            switch_mode = str(params.get("switch_on_mode") or "all").strip().lower()
            lamps = await self._resolve_all_target_lamps(
                scope=scope, switch_on_mode=switch_mode,
                street=street or None,
                cabinet_code=cab_code or None,
                pole_codes=pole_codes or None,
                lamp_effect=effect,
                request_prefix="tool-prop-lamps",
            )
            if not lamps:
                target_desc = cab_code if scope == "cabinet" else (street or ",".join(pole_codes))
                raise SmartLightNotFoundError(f"未在照明设施中找到匹配的目标灯具：{target_desc}。")

            norm: dict[str, JsonValue] = {
                "scope": scope,
                "street": street or str(lamps[0].get("street_name") or "") or None,
                "cabinet_code": cab_code or str(lamps[0].get("rtu_code") or "") or None,
                "district": str(params.get("district") or "").strip() or None,
                "pole_codes": cast(JsonValue, sorted(set(pole_codes))),
                "lamp_effect": effect,
                "switch_on_mode": switch_mode,
            }

            if kind == "lamp.control":
                action = str(params.get("action") or "").strip().lower()
                raw_dim = params.get("dimming")
                if action not in {"on", "off", "dim"}:
                    if raw_dim is not None:
                        action = "off" if int(raw_dim) == 0 else "dim"
                    else:
                        raise SmartLightError("单灯操作请选择开灯、关灯或调光。")
                if action == "dim" and raw_dim is None:
                    raise SmartLightError("调光必须指定亮度百分比。")
                dimming = 0 if action == "off" else (100 if action == "on" and raw_dim is None else int(raw_dim))  # type: ignore[arg-type]
                if dimming < 0 or dimming > 100:
                    raise SmartLightError("调光值必须在 0 到 100 之间。")
                norm["action"] = "off" if dimming == 0 else action
                norm["dimming"] = dimming
                action_text = "关灯(0%)" if dimming == 0 else ("全亮(100%)" if dimming == 100 else f"调光至{dimming}%")
            else:
                dimming = 100
                action_text = "解除临时控制恢复原方案"

            if is_daytime:
                warnings.append("白天非亮灯时段，请在送电后核对现场状态")
            if effect:
                warnings.append(clip(f"双臂独立保护：仅控制「{effect}」，同杆其他灯臂保持原状态不变", 120))

            targets = [
                OperationTarget(
                    label=clip(f"{r.get('post_code')} ({r.get('effect_name')})", 80),
                    detail=clip(
                        f"{_format_lamp_preview_state(r)} -> {action_text}",
                        120,
                    ),
                )
                for r in lamps[:20]
            ]
            rev = lamp_revision(lamps)
            if scope == "cabinet":
                scope_label = f"配电箱{cab_code}"
            elif scope == "street":
                scope_label = street
            else:
                scope_label = "、".join(sorted({str(r.get("post_code")) for r in lamps})[:3])
            scope_label += {"half_odd": "（单号杆）", "half_even": "（双号杆）"}.get(switch_mode, "")
            eff_part = f" {effect}" if effect else ""
            risk: Literal["low", "medium", "high"] = (
                "high"
                if (kind == "lamp.control" and dimming == 0 and not is_daytime) or len(lamps) >= 30
                else ("medium" if len(lamps) >= 5 or scope in {"street", "cabinet"} else "low")
            )
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"{scope_label}{eff_part} {action_text}", 80),
                summary=clip(f"拟对「{scope_label}{eff_part}」共{len(lamps)}盏灯具执行{action_text}。", 300),
                params=norm,
                targets=targets,
                target_count=len(lamps),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )
            self._ledger.save_prepared_operation(
                proposal,
                target_type=scope,
                target=cab_code if scope == "cabinet" else scope_label,
                rehearsal=not self._config.allow_live_control,
                extra_params={"origin": "hezhou.tool"},
            )
            return proposal

        if kind == "rtu.switch":
            query = str(params.get("rtu_code") or params.get("cabinet_code") or "").strip()
            action = str(params.get("action") or "").strip().lower()
            if action not in {"on", "off"}:
                raise SmartLightError("支路操作请选择合闸或分闸。")
            if not query:
                raise SmartLightError("必须提供控制箱或终端编号。")

            rel_rows = await self._sql.query(
                build_resolve_rtu_relays_sql(query=query),
                max_rows=50,
                request_id="tool-prop-rtu",
            )
            if not rel_rows:
                raise SmartLightNotFoundError(f"未找到控制箱/RTU：{query}。")

            first_rtu_id = str(rel_rows[0].get("rtu_id") or "")
            if not first_rtu_id or any(r.get("rtu_id") != first_rtu_id for r in rel_rows):
                raise SmartLightConflictError("控制箱编号不唯一，请指定准确的 RTU 编号。")
            rtu_relays = [r for r in rel_rows if str(r.get("rtu_id") or "") == first_rtu_id and r.get("rturelay_number") is not None]
            req_nums = [int(x) for x in cast(list[Any], params["relays"])] if isinstance(params.get("relays"), list) else None
            switchable: list[dict[str, Any]] = []
            excluded: list[dict[str, Any]] = []
            for rel in rtu_relays:
                num = _to_int(rel.get("rturelay_number"))
                if req_nums is not None and num not in req_nums:
                    continue
                if str(rel.get("external_power_flag")) != "0":
                    excluded.append(rel)
                else:
                    switchable.append(rel)
            if not switchable:
                raise SmartLightError("无可切换的常规照明支路（24小时外接电保护支路已自动锁定排除）。")
            if excluded:
                warnings.append("已自动锁定并排除24小时外接电保护支路，防止误断常电设备")

            rcode = str(rel_rows[0].get("rtu_code") or "")
            if not rcode or len(rel_rows) >= 50 or any(not r.get("rturelay_id") for r in switchable):
                raise SmartLightConflictError("支路清单或标识不完整，请核对台账。")
            cname = str(rel_rows[0].get("control_cabinet_name") or rel_rows[0].get("control_cabinet_code") or rcode)
            action_cn = "合闸开灯" if action == "on" else "分闸关灯"
            norm_rtu: dict[str, JsonValue] = {
                "rtu_code": rcode,
                "cabinet_code": cname,
                "action": action,
                "relays": cast(JsonValue, sorted(_to_int(r.get("rturelay_number")) for r in switchable)),
                "exclude_ext_power": True,
            }
            targets = [
                OperationTarget(
                    label=clip(f"{rcode} {relay_label(_to_int(r.get('rturelay_number')), r.get('rturelay_name'))}", 80),
                    detail=clip(
                        f"{_format_relay_preview_state(r)} -> {action_cn}",
                        120,
                    ),
                )
                for r in switchable[:20]
            ]
            rev = _relay_revision(switchable)
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"{cname} 支路{action_cn}", 80),
                summary=clip(f"拟对「{cname}（{rcode}）」共{len(switchable)}条支路执行{action_cn}。", 300),
                params=norm_rtu,
                targets=targets,
                target_count=len(switchable),
                risk="high" if action == "off" and not is_daytime else "medium",
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )
            self._ledger.save_prepared_operation(
                proposal,
                target_type="rtu",
                target=rcode,
                rehearsal=not self._config.allow_live_control,
                extra_params={"origin": "hezhou.tool"},
            )
            return proposal

        if kind == "alarm.dispose":
            raw_ids = params.get("alarm_ids")
            if isinstance(raw_ids, str):
                ids = [s.strip() for s in raw_ids.replace("，", ",").split(",") if s.strip()]
            elif isinstance(raw_ids, list):
                ids = [str(x).strip() for x in cast(list[Any], raw_ids) if str(x).strip()]
            else:
                ids = []
            if not ids:
                raise SmartLightError("请至少提供一条待处置的报警编号。")
            remark = clip(str(params.get("remark") or "运维确认已处置").strip(), 200)
            disposed_raw = self._disposed_raw_ids()
            raw_alarms = await self._sql.query(
                build_raw_alarms_sql(status="未处置", disposed_alarm_ids=disposed_raw, limit=500),
                max_rows=500,
                request_id="tool-prop-alarms",
            )
            by_id = {
                str(r.get("alarm_id")): r
                for r in raw_alarms
                if r.get("alarm_id")
                and _to_int(r.get("db_disposed_or_recovered")) == 0
                and str(r.get("alarm_id")) not in disposed_raw
            }
            resolved = [by_id[i] for i in ids if i in by_id]
            if len(resolved) != len(ids) or len(ids) != len(set(ids)):
                raise SmartLightNotFoundError("部分报警已处置、重复或编号无效，请刷新后重新选择。")
            resolved.sort(key=lambda r: str(r.get("alarm_id")))
            norm_a: dict[str, JsonValue] = {
                "alarm_ids": [str(r["alarm_id"]) for r in resolved],
                "rtu_alarm_ids": [str(r["alarm_id"]) for r in resolved if r.get("source") == "rtu"],
                "lamp_alarm_ids": [str(r["alarm_id"]) for r in resolved if r.get("source") == "lamp"],
                "remark": remark,
            }
            targets = [
                OperationTarget(
                    label=clip(f"{r['alarm_id']} {r.get('alarm_type')} ({r.get('device_code')})", 80),
                    detail=clip(f"未处置 -> 已处置({remark})", 120),
                )
                for r in resolved[:20]
            ]
            rev = compute_revision([[str(r["alarm_id"]), str(r.get("source"))] for r in resolved])
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"批量处置{len(resolved)}条报警", 80),
                summary=clip(f"拟将照明{len(resolved)}条未处置报警标记为已处置（备注：{remark}）。", 300),
                params=norm_a,
                targets=targets,
                target_count=len(resolved),
                risk="medium" if len(resolved) > 5 else "low",
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )
            self._ledger.save_prepared_operation(
                proposal,
                target_type="alarm",
                target="alarms",
                rehearsal=not self._config.allow_live_control,
                extra_params={"origin": "hezhou.tool"},
            )
            return proposal

        raise SmartLightError("暂不支持此类照明操作。")

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult:
        """Execute an OpenUI-confirmed operation (rehearsal ledger if allow_live_control=False, SmartWeb if True)."""
        ts = time.time()
        if proposal.source_mode != self.source_mode:
            return OperationResult(status="conflict", message="数据源模式已变化，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

        stored = self._ledger.get_operation(proposal.operation_id)
        if stored is None or stored.proposal != proposal or stored.params.get("origin") != "hezhou.tool":
            return OperationResult(status="conflict", message="预览单不匹配，请重新生成。", executed_at=ts)
        try:
            self._ledger.claim_operation(proposal.operation_id, rehearsal=not self._config.allow_live_control)
        except SmartLightConflictError as exc:
            return OperationResult(status="conflict", message=exc.message, executed_at=ts)

        if not self._config.allow_live_control:
            receipt = f"REHEARSAL-{proposal.operation_id[:8].upper()}"
            if proposal.kind == "alarm.dispose":
                raw_ids = [str(x) for x in cast(list[Any], proposal.params.get("alarm_ids") or [])]
                remark = str(proposal.params.get("remark") or "运维确认已处置")
                disp_cnt, _ = self._ledger.mark_alarms_disposed(
                    [(aid, 1) for aid in raw_ids],
                    remark=remark,
                    rehearsal=True,
                    disposed_at=self._now().strftime("%Y-%m-%d %H:%M:%S"),
                )
                affected = disp_cnt
            else:
                affected = proposal.target_count
            result = OperationResult(
                status="applied",
                message=clip(f"模拟记录已生成（未开启现场控灯权限，未操作现场设备）：已记录「{proposal.title}」，覆盖{affected}项。", 300),
                receipt_code=receipt,
                executed_at=ts,
                affected=affected,
            )
            self._ledger.finalize_operation(proposal.operation_id, status="applied", result=result, rehearsal=True)
            return result

        result = await self._dispatch_operation(proposal)
        self._ledger.finalize_operation(proposal.operation_id, status=result.status, result=result, rehearsal=False)
        return result

    async def _dispatch_operation(self, proposal: OperationProposal) -> OperationResult:
        ts = time.time()
        client = self._smartweb_client()
        receipt = f"LIVE-{proposal.operation_id[:8].upper()}"

        if proposal.kind in ("lamp.control", "lamp.cancel_override"):
            scope = str(proposal.params.get("scope") or "street")
            street = str(proposal.params.get("street") or "") or None
            cab_code = str(proposal.params.get("cabinet_code") or "") or None
            pole_codes = [str(p) for p in cast(list[Any], proposal.params.get("pole_codes") or [])]
            effect = str(proposal.params.get("lamp_effect") or "") or None
            lamps = await self._resolve_all_target_lamps(
                scope=scope,
                street=street,
                cabinet_code=cab_code,
                pole_codes=pole_codes or None,
                lamp_effect=effect,
                switch_on_mode=str(proposal.params.get("switch_on_mode") or "all"),
                request_prefix="exec-lamps",
            )
            cur_rev = lamp_revision(lamps)
            if cur_rev != proposal.expected_revision:
                return OperationResult(status="conflict", message="目标灯具状态已变更，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

            cancel = proposal.kind == "lamp.cancel_override"
            command = lamp_command(lamps, dimming=_to_int(proposal.params.get("dimming"), 100), cancel=cancel)
            endpoint = "/singlelamp/cancelSwitch" if cancel else "/singlelamp/switch"
            resp = await client.post_form(endpoint, command, is_write=True)
            if not (resp is True or str(resp).strip().lower() == "true"):
                return OperationResult(status="failed", message="现场控制未成功，请核查设备通信。", receipt_code=None, executed_at=time.time(), affected=0)
            result = OperationResult(
                status="applied",
                message=clip(f"已向现场下发控灯指令，覆盖{len(lamps)}盏灯具。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=len(lamps),
            )
            return result

        if proposal.kind == "rtu.switch":
            rcode = str(proposal.params.get("rtu_code") or "")
            relay_nums = [str(n) for n in cast(list[Any], proposal.params.get("relays") or [])]
            latest = await self._sql.query(
                build_resolve_rtu_relays_sql(query=rcode), max_rows=50, request_id="exec-rtu",
            )
            current = [r for r in latest if r.get("rtu_code") == rcode
                       and str(r.get("rturelay_number")) in relay_nums and str(r.get("external_power_flag")) == "0"]
            if not current or _relay_revision(current) != proposal.expected_revision:
                return OperationResult(status="conflict", message="支路状态或常电保护已变化，请重新预览。", executed_at=ts)
            resp = await client.post_form(
                "/rtuCommand/rtuSwitch",
                {
                    "operateType": str(proposal.params.get("action") or "on"),
                    "operateParam": [{"rtuCode": rcode, "rturelayNumberList": relay_nums}],
                    "excludeExtPower": "1",
                },
                is_write=True,
            )
            resp_dict = cast(dict[str, Any], resp) if isinstance(resp, dict) else {}
            if not isinstance(resp_dict.get("list"), list) or resp_dict.get("externalPowerFlag"):
                return OperationResult(status="failed", message="未确认所有支路成功，请复核。", executed_at=ts)
            raw_failed = resp_dict.get("list")
            failed_items = cast(list[Any], raw_failed) if isinstance(raw_failed, list) else []
            if failed_items:
                return OperationResult(status="failed", message=clip(f"部分支路切换失败（失败{len(failed_items)}路）。", 300), receipt_code=receipt, executed_at=time.time(), affected=0)
            result = OperationResult(
                status="applied",
                message=clip(f"已向{rcode}下发{len(relay_nums)}条支路控制指令。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=len(relay_nums),
            )
            return result

        if proposal.kind == "alarm.dispose":
            rtu_ids = [str(x) for x in cast(list[Any], proposal.params.get("rtu_alarm_ids") or [])]
            lamp_ids = [str(x) for x in cast(list[Any], proposal.params.get("lamp_alarm_ids") or [])]
            remark = str(proposal.params.get("remark") or "运维确认已处置")
            now_str = self._now().strftime("%Y-%m-%d %H:%M:%S")
            affected = await client.dispose_alarms(
                rtu_ids, lamp_ids, remark=remark, now=now_str, ledger=self._ledger,
            )
            result = OperationResult(
                status="applied",
                message=clip(f"已完成{affected}条现场报警处置。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=affected,
            )
            return result

        return OperationResult(status="failed", message="暂不支持此类照明操作。", receipt_code=None, executed_at=ts, affected=0)

    # ==================================================================
    # Part B: 8 Canvas WS RPC Methods (`LOCKED WIRE CONTRACT V3`)
    # ==================================================================

    async def _attach_alarm_patrol(
        self, result: dict[str, Any], lamps: list[dict[str, Any]], cabinets: list[dict[str, Any]],
        past_boxes: list[dict[str, Any]],
    ) -> None:
        start = _parse_timestamp(result.get("night_start"))
        end = _parse_timestamp(result.get("night_end"))
        unsafe = {r.get("rtu_code") for r in cabinets + lamps if r.get("hitch_dic_id") in {"htch047", "htch049", "htch050"}
                  or any(s in str(r.get("hitch_name")) for s in ("漏电", "短路", "跳闸", "缺相", "电源停电", "触电", "接地"))}
        hazardous = {r["lamp_post_code"] for r in lamps if r.get("lamp_post_code") and r.get("hitch_dic_id") in
                     {"htch047", "htch049", "htch050", "htch042", "htch075", "htch007", "htch019"}}
        # Safety checks apply even outside the patrol lookup window, or if its data is unavailable.
        for lamp in lamps:
            if lamp.get("hitch_dic_id") in {"htch074", "htch006"} and lamp.get("has_pole") is True:
                if lamp.get("rtu_code") in unsafe or lamp.get("lamp_post_code") in hazardous:
                    lamp["safety_block"] = True
        if not start or not end or start >= end:
            return
        now = _parse_timestamp(result.get("snapshot_at"))
        if now:
            pending = [(r, last) for r in lamps if (last := cut_window(r, now))]
            if pending:
                ids = {str(r["alone_lamp_id"]) for r, _ in pending}
                times = [last for _, last in pending]
                samples = await self._sql.query_one(
                    build_cut_samples_sql(ids, min(times)-timedelta(minutes=25), max(end, max(times))),
                    request_id="alarm-cut",
                )
                cuts: dict[str, list[dict[str, Any]]] = {}
                for sample in _parse_json_list(samples.get("samples")):
                    cuts.setdefault(sample["alone_lamp_id"], []).append(sample)
                for row, last in pending:
                    points = cuts.get(row["alone_lamp_id"], [])
                    if row.get("lamp_post_code") in hazardous or row.get("rtu_code") in unsafe:
                        row["safety_block"] = True
                    row["cut_samples"] = points
                    row["later_dark"] = any(
                        _to_float(p.get("voltage")) >= 100 and p.get("active_power") == 0
                        and (at := _parse_timestamp(p["cop_date"])) and max(last, start) < at <= end for p in points
                    )
        heads = {str(r["alone_lamp_id"]) for r in lamps if r.get("hitch_dic_id") == "htch002" and r.get("alone_lamp_id")}
        boxes = {str(r["rtu_id"]) for r in cabinets + past_boxes if r.get("rtu_id")
                 and r.get("hitch_dic_id") in {"htch017", "htch068", "htch069"}}
        history: dict[str, list[dict[str, Any]]] = {}
        if heads or boxes:
            rows = await self._sql.query_one(build_alarm_patrol_sql(heads, boxes, start, end), request_id="alarm-patrol")
            for group, key in (("heads", "alone_lamp_id"), ("phases", "rtu_id")):
                for sample in _parse_json_list(rows.get(group)):
                    history.setdefault(sample[key], []).append(sample)
        for item in lamps + cabinets + past_boxes:
            owner = item.get("alone_lamp_id") if "lamp_post_code" in item else item.get("rtu_id")
            item.update(night_start=str(start), night_end=str(end), samples=history.get(str(owner), []),
                        unsafe_box=item.get("rtu_code") in unsafe)

    async def _load_full_alarms_snapshot(self, request_id: str = "canvas-alarms") -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        rev = self._ledger.revision()
        if (
            request_id == "canvas-alarms"
            and self._alarm_inflight is not None
            and self._alarm_inflight[0] is loop
            and self._alarm_inflight[1] == rev
            and not self._alarm_inflight[2].done()
        ):
            return await self._alarm_inflight[2]

        if request_id == "canvas-alarms":
            task = loop.create_task(self._compute_full_alarms_snapshot(request_id))
            self._alarm_inflight = (loop, rev, task)
            try:
                return await task
            finally:
                if self._alarm_inflight is not None and self._alarm_inflight[2] is task:
                    self._alarm_inflight = None

        return await self._compute_full_alarms_snapshot(request_id)

    async def _compute_full_alarms_snapshot(self, request_id: str = "canvas-alarms") -> dict[str, Any]:
        read_revision = self._ledger.revision()
        configs, bindings = self._ledger.circuit_records()
        boxes = await self._circuit_state() if configs or bindings else []
        targets = {h["alone_lamp_id"]: h["rturoad_id"] for b in boxes for h in b["lamps"] if h["rturoad_id"]}
        sql = build_alarm_snapshot_sql(targets) if targets else Q4_ALARM_SNAPSHOT
        result = await self._sql.query_one(sql, request_id=request_id)

        def alarm_rows(key: str) -> list[dict[str, Any]]:
            raw = result.get(key, "")
            if raw is None:  # PostgreSQL JSON_AGG over zero rows
                return []
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except ValueError as exc:
                    raise SmartLightError("未取得完整告警清单，请刷新后重试。") from exc
            if not isinstance(raw, list) or not all(isinstance(item, dict) for item in cast(list[Any], raw)):
                raise SmartLightError("未取得完整告警清单，请刷新后重试。")
            return cast(list[dict[str, Any]], raw)

        cabinets = alarm_rows("cabinets")
        lamps = alarm_rows("lamps")
        past_lamps = alarm_rows("recovered")
        observations = alarm_rows("observations")
        past_boxes = alarm_rows("recovered_cabinets")
        await self._attach_alarm_patrol(result, lamps, cabinets, past_boxes)
        raw_total = len(cabinets) + len(lamps) + len(past_lamps) + len(past_boxes)
        breakdown = raw_alarm_breakdown(
            (row.get("hitch_name") for row in lamps + past_lamps),
            (row.get("hitch_name") for row in cabinets + past_boxes),
        )
        disposed_map = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
        disposed_raw = extract_disposed_raw_alarm_ids(disposed_map)
        archived = disposed_raw | set(disposed_map)
        outages: dict[str, list[dict[str, Any]]] = {}
        cabinet_alarms: dict[str, list[dict[str, Any]]] = {}
        for box in cabinets:
            if box.get("rtu_code"):
                cabinet_alarms.setdefault(str(box["rtu_code"]).strip(), []).append(box)
            if box.get("rtu_code") and box.get("hitch_name") in {"电源停电", "回路断路", "缺相"}:
                outages.setdefault(str(box["rtu_code"]), []).append(box)
        loads: dict[str, list[dict[str, Any]]] = {}
        for load in alarm_rows("underload"):
            loads.setdefault(str(load["alarm_id"]), []).append(load)
        if boxes:
            resolved_lines = configured_alarms(boxes, cabinets)
            occupied = {(b["rtu_code"], c["addr"]) for b in boxes for c in b["circuits"]
                        if c["lamp_count"] or c["loaded_missing"]}
            for box in cabinets:
                aid = str(box["alarm_id"])
                if aid in resolved_lines:
                    box["configured_rule"] = resolved_lines[aid]
                for load in loads.get(aid, []):
                    if (box.get("rtu_code"), load["address"]) in occupied:
                        load["declared_heads"] = max(1, load.get("declared_heads") or 0)
        matches: list[dict[str, Any]] = []
        uc_params = parse_undercurrent_params(result.get("undercurrent_params"))
        daylit_settings, daylit_note = _daylit_settings(result)

        def separate(rows: list[dict[str, Any]], *, cabinet: bool, periodic: bool) -> list[dict[str, Any]]:
            return separate_plan_alarms(
                rows, cabinet=cabinet, periodic=periodic, snapshot_at=result.get("snapshot_at"),
                archived=archived, outages=outages, cabinet_alarms=cabinet_alarms, loads=loads, matches=matches,
                undercurrent_params=uc_params, daylit_note=daylit_note,
            )

        now = _parse_timestamp(result.get("snapshot_at"))
        recovered = separate(past_lamps, cabinet=False, periodic=True)
        recovered_boxes, _ = correlate(
            separate(past_boxes, cabinet=True, periodic=True), [], [], set(), now=now, recovered=True,
        )
        for box in recovered_boxes:
            recovered.append({
                **box, "item_category": "SELF_RECOVERED", "origin_tbl": "rtu",
                "occur_time": box["occur_date"], "last_seen_time": box.get("last_date"),
            })
        recovered.sort(key=lambda r: str(r.get("last_seen_time") or "").replace("T", " "), reverse=True)
        disabled = sum(bool(c.get("disabled")) for c in cabinets)
        eligible: list[dict[str, Any]] = []
        offline: list[dict[str, Any]] = []
        recent = 0
        maintenance = OFFLINE_RULE in self._ledger.alarm_calibrations()
        blocked = {r["lamp_post_code"] for r in lamps if r.get("lamp_post_code")
                   and r.get("hitch_dic_id") not in {"htch028", "htch045"}}
        for lamp in separate(lamps, cabinet=False, periodic=False):
            bucket = lamp.get("bucket")
            if bucket == "disabled":
                disabled += 1
            elif bucket == "recent":
                recent += 1
            elif bucket == "chronic":
                movable = (maintenance_eligible(lamp, now, blocked) and str(lamp["alarm_id"]) not in archived
                           and "LAMP-" + str(lamp["alarm_id"]) not in archived)
                moved = movable and maintenance
                lamp["maintenance_eligible"] = movable
                if not moved:
                    eligible.append(lamp)
                offline.append({
                    "movable": movable, "moved": moved,
                    "id": lamp["alarm_id"], "pole": lamp.get("lamp_post_code") or "",
                    "road": lamp.get("street_name") or "", "cabinet": lamp.get("rtu_code") or "",
                    "effect": lamp.get("lamp_effect_name") or "", "name": lamp["hitch_name"],
                    "since": str(lamp["occur_time"])[:19].replace("T", " "),
                    "hours": lamp.get("elapsed_hours"),
                })
            else:
                eligible.append(lamp)
        offline.sort(key=lambda row: (row["since"], row["id"]))
        active_boxes = [c for c in cabinets if not c.get("disabled")]
        cab_rows, independent = correlate(
            separate(active_boxes, cabinet=True, periodic=False),
            eligible, observations, disposed_raw, now=now,
        )
        power = self._ledger.lamp_power_configs()
        heads = {str(r["alarm_id"]): r for r in lamps}
        for match in matches:
            config = power.get(str(match.get("alone_lamp_id")))
            if (not config or match["periodic"] or match["rule_key"] not in {"under05", "overcurrent_mismatch"}
                    or config["pole_code"] != match["device_code"] or config["catalog_w"] != match.get("rated_w")):
                continue
            watts = config["calibrated_w"]
            match["evidence"] += f" 工作台参考已从 {config['catalog_w']:g}W 校准为 {watts:g}W。"
            actual = _to_float(match.get("reference_w"))
            if match["rule_key"] == "under05":
                row = heads[match["event_id"].removeprefix("PLAN-")]
                dim = _to_float(row.get("dimming_value"))
                if 50 <= dim <= 100 and 195 <= _to_float(row.get("voltage")) <= 255:
                    actual = _to_float(row.get("active_power")) * 100 / dim
            if abs(actual - watts) <= watts * 0.1:
                match["circuit_resolved"] = True
        studio = self._ledger.lighting_plans()
        if studio and now:
            ratings = active_ratings(studio, now.date().isoformat())
            by_id = {"PLAN-" + str(c["alarm_id"]): c for c in active_boxes}
            for match in matches:
                if (match["rule_key"] == "rating" and not match["periodic"]
                        and aligned_underload(by_id.get(match["event_id"], {}), ratings)):
                    match["circuit_resolved"] = True
                    match["evidence"] += " 已与工作台分时电流基准核对相符。"
        matches.sort(key=lambda item: item["periodic"])
        def _is_lamp_safety_item(item: dict[str, Any]) -> bool:
            h = str(item.get("hitch_name") or "")
            return any(k in h for k in ("漏电", "过流", "接地")) or (
                "过压" in h and _to_float(item.get("voltage"), 0.0) >= 300.0
            )

        # Independent electrical safety alerts precede ordinary faults, even in a large city list.
        independent.sort(key=lambda item: (item.get("bucket") == "chronic", not _is_lamp_safety_item(item)))
        item_rows = independent + recovered
        all_clusters: list[dict[str, Any]] = []
        underlying_by_event: dict[str, dict[str, list[str]]] = {}
        repair_details: dict[str, dict[str, Any]] = {}

        for r in cab_rows:
            rcode = str(r.get("rtu_code") or "")
            linked = cast(list[dict[str, Any]], r["linked"])
            cname = str(r.get("control_cabinet_name") or rcode or "未关联配电箱")
            rtu_types = r["alarm_name"]
            urgent = bool(linked) or any(x in rtu_types for x in ("漏电", "过电流", "电源停电", "缺相"))
            if "回路断路" in rtu_types or "回路欠电流" in rtu_types:
                urgent |= any(line.get("dark", 0) * 2 >= max(1, line["heads"]) or line.get("lost") is True
                              for line in loads.get(str(r["alarm_id"]), [])
                              if line["address"] in str(r.get("hitch_intro")))
            sev = "critical" if urgent else "high"
            samples = sorted({str(entry["lamp_post_code"]) for entry in linked})
            rtu_ids = [str(r["alarm_id"])]
            lamp_rep_ids = [str(entry["alarm_id"]) for entry in linked if entry["origin_tbl"] == "report"]
            lamp_live_ids = [str(entry["alarm_id"]) for entry in linked if entry["origin_tbl"] == "live"]
            raw_cnt = 1 + len(linked)
            # A cabinet may have many independent incidents over its lifetime.
            identity = [sorted(rtu_ids), sorted(lamp_rep_ids), sorted(lamp_live_ids)]
            event_id = f"CAB-{rcode}-{compute_revision(identity)[:16]}"
            repair_details[event_id] = {"coord": _resolve_coord(r), "poles": samples}
            underlying_by_event[event_id] = {
                "rtu_ids": rtu_ids,
                "lamp_report_ids": lamp_rep_ids,
                "lamp_live_ids": lamp_live_ids,
            }

            all_sub_ids = [*rtu_ids, *lamp_rep_ids, *lamp_live_ids]
            all_subs_disposed = bool(all_sub_ids) and all(sid in disposed_raw for sid in all_sub_ids)
            is_disp = all_subs_disposed

            valid_road = str(
                r["valid_street_name"]
                if "valid_street_name" in r
                else (r.get("street_name") or "")
            ).strip()
            evidence = r["evidence"]
            all_clusters.append(
                {
                    "event_id": event_id,
                    "kind": "cabinet",
                    "nature": "urgent",
                    "severity": sev,
                    "alarm_name": r.get("hitch_name") or rtu_types,
                    **_alarm_times(r),
                    "title": (f"{cname}（{rcode}）" if rcode and rcode != cname else cname) + f" / {rtu_types}",
                    "road": valid_road,
                    "focus_road": valid_road,
                    "rtu_code": rcode,
                    "device_code": rcode,
                    "raw_count": raw_cnt,
                    "evidence": evidence,
                    "evidence_detail": r["evidence_detail"],
                    "noise_keep_reason": retention_reason(r, now),
                    "sample_poles": samples[:5],
                    "related_poles": samples,
                    "recovered": False,
                    "disposed": is_disp,
                    "disposed_at": max((disposed_map.get(i, "") for i in all_sub_ids), default="") if is_disp else None,
                }
            )

        local_positions = self._ledger.pole_coordinates()
        for it in item_rows:
            aid = str(it.get("alarm_id") or "")
            cat = str(it.get("item_category") or "")
            origin_tbl = str(it.get("origin_tbl") or "report")
            is_rec = cat == "SELF_RECOVERED"
            prefix = "REC" if is_rec else "LAMP"
            event_id = f"{prefix}-{aid}"
            rtu_code_val = str(it.get("rtu_code") or "")
            pcode = str(it.get("lamp_post_code") or "")
            has_pole = bool(pcode and it.get("has_pole", True) and origin_tbl != "rtu")

            is_disp = event_id in disposed_map or aid in disposed_raw

            if not is_rec and aid:
                point = _resolve_coord(it)
                if has_pole and not valid_point(*point) and (local := local_positions.get(pcode)):
                    point = (local["lng"], local["lat"])
                repair_details[event_id] = {"coord": point, "poles": [pcode] if has_pole else []}
                underlying_by_event[event_id] = {
                    "rtu_ids": [aid] if origin_tbl == "rtu" else [],
                    "lamp_report_ids": [aid] if origin_tbl == "report" else [],
                    "lamp_live_ids": [aid] if origin_tbl == "live" else [],
                }

            hname = str(it.get("hitch_name") or "单灯故障")
            eff = str(it.get("lamp_effect_name") or "")
            rname = str(it.get("rtu_name") or "")
            valid_road = str(
                it["valid_street_name"]
                if "valid_street_name" in it
                else (it.get("street_name") or "")
            ).strip()
            road_display = valid_road or str(it.get("street_name") or "")
            if origin_tbl == "rtu":
                label = it.get("control_cabinet_name") or rname or "配电箱"
                device = f"{label}（{rtu_code_val}）" if rtu_code_val else label
                hname = it.get("alarm_name") or hname
            else:
                device = " ".join(filter(None, [pcode or "杆号待核", eff]))
            proof = ({"evidence": it["evidence"], "evidence_detail": it["evidence_detail"]}
                     if origin_tbl == "rtu" else lamp_evidence(it, now, recovered=is_rec))
            sev_item = "recovered" if is_rec else ("high" if _is_lamp_safety_item(it) else "medium")

            all_clusters.append(
                {
                    "event_id": event_id,
                    "kind": "recovered" if is_rec else "lamp",
                    "nature": "communication" if it.get("bucket") == "chronic" else
                              "urgent" if "漏电" in hname or it.get("hitch_dic_id") in {"htch047", "htch049", "htch050"}
                              else "hardware",
                    "severity": sev_item,
                    "alarm_name": hname,
                    **_alarm_times(it),
                    **({"noise_keep": it["noise_keep"]} if it.get("noise_keep") else {}),
                    **({"noise_keep_reason": reason} if not is_rec and (reason := retention_reason(it, now)) else {}),
                    "title": f"{device} / {hname}",
                    "road": road_display,
                    "focus_road": valid_road,
                    "rtu_code": rtu_code_val,
                    "device_code": pcode or rtu_code_val, "has_pole": has_pole,
                    "raw_count": 1,
                    **proof,
                    "sample_poles": [pcode] if has_pole else [],
                    "recovered": is_rec,
                    "disposed": is_disp,
                    "disposed_at": disposed_map.get(event_id) or disposed_map.get(aid),
                }
            )

        for cluster in all_clusters:
            details = repair_details.get(cluster["event_id"])
            if details and _valid_hezhou_coord(*details["coord"]):
                cluster["lng"], cluster["lat"] = details["coord"]

        cabinet_undisposed = sum(1 for c in all_clusters if c["kind"] == "cabinet" and not c["disposed"])
        lamp_undisposed = sum(1 for c in all_clusters if c["kind"] == "lamp" and not c["disposed"])
        recovered_undisposed = sum(1 for c in all_clusters if c["kind"] == "recovered" and not c["disposed"])
        disposed_total = sum(1 for c in all_clusters if c["disposed"])
        actionable_events = cabinet_undisposed + lamp_undisposed

        category_counts = {
            "all_active": actionable_events,
            "plan_false": len(matches),
            "cabinet": cabinet_undisposed,
            "lamp": lamp_undisposed,
            "recovered": recovered_undisposed,
            "disposed": disposed_total,
        }

        archived_active = sum(c["raw_count"] for c in all_clusters if c["disposed"] and not c["recovered"])
        linked_total = sum(c["raw_count"] - 1 for c in all_clusters if c["kind"] == "cabinet" and not c["disposed"])
        moved_count = sum(r["moved"] for r in offline)
        excluded = len(recovered) + disabled + recent + moved_count + archived_active
        if raw_total - excluded - linked_total - len(matches) != actionable_events:
            raise SmartLightError("告警分类数量不一致，请刷新后重试。")
        funnel = {
            "raw_total": raw_total,
            "raw_breakdown": breakdown,
            "plan_total": len(matches),
            "non_dispatch": excluded,
            **daylit_settings,
            "unrated_boxes": result.get("unrated_boxes"),
            "unrated_disabled": result.get("unrated_disabled"),
            "daytime_or_transient_filtered": disabled + recent,
            "disabled_excluded": disabled,
            "recent_offline": recent,
            "chronic_comm_offline": len(offline),
            "maintenance_enabled": maintenance,
            "maintenance_eligible": sum(r["movable"] for r in offline),
            "maintenance_count": moved_count,
            "self_recovered": len(recovered),
            "archived_active": archived_active,
            "clustered_lamp_alarms": linked_total,
            "active_clusters": cabinet_undisposed,
            "isolated_faults": lamp_undisposed,
            "actionable_events": actionable_events,
            "category_counts": category_counts,
        }
        # Keep the exact alarm owners for pole verification, including threshold records.
        owners = {aid: eid for eid, ids in underlying_by_event.items()
                  for aid in ids["lamp_report_ids"] + ids["lamp_live_ids"]}
        plans = {m["event_id"].removeprefix("PLAN-"): m["event_id"] for m in matches if m["has_pole"]}
        by_pole: dict[str, list[dict[str, Any]]] = {}
        for past, rows_list in ((False, lamps), (True, past_lamps)):
            for item in rows_list:
                aid = str(item["alarm_id"])
                code = item.get("lamp_post_code")
                is_past = past or item.get("item_category") == "SELF_RECOVERED"
                owner = plans.get(aid) or owners.get(aid) or (f"REC-{aid}" if is_past else None)
                if not code or owner in disposed_map or aid in disposed_raw:
                    continue
                by_pole.setdefault(code, []).append({
                    **{k: v for k, v in item.items() if k not in {"samples", "cut_samples"}},
                    "event_id": owner,
                    "historical": False,
                    "non_current": is_past,
                    "archivable": bool(owner and not is_past and not owner.startswith("CAB-") and not self._config.allow_live_control),
                })
        # Share only the read model. Disposal always verifies fresh source rows.
        snapshot = {
            "snapshot_id": uuid.uuid4().hex,
            "funnel": funnel,
            "category_counts": category_counts,
            "offline_ledger": offline,
            "all_clusters": all_clusters,
            "plan_records": matches,
            "patrol_alarms": by_pole,
            "repair_details": repair_details,
            "undercurrent_params": uc_params,
            "cycle_context": {key: result.get(key) for key in (
                "snapshot_at", "today_sunrise", "today_sunset", "dimming_evening_cleared_arms",
                "active_plans", "expired_plans",
            )},
        }
        if read_revision == self._ledger.revision():
            self._alarm_revision = read_revision
            self._alarm_read_cache = (time.monotonic(), set(disposed_map), snapshot)
        return {
            **snapshot,
            "underlying_by_event": underlying_by_event,
        }

    async def _prewarm_power_candidates(self) -> None:
        try:
            await asyncio.sleep(0.6)
            tasks = []
            if self._power_cache is None or time.monotonic() - self._power_cache[0] >= self._POWER_CACHE_SECONDS:
                tasks.append(self._power_candidates())
            if self._line_cache is None or time.monotonic() - self._line_cache[0] >= self._LINE_CACHE_SECONDS:
                tasks.append(self._circuit_rows())
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        except Exception:
            return

    async def get_canvas_briefing(self) -> dict[str, Any]:
        if self._is_live_http and (
            self._power_cache is None
            or time.monotonic() - self._power_cache[0] >= self._POWER_CACHE_SECONDS
            or self._line_cache is None
            or time.monotonic() - self._line_cache[0] >= self._LINE_CACHE_SECONDS
        ):
            asyncio.create_task(self._prewarm_power_candidates())
        briefing, alarms, _ = await self._briefing_snapshot()
        # The center opened after refresh must reuse this briefing's exact fault and health probes.
        self.snapshots.invalidate("governance_overview")
        return {**briefing, "alarm_snapshot_id": alarms["snapshot_id"]}

    async def _briefing_snapshot(self, *, handover: bool = False) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """The briefing and handover details must use the same alarms and meter readings."""
        disposed_raw = self._disposed_raw_ids()
        (
            cockpit,
            street_rates,
            catalog_rows,
            alarms_snap,
            (energy_rows, cab_rows, live_pages, native),
        ) = await asyncio.gather(
            self._sql.query_one(build_q1_1_cockpit_summary_sql(
                disposed_raw, watts=power_expr("al", self._ledger.lamp_power_configs()),
            ), request_id="canvas-brief-q11"),
            self._sql.query(Q1_2_STREET_RATES, max_rows=20, request_id="canvas-brief-q12"),
            self._sql.query(build_q_streets_catalog_sql(disposed_raw), max_rows=150, request_id="canvas-brief-streets"),
            self._load_full_alarms_snapshot(),
            self._health_inputs(disposed_raw, source="handover" if handover else "brief"),
        )
        summary = None
        if not handover:
            self._filter_governed_alarms(cab_rows, alarms_snap)
            cards, _ = _health_checks([_format_energy_anomaly_row(r) for r in energy_rows], cab_rows, live_pages, native)
            summary = health_summary(cards)
            # The center follows the briefing immediately. Reuse the same 28 probes for this snapshot only.
            self._brief_health = (alarms_snap["snapshot_id"], self._ledger.alarm_calibrations(), summary)
        power_dev_page = live_pages.get("power_deviation")

        funnel = cast(dict[str, Any], alarms_snap["funnel"])
        all_clusters = cast(list[dict[str, Any]], alarms_snap["all_clusters"])
        undisposed_cabs = [c for c in all_clusters if c["kind"] == "cabinet" and not c["disposed"]]

        raw_alarms = _to_int(funnel.get("raw_total"))
        root_clusters = _to_int(funnel.get("active_clusters"))
        isolated_faults = _to_int(funnel.get("isolated_faults"))
        actionable_events = _to_int(funnel.get("actionable_events"))
        noise_red_pct = (
            round(max(0.0, (1.0 - actionable_events / raw_alarms) * 100.0), 1)
            if raw_alarms > 0
            else 0.0
        )

        sunrise = _fmt_hhmm(cockpit.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(cockpit.get("sunset_time"), "17:53")
        midnight_hours = _calc_midnight_hours(sunrise)

        # Unified saving math shared with Tab 3 (50% midnight aux-arm dimming across city aux rated kW).
        aux_kw_city = _to_float(cockpit.get("aux_road_kw"))
        saving_kwh_month = (
            round(aux_kw_city * 0.50 * midnight_hours * 30, 1)
            if aux_kw_city > 0 and cockpit.get("sunrise_time") else None
        )
        reg_roads = _to_int(cockpit.get("street_total"), len(catalog_rows))
        active_roads = _to_int(cockpit.get("active_street_total"), len(catalog_rows))
        active_plans = _to_int(cockpit.get("active_plans"))
        expiring_today = _to_int(cockpit.get("expiring_today"))
        expired_plans = _to_int(cockpit.get("expired_plans"))
        checks: dict[str, Any] = {}
        if any(self._ledger.plan_records()):
            overview = await self.get_canvas_plans_overview()
            checks = overview["plan_checks"]
            active_plans = checks["active"]
            expiring_today = sum(p.get("days_left") == 0 for p in overview["plans"])
            expired_plans = overview["expired"]

        # Insight 1: Critical Root-Cause Outage (cross-verify tonight's live status & NEVER glue unrelated cabinets!)
        live_by_road = {str(s.get("street_name") or ""): s for s in catalog_rows if s.get("street_name")}
        worst_street = street_rates[0] if street_rates else {}
        top_cluster = undisposed_cabs[0] if undisposed_cabs else {}

        crit_road = str(worst_street.get("street_name") or "")
        crit_unlit = _to_int(worst_street.get("abnormal_close_count"))
        crit_open = round(_to_float(worst_street.get("open_rate_pct")), 2)
        crit_online = (
            f"{_to_float(worst_street['online_rate_pct']):.2f}%"
            if worst_street.get("online_rate_pct") is not None else "暂无数据"
        )

        live_st = live_by_road.get(crit_road) if crit_road else None
        has_live_metrics = live_st is not None and "live_lit_poles" in live_st
        live_poles = _to_int(live_st.get("pole_count")) if live_st else 0
        live_lit = _to_int(live_st.get("live_lit_poles")) if live_st else 0
        live_lit_alarm = _to_int(live_st.get("live_lit_alarm_poles")) if live_st else 0
        live_unlit = _to_int(live_st.get("live_unlit_poles")) if live_st else 0
        live_faults = _to_int(live_st.get("live_fault_poles")) if live_st else 0
        recovered_tonight = (
            has_live_metrics
            and live_poles > 0
            and live_lit >= live_poles * 0.85
            and live_faults <= max(3, int(live_poles * 0.1))
        )

        same_road_cluster = (
            next(
                (
                    c
                    for c in undisposed_cabs
                    if crit_road and (c.get("focus_road") == crit_road or c.get("road") == crit_road)
                ),
                None,
            )
            if crit_road
            else None
        )

        if crit_road and crit_unlit >= 20 and not recovered_tonight:
            lit_total = live_lit + live_lit_alarm
            live_note = ""
            advice = "请核对回路与异常灯杆是否对应。" if same_road_cluster else "请核对接触器和出线开关。"
            if has_live_metrics and live_poles > 0 and live_lit_alarm > 0:
                live_note = (
                    f"最近监测 {live_poles} 杆中已亮灯 {lit_total} 杆"
                    f"（其中 {live_lit_alarm} 杆亮灯有告警），灭灯 {live_unlit} 杆。"
                )
                if live_unlit == 0 or lit_total >= live_poles * 0.85:
                    advice = "请核对日报口径与单灯告警原因（含调光欠流）。"
            elif has_live_metrics and live_faults > 0 and not same_road_cluster:
                live_note = f"最近监测 {live_poles} 杆，{live_faults} 杆异常。"
            if same_road_cluster is not None:
                sr_rtu = str(same_road_cluster.get("rtu_code") or "")
                sr_title = str(same_road_cluster.get("title") or sr_rtu)
                live_note += f"同路另有告警「{sr_title}」。"
                crit_focus: dict[str, Any] = {"road": crit_road, "cabinet_code": sr_rtu}
            else:
                crit_focus = {"road": crit_road}
            insight_crit = {
                "id": "insight-critical-outage",
                "level": "critical",
                "badge": "日报未亮",
                "title": f"{crit_road}日报统计未亮 {crit_unlit} 盏（最新日报亮灯率 {crit_open}% / 在线率 {crit_online}）",
                "detail": live_note + advice,
                "target_tab": "topology",
                "focus": crit_focus,
                "ask_prompt": f"{cockpit.get('open_rate_date') or '最近一期'} {crit_road}日报统计未亮 {crit_unlit} 盏，亮灯率 {crit_open}%。请按最近一次监测记录逐杆核对配电箱、支路与单灯，区分无数据和实际熄灯。",
            }
        elif top_cluster:
            tc_rtu = str(top_cluster.get("rtu_code") or "")
            tc_road = str(top_cluster.get("focus_road") or "")
            tc_title = str(top_cluster.get("title") or tc_rtu)
            rec_prefix = (
                f"（注：{crit_road}最新日报灭灯 {crit_unlit} 盏，最近监测记录 {live_lit}/{live_poles} 杆亮灯）"
                if (crit_road and crit_unlit >= 20 and recovered_tonight)
                else ""
            )
            insight_crit = {
                "id": "insight-critical-cluster",
                "level": "critical",
                "badge": "待核查 / 配电箱告警",
                "title": tc_title,
                "detail": f"{top_cluster.get('evidence') or ''} {rec_prefix}".strip(),
                "target_tab": "topology",
                "focus": {
                    **({"road": tc_road} if tc_road else {}),
                    "cabinet_code": tc_rtu,
                    "scope_mode": "cabinet",
                },
                "ask_prompt": f"帮我深度诊断配电箱 {tc_rtu} 告警，核对供电回路与下游实测电压、电流",
            }
        else:
            fallback_road = crit_road
            rec_note = (
                f"最近监测记录 {live_lit}/{live_poles} 杆正常亮灯，仅余 {live_faults} 杆零散异常。"
                if recovered_tonight
                else "本次查询未见待办配电箱事件，请结合监测数据核对。"
            )
            insight_crit = {
                "id": "insight-critical-healthy",
                "level": "critical",
                "badge": "状态 / 重点路段复核",
                "title": f"{fallback_road}供电复核（报表灭灯 {crit_unlit} 盏）" if crit_road else "暂无道路考核数据",
                "detail": rec_note,
                "target_tab": "topology",
                "focus": {"road": fallback_road},
                "ask_prompt": f"帮我核查{fallback_road}最近一次监测的亮灯记录与异常灯杆，区分无数据和关灯",
            }

        insight_saving: dict[str, Any] = {
            "id": "insight-saving-dimming",
            "level": "saving",
            "badge": "节能测算",
            "title": (
                f"辅道灯下半夜调至 50%，相比整夜全亮每月约少用 {saving_kwh_month:,} kWh"
                if saving_kwh_month is not None else "缺少辅道灯功率或日出数据，暂无法估算"
            ),
            "detail": "按工作台参考额定功率和 30 天估算。实际增减用电还需对照现行时控方案与照度要求。",
            "target_tab": "control",
            "focus": {},
            "ask_prompt": "请根据现行时控方案，找出适合下半夜辅道灯调光的道路并测算节电收益",
        }

        # Insight 3: Predictive Sub-health
        meter_counts = Counter(r.get("energy_anomaly_type") for r in energy_rows)
        health_focus = {"health_node": "power_deviation"}
        if power_dev_page is None:
            power_note = "单灯功率诊断暂不可用，请稍后重试。"
        elif not power_dev_page[0]:
            power_note = "本次诊断未检出功率偏离灯具。"
        else:
            sample = power_dev_page[0][0]
            code = str(sample.get("灯杆编号") or "").strip()
            rated = _to_float(sample.get("额定功率(W)"), -1)
            measured = _to_float(sample.get("实测功率(W)"), -1)
            power_note = f"功率偏离记录共 {power_dev_page[1]} 条。"
            if code and rated > 0 and measured >= 0:
                health_focus["pole_code"] = code
                power_note += f"{code} 额定 {rated:g} W，实测 {measured:g} W。"

        meter_notes = [
            f"{meter_counts[key]} 台{label}"
            for key, label in (("MISSING_METER_UPLOAD", "未抄表"), ("INVALID_METER_READING", "读数异常待查"))
            if meter_counts[key]
        ]
        missing_note = "另有 " + "、".join(meter_notes) + "。" if meter_notes else ""
        insight_subhealth = {
            "id": "insight-subhealth-audit",
            "level": "subhealth",
            "badge": "设备隐患提醒",
            "title": (f"检出 {meter_counts['DROP_GT_50PCT']} 台配电箱日电量下降至少 50%，"
                      f"{meter_counts['SPIKE_GT_50PCT']} 台上升至少 50%"),
            "detail": f"{power_note}{missing_note}",
            "target_tab": "audit",
            "focus": health_focus,
            "ask_prompt": "帮我梳理全城日电量异常波动的控制箱和实测功率偏离额定值的单灯清单，区分开关反馈异常和实际功率衰减",
        }

        insights = [insight_crit, insight_saving, insight_subhealth]
        if active_plans == 0 and expired_plans > 0:
            plan_counts = checks or await self._audit_plan_checks() or {}
            recent = plan_counts.get("recent_expired")
            eligible = plan_counts.get("eligible")
            recent_note = f"其中 {recent} 套为近期到期，" if recent else ""
            gap_note = f"，或为 {eligible} 条支持单灯调光的未配方案路段补配方案" if eligible else ""
            insights.insert(0, {
                "id": "insight-plans-expired",
                "level": "critical",
                "badge": "方案已全到期",
                "title": f"全城 {expired_plans} 套节能方案均已到期，当前无在运行调光方案",
                "detail": f"{recent_note}夜间路灯将按满亮运行；可前往方案页一键续期{gap_note}。",
                "target_tab": "control",
                "focus": {"category": "expired_plans"},
                "ask_prompt": "当前全城已无在运行节能方案，请列出已过期方案的续期优先级，并评估夜间多耗电的风险。",
            })

        return {
            "source_mode": self.source_mode,
            "live_control": bool(self._config.allow_live_control),
            "clock": {
                "date": str(cockpit.get("sun_date") or self._now().date().isoformat()),
                "sunrise": sunrise,
                "sunset": sunset,
                "is_daytime_cut": bool(cockpit.get("is_daytime_cut")),
            },
            "scale": {
                "roads": active_roads,
                "registered_roads": reg_roads,
                "cabinets": _to_int(cockpit.get("cabinet_total")),
                "rtus_total": _to_int(cockpit.get("rtu_total")),
                "rtus_online": _to_int(cockpit.get("rtu_online")),
                "rtus_offline": _to_int(cockpit.get("rtu_offline")),
                "rtus_disabled": _to_int(cockpit.get("rtu_disabled")),
                "poles": _to_int(cockpit.get("pole_total")),
                "lamps": _to_int(cockpit.get("lamp_total")),
                "relays": _to_int(cockpit.get("relay_total")),
                "rated_kw": round(_to_float(cockpit.get("total_rated_kw")), 2) if cockpit.get("total_rated_kw") is not None else None,
                "active_plans": active_plans,
                "expiring_plans": checks.get("expiring", cockpit.get("expiring_plans")),
                "expiring_today": expiring_today,
                "expired_plans": expired_plans,
                "native_expiring": cockpit.get("expiring_plans"),
                "renewed": checks.get("renewed", 0), "configured": checks.get("configured", 0),
            },
            "health_summary": summary,
            "kpis": {
                "open_rate_pct": round(_to_float(cockpit.get("open_rate_pct")), 2) if cockpit.get("open_rate_pct") is not None else None,
                "online_rate_pct": round(_to_float(cockpit.get("online_rate_pct")), 2) if cockpit.get("online_rate_pct") is not None else None,
                "report_date": str(cockpit.get("open_rate_date") or ""),
                "online_report_date": str(cockpit.get("online_rate_date") or ""),
                "raw_alarms": raw_alarms,
                "root_cause_clusters": root_clusters,
                "isolated_faults": isolated_faults,
                "actionable_events": actionable_events,
                "noise_reduction_pct": noise_red_pct,
                "alarm_funnel": funnel,
                "saving_potential_kwh_month": saving_kwh_month,
                "monthly_saving_kwh": saving_kwh_month,
            },
            "insights": insights,
        }, alarms_snap, energy_rows

    async def _replay_window(self) -> ReplayWindow:
        now = self._now().astimezone(timezone(timedelta(hours=8)))
        if 18 * 60 + 30 <= now.hour * 60 + now.minute < 21 * 60:
            sun = await self._sql.query_one(SUN_CLOCK_SQL, request_id="canvas-replay-sunset")
            sunset = _hhmm_to_minutes(str(sun.get("sunset_time")), 18 * 60)
            return ReplayWindow.at(now, sunset_minutes=sunset)
        return ReplayWindow.at(now)

    async def _recover_interrupted(self, candidates: list[dict[str, Any]], sun: dict[str, Any], now: datetime) -> None:
        # Directory hits only carry IDs, while topology also needs per-arm readings.
        ids = sorted({
            str(key) for p in candidates
            for key in (p.get("alone_lamp_ids") or [a["alone_lamp_id"] for a in p.get("arms", [])]) if key
        })
        if not ids:
            return
        daytime = bool(sun.get("is_daytime_cut"))
        local = now.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None) if now.tzinfo else now
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = _parse_timestamp(sun.get("ends"))
        if not end:
            sunrise = midnight + timedelta(minutes=_hhmm_to_minutes(str(sun.get("sunrise_time")), 435))
            end = min(local, sunrise) if daytime else local
        start = _parse_timestamp(sun.get("starts"))
        if not start:
            start = midnight + timedelta(minutes=_hhmm_to_minutes(str(sun.get("sunset_time")), 1073))
            if start > end:
                start -= timedelta(days=1)
        start = max(start, end - timedelta(hours=18))

        async def load() -> dict[str, dict[str, Any]]:
            samples = {}
            for i in range(0, len(ids), SQL_MAX_ROWS_CEILING):
                batch = ids[i:i + SQL_MAX_ROWS_CEILING]
                rows = await self._sql.query(build_night_interrupted_recovery_sql(batch, start, end),
                                             request_id="topology-night-interrupted")
                samples.update({str(row["alone_lamp_id"]): row for row in rows if row.get("valid_at")})
            return samples

        poll = max(str(p.get("last_report_at") or "")[:19] for p in candidates)
        try:
            samples = await self._interrupted_samples.read(
                "night", {"start": start, "ids": ids, "poll": poll}, load,
            )
        except SmartLightUnavailableError:
            return
        for pole in candidates:
            if "arms" in pole:
                _restore_interrupted_pole(pole, samples, daytime=daytime)
            elif matched := [samples[str(key)] for key in pole.get("alone_lamp_ids") or [] if str(key) in samples]:
                _mark_interrupted(pole, daytime=daytime)
                latest = max(matched, key=lambda s: (str(s.get("valid_at") or ""), int(s.get("missed_polls") or 0)))
                valid_at = str(latest["valid_at"]).split(".")[0]
                pole.update(
                    last_report_at=valid_at,
                    patrol_interruption={
                        "last_valid_at": valid_at,
                        "first_missed_at": str(latest["first_missed_at"])[:19] if latest.get("first_missed_at") else None,
                        "last_missed_at": str(latest["last_missed_at"])[:19] if latest.get("last_missed_at") else None,
                        "missed_polls": _to_int(latest.get("missed_polls")),
                    },
                )

    async def get_canvas_topology(
        self,
        *,
        window_mode: Literal["realtime", "last_night"] = "realtime",
        road: str | None = None,
        cabinet_code: str | None = None,
        pole_code: str | None = None,
        search: str | None = None,
        scope_mode: Literal["road", "cabinet"] | None = None,
    ) -> dict[str, Any]:
        """Tab 2: ``smartlight.canvas.topology`` (Dual-scope cross-street GIS + 9-layer causal chain)."""
        replay = await self._replay_window() if window_mode == "last_night" else None
        disposed_raw = self._disposed_raw_ids()
        sel_road = (road or "").strip()
        sel_cab = (cabinet_code or "").strip()
        sel_pole = (pole_code or "").strip()
        sel_search = (search or "").strip()
        origin_road = sel_road

        # Explicit road and box lookups don't need to wait for city-wide classification.
        async def scoped_rows() -> list[dict[str, Any]] | None:
            if sel_search:
                return None
            if sel_cab and (scope_mode == "cabinet" or not sel_road):
                if sel_cab.isdigit() and len(sel_cab) in (4, 8):
                    return await self._query_all_poles_q2_2(
                        cabinet_code=sel_cab, pole_code=sel_pole or None,
                        disposed_alarm_ids=disposed_raw, replay=replay, request_prefix="canvas-topo-cab-poles",
                    )
            elif sel_road and scope_mode != "cabinet":
                return await self._query_all_poles_q2_2(
                    road=sel_road, pole_code=sel_pole or None,
                    disposed_alarm_ids=disposed_raw, replay=replay, request_prefix="canvas-topo-road-poles",
                )
            return None

        if replay and not (sel_road or sel_cab or sel_pole or sel_search):
            catalog, all_cab_rows = await asyncio.gather(
                self._sql.query_one(build_q2_2_poles_sql(disposed_alarm_ids=disposed_raw, replay=replay,
                                                         ranked_catalog=True), request_id="canvas-topo-ranked"),
                self._sql.query(build_q2_1_cabinets_sql(disposed_raw, replay=replay),
                                max_rows=150, request_id="canvas-topo-cabs"),
            )
            origin_road = sel_road = str(catalog.get("road") or "")
            street_rows = _parse_json_list(catalog.get("streets"))
            prefetched = _parse_json_list(catalog.get("poles"))
            if len(prefetched) >= SQL_MAX_ROWS_CEILING:
                prefetched = None  # use normal pagination for large roads
            sun_row: dict[str, Any] = {}
        else:
            sun_row, street_rows, all_cab_rows, prefetched = await asyncio.gather(
                self._sql.query_one(TOPOLOGY_CLOCK_SQL, request_id="canvas-topo-sun"),
                self._sql.query(build_q_streets_catalog_sql(disposed_raw, replay=replay),
                                max_rows=150, request_id="canvas-topo-streets"),
                self._sql.query(build_q2_1_cabinets_sql(disposed_raw, replay=replay),
                                max_rows=150, request_id="canvas-topo-cabs"),
                scoped_rows(),
            )
        is_daytime = not replay and bool(sun_row.get("is_daytime_cut"))
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        now_dt = self._now()

        # Default to highest-impact live fault street when nothing is selected.
        if not sel_road and not sel_cab and not sel_pole and not sel_search:
            worst = sorted(
                street_rows,
                key=lambda r: (
                    -_to_int(r.get("live_fault_poles")),
                    -_to_int(r.get("abnormal_close_count")),
                    _to_float(r.get("open_rate_pct"), 100.0),
                ),
            )
            sel_road = str(worst[0].get("street_name") or "") if worst else ""
            origin_road = sel_road

        # Resolve full street names before a partial match against a cabinet name.
        if sel_search and not sel_cab and not sel_pole:
            street = next((s["street_name"] for s in street_rows if s.get("street_name") == sel_search), None)
            if street:
                sel_road = origin_road = street
                sel_search = ""
                scope_mode = "road"

        # A unique box/RTU code takes precedence over the previously selected road.
        if sel_search and not sel_cab and not sel_pole:
            exact = [
                c for c in all_cab_rows
                if any(
                    str(c.get(k) or "").strip().casefold() == sel_search.casefold()
                    for k in ("rtu_code", "control_cabinet_code", "cabinet_code")
                )
            ]
            if len(exact) == 1:
                sel_cab = str(exact[0].get("rtu_code") or sel_search)
                origin_road = sel_road = ""
            elif not exact and not sel_road:
                match = _match_focused_cabinet(all_cab_rows, sel_search)
                if match is not None:
                    sel_cab = str(match.get("rtu_code") or match.get("control_cabinet_code") or "")

        effective_scope: Literal["road", "cabinet"] = (
            "cabinet" if scope_mode == "cabinet" or (sel_cab and not sel_road) else "road"
        )

        focused_raw = _match_focused_cabinet(all_cab_rows, sel_cab) if sel_cab else None
        pole_rows: list[dict[str, Any]] = []

        if effective_scope == "cabinet":
            q_cab = (
                str(focused_raw.get("rtu_code") or focused_raw.get("control_cabinet_code") or sel_cab)
                if focused_raw is not None
                else sel_cab
            )
            if prefetched is not None and all(p.get("rtu_code") == q_cab for p in prefetched) and (
                prefetched or q_cab == sel_cab
            ):
                pole_rows = prefetched
            elif q_cab:
                pole_rows = await self._query_all_poles_q2_2(
                    cabinet_code=q_cab,
                    pole_code=sel_pole or None,
                    disposed_alarm_ids=disposed_raw,
                    replay=replay, request_prefix="canvas-topo-cab-poles",
                )
            elif sel_search:
                pole_rows = await self._query_all_poles_q2_2(
                    search=sel_search,
                    pole_code=sel_pole or None,
                    disposed_alarm_ids=disposed_raw,
                    replay=replay, request_prefix="canvas-topo-search-poles",
                )
        else:
            pole_rows = prefetched if prefetched is not None else await self._query_all_poles_q2_2(
                road=sel_road or None,
                pole_code=sel_pole or None,
                search=sel_search or None,
                disposed_alarm_ids=disposed_raw,
                replay=replay, request_prefix="canvas-topo-road-poles",
            )
            # If cabinet_code was clicked while on a road where that cabinet feeds 0 poles (e.g. clicking 0117 from 爱莲西路)
            # AND that cabinet actually feeds poles on another street, auto-promote to full cabinet scope!
            if focused_raw is not None:
                focus_raw_keys = {
                    str(focused_raw.get("rtu_code") or "").strip().lower(),
                    str(focused_raw.get("control_cabinet_code") or "").strip().lower(),
                    str(focused_raw.get("control_cabinet_id") or "").strip().lower(),
                }
                focus_raw_keys.discard("")
                road_cab_matches = [
                    p
                    for p in pole_rows
                    if {
                        str(p.get("rtu_code") or "").strip().lower(),
                        str(p.get("control_cabinet_code") or "").strip().lower(),
                        str(p.get("control_cabinet_id") or "").strip().lower(),
                    }
                    & focus_raw_keys
                ]
                total_cab_poles = _to_int(
                    focused_raw["downstream_pole_count"]
                    if "downstream_pole_count" in focused_raw
                    else focused_raw.get("pole_count")
                )
                if not road_cab_matches and total_cab_poles > 0:
                    q_cab = str(focused_raw.get("rtu_code") or focused_raw.get("control_cabinet_code") or sel_cab)
                    pole_rows = await self._query_all_poles_q2_2(
                        cabinet_code=q_cab,
                        pole_code=sel_pole or None,
                        disposed_alarm_ids=disposed_raw,
                        replay=replay, request_prefix="canvas-topo-autopromote-poles",
                    )
                    effective_scope = "cabinet"

        if sel_search and not sel_cab:
            exact_poles = [p for p in pole_rows if str(p.get("lamp_post_code")).casefold() == sel_search.casefold()]
            if exact_poles:
                pole_rows = exact_poles
                sel_pole = sel_search
        if len(pole_rows) == 1 and (sel_pole or (sel_search and not sel_cab)):
            sel_pole = str(pole_rows[0].get("lamp_post_code") or sel_pole)
            sel_road = origin_road = str(pole_rows[0].get("street_name") or sel_road)

        # Resolve matched_cabs strictly without 0-pole intersection name substring pollution!
        pole_cab_ids = {str(p.get("control_cabinet_id") or "") for p in pole_rows if p.get("control_cabinet_id")}
        pole_rtu_codes = {str(p.get("rtu_code") or "") for p in pole_rows if p.get("rtu_code")}

        matched_cabs: list[dict[str, Any]] = []
        if effective_scope == "cabinet" and focused_raw is not None:
            matched_cabs = [focused_raw]
        else:
            fed_cabs: list[dict[str, Any]] = []
            zero_pole_registered_cabs: list[dict[str, Any]] = []
            registered_cabs: list[dict[str, Any]] = []
            for cab in all_cab_rows:
                cid = str(cab.get("control_cabinet_id") or "")
                rcode = str(cab.get("rtu_code") or "")
                sname = str(cab.get("street_name") or "").strip()
                sb = _parse_json_list(cab.get("street_breakdown"))
                feeds_road = (
                    cid in pole_cab_ids
                    or rcode in pole_rtu_codes
                    or (not sel_pole and bool(sel_road) and any(str(item.get("road") or "") == sel_road and _to_int(item.get("poles")) > 0 for item in sb))
                )
                tot_p = _to_int(cab["downstream_pole_count"] if "downstream_pole_count" in cab else cab.get("pole_count"))
                if feeds_road:
                    fed_cabs.append(cab)
                elif not sel_pole and sel_road and sname == sel_road:
                    registered_cabs.append(cab)
                    if tot_p == 0:
                        zero_pole_registered_cabs.append(cab)

            if fed_cabs:
                matched_cabs = [*fed_cabs, *zero_pole_registered_cabs]
            elif registered_cabs:
                matched_cabs = registered_cabs
            elif not sel_road and sel_search:
                q_s = sel_search.lower()
                matched_cabs = [
                    cab
                    for cab in all_cab_rows
                    if q_s in str(cab.get("rtu_code") or "").lower()
                    or q_s in str(cab.get("control_cabinet_code") or "").lower()
                    or q_s in str(cab.get("control_cabinet_name") or cab.get("rtu_name") or "").lower()
                    or q_s in str(cab.get("street_name") or "").lower()
                ]

            if focused_raw is not None and all(
                str(c.get("rtu_code") or "") != str(focused_raw.get("rtu_code") or "") for c in matched_cabs
            ):
                matched_cabs.append(focused_raw)

        if not matched_cabs and all_cab_rows and not sel_cab and not sel_road and not sel_search and not sel_pole:
            matched_cabs = all_cab_rows[:131]

        if not replay:
            await self._backfill_dimming(pole_rows)
        alarm_configs = self._ledger.alarm_calibration_configs()
        if ("overcurrent_mismatch" in alarm_configs
                and any("过流报警" in str(p.get("active_alarm_names")) for p in pole_rows)):
            snapshot = self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot()
            references = {r["alone_lamp_id"]: r["reference_w"] for r in snapshot["plan_records"]
                          if r.get("reference_w") and is_plan_record_resolved(r, set(alarm_configs), alarm_configs)}
            for pole in pole_rows:
                arms = _parse_arms(pole.get("arms"))
                for arm in arms:
                    reference = references.get(arm.get("alone_lamp_id"))
                    if reference and "过流报警" in str(arm.get("alarm_names")):
                        arm["reference_w"] = reference
                        pole["arms"] = arms
        saved_power = self._ledger.lamp_power_configs()
        cached = self._power_cache
        proposals = {r["alone_lamp_id"]: r for r in cached[1]} if (
            cached and time.monotonic() - cached[0] < self._POWER_CACHE_SECONDS
        ) else {}
        if saved_power or proposals:
            for pole in pole_rows:
                arms = _parse_arms(pole.get("arms"))
                for arm in arms:
                    key = str(arm.get("alone_lamp_id"))
                    config = saved_power.get(key) or proposals.get(key)
                    if (config and config["pole_code"] == pole.get("lamp_post_code")
                            and config["effect"] == arm.get("lamp_effect_name") and config["catalog_w"] == arm.get("rated_w")):
                        arm["power_config"] = dict(config, applied=key in saved_power)
                        if key in saved_power:
                            arm["reference_w"] = config["calibrated_w"]
                pole["arms"] = arms
        poles_out: list[dict[str, Any]] = [
            _convert_pole_row(
                p,
                fallback_road=sel_road,
                is_daytime=is_daytime,
                now_dt=now_dt,
                sunset_hhmm=sunset,
                sunrise_hhmm=_fmt_hhmm(sun_row.get("sunrise_time"), "07:15"),
            )
            for p in pole_rows
        ]

        if replay:
            for node, raw in zip(poles_out, pole_rows, strict=True):
                status = raw["pole_status"]
                node.update(status=status, last_night_status=status, sub_status=raw["sub_status"],
                            historical_reading=node["has_coplog"], is_lit=status in {"lit", "lit_alarm"},
                            is_fault=status in {"unlit", "lit_alarm"})
        else:
            candidates = [p for p, raw in zip(poles_out, pole_rows, strict=True)
                          if p["sub_status"] == "controller_offline" and raw.get("fresh_tonight")]
            if candidates:
                await self._recover_interrupted(candidates, sun_row, now_dt)

        # Aggregate loaded poles per cabinet & road so CabinetNode road_poles / road_fault_poles are 100% exact.
        # SQL counted these as unlit. Correct only loaded evidence, even for partial cross-street scopes.
        recovered: dict[tuple[str | None, str | None], Counter[str]] = {}
        loaded_by_cab_road: dict[str, dict[str, dict[str, int]]] = {}
        for po, raw_p in zip(poles_out, pole_rows, strict=False):
            cab_k = str(raw_p.get("rtu_code") or po.get("cabinet_code") or raw_p.get("control_cabinet_code") or "")
            rd_k = str(po.get("road") or "")
            if po["sub_status"] == "night_interrupted":
                for scope in ((cab_k, rd_k), (cab_k, None), (None, rd_k)):
                    recovered.setdefault(scope, Counter())[po["last_night_status"]] += 1
            if not cab_k:
                continue
            by_rd = loaded_by_cab_road.setdefault(cab_k, {})
            agg = by_rd.setdefault(
                rd_k,
                {"poles": 0, "fault_poles": 0, "unlit": 0, "lit_alarm": 0, "lit": 0, "unmonitored": 0},
            )
            agg["poles"] += 1
            st = str(po["status"])
            lns = str(po.get("last_night_status") or st)
            if po["is_fault"]:
                agg["fault_poles"] += 1
            if st == "unlit":
                agg["unlit"] += 1
            elif st == "lit_alarm":
                agg["lit_alarm"] += 1
            elif st == "lit" or (st == "daytime_off" and lns == "lit"):
                agg["lit"] += 1
            else:
                agg["unmonitored"] += 1

        cabinets_out: list[dict[str, Any]] = []
        matched_cabs = matched_cabs[:131]
        for c in matched_cabs:
            lng, lat = _resolve_coord(c)
            online_state = str(c.get("online_state") or "online")
            rtu_alarms = _to_int(c.get("active_rtu_alarms"))
            rcode = str(c.get("rtu_code") or "")
            ccode = str(c.get("control_cabinet_code") or "")
            cab_key = rcode or ccode
            reg_road = str(c.get("street_name") or "")

            sb_raw = _parse_json_list(c.get("street_breakdown"))
            has_sql_sb = len(sb_raw) > 0
            street_breakdown: list[dict[str, Any]] = []
            for item in sb_raw:
                delta = recovered.get((cab_key, item.get("road")))
                if delta:
                    item = dict(item, fault_poles=max(0, _to_int(item.get("fault_poles")) - delta["lit"]),
                                unlit=max(0, _to_int(item.get("unlit")) - delta.total()),
                                lit=_to_int(item.get("lit")) + delta["lit"],
                                lit_alarm=_to_int(item.get("lit_alarm")) + delta["lit_alarm"])
                street_breakdown.append(
                    {
                        "road": str(item.get("road") or ""),
                        "poles": _to_int(item.get("poles")),
                        "fault_poles": _to_int(item.get("fault_poles")),
                        "unlit": _to_int(item.get("unlit")),
                        "lit_alarm": _to_int(item.get("lit_alarm")),
                        "lit": _to_int(item.get("lit")),
                        "unmonitored": _to_int(item.get("unmonitored")),
                    }
                )

            if has_sql_sb:
                downstream_poles = sum(int(x["poles"]) for x in street_breakdown)
                downstream_faults = sum(int(x["fault_poles"]) for x in street_breakdown)
                unlit_poles = sum(int(x["unlit"]) for x in street_breakdown)
                lit_alarm_poles = sum(int(x["lit_alarm"]) for x in street_breakdown)
                unmonitored_poles = sum(int(x["unmonitored"]) for x in street_breakdown)
            else:
                downstream_poles = _to_int(
                    c["downstream_pole_count"] if "downstream_pole_count" in c else c.get("pole_count")
                )
                downstream_faults = _to_int(
                    c["downstream_fault_poles"] if "downstream_fault_poles" in c else c.get("downstream_lamp_faults")
                )
                unlit_poles = _to_int(c.get("unlit_poles"), downstream_faults)
                lit_alarm_poles = _to_int(c.get("lit_alarm_poles"), 0)
                unmonitored_poles = _to_int(c.get("unmonitored_poles"), 0)
                delta = recovered.get((cab_key, None))
                if delta:
                    downstream_faults = max(0, downstream_faults - delta["lit"])
                    unlit_poles = max(0, unlit_poles - delta.total())
                    lit_alarm_poles += delta["lit_alarm"]
                if cab_key in loaded_by_cab_road and effective_scope == "cabinet":
                    for rd_name, agg in sorted(
                        loaded_by_cab_road[cab_key].items(),
                        key=lambda kv: (-kv[1]["poles"], kv[0]),
                    ):
                        street_breakdown.append({"road": rd_name, **agg})
                    downstream_poles = sum(int(x["poles"]) for x in street_breakdown)
                    downstream_faults = sum(int(x["fault_poles"]) for x in street_breakdown)
                    unlit_poles = sum(int(x["unlit"]) for x in street_breakdown)
                    lit_alarm_poles = sum(int(x["lit_alarm"]) for x in street_breakdown)
                    unmonitored_poles = sum(int(x["unmonitored"]) for x in street_breakdown)
                elif downstream_poles > 0:
                    fallback_sb_road = reg_road or sel_road
                    street_breakdown = [
                        {
                            "road": fallback_sb_road,
                            "poles": downstream_poles,
                            "fault_poles": downstream_faults,
                            "unlit": unlit_poles,
                            "lit_alarm": lit_alarm_poles,
                            "lit": max(0, downstream_poles - downstream_faults - unmonitored_poles),
                            "unmonitored": unmonitored_poles,
                        }
                    ]

            is_cross_street = len(street_breakdown) > 1 or (
                len(street_breakdown) == 1
                and bool(street_breakdown[0]["road"])
                and street_breakdown[0]["road"] != reg_road
            )

            target_road_for_counts = sel_road or (street_breakdown[0]["road"] if street_breakdown else reg_road)
            # One search hit is not the complete road served by this box.
            if not sel_pole and cab_key in loaded_by_cab_road and target_road_for_counts in loaded_by_cab_road[cab_key]:
                road_poles = loaded_by_cab_road[cab_key][target_road_for_counts]["poles"]
                road_fault_poles = loaded_by_cab_road[cab_key][target_road_for_counts]["fault_poles"]
            else:
                sb_match = next((x for x in street_breakdown if x["road"] == target_road_for_counts), None)
                road_poles = int(sb_match["poles"]) if sb_match is not None else (0 if sel_road else downstream_poles)
                road_fault_poles = int(sb_match["fault_poles"]) if sb_match is not None else (0 if sel_road else downstream_faults)

            cab_status = cabinet_state(online_state, rtu_alarms, downstream_faults)
            if cab_status == "healthy":
                cab_status = "online"

            primary_fed_road = street_breakdown[0]["road"] if street_breakdown else reg_road
            cabinets_out.append(
                {
                    "cabinet_id": str(c.get("control_cabinet_id") or ""),
                    "cabinet_code": ccode,
                    "rtu_id": str(c.get("rtu_id") or ""),
                    "rtu_code": rcode,
                    "name": str(c.get("control_cabinet_name") or c.get("rtu_name") or ""),
                    "road": reg_road or primary_fed_road or sel_road,
                    "registered_road": reg_road,
                    "primary_fed_road": primary_fed_road,
                    "is_cross_street": is_cross_street,
                    "lng": lng,
                    "lat": lat,
                    "status": cab_status,
                    "u_a": reading(c.get("u_a")),
                    "u_b": reading(c.get("u_b")),
                    "u_c": reading(c.get("u_c")),
                    "i_a": reading(c.get("i_a")),
                    "i_b": reading(c.get("i_b")),
                    "i_c": reading(c.get("i_c")),
                    "total_current_a": c.get("total_current_a"),
                    "outgoing_a": c.get("outgoing_a"),
                    "alarm_count": rtu_alarms,
                    "cop_date": str(c.get("last_patrol_time") or "")[:19],
                    "downstream_poles": downstream_poles,
                    "downstream_faults": downstream_faults,
                    "total_poles": downstream_poles,
                    "total_fault_poles": downstream_faults,
                    "unlit_poles": unlit_poles,
                    "lit_alarm_poles": lit_alarm_poles,
                    "unmonitored_poles": unmonitored_poles,
                    "road_poles": road_poles,
                    "road_fault_poles": road_fault_poles,
                    "street_breakdown": street_breakdown,
                }
            )

        focused_cab = _match_focused_cabinet(cabinets_out, sel_cab) if sel_cab else (
            cabinets_out[0] if (effective_scope == "cabinet" and len(cabinets_out) == 1) else None
        )

        # Resolve effective_road WITHOUT silently overwriting cabinet search "0079" with poles_out[0]["road"] ("宝泉巷")!
        if sel_road and not (effective_scope == "cabinet" and origin_road and focused_cab and focused_cab.get("road_poles") == 0):
            effective_road = sel_road
        elif focused_cab is not None:
            effective_road = str(
                focused_cab.get("primary_fed_road")
                or focused_cab.get("registered_road")
                or focused_cab.get("road")
                or ""
            )
        elif poles_out:
            # Pick dominant street by pole count rather than alphabetical poles_out[0].
            road_counts: dict[str, int] = {}
            for po in poles_out:
                r_n = str(po.get("road") or "")
                if r_n:
                    road_counts[r_n] = road_counts.get(r_n, 0) + 1
            effective_road = max(road_counts.items(), key=lambda kv: kv[1])[0] if road_counts else ""
        else:
            effective_road = cabinets_out[0]["road"] if cabinets_out else ""

        cross_street_note = ""
        if focused_cab is not None:
            focus_keys = {
                k.strip().lower()
                for k in (
                    focused_cab.get("rtu_code"),
                    focused_cab.get("cabinet_code"),
                    focused_cab.get("cabinet_id"),
                )
                if isinstance(k, str) and k.strip()
            }
            if effective_scope == "cabinet":
                scoped_poles: list[dict[str, Any]] = poles_out
            else:
                scoped_poles = []
                for po, raw_p in zip(poles_out, pole_rows, strict=False):
                    pole_keys = {
                        k.strip().lower()
                        for k in (
                            po.get("cabinet_code"),
                            raw_p.get("rtu_code"),
                            raw_p.get("control_cabinet_code"),
                            raw_p.get("control_cabinet_id"),
                        )
                        if isinstance(k, str) and k.strip()
                    }
                    if pole_keys & focus_keys:
                        scoped_poles.append(po)

                if focused_cab.get("is_cross_street"):
                    sb_list = cast(list[dict[str, Any]], focused_cab.get("street_breakdown") or [])
                    other_parts = [
                        f"{x['road']} {x['poles']}杆(异常{x['fault_poles']})"
                        for x in sb_list
                        if x["road"] != effective_road
                    ]
                    if other_parts:
                        cross_street_note = (
                            f"跨街供电说明：该配电箱全辖共 {focused_cab['downstream_poles']} 杆"
                            f"（另供 {'、'.join(other_parts)}），当前仅展示并诊断「{effective_road}」段 {len(scoped_poles)} 杆；"
                            "可切换至「按配电箱全辖查看」查看全箱拓扑。"
                        )

            q23_cab_key = str(
                focused_cab.get("rtu_code")
                or focused_cab.get("cabinet_code")
                or focused_cab.get("cabinet_id")
                or ""
            )
            target_cab_codes = [q23_cab_key] if q23_cab_key else []
            causal_cabs = [focused_cab]
            causal_poles = scoped_poles
            scoped_to_cabinet = True
        else:
            target_cab_codes = [str(c.get("rtu_code") or "") for c in cabinets_out[:20] if c.get("rtu_code")]
            causal_cabs = cabinets_out
            causal_poles = poles_out
            scoped_to_cabinet = False

        # Wiring covers the entire cabinet even when the diagnosis is scoped to one street.
        codes = [str(c["rtu_code"]) for c in cabinets_out if c.get("rtu_code")]
        local_lines, local_heads = self._ledger.circuit_records()
        applied: dict[str, dict[str, Any]] = {}
        bindings: dict[str, str] = {}
        if any(record["rtu_code"] in codes for record in (*local_lines.values(), *local_heads.values())):
            for box in await self._circuit_state():
                if box["rtu_code"] in codes:
                    bindings.update({h["alone_lamp_id"]: h["rturoad_id"] for h in box["lamps"] if h["rturoad_id"]})
                    applied.update({c["rturoad_id"]: c for c in box["circuits"] if c.get("applied")})
        causal_sql = build_q2_3_causal_topology_sql(
            replay=replay,
            bindings=bindings,
            cabinet_codes=target_cab_codes or None,
            pole_ids=None if focused_cab and effective_scope == "cabinet" else [p["pole_id"] for p in causal_poles],
            road=None if focused_cab or target_cab_codes else (effective_road or None),
            disposed_alarm_ids=disposed_raw,
        )
        diagnosis = self._sql.query(causal_sql, max_rows=200 if focused_cab else 300, request_id="canvas-topo-q23")
        if codes:
            end = self._now().astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
            causal_rows, wiring_rows, _ = await asyncio.gather(
                diagnosis,
                self._sql.query(build_wiring_sql(codes, bindings, end=end, replay=replay),
                                max_rows=150, request_id="canvas-topo-wiring"),
                self._locate_poles(poles_out),
            )
            by_rtu = {r["rtu_id"]: _parse_json_list(r.get("wiring_rows")) for r in wiring_rows}
            for node, raw in zip(cabinets_out, matched_cabs, strict=True):
                raw["rating_periods"] = _parse_json_list(raw.get("rating_periods"))
                node["wiring"] = cabinet_wiring(raw, by_rtu.get(raw.get("rtu_id"), []))
                for relay in node["wiring"]["relays"]:
                    for line in relay["circuits"]:
                        config = applied.get(line["rturoad_id"])
                        if not config:
                            continue
                        if config["mode"] == "mute_empty" and (line["has_lamps"] or line["current_a"] is None
                                                               or line["current_a"] > 0.35):
                            continue
                        line.update(original_a=line["rated_a"], rated_a=config["recommended_a"],
                                    dimmed_a=config["dimmed_a"], mode=config["mode"], basis=config["basis"])
        else:
            causal_rows, _ = await asyncio.gather(diagnosis, self._locate_poles(poles_out))

        streets_out: list[dict[str, Any]] = []
        for s in street_rows:
            delta = recovered.get((None, s.get("street_name")))
            if delta:
                s = dict(s, live_fault_poles=max(0, _to_int(s.get("live_fault_poles")) - delta["lit"]),
                         live_unlit_poles=max(0, _to_int(s.get("live_unlit_poles")) - delta.total()),
                         live_lit_poles=_to_int(s.get("live_lit_poles")) + delta["lit"],
                         live_lit_alarm_poles=_to_int(s.get("live_lit_alarm_poles")) + delta["lit_alarm"])
            open_pct = round(
                _to_float(s.get("report_open_rate_pct") if "report_open_rate_pct" in s else s.get("open_rate_pct")),
                2,
            )
            streets_out.append(
                {
                    "street_id": str(s.get("street_id") or ""),
                    "street_name": str(s.get("street_name") or ""),
                    "pole_count": _to_int(s.get("pole_count")),
                    "lamp_count": _to_int(s.get("lamp_count")),
                    "open_rate_pct": open_pct,
                    "report_open_rate_pct": open_pct,
                    "report_online_rate_pct": s.get("report_online_rate_pct"),
                    "report_date": str(s.get("report_date") or ""),
                    "non_calc_lamps": _to_int(s.get("non_calc_lamps")),
                    "live_fault_poles": _to_int(s.get("live_fault_poles")),
                    "live_unlit_poles": _to_int(s.get("live_unlit_poles")),
                    "live_lit_alarm_poles": _to_int(s.get("live_lit_alarm_poles")),
                    "live_lit_poles": _to_int(s.get("live_lit_poles")),
                    "unmonitored_poles": _to_int(s.get("unmonitored_poles")),
                }
            )

        causal_chain = self._build_9_layer_causal_chain(
            road_name=effective_road,
            cabinets=causal_cabs,
            poles=causal_poles,
            causal_rows=causal_rows,
            is_daytime_cut=is_daytime,
            scoped_to_cabinet=scoped_to_cabinet,
            selected_pole=sel_pole if len(causal_poles) == 1 else "",
            scope_mode=effective_scope,
            replay=bool(replay),
            cross_street_note=cross_street_note,
        )

        selected_cab_code = (
            str(focused_cab.get("rtu_code") or focused_cab.get("cabinet_code") or "")
            if focused_cab is not None
            else (sel_cab or (cabinets_out[0]["rtu_code"] if (not sel_road and len(cabinets_out) == 1) else ""))
        )

        if replay:
            lit = sum(p["is_lit"] for p in causal_poles)
            missing = sum(not p["has_coplog"] for p in causal_poles)
            replay_prefix = "今晚回看" if replay.start.date() == now_dt.date() else "昨夜回看"
            causal_chain.update(
                verdict_level="unknown",
                verdict_title=f"{replay_prefix}共 {len(causal_poles)} 杆，实测亮灯 {lit} 杆，无数据 {missing} 杆",
            )
        return {
            "window_mode": window_mode,
            "replay_window_label": replay.label if replay else "",
            "scope_mode": effective_scope,
            "streets": streets_out,
            "selected": {
                "road": effective_road,
                "origin_road": origin_road,
                "cabinet_code": selected_cab_code,
                "pole_code": sel_pole,
                "search": sel_search,
                "scope_mode": effective_scope,
            },
            "cabinets": cabinets_out,
            "poles": poles_out,
            "causal_chain": causal_chain,
        }

    def _build_9_layer_causal_chain(
        self,
        *,
        road_name: str,
        cabinets: list[dict[str, Any]],
        poles: list[dict[str, Any]],
        causal_rows: list[dict[str, Any]],
        is_daytime_cut: bool,
        scoped_to_cabinet: bool = False,
        selected_pole: str = "",
        scope_mode: Literal["road", "cabinet"] = "road",
        cross_street_note: str = "",
        replay: bool = False,
    ) -> dict[str, Any]:
        """Construct the deterministic 9-layer supply causal topology chain (`b_street` -> `l_alonelamp`)."""
        single_cab_mode = scoped_to_cabinet or len(cabinets) == 1

        # Count poles, faulted poles & unlit poles per cabinet ON THIS CURRENT POLE SLICE (fixing D-05 false attribution!).
        faults_by_cab: dict[str, int] = {}
        unlit_by_cab: dict[str, int] = {}
        lit_by_cab: dict[str, int] = {}
        undercurrent_only_poles = 0
        for p in poles:
            if (p["status"] == "lit_alarm" and p.get("sub_status") != "partial_arm_dark"
                    and p.get("alarm_names") and all(name == "欠流报警" for name in p["alarm_names"])):
                undercurrent_only_poles += 1
            ck = str(p.get("cabinet_code") or "")
            if ck:
                if p["status"] in {"lit", "lit_alarm"}:
                    lit_by_cab[ck] = lit_by_cab.get(ck, 0) + 1
                if p.get("status") == "unlit":
                    unlit_by_cab[ck] = unlit_by_cab.get(ck, 0) + 1
                if p.get("is_fault", p.get("status") in {"unlit", "lit_alarm", "alarm"}):
                    faults_by_cab[ck] = faults_by_cab.get(ck, 0) + 1

        total_poles = len(poles)
        total_arms = sum(len(p["arms"]) for p in poles)
        unlit_only = sum(1 for p in poles if p["status"] == "unlit")
        lit_alarm_only = sum(1 for p in poles if p["status"] in {"lit_alarm", "alarm"})
        fault_poles = unlit_only + lit_alarm_only
        lit_poles = sum(
            1
            for p in poles
            if p["status"] == "lit" or (p["status"] == "daytime_off" and p.get("last_night_status", "lit") == "lit")
        )
        unmonitored_poles = sum(
            1
            for p in poles
            if p["status"] == "unmonitored"
            or (p["status"] == "daytime_off" and p.get("last_night_status") == "unmonitored")
        )
        patrol_pending_poles = sum(
            1 for p in poles if p["status"] == "unmonitored" and p.get("sub_status") == "patrol_pending"
        )
        missing_night = sum(
            1 for p in poles if p.get("has_coplog") and p.get("sub_status") == "daytime_unmonitored"
        )
        normal_label = "正常巡测记录" if any(p.get("sub_status") == "daytime_off" for p in poles) else "正常亮灯记录"

        # In multi-cabinet road mode, ONLY allow a cabinet to claim road power-outage root-cause if it actually feeds >=1 UNLIT pole on this road
        # (a lit_alarm pole like 星光路三G001 on 0037 is energized & lit, so 0037's loop alarm on another street cannot explain 星光路's unlit poles!).
        def _cab_eligible_for_root(c: dict[str, Any]) -> bool:
            if c["status"] == "disabled":
                return False
            if single_cab_mode and (scope_mode == "cabinet" or not c.get("is_cross_street")):
                return True
            ck = str(c.get("rtu_code") or c.get("cabinet_code") or "")
            if scope_mode == "road" and c.get("is_cross_street"):
                return unlit_by_cab.get(ck, 0) > 0
            return total_poles == 0 or unlit_by_cab.get(ck, 0) > 0

        eligible_rtu_codes = {
            str(c.get("rtu_code") or c.get("cabinet_code") or "")
            for c in cabinets
            if _cab_eligible_for_root(c)
        }
        eligible_rtu_codes.discard("")

        offline_cabs = [c for c in cabinets if c["status"] == "offline" and _cab_eligible_for_root(c)]
        alarm_cabs = [
            c
            for c in cabinets
            if (c["status"] == "alarm" or _to_int(c.get("alarm_count")) > 0) and _cab_eligible_for_root(c)
        ]

        # The diagram covers the complete cabinet. The diagnostic query can be limited
        # to just the lamps on one street and must not supply the equipment totals.
        relays = [r for c in cabinets for r in c.get("wiring", {}).get("relays", [])]
        circuits = [q for r in relays for q in r["circuits"]]
        loaded_relays = sum(any(q["has_lamps"] for q in r["circuits"]) for r in relays)
        loaded_circuits = sum(q["has_lamps"] for q in circuits)
        scope_pole_codes = {str(p.get("pole_code") or "") for p in poles if p.get("pole_code")}
        circuit_pole_codes = {str(code) for q in circuits for code in (q.get("pole_codes") or ()) if code}
        cross_street_scoped = (
            scope_mode == "road"
            and not selected_pole
            and bool(scope_pole_codes)
            and bool(circuit_pole_codes - scope_pole_codes)
        )
        road_loaded_relays = sum(
            any(bool(scope_pole_codes.intersection(q.get("pole_codes") or ())) for q in r["circuits"])
            for r in relays
        )
        road_loaded_circuits = sum(
            bool(scope_pole_codes.intersection(q.get("pole_codes") or ()))
            for q in circuits
        )
        relay_alarms = sum(r["alarm"] for r in relays)
        circuit_alarms = sum(q["alarm"] for q in circuits)
        unbound_lamps = 0
        disabled_relays: set[str] = set()
        # Count even switches without a circuit. Three phases can share one switch.
        switches_seen = {sid for relay in relays for sid in relay.get("road_switch_ids", [])}
        loaded_ids = {q["road_switch_id"] for q in circuits if q.get("road_switch_id") and q["has_lamps"]}
        road_loaded_ids = {
            q["road_switch_id"]
            for q in circuits
            if q.get("road_switch_id") and scope_pole_codes.intersection(q.get("pole_codes") or ())
        }
        wired_boxes = {c.get("rtu_code") for c in cabinets if c.get("wiring", {}).get("relays")}
        rtu_alarm_names: set[str] = set()
        verdicts: set[str] = set()
        outage_rtu_codes: set[str] = set()

        for r in causal_rows:
            rcode = str(r.get("rtu_code") or "")
            verdict = str(r.get("diagnosis_verdict") or "NORMAL")
            if verdict == "UNBOUND_LAMPS":
                unbound_lamps += _to_int(r.get("downstream_lamps"))
                continue
            swid = str(r.get("road_switch_id") or "")
            if swid and rcode not in wired_boxes:
                switches_seen.add(swid)
                if _to_int(r.get("downstream_lamps")) > 0:
                    loaded_ids.add(swid)
                    road_loaded_ids.add(swid)
            if rcode and rcode not in eligible_rtu_codes:
                continue
            if r.get("rturelay_id") and _to_int(r.get("relay_enabled"), 1) == 0 and _to_int(r.get("downstream_lamps")):
                disabled_relays.add(str(r["rturelay_id"]))
                outage_rtu_codes.add(rcode)
            verdicts.add(verdict)
            if verdict in {"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT", "BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} and rcode:
                outage_rtu_codes.add(rcode)
            al = str(r.get("active_rtu_alarms") or "").strip()
            if al:
                rtu_alarm_names.add(al)

        suspected_outage = bool({"BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} & verdicts)
        has_cab_root = bool(
            offline_cabs or alarm_cabs or rtu_alarm_names or disabled_relays or suspected_outage
            or ({"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT"} & verdicts)
        )
        box_scope_label = "全箱" if single_cab_mode else f"{len(cabinets)}箱全辖"
        if cross_street_scoped:
            relay_loaded_txt = (
                f"本路 {road_loaded_relays} 路挂灯（{box_scope_label} {loaded_relays} 路）"
                if road_loaded_relays != loaded_relays
                else f"本路 {road_loaded_relays} 路挂灯"
            )
            circuit_loaded_txt = (
                f"本路 {road_loaded_circuits} 条挂灯（{box_scope_label} {loaded_circuits} 条）"
                if road_loaded_circuits != loaded_circuits
                else f"本路 {road_loaded_circuits} 条挂灯（含跨街共线）"
            )
        else:
            relay_loaded_txt = f"{loaded_relays} 路挂灯"
            circuit_loaded_txt = f"{loaded_circuits} 条挂灯"
        relay_summary = [relay_loaded_txt]
        if relay_alarms:
            relay_summary.append(f"{relay_alarms} 路告警")
        if disabled_relays:
            relay_summary.append(f"{len(disabled_relays)} 路停用")
        circuit_summary = [circuit_loaded_txt]
        if unbound_lamps:
            circuit_summary.append(f"{unbound_lamps} 盏未绑回路")

        if not cabinets:
            primary_cab: dict[str, Any] = {}
        elif len(cabinets) == 1:
            primary_cab = cabinets[0]
        else:
            primary_cab = (
                (offline_cabs[0] if offline_cabs else None)
                or next((c for c in cabinets if str(c.get("rtu_code") or "") in outage_rtu_codes), None)
                or (alarm_cabs[0] if alarm_cabs else None)
                or next(
                    (
                        c
                        for c in sorted(
                            cabinets,
                            key=lambda x: -faults_by_cab.get(str(x.get("rtu_code") or x.get("cabinet_code") or ""), 0),
                        )
                        if faults_by_cab.get(str(c.get("rtu_code") or c.get("cabinet_code") or ""), 0) > 0
                    ),
                    None,
                )
                or next((c for c in cabinets if c.get("status") == "downstream_warn"), None)
                or cabinets[0]
            )

        cab_code_str = str(primary_cab.get("cabinet_code") or primary_cab.get("rtu_code") or "-")
        cab_rtu_str = str(primary_cab.get("rtu_code") or cab_code_str)
        cab_name_str = str(primary_cab.get("name") or cab_code_str)
        cab_short = cab_name_str if cab_name_str.startswith(cab_code_str) else f"{cab_code_str} {cab_name_str}".strip()
        if scoped_to_cabinet and scope_mode == "road" and primary_cab.get("is_cross_street") and road_name:
            cab_scope_title = f"{cab_short} / 当前{road_name}段"
        else:
            cab_scope_title = cab_short
        cab_label = cab_scope_title if single_cab_mode else f"{cab_name_str}（共{len(cabinets)}箱）"

        faults = [p for p in poles if p["status"] in {"unlit", "lit_alarm", "alarm"}]
        no_report = sum(p.get("has_coplog") is False for p in faults)
        stale = sum(p.get("sub_status") == "old_record" or (
            p.get("has_coplog") is True and p.get("recent_controllers") == 0
        ) for p in faults)
        offline_ctrl = sum(p.get("sub_status") == "controller_offline" for p in faults)
        interrupted = sum(p.get("sub_status") == "night_interrupted" for p in poles)
        invalid = sum(p.get("sub_status") == "invalid_reading" for p in faults)
        conflict = sum(p.get("sub_status") == "off_with_power" for p in faults)
        partial_dark_only = sum(
            1
            for p in poles
            if p["status"] in {"lit_alarm", "alarm"}
            and p.get("sub_status") == "partial_arm_dark"
            and _to_int(p.get("alarm_count")) == 0
        )
        fault_breakdown_txt = _format_fault_breakdown(
            unlit_only,
            lit_alarm_only,
            needs_check=bool(no_report or stale or offline_ctrl or invalid or conflict),
            partial_dark_cnt=partial_dark_only,
        )

        if not cabinets and not poles:
            verdict_level = "unknown"
            verdict_title = "未匹配到照明设备"
            verdict_detail = "请核对道路、配电箱或灯杆编号。"
        elif not cabinets:
            verdict_level = "unknown"
            verdict_title = f"未匹配到供电箱，已查到 {total_poles} 杆，其中 {fault_poles} 杆异常"
            verdict_detail = "请核对供电箱与灯杆的关联，暂无法判断上游供电状态。"
        elif all(c["status"] == "disabled" for c in cabinets):
            verdict_level = "disabled"
            verdict_title = f"{cab_short if single_cab_mode else road_name}，台账停用"
            verdict_detail = "历史电参不代表当前供电。请先核实投运状态。"
        elif has_cab_root:
            verdict_level = "cabinet_root_cause"
            if offline_cabs:
                reason = "终端离线" if single_cab_mode else f"终端离线（{offline_cabs[0]['rtu_code']}）"
            elif circuit_alarms or relay_alarms:
                alerts: list[str] = []
                if relay_alarms:
                    alerts.append(f"{relay_alarms} 路支路告警")
                if circuit_alarms:
                    alerts.append(f"{circuit_alarms} 条回路告警")
                reason = "，".join(alerts)
            elif disabled_relays:
                reason = f"{len(disabled_relays)} 路支路停用"
            elif rtu_alarm_names or alarm_cabs:
                reason = "、".join(sorted(rtu_alarm_names)) or "箱体告警"
            else:
                reason = "疑似供电异常，待核实"

            scope_prefix = cab_short if single_cab_mode else (road_name or cab_label)
            verdict_title = f"{scope_prefix}，{reason}"
            if fault_poles:
                verdict_detail = f"下游 {fault_poles} 杆异常，请核对供电回路和故障时间。"
            else:
                verdict_detail = "未发现下游异常灯杆。" if total_poles else "未挂载单灯杆。"
            if any(c["status"] == "offline" for c in offline_cabs):
                verdict_detail = "终端离线不代表停电，灯杆亮灭以单灯巡测为准。" + verdict_detail
        elif fault_poles > 0:
            verdict_level = "isolated_lamp"
            scope = cab_scope_title if single_cab_mode else (road_name or "当前路段")
            verdict_title = f"{scope} 检出 {fault_poles} 杆异常（{fault_breakdown_txt}）"
            verdict_detail = "未发现对应的上游告警，请核对单灯巡测和现场供电。"
        elif total_poles and unmonitored_poles == total_poles and patrol_pending_poles == 0 and not any(
            max(_to_float(c.get("total_current_a")), _to_float(c.get("outgoing_a"))) > 0.5
            for c in cabinets
        ):
            scope = cab_scope_title if single_cab_mode else (road_name or "当前路段")
            verdict_level = "daytime_cut" if is_daytime_cut else "unknown"
            verdict_title = (
                f"白天关灯时段，{scope} 支路已空载（下游 {total_poles} 杆无单灯巡测）"
                if is_daytime_cut
                else f"{scope}，当前支路空载且 {total_poles} 杆缺少单灯巡测"
            )
            verdict_detail = (
                "白天关灯时段支路已分闸空载，且下游灯杆未回传单灯巡测记录。"
                if is_daytime_cut
                else "当前箱体进出线电流为 0A（支路分闸或半夜关灯），且下游灯杆无单灯巡测回传，无法远程确认亮灭，请结合支路开关计划核对。"
            )
        elif single_cab_mode:
            verdict_level = "healthy"
            if total_poles == 0:
                verdict_title = f"{cab_short} 在线，无箱体告警"
                verdict_detail = "未挂载单灯杆，无法统计下游亮灭。"
            elif patrol_pending_poles:
                other_unmonitored = max(0, unmonitored_poles - patrol_pending_poles)
                extra_txt = f"（另 {other_unmonitored} 杆未接监测）" if other_unmonitored else ""
                verdict_title = f"{cab_scope_title}，日落开灯首轮回传中（{patrol_pending_poles} 杆等待上报）{extra_txt}"
                verdict_detail = f"已回传亮灯 {lit_poles} 杆，开灯后约 15~45 分钟陆续回传首轮电参，期间不计异常。"
            elif unmonitored_poles:
                verdict_title = f"{cab_scope_title}，{unmonitored_poles} 杆待回传"
                tot_i = _to_float(primary_cab.get("total_current_a"))
                out_i = _to_float(primary_cab.get("outgoing_a"))
                verdict_detail = f"{normal_label} {lit_poles} 杆。"
                if tot_i > 0.5:
                    verdict_detail += f"进线 {tot_i:.1f}A，不能仅凭电流确认亮灯。"
                elif out_i > 0.5:
                    verdict_detail += f"出线 {out_i:.1f}A，不能仅凭电流确认亮灯。"
            else:
                verdict_title = f"{cab_scope_title}，下游 {total_poles} 杆有{normal_label}"
                verdict_detail = "白天显示末次巡测记录。" if is_daytime_cut else "未发现箱体和下游灯杆告警。"
        elif patrol_pending_poles:
            other_unmonitored = max(0, unmonitored_poles - patrol_pending_poles)
            extra_txt = f"（另 {other_unmonitored} 杆未接监测）" if other_unmonitored else ""
            verdict_level = "healthy"
            verdict_title = f"{road_name or '当前路段'} 日落开灯首轮回传中：已亮灯 {lit_poles} 杆，{patrol_pending_poles} 杆等待首轮上报{extra_txt}"
            verdict_detail = "开灯后约 15~45 分钟内单灯控制器陆续回传首轮电参，等待上报期间不计入异常。"
        elif unmonitored_poles and unmonitored_poles < total_poles:
            verdict_level = "daytime_cut" if is_daytime_cut else "healthy"
            verdict_title = f"{road_name or '当前路段'}{normal_label} {lit_poles} 杆，{unmonitored_poles} 杆待回传"
            verdict_detail = "未上报的灯杆亮灭待确认，不计入异常。"
        elif is_daytime_cut and not unmonitored_poles:
            verdict_level = "daytime_cut"
            verdict_title = f"白天关灯时段，{road_name or '当前路段'} {lit_poles}/{total_poles} 杆有{normal_label}"
            verdict_detail = "末次巡测不代表当前供电。"
        elif total_poles > 0 and unmonitored_poles == total_poles:
            verdict_level = "healthy"
            verdict_title = f"{road_name or '当前路段'} {total_poles} 杆亮灭待核实"
            verdict_detail = "不能仅凭箱体电流确认亮灯。"
        else:
            verdict_level = "healthy"
            verdict_title = f"{road_name or '当前路段'}，正常亮灯记录 {lit_poles}/{total_poles} 杆"
            verdict_detail = "未发现本路灯杆告警。"

        if patrol_pending_poles and fault_poles > 0 and not replay and "首轮" not in verdict_detail:
            verdict_detail += f"另有 {patrol_pending_poles} 杆处于开灯首轮数据回传窗口（已回传亮灯 {lit_poles} 杆，不计异常）。"

        if undercurrent_only_poles and undercurrent_only_poles * 2 >= fault_poles:
            remaining = "需另行核实" if stale or offline_ctrl or invalid or conflict else "为灭灯或硬件/安全异常"
            verdict_detail += (f"其中 {undercurrent_only_poles} 杆仅报调光欠流且实际亮灯，"
                               f"其余 {fault_poles - undercurrent_only_poles} 杆{remaining}。")

        # Compare like scopes: a single road or search hit may show only part of a cabinet's load.
        zero_current_boxes: list[str] = []
        incoming_zero_boxes: list[str] = []
        pending_current_boxes: list[str] = []
        for cab in cabinets:
            if (cab["status"] in {"offline", "disabled"} or not cab.get("cop_date")
                    or reading(cab.get("total_current_a")) != 0):
                continue
            code = str(cab.get("rtu_code") or cab.get("cabinet_code") or "")
            short_code = str(cab.get("cabinet_code") or code)
            streets: list[dict[str, Any]] = cab.get("street_breakdown") or []
            total = _to_int(cab.get("total_poles"))
            lit_count = lit_by_cab.get(code, 0) or lit_by_cab.get(short_code, 0)
            if streets and not is_daytime_cut:
                lit_count = sum(_to_int(s.get("lit")) + _to_int(s.get("lit_alarm")) for s in streets)
            if total > 0 and lit_count * 2 > total:
                out_a = reading(cab.get("outgoing_a")) or (reading((cab.get("wiring") or {}).get("outgoing_a"))) or 0.0
                cab_ts = str(cab.get("cop_date") or "")[:19]
                lit_poles_for_cab = [
                    str(p.get("last_report_at") or "")[:19]
                    for p in poles
                    if p.get("status") in {"lit", "lit_alarm"}
                    and not p.get("historical_reading")
                    and str(p.get("cabinet_code") or "") in {code, short_code}
                    and p.get("last_report_at")
                ]
                if out_a > 0.5:
                    incoming_zero_boxes.append(short_code)
                elif not is_daytime_cut and cab_ts and lit_poles_for_cab and all(ts > cab_ts for ts in lit_poles_for_cab):
                    pending_current_boxes.append(short_code)
                else:
                    zero_current_boxes.append(short_code)
        if zero_current_boxes:
            if len(cabinets) > 1:
                verdict_detail += "、".join(zero_current_boxes) + " 号箱："
            verdict_detail += "箱体电流采样为 0A 但下游多数灯杆实测亮灯，请优先核对互感器采样与支路开关反馈。"
        if incoming_zero_boxes:
            if len(cabinets) > 1:
                verdict_detail += "、".join(incoming_zero_boxes) + " 号箱："
            verdict_detail += "箱体总进线采样为 0A（支路出线已有电流且下游多数灯杆实测亮灯，请核对总进线互感器采样）。"
        if pending_current_boxes:
            if len(cabinets) > 1:
                verdict_detail += "、".join(pending_current_boxes) + " 号箱："
            verdict_detail += "箱体末次抄表早于本轮开灯回传（暂显合闸前 0A），待下一轮箱体电流刷新。"

        if replay:
            verdict_detail = "配电箱显示该时段负载最高时的读数，灯臂显示该时段最后一次监测读数。当前告警仅供对照。"
        if offline_ctrl or invalid or conflict:
            reasons = ((offline_ctrl, "单灯控制器离线（无有效电压电流读数）"), (invalid, "监测数据无效"), (conflict, "显示关灯但仍有功率"))
            issues = [f"{n} 杆{label}" for n, label in reasons if n]
            verdict_detail += "其中 " + "、".join(issues) + "，暂不能确认亮灭。"
        if interrupted:
            today_str = self._now().astimezone(timezone(timedelta(hours=8))).date().isoformat()
            interrupted_poles = [p for p in poles if p.get("sub_status") == "night_interrupted"]
            same_day_tonight = (
                not is_daytime_cut
                and bool(interrupted_poles)
                and all(str(p.get("last_report_at") or "")[:10] == today_str for p in interrupted_poles)
            )
            if same_day_tonight:
                verdict_detail += f"另有 {interrupted} 杆今晚前段正常亮灯、随后巡测无响应（不计离线，建议关注箱体夜间通信或供电）。"
            else:
                verdict_detail += f"另有 {interrupted} 杆昨晚前半夜正常亮灯、后半夜巡测中断（不计离线，建议关注箱体后半夜通信或供电）。"

        box_count = len(cabinets)
        codes = sorted(str(c.get("cabinet_code") or c.get("rtu_code") or "")[-4:] for c in cabinets)
        box_list = " / ".join(codes) if box_count <= 5 else " / ".join(codes[:4]) + " 等"
        equipment_scope = "共" if single_cab_mode else f"{box_count} 箱共"
        total_switches, loaded_switches = len(switches_seen), len(loaded_ids)
        road_loaded_switches = len(road_loaded_ids)
        if cross_street_scoped:
            switch_loaded_txt = (
                f"本路 {road_loaded_switches} 组挂灯（{box_scope_label} {loaded_switches} 组）"
                if road_loaded_switches != loaded_switches
                else f"本路 {road_loaded_switches} 组挂灯"
            )
        else:
            switch_loaded_txt = f"{loaded_switches} 组挂灯"
        # Connectivity describes every box, even if it cannot explain this road's faults.
        offline = sum(c["status"] == "offline" for c in cabinets)
        disabled = sum(c["status"] == "disabled" for c in cabinets)
        online = box_count - offline - disabled
        alarming = sum(c["status"] == "alarm" or _to_int(c.get("alarm_count")) > 0 for c in cabinets)
        if single_cab_mode:
            if disabled or offline:
                terminal_summary = "停用" if disabled else "离线"
            else:
                volts = "/".join(str(primary_cab[k]) if primary_cab.get(k) is not None else "暂无" for k in ("u_a", "u_b", "u_c"))
                terminal_summary = f"在线 / 三相 {volts}V"
        else:
            states = [(online, "在线"), (offline, "离线"), (disabled, "停用")]
            terminal_summary = (f"{box_count} 台均在线" if online == box_count else
                                " / ".join(f"{n} {name}" for n, name in states if n))
        if alarming:
            terminal_summary += " / 有告警" if single_cab_mode else f"，其中 {alarming} 台有告警"

        active_alarm_count = sum(_to_int(p.get("alarm_count")) for p in poles)
        layer7_sub = f"{normal_label} {lit_poles} 杆 / 异常 {fault_poles} 杆"
        if no_report or stale:
            stale_parts = [
                txt for cnt, txt in ((no_report, f"无巡测 {no_report} 杆"), (stale, f"仅旧记录 {stale} 杆")) if cnt > 0
            ]
            layer7_sub += f"（其中{'，'.join(stale_parts)}，亮灭待核实）"
        if unmonitored_poles:
            rem_unmonitored = unmonitored_poles
            if missing_night:
                layer7_sub += f" / 昨夜无数据 {missing_night} 杆"
                rem_unmonitored -= missing_night
            if patrol_pending_poles:
                layer7_sub += f" / 首轮回传中 {patrol_pending_poles} 杆"
                rem_unmonitored -= patrol_pending_poles
            if rem_unmonitored > 0:
                layer7_sub += f" / 未装单控或暂未上报 {rem_unmonitored} 杆"
            layer7_sub += "（不计入异常）"

        # One controller may drive several arms. Count registered devices, never poles or lamp rows.
        if all(p.get("registered_controllers") is not None for p in poles):
            registered = sum(_to_int(p.get("registered_controllers")) for p in poles)
            reporting = sum(_to_int(p.get("reporting_controllers")) for p in poles)
            recent = sum(_to_int(p.get("recent_controllers")) for p in poles)
            layer8_title = f"台账登记单控 {registered} 台"
            layer8_sub = (
                f"有巡测记录 {reporting} 台（近24小时 {recent} 台，仅旧记录 {reporting - recent} 台）"
                f" / 无巡测记录 {registered - reporting} 台"
            )
        else:
            layer8_title = "单灯控制器登记数待核实"
            layer8_sub = f"有巡测记录 {sum(bool(p.get('has_coplog')) for p in poles)} 杆"

        if replay:
            layer7_sub = f"回看时段亮灯 {lit_poles + lit_alarm_only} 杆 / 未亮或待核 {unlit_only} 杆 / 无数据 {unmonitored_poles} 杆"
            layer8_sub = f"回看时段有监测记录 {sum(_to_int(p.get('reporting_controllers')) for p in poles)} 台"
        if offline_ctrl:
            layer8_sub += f" / 单灯控制器离线 {offline_ctrl} 杆（无有效电压电流读数）"

        layer1_title = (
            f"{cab_short}（供电涉及 {len(cast(list[Any], primary_cab.get('street_breakdown') or []))} 条路）"
            if (scope_mode == "cabinet" and len(cast(list[Any], primary_cab.get("street_breakdown") or [])) > 1)
            else (road_name or str(primary_cab.get("road") or "选定路段"))
        )

        if selected_pole:
            coverage = f"单杆检索 {selected_pole} / {total_arms} 盏灯具"
        elif single_cab_mode and not total_poles:
            coverage = "单箱聚焦诊断（未挂载单灯杆台账）"
        else:
            scope = "纳管"
            if single_cab_mode:
                scope = "本箱在本路" if scope_mode == "road" and primary_cab.get("is_cross_street") else "单箱下辖"
            coverage = f"{scope} {total_poles} 杆 / {total_arms} 盏灯具"

        nodes: list[dict[str, str]] = [
            {
                "layer": "1. 道路走廊",
                "title": layer1_title,
                "subtitle": coverage,
                "status": "fault" if has_cab_root else ("warn" if fault_poles > 0 else "ok"),
            },
            {
                "layer": "2. 配电控制箱",
                "title": cab_short if single_cab_mode else f"共 {box_count} 座配电箱",
                "subtitle": "单箱诊断" if single_cab_mode else box_list,
                "status": "fault" if offline else ("warn" if alarming or disabled else "ok"),
            },
            {
                "layer": "3. 智能终端 RTU",
                "title": f"RTU {cab_rtu_str}" if single_cab_mode else f"共 {box_count} 台 RTU",
                "subtitle": terminal_summary,
                "status": "fault" if offline else ("warn" if alarming or disabled else "ok"),
            },
            {
                "layer": "4. 接触器支路",
                "title": f"{equipment_scope} {len(relays)} 路支路" if relays else "暂无支路记录",
                "subtitle": " / ".join(relay_summary) if relays else "请核对接线台账",
                "status": "fault" if relay_alarms or disabled_relays else "ok",
            },
            {
                "layer": "5. 出线开关",
                "title": f"{equipment_scope} {total_switches} 组出线开关" if total_switches else "暂无出线开关记录",
                "subtitle": f"{switch_loaded_txt} / 接三相出线回路" if total_switches else "请核对出线开关台账",
                "status": "ok" if total_switches else "warn",
            },
            {
                "layer": "6. 供电回路",
                "title": f"{equipment_scope} {len(circuits)} 条回路" if circuits else "暂无回路记录",
                "subtitle": " / ".join(circuit_summary) if circuits or unbound_lamps else "请核对接线台账",
                "status": "fault" if circuit_alarms else ("warn" if unbound_lamps else "ok"),
            },
            {
                "layer": "7. 照明灯杆",
                "title": f"下游灯杆 {total_poles} 杆",
                "subtitle": layer7_sub,
                "status": "fault" if (has_cab_root and fault_poles > 0) else ("warn" if fault_poles > 0 else "ok"),
            },
            {
                "layer": "8. 单灯控制器",
                "title": layer8_title,
                "subtitle": layer8_sub,
                "status": "warn" if (lit_alarm_only or active_alarm_count or unmonitored_poles or stale or offline_ctrl) else "ok",
            },
            {
                "layer": "9. 双臂灯具光源",
                "title": f"主/辅道灯具 {total_arms} 盏",
                "subtitle": (
                    "未挂载单灯杆" if total_poles == 0 else "0 告警（仅统计当前单灯告警）"
                    if active_alarm_count == 0
                    else f"活跃单灯硬件告警 {active_alarm_count} 条"
                ),
                "status": "fault" if active_alarm_count else "ok",
            },
        ]
        if verdict_level == "disabled":
            for node in nodes:
                node["status"] = "warn"
        if not cabinets:
            nodes = [nodes[0], *nodes[6:]]
        out: dict[str, Any] = {
            "verdict_level": verdict_level,
            "verdict_title": verdict_title,
            "verdict_detail": verdict_detail,
            "scope": "cabinet" if scoped_to_cabinet else "road",
            "scope_mode": scope_mode,
            "focus_cabinet_code": str(primary_cab.get("rtu_code") or primary_cab.get("cabinet_code") or ""),
            "fault_poles": fault_poles,
            "unlit_poles": unlit_only,
            "lit_alarm_poles": lit_alarm_only,
            "undercurrent_only_poles": undercurrent_only_poles,
            "unmonitored_poles": unmonitored_poles,
            "nodes": nodes if cabinets or poles else [],
        }
        if cross_street_note:
            out["cross_street_note"] = cross_street_note
        return out

    async def get_canvas_control_sim(
        self,
        *,
        target_type: Literal["street", "cabinet", "pole"] = "street",
        target: str | None = None,
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        dim_start: str = "22:30",
        dim_end: str | None = None,
    ) -> dict[str, Any]:
        """Tab 3: ``smartlight.canvas.control_sim`` (supports street / cabinet / pole + all 96 streets)."""
        ttype: Literal["street", "cabinet", "pole"] = (
            "pole" if target_type == "pole" else ("cabinet" if target_type == "cabinet" else "street")
        )
        disposed_raw = self._disposed_raw_ids()
        sun_row, street_rows, cab_rows = await asyncio.gather(
            self._sql.query_one(SUN_CLOCK_SQL, request_id="canvas-sim-sun"),
            self._sql.query(build_q_streets_catalog_sql(disposed_raw), max_rows=150, request_id="canvas-sim-streets"),
            self._sql.query(build_q2_1_cabinets_sql(disposed_raw), max_rows=150, request_id="canvas-sim-cabs"),
        )

        sel_target = (target or "").strip()
        if not sel_target:
            if ttype == "pole":
                raise SmartLightError("请选择具体灯杆编号。")
            elif ttype == "cabinet":
                first_with_poles = next(
                    (c for c in cab_rows if _to_int(c.get("downstream_pole_count") or c.get("pole_count")) > 0),
                    cab_rows[0] if cab_rows else {},
                )
                sel_target = str(first_with_poles.get("rtu_code") or first_with_poles.get("control_cabinet_code") or "")
            else:
                sel_target = next((str(s["street_name"]) for s in street_rows if s.get("street_name")), "")
        if not sel_target:
            raise SmartLightNotFoundError("台账没有可用的控制目标。")

        power = self._ledger.lamp_power_configs()
        watts = power_expr("al", power)
        effect_rows = await self._sql.query(
            build_q3_1_target_effects_sql(target_type=ttype, target=sel_target, watts=watts),
            max_rows=50,
            request_id="canvas-sim-q31",
        )
        resolved_street = (
            str(effect_rows[0].get("street_name") or "")
            if effect_rows
            else (sel_target if ttype == "street" else "")
        )

        relay_rows: list[dict[str, Any]] = []
        plan_rows: list[dict[str, Any]] = []
        overrides, local_roads = self._ledger.plan_records()
        today = self._now().astimezone(timezone(timedelta(hours=8))).date().isoformat()
        if ttype == "cabinet" or resolved_street:
            pole = sel_target if ttype == "pole" else None
            cab_code = sel_target if ttype == "cabinet" else (str(effect_rows[0].get("rtu_code") or "") if pole else None)
            relay_rows, plan_rows = await asyncio.gather(
                self._sql.query(
                    build_q3_2_relays_blast_sql(street_name=resolved_street, cabinet_code=cab_code, pole_code=pole, watts=watts),
                    max_rows=200, request_id="canvas-sim-q32",
                ),
                self._sql.query(
                    include_renewed(build_q3_3_street_plans_sql(street_name=resolved_street, cabinet_code=cab_code, pole_code=pole, watts=watts),
                                    [k for k, v in overrides.items() if (v["renewed_end_date"] or "") >= today], "p."),
                    max_rows=200, request_id="canvas-sim-q33",
                ),
            )

        distinct_poles = _to_int(effect_rows[0].get("total_target_poles")) if effect_rows else 0
        poles_max = distinct_poles
        main_lamps = 0
        main_w = 0.0
        aux_lamps = 0
        aux_w = 0.0
        other_lamps = 0
        other_w = 0.0

        power_known = bool(sun_row.get("sunrise_time"))
        for r in effect_rows:
            if distinct_poles <= 0:
                poles_max = max(poles_max, _to_int(r.get("pole_count")))
            eff_name = str(r.get("lamp_effect_name") or "")
            l_cnt = _to_int(r.get("lamp_count"))
            w_val = _to_float(r.get("total_rated_w"))
            if (main_enabled and "主道" in eff_name) or (aux_enabled and "辅道" in eff_name):
                if w_val <= 0 or _to_int(r.get("missing_rated_power")) or r.get("online_lamps") == 0:
                    power_known = False
            if "主道" in eff_name:
                main_lamps += l_cnt
                main_w += w_val
            elif "辅道" in eff_name:
                aux_lamps += l_cnt
                aux_w += w_val
            else:
                other_lamps += l_cnt
                other_w += w_val

        power_known = power_known and bool((main_enabled and main_lamps) or (aux_enabled and aux_lamps))
        main_kw = main_w / 1000.0
        aux_kw = aux_w / 1000.0
        other_kw = other_w / 1000.0

        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        is_daytime = bool(sun_row.get("is_daytime_cut"))

        m_dim = max(0, min(100, int(main_dimming)))
        a_dim = max(0, min(100, int(aux_dimming)))
        stop = dim_end or sunrise
        if not night_minute(sunset) <= night_minute(dim_start) < night_minute(stop) <= night_minute(sunrise):
            raise SmartLightError("调光时段应在日落和次日日出之间。")
        low_traffic_hours = _calc_midnight_hours(stop, dim_start)
        for step in plan_rows:
            step["clock"] = _format_plan_step_time(step, sunrise=sunrise, sunset=sunset)
            if _hhmm_to_minutes(step["clock"], -1) < 0:
                raise SmartLightError("有方案缺少有效的动作时间，请核对。")
        if overrides:
            plan_rows = [edited for row in plan_rows for edited in apply_steps(
                [dict(row, unit=row.get("control_unit_id"))], overrides.get(str(row.get("onoff_plan_id")), {}))]
        if local_roads:
            active = {r["street_name"] for r in plan_rows}
            names = [n for n, v in local_roads.items() if n not in active and v["end_date"] >= today
                     and (ttype == "cabinet" or n == resolved_street)]
            if names:
                where = "s.street_name IN (" + ",".join(sql_quote(n) for n in names) + ")"
                if ttype == "cabinet":
                    where += " AND " + sql_cabinet_match_expr("c", "r", sel_target)
                elif ttype == "pole":
                    where += " AND lp.lamp_post_code=" + sql_quote(sel_target)
                local_groups = await self._sql.query(f"""
                    SELECT street_name, json_agg(json_build_array(num, effect, watts)) AS lamps
                    FROM (SELECT s.street_name, -row_number() OVER () AS num, e.lamp_effect_name AS effect, {power_expr("a", power)} AS watts
                      FROM sl.l_lamppost lp JOIN sl.b_street s USING(street_id)
                      JOIN sl.l_alonelamp a USING(lamp_post_id) JOIN sl.l_coplog lc USING(alone_lamp_id)
                      JOIN sl.b_alonelamp_effect e ON e.lamp_effect_id=a.lamp_effect_id
                      JOIN sl.r_control_cabinet c ON c.control_cabinet_id=lp.transformer_id
                      JOIN sl.r_rtu r ON r.control_cabinet_id=c.control_cabinet_id
                      WHERE {where} AND NULLIF(a.alone_lamp_control_id,'') IS NOT NULL AND lc.is_online=1
                      AND lc.cop_date BETWEEN (NOW() AT TIME ZONE 'Asia/Shanghai') - interval '2 hours'
                                          AND (NOW() AT TIME ZONE 'Asia/Shanghai')) scope
                    GROUP BY street_name""", request_id="canvas-sim-local")
                for group in local_groups:
                    record = local_roads[group["street_name"]]
                    plan_rows.extend(dict(step, onoff_plan_name=record["plan_name"], matched_lamps=group["lamps"])
                                     for step in road_steps(record, sunset, sunrise))
        plan_rows.sort(key=lambda step: (_hhmm_to_minutes(step["clock"], 0) - 720) % 1440)
        baseline = schedule_baseline(plan_rows, stop, main_enabled, aux_enabled, dim_start)
        main_saved, aux_saved = baseline or (0.0, 0.0)
        cur_main_pct = round(100 - main_saved * 100000 / main_w, 2) if main_w else 100
        cur_aux_pct = round(100 - aux_saved * 100000 / aux_w, 2) if aux_w else 100
        eff_main_pct = m_dim if main_enabled else cur_main_pct
        eff_aux_pct = a_dim if aux_enabled else cur_aux_pct
        saved_kw = ((main_w * (100 - m_dim) if main_enabled else 0)
                    + (aux_w * (100 - a_dim) if aux_enabled else 0)) / 100000
        nightly = saved_kw * low_traffic_hours
        incremental = (saved_kw - main_saved - aux_saved) * low_traffic_hours
        full_nightly_kwh = round(nightly, 2)
        full_monthly_kwh = round(nightly * 30, 1)
        full_monthly_cny = round(full_monthly_kwh * TARIFF_CNY_PER_KWH, 1)
        inc_nightly_kwh = round(incremental, 2) or 0.0
        inc_monthly_kwh = round(incremental * 30, 1) or 0.0
        inc_monthly_cny = round(inc_monthly_kwh * TARIFF_CNY_PER_KWH, 1)

        # The cabinet snapshot already includes the same patrol used by the wiring diagram.
        patrols = {c["rtu_id"]: c for c in cab_rows if c.get("rtu_id")}
        relays_out: list[dict[str, Any]] = []
        for r in relay_rows:
            if ttype == "pole" and (not effect_rows or r.get("rtu_code") != effect_rows[0].get("rtu_code")):
                continue
            cab = patrols.get(r.get("rtu_id"), {})
            number = _to_int(r.get("rturelay_number"))
            position = relay_position(cab, str(number))
            state = "状态待回传" if position == "未知" else f"当前{position}"
            current = relay_current(cab, str(number))
            if position == "分闸" and (current or 0) > 0:
                state = "分闸反馈待核"
            relays_out.append({
                "rtu_code": str(r.get("rtu_code") or ""),
                "cabinet_code": str(r.get("control_cabinet_code") or ""),
                "cabinet_name": str(r.get("control_cabinet_name") or r.get("rtu_name") or ""),
                "last_patrol_time": str(cab.get("last_patrol_time") or "")[:19],
                "relay_no": number, "current_a": current,
                "name": relay_label(number, r.get("rturelay_name")),
                "state": "台账停用" if _to_int(r.get("is_enabled"), 1) == 0 else state,
                "protected_24h": _to_int(r.get("external_power_flag")) == 1,
                "target_poles": _to_int(r.get("target_street_poles")),
                "target_lamps": _to_int(r.get("target_street_lamps")),
                "cross_street_poles": _to_int(r.get("cross_street_poles")),
                "cross_street_names": str(r.get("cross_street_names") or ""),
            })

        plans_grouped: dict[str, list[str]] = {}
        for pr in plan_rows:
            pname = str(pr.get("onoff_plan_name") or "")
            if not pname:
                continue
            effects = "、".join(sorted({lamp[1] or "其他" for lamp in pr.get("matched_lamps") or ()}))
            step_txt = f"{pr['clock']} {effects or pr.get('target_effects') or ''}{pr.get('action_label') or ''}".strip()
            bucket = plans_grouped.setdefault(pname, [])
            if step_txt and step_txt not in bucket:
                bucket.append(step_txt)

        existing_plans = [
            {"plan_name": k, "steps_summary": " → ".join(v)}
            for k, v in plans_grouped.items()
        ]

        # ALL 96 active streets (zero [:80] truncation!) + full cabinets catalog!
        streets_catalog = [
            {
                "target_type": "street",
                "street_id": str(s.get("street_id") or ""),
                "street_name": str(s.get("street_name") or ""),
                "value": str(s.get("street_name") or ""),
                "label": f"{s.get('street_name')}（{_to_int(s.get('pole_count'))}杆 / {_to_int(s.get('lamp_count'))}灯）",
                "poles": _to_int(s.get("pole_count")),
                "lamps": _to_int(s.get("lamp_count")),
            }
            for s in street_rows
        ]

        cabinets_catalog: list[dict[str, Any]] = []
        for c in cab_rows:
            c_poles = _to_int(c["downstream_pole_count"] if "downstream_pole_count" in c else c.get("pole_count"))
            c_lamps = _to_int(c.get("lamp_count"))
            rcode = str(c.get("rtu_code") or "")
            ccode = str(c.get("control_cabinet_code") or "")
            cname = str(c.get("control_cabinet_name") or c.get("rtu_name") or rcode)
            reg_road = str(c.get("street_name") or "")
            sb = _parse_json_list(c.get("street_breakdown"))
            fed_roads = [str(x.get("road") or "") for x in sb if x.get("road")]
            is_cross = len(fed_roads) > 1 or (len(fed_roads) == 1 and fed_roads[0] != reg_road)
            state = str(c.get("online_state") or "")
            tag = {"disabled": "停用 / ", "offline": "离线 / "}.get(state, "")
            road_tag = f"跨{'/'.join(fed_roads[:2])}" if len(fed_roads) > 1 else (fed_roads[0] if fed_roads else reg_road)
            cabinets_catalog.append(
                {
                    "target_type": "cabinet",
                    "rtu_code": rcode,
                    "cabinet_code": ccode,
                    "name": cname,
                    "road": fed_roads[0] if fed_roads else reg_road,
                    "registered_road": reg_road,
                    "is_cross_street": is_cross,
                    "value": rcode or ccode,
                    "label": f"{ccode or rcode[-4:]} {cname}（{tag}{road_tag + ' / ' if road_tag else ''}{c_poles}杆 / {c_lamps}灯）",
                    "poles": c_poles,
                    "lamps": c_lamps,
                }
            )

        targets_out: list[dict[str, Any]] = [
            {
                "target_type": "street",
                "value": st["value"],
                "label": st["label"],
                "poles": st["poles"],
                "lamps": st["lamps"],
            }
            for st in streets_catalog
        ]
        targets_out.extend(
            {
                "target_type": "cabinet",
                "value": cb["value"],
                "label": cb["label"],
                "poles": cb["poles"],
                "lamps": cb["lamps"],
            }
            for cb in cabinets_catalog
        )
        if ttype == "pole":
            total_l = main_lamps + aux_lamps + other_lamps
            targets_out.insert(
                0,
                {
                    "target_type": "pole",
                    "value": sel_target,
                    "label": f"{sel_target}（单杆 / {total_l}灯）",
                    "poles": poles_max,
                    "lamps": total_l,
                },
            )

        curve = [
            {"time": sunset, "main_pct": 100, "aux_pct": 100},
            {"time": dim_start, "main_pct": 100, "aux_pct": 100},
            {"time": dim_start, "main_pct": eff_main_pct, "aux_pct": eff_aux_pct},
            {"time": stop, "main_pct": eff_main_pct, "aux_pct": eff_aux_pct},
            *([{"time": stop, "main_pct": 100, "aux_pct": 100}] if stop != sunrise else []),
            {"time": sunrise, "main_pct": 0, "aux_pct": 0},
        ]

        target_cab = sel_target if ttype == "cabinet" else (
            str(effect_rows[0].get("rtu_code") or "") if ttype == "pole" and effect_rows else ""
        )
        target_state = next((c.get("online_state") for c in cab_rows if target_cab and
                             target_cab in (c.get("rtu_code"), c.get("control_cabinet_code"))), None)
        return {
            "targets": targets_out,
            "streets": streets_catalog,
            "cabinets": cabinets_catalog,
            "selected_target": {
                "target_type": ttype,
                "target": sel_target,
                "cabinet_state": target_state,
                "online_lamps": sum(_to_int(r.get("online_lamps")) for r in effect_rows),
                "poles": poles_max,
                "main_lamps": main_lamps,
                "main_kw": main_kw,
                "aux_lamps": aux_lamps,
                "aux_kw": aux_kw,
                "other_lamps": other_lamps,
                "other_kw": other_kw,
            },
            "relays": relays_out,
            "existing_plans": existing_plans,
            "simulation": {
                "sunrise": sunrise,
                "sunset": sunset,
                "is_daytime_cut": is_daytime,
                "midnight_hours": low_traffic_hours,
                "nightly_saved_kwh": full_nightly_kwh if power_known else None,
                "monthly_saved_kwh": full_monthly_kwh if power_known else None,
                "monthly_saved_cny": full_monthly_cny if power_known else None,
                "full_baseline_saving_kwh_month": full_monthly_kwh if power_known else None,
                "incremental_nightly_saved_kwh": inc_nightly_kwh if power_known and baseline else None,
                "incremental_saving_kwh_month": inc_monthly_kwh if power_known and baseline else None,
                "incremental_saving_cny_month": inc_monthly_cny if power_known and baseline else None,
                "baseline_main_pct": cur_main_pct,
                "baseline_aux_pct": cur_aux_pct,
                "control_mode": "temporary_live_override",
                "curve": curve,
            },
            "recent_operations": self._ledger.recent_operations(rehearsal=not self._config.allow_live_control, origin="hezhou.canvas"),
            "live_control": bool(self._config.allow_live_control),
        }

    # Alias for callers referencing ``get_canvas_control``.
    get_canvas_control = get_canvas_control_sim

    async def act_canvas_control(
        self,
        *,
        step: Literal["prepare", "confirm", "revert"],
        target_type: Literal["street", "cabinet", "pole"] = "street",
        target: str = "",
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        """Tab 3: ``smartlight.canvas.control_act`` (2-step prepare -> confirm -> revert)."""
        ttype: Literal["street", "cabinet", "pole"] = (
            "pole" if target_type == "pole" else ("cabinet" if target_type == "cabinet" else "street")
        )
        clean_target = target.strip()

        if step == "prepare":
            if not clean_target:
                raise SmartLightError("控灯预演必须指定目标道路、配电箱或灯杆。")
            if not main_enabled and not aux_enabled:
                raise SmartLightError("请至少勾选一路受控灯臂（主道灯或辅道灯）；未勾选灯臂默认锁定保持原状。")

            m_dim = max(0, min(100, int(main_dimming)))
            a_dim = max(0, min(100, int(aux_dimming)))
            sun_row, matched_lamps = await asyncio.gather(
                self._sql.query_one(SUN_CLOCK_SQL, request_id="canvas-act-sun"),
                self._resolve_all_target_lamps(
                    scope=ttype,
                    street=clean_target if ttype == "street" else None,
                    cabinet_code=clean_target if ttype == "cabinet" else None,
                    pole_codes=[clean_target] if ttype == "pole" else None,
                    main_enabled=main_enabled,
                    aux_enabled=aux_enabled,
                    request_prefix="canvas-act-lamps",
                ),
            )
            selected_lamps = selected_arms(matched_lamps, main_enabled, m_dim, aux_enabled, a_dim)
            arm_actions: list[str] = []
            if any("主道" in str(r["effect_name"]) for r in selected_lamps):
                arm_actions.append(f"主道灯{m_dim}%")
            if any("辅道" in str(r["effect_name"]) for r in selected_lamps):
                arm_actions.append(f"辅道灯{a_dim}%")

            warnings: list[str] = []
            if not self._config.allow_live_control:
                warnings.append("未开启现场控灯权限，确认后只生成模拟记录，不操作现场设备")
            if bool(sun_row.get("is_daytime_cut")):
                warnings.append("白天非亮灯时段，请核实支路供电状态")
            if not (main_enabled and aux_enabled):
                locked_arm = "辅道灯" if main_enabled else "主道灯"
                warnings.append(f"双臂防误关保护：未勾选的「{locked_arm}」及其他灯臂保持原状态不变")

            targets = [
                OperationTarget(
                    label=clip(f"{r.get('post_code')} ({r.get('effect_name')})", 80),
                    detail=clip(
                        f"{_format_lamp_preview_state(r)} -> 调光{r['_target_dimming']}%",
                        120,
                    ),
                )
                for r in selected_lamps[:20]
            ]
            rev = lamp_revision(selected_lamps)
            action_summary = " + ".join(arm_actions)
            pole_cnt = len({str(r.get("post_id") or r.get("post_code")) for r in selected_lamps})
            target_prefix = f"配电箱{clean_target}" if ttype == "cabinet" else clean_target
            norm_params: dict[str, JsonValue] = {
                "scope": ttype,
                "target": clean_target,
                "lamp_set": lamp_revision(selected_lamps, include_state=False),
                "street": clean_target if ttype == "street" else str(selected_lamps[0].get("street_name") or ""),
                "cabinet_code": clean_target if ttype == "cabinet" else str(selected_lamps[0].get("rtu_code") or ""),
                "pole_codes": [clean_target] if ttype == "pole" else [],
                "main_enabled": main_enabled,
                "main_dimming": m_dim,
                "aux_enabled": aux_enabled,
                "aux_dimming": a_dim,
            }
            risk: Literal["low", "medium", "high"] = (
                "high"
                if len(selected_lamps) >= 50 or ((main_enabled and m_dim == 0) or (aux_enabled and a_dim == 0))
                else ("medium" if ttype in {"street", "cabinet"} or len(selected_lamps) >= 5 else "low")
            )
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind="lamp.control",
                title=clip(f"{target_prefix} {action_summary}", 80),
                summary=clip(
                    f"拟对「{target_prefix}」共{pole_cnt}杆/{len(selected_lamps)}盏受控灯具执行临时调光：{action_summary}。",
                    300,
                ),
                params=norm_params,
                targets=targets,
                target_count=len(selected_lamps),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )
            self._ledger.save_prepared_operation(
                proposal,
                target_type=ttype,
                target=clean_target,
                rehearsal=not self._config.allow_live_control,
                extra_params={"origin": "hezhou.canvas"},
            )
            return {
                "stage": "prepared",
                "proposal": proposal.model_dump(mode="json"),
                "rehearsal": not self._config.allow_live_control,
            }

        if not operation_id or step not in {"confirm", "revert"}:
            raise SmartLightError("确认或解除必须提供原操作单编号。")
        original = self._ledger.get_operation(operation_id)
        if (original is None
                or (step == "confirm" and original.params.get("origin") != "hezhou.canvas")
                or (step == "revert" and not original.is_canvas_receipt("hezhou.canvas"))
                or (clean_target and (clean_target != original.target or ttype != original.target_type))):
            raise SmartLightConflictError("未找到对应目标的控灯预览，请重新核对。")
        stored = self._ledger.claim_operation(
            operation_id, rehearsal=not self._config.allow_live_control, revert=step == "revert",
        )
        if step == "confirm":
            ts = time.time()
            if not self._config.allow_live_control:
                receipt = f"REHEARSAL-{stored.operation_id[:8].upper()}"
                res = OperationResult(
                    status="applied",
                    message=clip(
                        f"模拟记录已生成（未开启现场控灯权限，未操作现场设备）：已记录「{stored.proposal.title}」，覆盖{stored.proposal.target_count}盏灯具。",
                        300,
                    ),
                    receipt_code=receipt,
                    executed_at=ts,
                    affected=stored.proposal.target_count,
                )
                self._ledger.finalize_operation(stored.operation_id, status="applied", result=res, rehearsal=True)
                return {
                    "stage": "applied",
                    "proposal": stored.proposal.model_dump(mode="json"),
                    "result": res.model_dump(mode="json"),
                    "rehearsal": True,
                }

            # Live hardware dispatch (allow_live_control=True)
            res = await self._dispatch_live_canvas_control(stored.proposal)
            self._ledger.finalize_operation(stored.operation_id, status=res.status, result=res, rehearsal=False)
            return {
                "stage": res.status,
                "proposal": stored.proposal.model_dump(mode="json"),
                "result": res.model_dump(mode="json"),
                "rehearsal": False,
            }

        if stored.rehearsal:
            receipt = f"REHEARSAL-REV-{operation_id[:8].upper()}"
            message = f"已取消「{stored.target}」的临时调光模拟，未向现场下发指令。"
        else:
            result = await self._dispatch_live_canvas_control(stored.proposal, cancel=True)
            if result.status != "applied":
                self._ledger.finalize_operation(operation_id, status=result.status, result=result, rehearsal=False)
                return {"stage": result.status, "result": result.model_dump(mode="json"), "rehearsal": False}
            receipt = f"LIVE-REV-{operation_id[:8].upper()}"
            message = f"「{stored.target}」原操作灯臂的解除指令已下发，请核对巡测结果。"
        self._ledger.mark_reverted(operation_id=operation_id, receipt_code=receipt)
        return {"stage": "reverted", "operation_id": operation_id, "receipt_code": receipt,
                "rehearsal": stored.rehearsal, "message": message}

    async def _dispatch_live_canvas_control(
        self, proposal: OperationProposal, *, cancel: bool = False,
    ) -> OperationResult:
        client = self._smartweb_client()
        p = proposal.params
        scope, target = str(p["scope"]), str(p["target"])
        main, aux = bool(p["main_enabled"]), bool(p["aux_enabled"])
        lamps = await self._resolve_all_target_lamps(
            scope=scope,
            street=target if scope == "street" else None,
            cabinet_code=target if scope == "cabinet" else None,
            pole_codes=[target] if scope == "pole" else None,
            main_enabled=main, aux_enabled=aux, request_prefix="canvas-live-lamps",
        )
        selected = selected_arms(lamps, main, _to_int(p["main_dimming"]), aux, _to_int(p["aux_dimming"]))
        expected = p["lamp_set"] if cancel else proposal.expected_revision
        if lamp_revision(selected, include_state=not cancel) != expected:
            return OperationResult(status="conflict", message="目标灯具或状态已变化，请核对。", executed_at=time.time())
        resp = await client.post_form(
            "/singlelamp/cancelSwitch" if cancel else "/singlelamp/switch",
            lamp_command(selected, cancel=cancel), is_write=True,
        )
        if resp is not True and str(resp).strip().lower() != "true":
            return OperationResult(status="failed", message="未收到成功回执，请核对现场。", executed_at=time.time())
        return OperationResult(
            status="applied", message=f"已向现场下发指令，覆盖{len(selected)}盏灯具。",
            receipt_code=f"LIVE-{proposal.operation_id[:8].upper()}", executed_at=time.time(), affected=len(selected),
        )

    async def get_canvas_alarms(
        self,
        *,
        filter: Literal["all", "cabinet", "lamp", "recovered", "plan_false"] = "all",
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        """Tab 4: ``smartlight.canvas.alarms`` (filter-invariant funnel + full cluster metadata)."""
        snap = self._recent_alarm_snapshot() if snapshot_id else None
        if not snap or snap["snapshot_id"] != snapshot_id:
            snap = await self._load_full_alarms_snapshot()
        all_clusters = cast(list[dict[str, Any]], snap["all_clusters"])
        # Resolution belongs to this response, never mutate the shared raw snapshot.
        records = [dict(row) for row in snap["plan_records"]]
        configs = self._ledger.alarm_calibration_configs()
        calibrated = set(configs)
        groups = noise_groups(
            records, all_clusters, calibrated, undercurrent_params=snap.get("undercurrent_params"),
            unrated_boxes=snap["funnel"].get("unrated_boxes"), unrated_disabled=snap["funnel"].get("unrated_disabled"),
            calibration_configs=configs, settings=snap["funnel"], cycle_context=snap.get("cycle_context"),
        )
        rules: list[dict[str, Any]] = []
        uc_note = undercurrent_rule_note(cast(dict[str, float] | None, snap.get("undercurrent_params")))
        for key in RULES:
            hits = [row for row in records if row["rule_key"] == key]
            periodic = sum(bool(row["periodic"]) for row in hits)
            rule_entry: dict[str, Any] = {
                "rule_key": key, "active": len(hits) - periodic, "periodic": periodic,
                "circuit_resolved": sum(bool(row.get("circuit_resolved")) for row in hits),
                "calibrated": key in calibrated,
            }
            if key == "under05" and uc_note:
                rule_entry["threshold_note"] = uc_note
            rules.append(rule_entry)
        resolved = sum(row["resolved"] for row in records)
        counts = {**snap["category_counts"], "plan_false": len(records) - resolved}
        if filter in {"cabinet", "lamp", "recovered"}:
            visible_clusters = [c for c in all_clusters if c["kind"] == filter and not c["disposed"]]
        elif filter == "plan_false":
            visible_clusters = records
        else:
            visible_clusters = all_clusters + records

        # A second operator or a patrol refresh may replace the shared read cache before download.
        cached = self._alarm_read_cache
        if cached and cached[2]["snapshot_id"] == snap["snapshot_id"]:
            self._dispatch_sheets[snap["snapshot_id"]] = (cached[0], cached[1], {
                "funnel": snap["funnel"], "all_clusters": all_clusters, "repair_details": snap["repair_details"],
                "offline_ledger": snap["offline_ledger"], "plan_records": snap["plan_records"],
                "undercurrent_params": snap.get("undercurrent_params"),
            })
            while len(self._dispatch_sheets) > 4:
                self._dispatch_sheets.pop(next(iter(self._dispatch_sheets)))
        return {
            "snapshot_id": snap["snapshot_id"],
            "funnel": {**snap["funnel"], "plan_calibrated": resolved, "category_counts": counts},
            "plan_rules": rules,
            "noise_groups": groups,
            "category_counts": counts,
            "clusters": visible_clusters,
            "offline_ledger": snap["offline_ledger"],
        }

    async def calibrate_canvas_alarms(
        self, *, action: str, rule_key: str, noise_only: bool = False, dimming_config: dict[str, Any] | None = None,
        rule_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if action not in {"calibrate", "restore"} or rule_key not in (*RULES, *NOISE_GROUPS, OFFLINE_RULE, "all"):
            raise SmartLightError("请选择有效的校准操作和成因。")
        # Only the local review state changes. Never dispose upstream alerts or adjust live thresholds.
        keys = (*RULES, OFFLINE_RULE) if action == "restore" and not noise_only else RULES
        selected = keys if rule_key == "all" else NOISE_GROUPS.get(rule_key, (rule_key,))
        if dimming_config is not None:
            if action != "calibrate" or rule_key not in {"under05", "dimming"}:
                raise SmartLightError("只有处理单灯调光欠流时才能设置方案。")
            snap = self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot()
            records = snap["plan_records"]
            analysis = build_dimming_analysis(records, snap.get("undercurrent_params"))
            dimming_config = validate_dimming_config(dimming_config, analysis, records)
        if rule_config is not None:
            if dimming_config is not None:
                raise SmartLightError("请单独选择治理设置。")
            snap = self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot()
            current = self._ledger.alarm_calibration_configs()
            changes = rule_changes(rule_key, rule_config, action == "restore", current, snap["plan_records"])
            self._ledger.update_alarm_configs(changes, current)
        else:
            self._ledger.set_alarm_calibrations(selected, restore=action == "restore", config=dimming_config)
        if OFFLINE_RULE in selected:
            self._circuits_changed()
        recent = self._recent_alarm_snapshot()
        return await self.get_canvas_alarms(snapshot_id=recent["snapshot_id"] if recent else None)

    async def dispose_canvas_alarms(
        self,
        *,
        event_ids: list[str] | None = None,
        recovered_only: bool = False,
        local_pole: str | None = None,
    ) -> dict[str, Any]:
        """Tab 4: ``smartlight.canvas.alarms_dispose`` (propagating CAB-* disposals to underlying RTU & lamp IDs)."""
        snap = await self._load_full_alarms_snapshot()
        clusters = cast(list[dict[str, Any]], snap["all_clusters"])
        underlying_by_event = cast(dict[str, dict[str, list[str]]], snap["underlying_by_event"])
        id_set = {e.strip() for e in (event_ids or []) if e and e.strip()}
        if local_pole is not None:
            if self._config.allow_live_control or recovered_only or not id_set:
                raise SmartLightError("当前模式不支持单杆本地归档。")
            allowed = {a["event_id"]: a for a in snap["patrol_alarms"].get(local_pole, []) if a["archivable"]}
            if not id_set <= allowed.keys():
                raise SmartLightConflictError("该杆告警已变化，请刷新后重新核验。")
            # A scoped local action never disposes a cabinet package, another pole or a historical event.
            for eid in id_set:
                if eid.startswith("PLAN-"):
                    item = allowed[eid]
                    source = "lamp_live_ids" if item["origin_tbl"] == "live" else "lamp_report_ids"
                    underlying_by_event[eid] = {"rtu_ids": [], "lamp_report_ids": [], "lamp_live_ids": [],
                                                source: [item["alarm_id"]]}
            clusters = clusters + snap["plan_records"]

        selected = [
            c for c in clusters if not c["disposed"]
            and ((recovered_only and c["recovered"]) or c["event_id"] in id_set)
        ]
        if id_set - {c["event_id"] for c in selected}:
            raise SmartLightConflictError("事件内容或状态已变化，请刷新后重新选择。")

        is_rehearsal = not self._config.allow_live_control
        now_str = self._now().strftime("%Y-%m-%d %H:%M:%S")
        remark = "照明工作台确认处置归档"
        disposed = self._disposed_raw_ids()
        rtu_ids: set[str] = set()
        report_ids: set[str] = set()
        live_ids: set[str] = set()
        recovered: list[tuple[str, int]] = []
        for cluster in selected:
            eid = cluster["event_id"]
            if cluster["recovered"]:
                recovered.append((eid, 1))
                continue
            under = underlying_by_event.get(eid)
            if not under or len({aid for ids in under.values() for aid in ids}) != cluster["raw_count"]:
                raise SmartLightConflictError("原始告警编号不完整，无法归档。")
            rtu_ids.update(under["rtu_ids"])
            report_ids.update(under["lamp_report_ids"])
            live_ids.update(under["lamp_live_ids"])

        pending = (rtu_ids | report_ids | live_ids) - disposed
        if pending and not is_rehearsal:
            if live_ids - disposed - report_ids:
                raise SmartLightError("事件含未关联处置单的实时告警，请先核实现场恢复状态。")
            await self._smartweb_client().dispose_alarms(
                sorted(rtu_ids - disposed), sorted(report_ids - disposed),
                remark=remark, now=now_str, ledger=self._ledger,
            )
        elif pending:
            self._ledger.mark_alarms_disposed(
                [(key, 1) for key in pending], remark=remark, rehearsal=True, disposed_at=now_str,
            )
        if recovered:
            self._ledger.mark_alarms_disposed(
                recovered, remark=remark, rehearsal=is_rehearsal, disposed_at=now_str,
            )
        disposed_count = len(selected)
        raw_archived = len(pending) + len(recovered)

        fresh = await self.get_canvas_alarms(filter="all")
        return {
            "disposed_count": disposed_count,
            "raw_archived": raw_archived,
            "rehearsal": is_rehearsal,
            "alarms": fresh,
        }

    async def canvas_strategy(self, req: StrategyRequest) -> dict[str, Any]:
        now = self._now().astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
        return await strategy(req, now, self._ledger, self._sql, self.snapshots, self._plan_data)

    async def _plan_data(self, renewed: list[str]) -> dict[str, Any]:
        watts = power_expr("a", self._ledger.lamp_power_configs())
        query = build_plans_overview_sql(watts)
        data = await self._sql.query_one(include_renewed(query, renewed), request_id="canvas-plans")
        sunrise = data["sunrise"] = _fmt_hhmm(data.get("sunrise"), "")
        sunset = data["sunset"] = _fmt_hhmm(data.get("sunset"), "")
        if not sunrise or not sunset:
            raise SmartLightError("缺少当日日出日落时间，暂无法估算节电量。")
        for step in data.get("steps") or ():
            step["clock"] = _format_plan_step_time(step, sunrise=sunrise, sunset=sunset)
            if _hhmm_to_minutes(step["clock"], -1) < 0:
                raise SmartLightError("有方案缺少有效的动作时间，请核对。")
        return data

    async def get_canvas_cabinet_matrix(
        self, *, window_mode: Literal["realtime", "last_night"] = "realtime",
    ) -> dict[str, Any]:
        replay = await self._replay_window() if window_mode == "last_night" else None
        result = await self._sql.query_one(
            build_directory_sql(self._disposed_raw_ids(), replay=replay), request_id="canvas-matrix",
        )
        return dict(cabinet_matrix(_parse_json_list(result.get("cabinets"))),
                    window_mode=window_mode, replay_window_label=replay.label if replay else "")

    def current_alarm_snapshot_id(self) -> str | None:
        snapshot = self._recent_alarm_snapshot()
        return str(snapshot["snapshot_id"]) if snapshot else None

    def _recent_alarm_snapshot(self) -> dict[str, Any] | None:
        cached = self._alarm_read_cache
        if cached and time.monotonic() - cached[0] < 60 and self._alarm_revision == self._ledger.revision():
            if cached[1] == set(self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)):
                return cached[2]
        return None

    async def _active_search_clusters(self) -> list[dict[str, Any]]:
        snap = self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot("search-alarms")
        return [
            *cast(list[dict[str, Any]], snap["all_clusters"]),
            *cast(list[dict[str, Any]], snap["plan_records"]),
        ]

    async def _power_candidates(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        async with self._power_lock:
            if not refresh and self._power_cache and time.monotonic() - self._power_cache[0] < self._POWER_CACHE_SECONDS:
                return self._power_cache[1]
            night = await self._sql.query_one(NIGHT_CLOCK_SQL, request_id="power-clock")
            start, end = _parse_timestamp(night.get("starts")), _parse_timestamp(night.get("ends"))
            if not start or not end or start > end:
                raise SmartLightError("缺少夜间巡测时段，请刷新后重试。")
            raw = await self._sql.query_one(power_sql(start, end), request_id="lamp-power")
            if "items" not in raw:
                raise SmartLightError("未取得灯臂巡测，请刷新后重试。")
            rows = [item for r in _parse_json_list(raw["items"]) if (item := recommend(r))]
            self._power_cache = (time.monotonic(), rows)
            return rows

    async def _circuit_rows(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        async with self._line_read_lock:
            if not refresh and self._line_cache and time.monotonic() - self._line_cache[0] < self._LINE_CACHE_SECONDS:
                return self._line_cache[1]
            end = self._now().astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
            rows = await self._sql.query(build_circuit_governance_sql(end), request_id="circuit-governance")
            if not rows:
                raise SmartLightError("未取得回路台账，请刷新后重试。")
            for box in rows:
                for field in ("heads", "lines"):
                    if isinstance(box.get(field), str):
                        box[field] = json.loads(box[field])
            self._line_cache = (time.monotonic(), rows)
            return rows

    def _circuits_changed(self) -> None:
        self._line_cache = None
        self._alarm_read_cache = None
        self._dispatch_sheets.clear()

    _supports_alarm_rules = True
    _brief_health: tuple[str, set[str], dict[str, Any]] | None = None

    async def _governance_checks(self) -> tuple[dict[str, Any], dict[str, Any]]:
        snap = self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot()
        alarms = await self.get_canvas_alarms(filter="plan_false", snapshot_id=snap["snapshot_id"])
        cached = self._brief_health
        calibrated = self._ledger.alarm_calibrations()
        if cached and cached[:2] == (snap["snapshot_id"], calibrated):
            return alarms, cached[2]
        energy, cabinets, pages, native = await self._health_inputs(self._disposed_raw_ids())
        cards, _ = _health_checks([_format_energy_anomaly_row(r) for r in energy], cabinets, pages, native)
        summary = health_summary(cards)
        self._brief_health = (snap["snapshot_id"], calibrated, summary)
        return alarms, summary

    async def _rating_gaps(self) -> tuple[list[dict[str, Any]], int]:
        configs, bindings = self._ledger.circuit_records()
        lines: dict[str, str] = {}
        tuned: set[str] = set()
        if configs or bindings:
            for box in await self._circuit_state():
                lines.update({h["alone_lamp_id"]: h["rturoad_id"] for h in box["lamps"] if h["rturoad_id"]})
                tuned.update(c["rturoad_id"] for c in box["circuits"] if c.get("applied") and c["mode"] == "tune_rating")
        rows = await self._sql.query(build_rating_check_sql(lines), request_id="circuit-gaps")
        original = len(await self._sql.query(build_rating_check_sql({}), request_id="native-gaps")) if lines else len(rows)
        out_gaps: list[dict[str, Any]] = []
        for r in rows:
            if r.pop("line_key", None) in tuned:
                continue
            addr = str(r.get("回路") or "")
            if re.fullmatch(r"\d+-[ABC]-\d+", addr):
                r = {**r, "回路": circuit_location(addr)}
            out_gaps.append(r)
        return out_gaps, original

    async def _coordinate_rows(self) -> list[dict[str, Any]]:
        async with self._coord_lock:
            if self._coord_cache is not None and time.monotonic() - self._coord_cache[0] < self._COORD_CACHE_SECONDS:
                return self._coord_cache[1]
            groups = await self._sql.query(COORDINATE_ROADS, request_id="coordinate-roads")
            rows = [p for group in groups for p in _parse_json_list(group.get("entries"))]
            self._coord_cache = (time.monotonic(), rows)
            return rows

    def _coordinates_changed(self) -> None:
        self._alarm_read_cache = None
        self._dispatch_sheets.clear()

    async def _locate_poles(self, poles: list[dict[str, Any]]) -> None:
        missing = any(not valid_point(p.get("lng"), p.get("lat")) for p in poles)
        overlay(poles, (await self.get_canvas_coords_preview())["items"] if missing else [])

    async def get_canvas_global_search(self, *, query: str, limit: int = 8) -> dict[str, Any]:
        assets, clusters = await asyncio.gather(
            self._sql.query_one(build_directory_sql(self._disposed_raw_ids(), query, limit), request_id="search-assets"),
            self._active_search_clusters(),
        )
        poles = _parse_json_list(assets.get("poles"))[:limit]
        candidates = [p for p in poles if p.get("sub_status") == "controller_offline" and p.get("alone_lamp_ids")]
        if candidates:
            await asyncio.gather(self._locate_poles(poles), self._recover_interrupted(candidates, assets, self._now()))
        else:
            await self._locate_poles(poles)
        for pole in poles:
            pole.pop("alone_lamp_ids", None)
            if pole.get("last_report_at"):
                pole["last_report_at"] = str(pole["last_report_at"]).split(".")[0]
        return search_results(
            query, limit, _parse_json_list(assets.get("streets")), _parse_json_list(assets.get("cabinets")),
            poles, clusters,
        )

    async def get_canvas_pole_patrol(self, *, pole_code: str, hours: int = 24) -> dict[str, Any]:
        code = pole_code.strip()
        if not code or hours not in (24, 48):
            raise SmartLightError("请核对灯杆号和巡测时长。")
        rows = await self._sql.query(
            build_q2_2_poles_sql(pole_code=code, disposed_alarm_ids=self._disposed_raw_ids(), limit=2),
            max_rows=2, request_id="patrol-pole",
        )
        if len(rows) != 1 or rows[0].get("lamp_post_code") != code:
            raise SmartLightNotFoundError("未能唯一定位灯杆，请核对完整杆号。")
        raw = rows[0]
        post = str(raw["lamp_post_id"])
        end = self._now().astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
        start = end - timedelta(hours=hours)
        pole = _convert_pole_row(raw, fallback_road="", is_daytime=bool(raw.get("is_daytime_cut")), now_dt=end)
        pole.update(cabinet_code=raw.get("control_cabinet_code"), cabinet_name=raw.get("control_cabinet_name"),
                    rtu_code=raw.get("rtu_code"))

        async def alarm_snapshot() -> dict[str, Any]:
            return self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot("patrol-alarms")

        snapshot, live, _ = await asyncio.gather(
            alarm_snapshot(),
            self._sql.query(build_pole_live_alarms_sql(post), request_id="patrol-live"),
            self._locate_poles([pole]),
        )
        disposed_map = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
        disposed_raw = extract_disposed_raw_alarm_ids(disposed_map)
        alarms = list(snapshot["patrol_alarms"].get(code, []))
        for item in live:
            aid = str(item["alarm_id"])
            if aid in disposed_raw or f"REC-{aid}" in disposed_map or f"PLAN-{aid}" in disposed_map:
                continue
            alarms.append({**item, "origin_tbl": "live", "live_alarm_state": item["alarm_state"]})
        arms = _parse_arms(raw.get("arms"))
        alarms = merge_patrol_alarms(arms, alarms)
        samples, history, param_rows = await asyncio.gather(
            self._sql.query_one(build_pole_patrol_sql(post, patrol_windows(start, end, alarms)), request_id="patrol-history"),
            self._sql.query(build_past_undercurrent_sql(post, start, end), request_id="patrol-past"),
            self._sql.query(ALARM_PARAMS_SQL, request_id="patrol-alarm-params"),
        )
        alarms.extend({**item, "historical": True, "non_current": False} for item in history)
        return assemble_patrol(
            pole, arms, alarms, _parse_json_list(samples.get("samples")),
            start, end, alarm_params=param_rows, undercurrent_params=snapshot.get("undercurrent_params"),
        )

    @staticmethod
    def _month_slices(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        """Split [start, end] into reverse-chronological single-month slices for PG partition pruning."""
        slices: list[tuple[datetime, datetime]] = []
        cursor_end = end
        while cursor_end >= start:
            month_start = cursor_end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            slice_start = max(start, month_start)
            slices.append((slice_start, cursor_end))
            if slice_start <= start:
                break
            cursor_end = month_start - timedelta(seconds=1)
        return slices

    async def get_canvas_pole_last_lit(self, *, pole_code: str, lookback_days: int = 30) -> dict[str, Any]:
        """Look up each arm's most recent energized-with-current (lit) record directly in sl.l_his_coplog."""
        code = pole_code.strip()
        if not code or lookback_days not in (30, 90):
            raise SmartLightError("请核对灯杆号和历史巡测回溯天数。")
        now_mono = time.monotonic()
        cached = self._pole_last_lit_cache.get((code, lookback_days))
        if cached and now_mono - cached[0] < 1800:
            return cached[1]

        meta_rows = await self._sql.query(build_pole_arms_meta_sql(code), max_rows=20, request_id="pole-last-lit-meta")
        if not meta_rows:
            raise SmartLightNotFoundError("未能唯一定位灯杆，请核对完整杆号。")

        arms_meta = [r for r in meta_rows if r.get("alone_lamp_id")]
        end = self._now().astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
        start = end - timedelta(days=lookback_days)
        if not arms_meta:
            result = {
                "pole_code": code,
                "lookback_days": lookback_days,
                "scanned_days": lookback_days,
                "partial": False,
                "arms": [],
            }
            self._pole_last_lit_cache[(code, lookback_days)] = (now_mono, result)
            return result

        # Track per-arm discoveries across reverse-chronological single-month slices.
        by_id: dict[str, dict[str, Any]] = {
            str(r["alone_lamp_id"]): {
                "alone_lamp_id": str(r["alone_lamp_id"]),
                "effect": str(r.get("lamp_effect_name") or "未分类"),
                "last_lit_at": "",
                "last_energized_at": "",
                "max_voltage_v": None,
                "max_current_a": None,
                "sample_count": 0,
                "valid_sample_count": 0,
                "legacy_elecparam": (
                    {
                        "at": str(r["legacy_elecparam_at"])[:19],
                        "voltage_v": reading(r.get("legacy_elecparam_v")),
                        "current_a": reading(r.get("legacy_elecparam_a")),
                        "power_factor": reading(r.get("legacy_elecparam_pf")),
                    }
                    if r.get("legacy_elecparam_at")
                    else None
                ),
            }
            for r in arms_meta
        }

        remaining = set(by_id.keys())
        partial = False
        scanned_start = end
        budget_s = 22.0 if lookback_days == 90 else 15.0
        t_begin = time.monotonic()

        for slice_start, slice_end in self._month_slices(start, end):
            if not remaining:
                break
            if time.monotonic() - t_begin > budget_s:
                partial = True
                break
            ordered_ids = sorted(remaining)
            req_id = f"pole-last-lit-{slice_start:%Y%m}"
            try:
                rows = await self._sql.query(
                    build_pole_last_lit_window_sql(ordered_ids, slice_start, slice_end),
                    max_rows=len(ordered_ids) + 4,
                    request_id=req_id,
                )
            except SmartLightUnavailableError:
                if time.monotonic() - t_begin > budget_s:
                    partial = True
                    break
                # Cold monthly partitions may time out once while paging tuples into PG cache;
                # retry in <=2-arm chunks before degrading to partial.
                try:
                    rows = []
                    for i in range(0, len(ordered_ids), 2):
                        chunk = ordered_ids[i : i + 2]
                        rows.extend(
                            await self._sql.query(
                                build_pole_last_lit_window_sql(chunk, slice_start, slice_end),
                                max_rows=len(chunk) + 4,
                                request_id=req_id,
                            )
                        )
                except SmartLightUnavailableError:
                    partial = True
                    break
            scanned_start = slice_start
            for row in rows:
                aid = str(row.get("alone_lamp_id") or "")
                slot = by_id.get(aid)
                if not slot:
                    continue
                slot["sample_count"] += _to_int(row.get("sample_count"))
                slot["valid_sample_count"] += _to_int(row.get("valid_sample_count"))
                v_max = reading(row.get("max_voltage_v"))
                a_max = reading(row.get("max_current_a"))
                if v_max is not None and (slot["max_voltage_v"] is None or v_max > slot["max_voltage_v"]):
                    slot["max_voltage_v"] = round(v_max, 1)
                if a_max is not None and (slot["max_current_a"] is None or a_max > slot["max_current_a"]):
                    slot["max_current_a"] = round(a_max, 2)
                if not slot["last_energized_at"] and row.get("last_energized_at"):
                    slot["last_energized_at"] = str(row["last_energized_at"])[:19]
                if not slot["last_lit_at"] and row.get("last_lit_at"):
                    slot["last_lit_at"] = str(row["last_lit_at"])
                    remaining.discard(aid)

        # Fetch exact electrical readings for arms where a real lit timestamp was found.
        lit_pairs = [(aid, slot["last_lit_at"]) for aid, slot in by_id.items() if slot["last_lit_at"]]
        details: dict[str, dict[str, Any]] = {}
        if lit_pairs:
            try:
                detail_rows = await self._sql.query(
                    build_pole_last_lit_detail_sql(lit_pairs),
                    max_rows=len(lit_pairs) + 4,
                    request_id="pole-last-lit-detail",
                )
                details = {str(r["alone_lamp_id"]): r for r in detail_rows if r.get("alone_lamp_id")}
            except SmartLightUnavailableError:
                details = {}

        scanned_days = lookback_days if not partial else max(1, (end - scanned_start).days)
        arms_out: list[dict[str, Any]] = []
        for r in arms_meta:
            aid = str(r["alone_lamp_id"])
            slot = by_id[aid]
            det = details.get(aid) or {}
            lit_ts = str(slot["last_lit_at"])[:19] if slot["last_lit_at"] else ""
            if lit_ts:
                status = "lit"
            elif slot["last_energized_at"]:
                status = "energized_no_load"
            else:
                status = "no_valid_reading"
            arms_out.append(
                {
                    "alone_lamp_id": aid,
                    "effect": slot["effect"],
                    "status": status,
                    "last_lit_at": lit_ts,
                    "last_lit_v": round(reading(det.get("voltage_v")), 1) if reading(det.get("voltage_v")) is not None else None,
                    "last_lit_a": round(reading(det.get("current_a")), 2) if reading(det.get("current_a")) is not None else None,
                    "last_lit_w": round(reading(det.get("active_w")), 1) if reading(det.get("active_w")) is not None else None,
                    "last_lit_pf": round(reading(det.get("power_factor")), 2) if reading(det.get("power_factor")) is not None else None,
                    "last_lit_dimming": det.get("dimming"),
                    "last_energized_at": slot["last_energized_at"],
                    "max_voltage_v": slot["max_voltage_v"],
                    "max_current_a": slot["max_current_a"],
                    "sample_count": slot["sample_count"],
                    "valid_sample_count": slot["valid_sample_count"],
                    "legacy_elecparam": slot["legacy_elecparam"],
                }
            )

        result = {
            "pole_code": code,
            "lookback_days": lookback_days,
            "scanned_days": scanned_days,
            "partial": partial,
            "arms": arms_out,
        }
        if not partial:
            self._pole_last_lit_cache[(code, lookback_days)] = (now_mono, result)
        return result

    async def get_canvas_trends(self, *, cabinet_code: str | None = None) -> dict[str, Any]:
        days = await self._sql.query(build_trend_days_sql(cabinet_code), max_rows=14, request_id="canvas-trend-days")
        if not cabinet_code:
            return city_trends(days)
        if not days or days[0]["cabinet_count"] != 1:
            raise SmartLightNotFoundError("未能唯一定位配电箱，请核对编号。")
        end = datetime.fromisoformat(days[0]["end_hour"])
        patrol = await self._sql.query(
            build_hourly_current_sql(str(days[0]["rtu_id"]), end), max_rows=48, request_id="canvas-trend-hours",
        )
        return cabinet_history(days, patrol, end)

    async def _health_inputs(
        self, disposed_raw: set[str], selected: str | None = None, *, source: str = "audit",
    ) -> tuple[
        list[dict[str, Any]], list[dict[str, Any]], dict[str, tuple[list[dict[str, Any]], int] | None], dict[str, int],
    ]:
        energy = self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=200, request_id=f"canvas-{source}-q52")
        if source == "handover":
            # Only the power deviation sample and meter exceptions appear in the five sheets.
            readings, page = await asyncio.gather(
                energy, self._diag.get_paged(DIAGNOSIS_NODE_BY_KEY["power_deviation"].path, page_size=3),
            )
            return readings, [], {"power_deviation": page}, {}
        readings, cabinets, pages, positions, gaps = await asyncio.gather(
            energy,
            self._sql.query(build_q2_1_cabinets_sql(disposed_raw), max_rows=150, request_id=f"canvas-{source}-cabs"),
            self._diag.get_live_node_pages(audit=True, selected=selected),
            self.get_canvas_coords_preview(),
            self._rating_gaps(),
        )
        pages["rating_isp"] = (gaps[0], len(gaps[0]))
        native = {"rating_isp": gaps[1], "pole_coords": positions["summary"]["original"],
                  "cabinet_alarm": sum(c.get("online_state") != "disabled" and bool(_to_int(c.get("active_rtu_alarms")))
                                       for c in cabinets)}
        if source != "brief" and (self._ledger.alarm_calibrations() or any(self._ledger.circuit_records())):
            self._filter_governed_alarms(cabinets, self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot())
        # The upstream check misses zero and out-of-range GCJ pairs. Use the same catalogue as the map.
        pending = [{"灯杆编号": p["pole_code"], "所属道路": p["road"], "配电箱编号": p["cabinet_code"],
                    "补录建议": p["basis"]} for p in positions["items"] if not p["current_source"]]
        pages["pole_coords"] = (pending, len(pending))
        return readings, cabinets, pages, native

    def _filter_governed_alarms(self, cabinets: list[dict[str, Any]], snap: dict[str, Any]) -> None:
        configs = self._ledger.alarm_calibration_configs()
        calibrated = set(configs)
        if snap.get("plan_records"):
            resolved = {(r["rtu_code"], r["event_id"].removeprefix("PLAN-")) for r in snap["plan_records"]
                        if not r["periodic"] and not r["has_pole"] and r["rule_key"] != "orphan_ledger"
                        and is_plan_record_resolved(r, calibrated, configs)}
            for c in cabinets:
                events = _parse_json_list(c.get("current_events"))
                if events and len(events) == _to_int(c.get("active_rtu_alarms")):
                    left = [e for e in events if (c["rtu_code"], str(e["id"])) not in resolved]
                    c["active_rtu_alarms"] = len(left)
                    c["rtu_alarm_names"] = "、".join(sorted({str(e["name"] or "待核") for e in left}))

    async def _audit_plan_checks(self) -> dict[str, Any] | None:
        try:
            return (await self.get_canvas_plans_overview())["plan_checks"]
        except SmartLightError:
            return None  # A missing solar calendar must not prevent viewing the meter checks.

    async def _enrich_subhealth_roads(
        self,
        detail_rows: list[dict[str, Any]],
        roads: dict[str, str] | None = None,
    ) -> None:
        road_map: dict[str, str] = dict(roads) if roads else {}
        pole_codes = sorted({
            str(r["灯杆编号"]) for r in detail_rows
            if r.get("灯杆编号") and not (r.get("道路名称") or r.get("街道名称") or r.get("所属道路"))
            and str(r["灯杆编号"]) not in road_map
        })
        for offset in range(0, len(pole_codes), 450):
            chunk = pole_codes[offset:offset + 450]
            values = ", ".join(sql_quote(code) for code in chunk)
            try:
                locations = await self._sql.query(
                    "SELECT lp.lamp_post_code AS pole, MIN(s.street_name) AS road "
                    "FROM sl.l_lamppost lp JOIN sl.b_street s ON s.street_id=lp.street_id "
                    f"WHERE lp.lamp_post_code IN ({values}) GROUP BY 1 HAVING COUNT(DISTINCT lp.street_id)=1",
                    max_rows=len(chunk) + 4,
                    request_id="audit-pole-roads",
                )
            except SmartLightError:
                break
            road_map.update({str(r["pole"]): str(r["road"]) for r in locations if r.get("pole") and r.get("road")})

        cab_codes = sorted({
            str(r.get("RTU编号") or r.get("控制箱编码") or "")
            for r in detail_rows
            if (r.get("RTU编号") or r.get("控制箱编码"))
            and not (r.get("道路名称") or r.get("街道名称") or r.get("所属道路"))
            and str(r.get("RTU编号") or r.get("控制箱编码") or "") not in road_map
        } - {""})
        if cab_codes:
            values = ", ".join(sql_quote(code) for code in cab_codes[:450])
            try:
                cab_locs = await self._sql.query(
                    "SELECT r.rtu_code, c.control_cabinet_code, COALESCE(s.street_name, '') AS road "
                    "FROM sl.r_rtu r JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id "
                    "LEFT JOIN sl.b_street s ON s.street_id = c.street_id "
                    f"WHERE r.rtu_code IN ({values}) OR c.control_cabinet_code IN ({values})",
                    max_rows=min(500, len(cab_codes) * 2 + 4),
                    request_id="audit-cabinet-roads",
                )
                for r in cab_locs:
                    rd = str(r.get("road") or "")
                    if rd:
                        if r.get("rtu_code"):
                            road_map.setdefault(str(r["rtu_code"]), rd)
                        if r.get("control_cabinet_code"):
                            road_map.setdefault(str(r["control_cabinet_code"]), rd)
            except SmartLightError:
                pass

        for row in detail_rows:
            code = str(row.get("灯杆编号") or row.get("RTU编号") or row.get("控制箱编码") or "")
            if code in road_map and not (row.get("道路名称") or row.get("街道名称") or row.get("所属道路")):
                row["所属道路"] = road_map[code]

    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]:
        """Tab 5: ``smartlight.canvas.audit`` (all 96 roads, all 131 energy rows, live `:5100` paged totals)."""
        active_node = (health_node or "").strip() or None
        selected_spec: DiagnosisNodeSpec | None = DIAGNOSIS_NODE_BY_KEY.get(active_node) if active_node else None

        rate_rows, (energy_rows, cab_rows, live_pages, native), city = await asyncio.gather(
            self._sql.query(Q5_1_MULTI_DAY_RATES, max_rows=150, request_id="canvas-audit-q51"),
            self._health_inputs(self._disposed_raw_ids(), active_node),
            self._audit_plan_checks(),
        )

        rate_ranking: list[dict[str, Any]] = []
        for r in rate_rows:
            open_pct = round(_to_float(r["latest_open_pct"]), 2) if r.get("latest_open_pct") is not None else None
            online_pct = round(_to_float(r["latest_online_pct"]), 2) if r.get("latest_online_pct") is not None else None
            unlit = _to_int(r["abnormal_close_count"]) if r.get("abnormal_close_count") is not None else None
            if (open_pct is not None and open_pct < 80.0) or (unlit is not None and unlit >= 20):
                st = "critical"
            elif (open_pct is not None and open_pct < 95.0) or (unlit is not None and unlit > 0):
                st = "warn"
            else:
                st = "ok"
            rate_ranking.append(
                {
                    "road": str(r.get("street_name") or ""),
                    "poles": _to_int(r.get("pole_count"), _to_int(r.get("lamp_count"))),
                    "lamp_count": _to_int(r["lamp_count"]) if r.get("lamp_count") is not None else None,
                    "report_date": str(r.get("report_date") or ""),
                    "open_rate_pct": open_pct,
                    "online_rate_pct": online_pct,
                    "unlit_count": unlit,
                    "status": st,
                }
            )

        energy_anomalies = [_format_energy_anomaly_row(r) for r in energy_rows]
        health_cards, roads = _health_checks(energy_anomalies, cab_rows, live_pages, native)

        health_detail: dict[str, Any] | None = None
        if selected_spec is not None:
            page = live_pages.get(selected_spec.node)
            detail_rows, detail_total = page if page is not None else ([], 0)
            if selected_spec.node in METER_CHECKS:
                detail_rows = detail_rows[:50]
            await self._enrich_subhealth_roads(detail_rows, roads)
            health_detail = {
                "node": selected_spec.node, "title": selected_spec.title,
                "columns": _detail_columns(detail_rows) if detail_rows else ["项目", "说明"],
                "rows": detail_rows, "total_count": detail_total,
            }

        return {
            "chart_mode": chart_mode,
            "rate_ranking": rate_ranking,
            "energy_anomalies": energy_anomalies,
            "health_cards": health_cards,
            "plan_checks": city,
            "health_summary": health_summary(health_cards),
            "health_detail": health_detail,
        }

    async def export_canvas_xlsx(
        self,
        *,
        kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit", "shift_handover", "config_governance", "noise_fix_sheet"] = "repair_sheet",
        node: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        if kind == "config_governance":
            return await self.export_governance()
        today_str = self._now().astimezone(timezone(timedelta(hours=8))).date().isoformat()

        if kind in {"repair_sheet", "shift_handover", "noise_fix_sheet"}:
            handover = await self._briefing_snapshot(handover=True) if kind == "shift_handover" else None
            if snapshot_id and kind in {"repair_sheet", "noise_fix_sheet"}:
                pinned = self._dispatch_sheets.get(snapshot_id)
                disposed = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
                if not pinned or time.monotonic() - pinned[0] > 300 or pinned[1] != set(disposed):
                    raise SmartLightConflictError("告警清单已过期或处置状态已变，请刷新后再导出。")
                snapshot = pinned[2]
            else:
                snapshot = handover[1] if handover else (self._recent_alarm_snapshot() or await self._load_full_alarms_snapshot())
            if kind == "noise_fix_sheet":
                configs = self._ledger.alarm_calibration_configs()
                return encode_xlsx_export_payload(
                    filename=f"照明原系统参数修改清单_{today_str}.xlsx", sheet_title="原系统参数修改清单",
                    columns=["修改项目", "道路", "配电箱终端号", "灯杆号", "设备及灯臂", "告警类型", "告警状态",
                             "原设置或台账", "推荐修改内容", "实测依据"],
                    rows=noise_fix_rows(
                        snapshot["plan_records"], node, configs.get("under05"),
                        snapshot.get("undercurrent_params"), configs,
                    ),
                )
            clusters = cast(list[dict[str, Any]], snapshot["all_clusters"])
            details = snapshot["repair_details"]
            export_items = [
                c
                for c in clusters
                if c.get("kind") in {"cabinet", "lamp"} and not c.get("recovered") and not c.get("disposed")
            ]
            if len(export_items) != snapshot["funnel"]["actionable_events"]:
                raise SmartLightError("派修单与待办数量不符，请刷新后重试。")
            columns = [
                "待办序号",
                "故障层级",
                "严重级别",
                "所属道路",
                "配电箱终端号",
                "故障标题",
                "关联告警条数",
                "关联灯杆",
                "GCJ-02经度",
                "GCJ-02纬度",
                "备件建议",
                "研判依据与核查建议",
                "处置状态",
            ]
            sev_cn = {"critical": "紧急", "high": "高", "medium": "中", "recovered": "已退出实时"}
            kind_cn = {"cabinet": "配电箱告警", "lamp": "独立单灯告警"}
            rows: list[dict[str, Any]] = []
            for idx, c in enumerate(export_items, start=1):
                detail = details.get(c["event_id"], {})
                lng, lat = detail.get("coord", (0, 0))
                rows.append({
                    "待办序号": idx,
                    "故障层级": kind_cn.get(str(c.get("kind")), "照明告警"),
                    "严重级别": sev_cn.get(str(c.get("severity")), "中"),
                    "所属道路": c.get("road") or "道路待核",
                    "配电箱终端号": c.get("rtu_code") or "箱号待核",
                    "故障标题": c.get("title") or "",
                    "关联告警条数": _to_int(c.get("raw_count"), 1),
                    "关联灯杆": "、".join(detail.get("poles", [])) or (
                        "未匹配台账" if c["kind"] == "lamp" else "未关联"
                    ),
                    "GCJ-02经度": f"{lng:.6f}" if lng else "",
                    "GCJ-02纬度": f"{lat:.6f}" if lat else "",
                    "备件建议": (
                        "核对接触器、空开、互感器规格" if c["kind"] == "cabinet"
                        else "核查通信卡、模块与供电" if c.get("nature") == "communication"
                        else "核对驱动、光源、控制器型号"
                    ),
                    "研判依据与核查建议": c.get("evidence") or "",
                    "处置状态": "待处置",
                })
            if handover:
                briefing, _, energy = handover
                return export_shift_handover(
                    day=briefing["clock"]["date"], briefing=briefing, repair_columns=columns, repairs=rows,
                    readings=[_format_energy_anomaly_row(r) for r in energy], ledger=self._ledger,
                )
            moved = [[r["cabinet"], r["road"], r["pole"], r["effect"], r["name"], r["since"], r["hours"]]
                     for r in snapshot.get("offline_ledger", []) if r["moved"]]
            if moved:
                return encode_workbook(f"照明现场抢修单_{today_str}.xlsx", [
                    ("照明现场抢修单", columns, rows),
                    ("长期离线单独跟进", ["箱号", "道路", "杆号", "灯臂", "告警", "首次告警", "告警时长(小时)"], moved),
                ])
            return encode_xlsx_export_payload(
                filename=f"照明现场抢修单_{today_str}.xlsx",
                sheet_title="照明现场抢修单",
                columns=columns,
                rows=rows,
            )

        if kind == "subhealth_sheet":
            target_node = (node or "power_deviation").strip() or "power_deviation"
            spec = DIAGNOSIS_NODE_BY_KEY.get(target_node)

            if spec is not None and (not spec.path or spec.node in METER_CHECKS or spec.node in {"pole_coords", "rating_isp"}):
                energy, cabinets, pages, native = await self._health_inputs(self._disposed_raw_ids(), target_node)
                _, roads = _health_checks([_format_energy_anomaly_row(r) for r in energy], cabinets, pages, native)
                page = pages.get(spec.node)
                if page is None or len(page[0]) != page[1]:
                    raise SmartLightError("检查数据不完整，请稍后重试。")
                d_rows = page[0]
                if not d_rows:
                    raise SmartLightError("当前检查项没有可导出的异常记录。")
                for row in d_rows:
                    if not row.get("所属道路"):
                        row["所属道路"] = roads.get(str(row.get("RTU编号")), "")
                return encode_xlsx_export_payload(
                    filename=f"照明设备隐患整改清单_{today_str}.xlsx", sheet_title=spec.title,
                    columns=_detail_columns(d_rows), rows=d_rows,
                )
            if spec is not None:
                all_paged = await self._diag.get_all_paged(spec.path, page_size=5000)
                if all_paged is None or len(all_paged[0]) != all_paged[1]:
                    raise SmartLightError("检查数据不完整，已停止导出，请稍后重试。")
                if not all_paged[0]:
                    raise SmartLightError("当前检查项没有可导出的异常记录。")
                d_rows = all_paged[0]
                if len({json.dumps(row, sort_keys=True) for row in d_rows}) != len(d_rows):
                    raise SmartLightError("明细重复，请刷新后重试。")
                await self._enrich_subhealth_roads(d_rows)
                cols = _detail_columns(d_rows)
                return encode_xlsx_export_payload(
                    filename=f"照明设备隐患整改清单_{today_str}.xlsx",
                    sheet_title=spec.title,
                    columns=cols,
                    rows=d_rows,
                )
            raise SmartLightError("找不到该检查项，无法导出排查明细。")

        # kind == "energy_audit" -> ALL 131 cabinets lossless!
        raw_energy = await self._sql.query(
            Q5_2_DEDUP_ENERGY_ANOMALIES,
            max_rows=200,
            request_id="export-energy-all",
        )
        e_rows = [_format_energy_anomaly_row(r) for r in raw_energy]
        columns = ["终端编号", "控制箱名称", "所属道路", "抄表日期", "前7日日均电量(kWh)", "最新日电量(kWh)", "波动幅度(%)", "核查结果"]
        rows = [
            {
                "终端编号": r["rtu_code"],
                "控制箱名称": r["name"],
                "所属道路": r["road"],
                "抄表日期": r["target_date"],
                "前7日日均电量(kWh)": r["prev_avg_kwh"] if r["prior_days"] else "",
                "最新日电量(kWh)": "" if not r["has_reading"] else r["latest_kwh"],
                "波动幅度(%)": "" if not r["comparable"] else r["delta_pct"],
                "核查结果": r["status_label"],
            }
            for r in e_rows
        ]
        return encode_xlsx_export_payload(
            filename=f"照明用电排查表_{today_str}.xlsx",
            sheet_title="配电箱日用电异常排查",
            columns=columns,
            rows=rows,
        )


def _format_plan_step_time(pr: dict[str, Any], *, sunrise: str, sunset: str) -> str:
    """Format fixed HH:MM or astronomical sunrise/sunset offset time on ``l_onoff_time``."""
    raw_t = str(pr.get("start_time") or "").strip()
    ttype = _to_int(pr.get("strat_time_type"), 0)
    adj = _to_int(pr.get("start_adjust_min"), 0)
    if ttype == 0 and raw_t:
        return _fmt_hhmm(raw_t, raw_t)
    if ttype in (1, 2):
        base = sunset if ttype == 1 else sunrise
        base_min = _hhmm_to_minutes(base, 17 * 60 + 53 if ttype == 1 else 7 * 60 + 15) + adj
        norm_min = base_min % (24 * 60)
        return f"{norm_min // 60:02d}:{norm_min % 60:02d}"
    return raw_t


def _detail_columns(rows: list[dict[str, Any]]) -> list[str]:
    cols = list(dict.fromkeys(k for row in rows for k, value in row.items() if value not in (None, "")))
    if (
        len(cols) > 1
        and "所属道路" in cols
        and cols[0] in {"灯杆编号", "RTU编号", "终端编号", "控制箱编码"}
        and cols[1] != "所属道路"
    ):
        cols.remove("所属道路")
        cols.insert(1, "所属道路")
    return cols


def _health_checks(
    energy_anomalies: list[dict[str, Any]],
    cab_rows: list[dict[str, Any]],
    live_pages: dict[str, tuple[list[dict[str, Any]], int] | None],
    native: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Add local readings to the diagnosis pages and build the same checks for both views."""
    local_rows: dict[str, list[dict[str, Any]]] = {
        "rtu_energy": [], "missing_upload": [], "cabinet_alarm": [], "cabinet_offline": [],
    }
    for x in energy_anomalies:
        if x["flag"] == "normal":
            continue
        missing = x["flag"] == "missing_upload"
        local_rows["missing_upload" if missing else "rtu_energy"].append({
            "RTU编号": x["rtu_code"], "控制箱名称": x["name"], "所属道路": x["road"],
            "抄表日期": x["target_date"], "前7日均电量(kWh)": x["prev_avg_kwh"],
            "最新日电量(kWh)": "待补抄" if missing else x["latest_kwh"],
            "变化率(%)": "无法比较" if missing else x["delta_pct"], "状态说明": x["status_label"],
        })
    roads: dict[str, str] = {}
    for c in cab_rows:
        road = str(c.get("street_name") or "")
        for key in ("rtu_code", "control_cabinet_code"):
            if c.get(key):
                roads[str(c[key])] = road
        if c.get("online_state") == "disabled":
            continue
        item = {"RTU编号": c.get("rtu_code"), "所属道路": road, "控制箱名称": c.get("control_cabinet_name")}
        if c.get("online_state") == "offline":
            local_rows["cabinet_offline"].append({**item, "末次巡测": c.get("last_patrol_time")})
        if _to_int(c.get("active_rtu_alarms")):
            local_rows["cabinet_alarm"].append({**item, "告警条数": c["active_rtu_alarms"],
                                                "告警类型": c.get("rtu_alarm_names")})

    if cab_rows:
        active = {str(c["rtu_code"]) for c in cab_rows if c.get("rtu_code") and c.get("online_state") != "disabled"}
        for node in METER_CHECKS:
            page = live_pages.get(node)
            if page is None or len(page[0]) != page[1]:
                live_pages[node] = None
                continue
            filtered = [row for row in page[0] if str(row.get("RTU编号")) in active]
            for row in filtered:
                if node in {"no_energy", "branch_missing"}:
                    row["存在问题"] = DIAGNOSIS_NODE_BY_KEY[node].title
            live_pages[node] = (filtered, len(filtered))

    for key, rows in local_rows.items():
        has_source = energy_anomalies if key in {"rtu_energy", "missing_upload"} else cab_rows
        live_pages[key] = (rows, len(rows)) if has_source else None

    health_cards: list[dict[str, Any]] = []
    for spec in FAST_DIAGNOSIS_NODES:
        page = live_pages.get(spec.node)
        summary = ""
        if spec.node == "power_deviation" and page and page[0]:
            p0 = page[0][0]
            summary = f"{p0.get('灯杆编号')}额定{p0.get('额定功率(W)')}W，实测{p0.get('实测功率(W)')}W"
        health_cards.append({
            "node": spec.node, "title": spec.title, "count": page[1] if page else 0,
            "available": page is not None, "category": spec.category, "advice": spec.advice,
            "severity": spec.severity, "summary": summary or spec.advice,
        })

    domains = {"pole_coords": "coords", "rating_isp": "circuits", "cabinet_alarm": "alarms"}
    for card in health_cards:
        key = card["node"]
        if key == "power_deviation" and card["available"]:
            card["governance_domain"] = "power"
        if key in domains and card["available"]:
            original = (native or {}).get(key, card["count"])
            pending = card["count"]
            done = max(0, original - pending)
            card.update(governance_domain=domains[key], original_count=original, configured=done)
            card["summary"] = (f"原系统缺位置 {original} 杆，本页已补填 {done} 杆，剩余 {pending} 杆待标位置"
                               if key == "pole_coords" else f"原系统有 {original} 项，工作台已配置 {done} 项，当前 {pending} 项")
    return health_cards, roads


def _format_energy_anomaly_row(r: dict[str, Any]) -> dict[str, Any]:
    anom = str(r.get("energy_anomaly_type") or "NORMAL")
    has_reading = bool(r.get("has_target_reading", anom != "MISSING_METER_UPLOAD"))
    if anom == "MISSING_METER_UPLOAD":
        flag = "missing_upload"
        label = "未抄表，需补抄"
    elif anom == "DROP_GT_50PCT":
        flag = "drop"
        label = "电量骤降（≥50%）"
    elif anom == "SPIKE_GT_50PCT":
        flag = "spike"
        label = "电量激增（≥50%）"
    else:
        flag = "normal"
        label = {
            "ZERO_METER_READING": "回传零电量", "DISABLED": "停用，不参与核查",
            "INVALID_METER_READING": "电表读数异常，需现场核实", "INSUFFICIENT_HISTORY": "历史数据不足",
            "LOW_BASELINE": "历史基数偏低",
        }.get(anom, "正常")
    return {
        "rtu_code": str(r.get("rtu_code") or r.get("control_cabinet_code") or ""),
        "name": str(r.get("control_cabinet_name") or r.get("rtu_name") or ""),
        "road": str(r.get("street_name") or ""),
        "target_date": str(r.get("target_date") or ""),
        "comparable": has_reading and anom in {"NORMAL", "DROP_GT_50PCT", "SPIKE_GT_50PCT"}
                      and r.get("delta_pct") is not None,
        "prior_days": _to_int(r.get("prior_days"), 7),
        "nonzero_prior_days": _to_int(r.get("nonzero_prior_days"), 7),
        "has_reading": has_reading,
        "has_target_reading": has_reading,
        "prev_avg_kwh": round(_to_float(r.get("prior_7d_avg_kwh")), 2),
        "latest_kwh": 0.0 if not has_reading else round(_to_float(r.get("yesterday_kwh")), 2),
        "delta_pct": 0.0 if not has_reading else round(_to_float(r.get("delta_pct")), 1),
        "flag": flag,
        "anomaly_type": anom,
        "status_code": anom,
        "status_label": label,
    }

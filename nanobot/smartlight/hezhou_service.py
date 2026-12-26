"""Live Hezhou PostgreSQL + `:5100` Diagnosis + SQLite Ops Ledger SmartLightService."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

import httpx
from pydantic import JsonValue

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.client import SmartWebClient
from nanobot.smartlight.diagnosis_client import (
    DIAGNOSIS_NODE_BY_KEY,
    FAST_DIAGNOSIS_NODES,
    DiagnosisNodeSpec,
    HezhouDiagnosisClient,
)
from nanobot.smartlight.errors import (
    SmartLightConfigError,
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
)
from nanobot.smartlight.hezhou_sql import (
    Q1_1_COCKPIT_SUMMARY,
    Q1_2_STREET_RATES,
    Q2_1_ALL_CABINETS,
    Q4_1_ALARM_FUNNEL,
    Q4_2_CABINET_CLUSTERS,
    Q5_1_MULTI_DAY_RATES,
    Q5_2_DEDUP_ENERGY_ANOMALIES,
    SQL_MAX_ROWS_CEILING,
    HezhouSqlClient,
    build_alarm_summary_sql,
    build_daily_energy_sql,
    build_energy_period_sql,
    build_q1_1_cockpit_summary_sql,
    build_q2_1_cabinets_sql,
    build_q2_2_poles_sql,
    build_q2_3_causal_topology_sql,
    build_q3_1_target_effects_sql,
    build_q3_2_relays_blast_sql,
    build_q3_3_street_plans_sql,
    build_q4_3_isolated_and_recovered_sql,
    build_q_streets_catalog_sql,
    build_raw_alarms_sql,
    build_resolve_lamps_sql,
    build_resolve_rtu_relays_sql,
)
from nanobot.smartlight.models import MAX_RECORDS, SmartLightReadResult, make_record
from nanobot.smartlight.operations import (
    OperationKind,
    OperationProposal,
    OperationResult,
    OperationTarget,
    SourceMode,
    clip,
    compute_revision,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger, extract_disposed_raw_alarm_ids
from nanobot.smartlight.xlsx_export import encode_xlsx_export_payload

_TARIFF_CNY_PER_KWH = 0.78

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
    return round(max(1.0, min(12.0, span_min / 60.0)), 2)


def _valid_hezhou_coord(lng: float, lat: float) -> bool:
    return 110.4 <= lng <= 112.6 and 23.4 <= lat <= 25.6


def _resolve_coord(row: dict[str, Any]) -> tuple[float, float]:
    """Pick clean GCJ-02 coordinates in Hezhou bounds; return (0.0, 0.0) when unmapped in DB."""
    for lk, ak in (("gcj_lng", "gcj_lat"), ("wgs84_lng", "wgs84_lat"), ("bd09_lng", "bd09_lat")):
        lng = _to_float(row.get(lk), 0.0)
        lat = _to_float(row.get(ak), 0.0)
        if _valid_hezhou_coord(lng, lat):
            return round(lng, 6), round(lat, 6)
    return 0.0, 0.0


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


def _parse_arms(raw_arms: Any) -> list[dict[str, Any]]:
    return _parse_json_list(raw_arms)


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
    is_daytime_cut: bool = False,
    fresh_tonight: bool = False,
    in_patrol_window: bool = False,
    partial_arm_dark: bool = False,
) -> tuple[PoleStatus, bool, bool, str, NightPoleStatus]:
    """Canonical 5-state orthogonal pole classifier matching ``build_pole_classified_cte_sql`` 1:1.

    Returns ``(status, is_lit, is_fault, sub_status, last_night_status)``.
    """
    if lit_arms > 0 and (upstream_energized or fresh_tonight):
        if active_hw_alarms > 0:
            last_night: NightPoleStatus = "lit_alarm"
            base_sub = "hw_alarm"
        elif partial_arm_dark:
            last_night = "lit_alarm"
            base_sub = "partial_arm_dark"
        else:
            last_night = "lit"
            base_sub = "normal"
    elif not upstream_energized:
        last_night = "unlit"
        base_sub = "upstream_deenergized"
    elif has_dark_alarm:
        last_night = "unlit"
        base_sub = "dark_alarm"
    elif has_coplog and lit_arms == 0:
        if in_patrol_window and active_hw_alarms == 0:
            last_night = "unmonitored"
            base_sub = "patrol_pending"
        else:
            last_night = "unlit"
            base_sub = "coplog_off"
    elif not has_coplog and active_hw_alarms > 0:
        last_night = "unlit"
        base_sub = "no_coplog_alarm"
    else:
        last_night = "unmonitored"
        base_sub = "no_controller"

    if is_daytime_cut:
        if has_daytime_fault:
            status: PoleStatus = "lit_alarm" if lit_arms > 0 else "unlit"
            sub_status = base_sub
        elif last_night in ("unlit", "lit_alarm"):
            status = last_night
            sub_status = base_sub
        else:
            status = "daytime_off"
            sub_status = f"daytime_{last_night}"
        is_lit = bool((live_online_arms > 0 and lit_arms > 0) or (has_daytime_fault and lit_arms > 0))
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
) -> dict[str, Any]:
    lng, lat = _resolve_coord(p)
    raw_arms = _parse_arms(p.get("arms"))
    arm_count = max(_to_int(p.get("arm_count")), len(raw_arms))
    last_lit = _to_int(p.get("last_lit_arms"))
    if last_lit == 0 and raw_arms:
        last_lit = sum(1 for a in raw_arms if _to_int(a.get("is_switch_on")) > 0)
    live_online = _to_int(p.get("live_online_arms"))
    if live_online == 0 and raw_arms:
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
            or str(p.get("last_telemetry_time") or "").strip()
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

    if now_dt is not None and not is_daytime and "pole_status" not in p:
        sunset_min = _hhmm_to_minutes(sunset_hhmm, 17 * 60 + 53)
        sunset_dt = now_dt.replace(hour=sunset_min // 60, minute=sunset_min % 60, second=0, microsecond=0)
        if now_dt < sunset_dt:
            sunset_dt -= timedelta(days=1)
        cop_ts = _parse_timestamp(p.get("last_telemetry_time"))
        if cop_ts is not None and cop_ts >= sunset_dt:
            fresh_tonight = True
        if sunset_dt <= now_dt <= sunset_dt + timedelta(minutes=45) and has_coplog and not fresh_tonight:
            in_patrol_window = True
        cur_min = now_dt.hour * 60 + now_dt.minute
        if sunset_min <= cur_min < 22 * 60 and arm_count >= 2 and 0 < last_lit < arm_count:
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
        is_daytime_cut=is_daytime,
        fresh_tonight=fresh_tonight,
        in_patrol_window=in_patrol_window,
        partial_arm_dark=partial_arm_dark,
    )

    last_v = round(_to_float(p.get("last_energized_v")), 1)
    arms_out: list[dict[str, Any]] = []
    for arm in raw_arms:
        arms_out.append(
            {
                "effect": str(arm.get("lamp_effect_name") or "主道灯"),
                "rated_w": round(_to_float(arm.get("rated_w")), 1),
                "active_w": round(_to_float(arm.get("active_power_w")), 1),
                "switch_on": _to_int(arm.get("is_switch_on")) > 0,
                "dimming": _to_int(arm.get("dimming_value")),
            }
        )
    alarm_names_list = [
        part.strip()
        for part in alarm_names.replace(",", "、").replace(";", "、").split("、")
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
        "live_online": live_online > 0,
        "alarm_count": active_alarms,
        "alarm_names": alarm_names_list,
        "voltage": last_v,
        "current_a": round(_to_float(p.get("last_energized_i")), 2),
        "power_w": round(_to_float(p.get("last_energized_w")), 1),
        "arms": arms_out,
    }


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


def _format_fault_breakdown(unlit_cnt: int, lit_alarm_cnt: int) -> str:
    parts: list[str] = []
    if unlit_cnt > 0:
        parts.append(f"未亮 {unlit_cnt} 杆")
    if lit_alarm_cnt > 0:
        parts.append(f"带告警亮灯 {lit_alarm_cnt} 杆")
    return " / ".join(parts) if parts else "0 杆异常"


class HezhouSmartLightService:
    """100% live Hezhou PostgreSQL + `:5100` diagnosis + SQLite rehearsal/live ledger service."""

    source_mode: SourceMode = "live"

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
            raise SmartLightConfigError(err)
        self._config = config
        self._clock: Callable[[], datetime] = clock or datetime.now
        self._sql = HezhouSqlClient(
            query_url=config.sql_query_url,
            login_id=config.sql_login_id,
            api_token=config.sql_api_token,
            timeout_seconds=config.timeout_seconds,
            transport=sql_transport,
        )
        self._diag = HezhouDiagnosisClient(
            base_url=config.diagnosis_base_url,
            timeout_seconds=min(config.timeout_seconds, 6.0),
            transport=diagnosis_transport,
        )
        self._smartweb_transport = smartweb_transport
        self._ledger = SmartLightOpsLedger(data_dir)

    @property
    def ledger(self) -> SmartLightOpsLedger:
        return self._ledger

    def _now(self) -> datetime:
        return self._clock()

    def _disposed_raw_ids(self) -> set[str]:
        return extract_disposed_raw_alarm_ids(self._ledger.get_disposed_map())

    def _smartweb_client(self) -> SmartWebClient:
        err = self._config.live_config_error()
        if err is not None:
            raise SmartLightConfigError(
                "开启实控写入（allow_live_control=true）时必须配置有效的 apiBase 与租户标识（organId）。"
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
        request_prefix: str = "canvas-topo-poles",
    ) -> list[dict[str, Any]]:
        """Paginate Q2.2 past the 500-row HTTP ceiling via ``OFFSET`` so large roads are never truncated."""
        disp = disposed_alarm_ids if disposed_alarm_ids is not None else self._disposed_raw_ids()
        all_rows: list[dict[str, Any]] = []
        for page_idx in range(5):
            offset = page_idx * SQL_MAX_ROWS_CEILING
            chunk = await self._sql.query(
                build_q2_2_poles_sql(
                    road=road,
                    cabinet_code=cabinet_code,
                    pole_code=pole_code,
                    search=search,
                    disposed_alarm_ids=disp,
                    limit=SQL_MAX_ROWS_CEILING,
                    offset=offset,
                ),
                max_rows=SQL_MAX_ROWS_CEILING,
                request_id=f"{request_prefix}-p{page_idx + 1}",
            )
            all_rows.extend(chunk)
            if len(chunk) < SQL_MAX_ROWS_CEILING:
                break
        return all_rows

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
        request_prefix: str = "resolve-lamps",
    ) -> list[dict[str, Any]]:
        """Paginate ``build_resolve_lamps_sql`` across 500-row pages so >500-lamp roads resolve 100% of lamps."""
        all_lamps: list[dict[str, Any]] = []
        for page_idx in range(6):
            offset = page_idx * SQL_MAX_ROWS_CEILING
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
                request_id=f"{request_prefix}-p{page_idx + 1}",
            )
            all_lamps.extend(chunk)
            if len(chunk) < SQL_MAX_ROWS_CEILING:
                break
        return all_lamps

    # ==================================================================
    # Part A: 12 Agent Tool Methods (Exact TOOL_COLUMNS Chinese keys!)
    # ==================================================================

    async def overview(self) -> SmartLightReadResult:
        disposed_map = self._ledger.get_disposed_map()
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
            f"当前为白天断电静默期（{sunrise}–{sunset}），常规回路正常断电，亮灯率/在线率按昨晚带电窗口（{report_date}）评估"
            if is_daytime
            else f"当前为夜间带电运行期（{sunset}–次日{sunrise}）"
        )
        road_note = (
            f"覆盖贺州{active_streets}条在管有杆道路（总登记{reg_streets}条）、{rtu_total}台配电箱/RTU，共{lamps}盏灯具"
            if reg_streets > active_streets
            else f"覆盖贺州{active_streets}条道路、{rtu_total}台配电箱/RTU，共{lamps}盏灯具"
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
                "指标": "RTU在线率",
                "数值": rtu_online_rate,
                "单位": "%",
                "说明": f"在用在线{rtu_online}/{active_rtu_denom}台（另停用{rtu_disabled}台，离线{rtu_offline}台）",
            },
            {
                "指标": "未处置报警总数",
                "数值": undisposed_total,
                "单位": "条",
                "说明": f"RTU现存未消告警{active_rtu_alarms}条、单灯去重未办结告警{raw_lamp_alarms}条",
            },
            {
                "指标": "昨日全区用电量",
                "数值": yesterday_kwh,
                "单位": "kWh",
                "说明": f"控制箱去重日抄表合计（{energy_date}）",
            },
        ]
        records = [make_record("smartlight_overview", r) for r in raw_rows]
        summary = (
            f"贺州照明实时总览：共纳管{active_streets}条有杆道路、{rtu_total}台配电箱（在线{rtu_online}、离线{rtu_offline}、停用{rtu_disabled}）、"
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
        if rows and "total_count" in rows[0]:
            for r in rows:
                atype = str(r.get("alarm_type") or "未分类报警")
                tot = _to_int(r.get("total_count"))
                und = _to_int(r.get("undisposed_count"))
                if only_undisposed and und <= 0:
                    continue
                grouped[atype] = [und if only_undisposed else tot, und]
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
        summary = f"贺州实测全表汇总共统计{len(grouped)}类报警，合计{total_cnt}条，其中未处置{undisp_cnt}条。"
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
            is_disp = bool(_to_int(r.get("db_disposed_or_recovered")) > 0 or aid in disposed_raw)
            st_label = "已处置" if is_disp else "未处置"
            if status in {"未处置", "已处置"} and st_label != status:
                continue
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
                        "报警信息": str(r.get("alarm_info") or ""),
                    },
                )
            )
        real_total = sql_total if sql_total is not None else len(filtered)
        records = filtered[:cap]
        summary = f"查询到{real_total}条贺州照明报警明细，展示前{len(records)}条。"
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
        area_label = "贺州市本级"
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
        summary = f"查询到{len(matched)}条贺州道路亮灯率与在线率（展示前{len(records)}条）。{low_note}"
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
                    "期间用电量(kWh)": round(_to_float(r.get("period_kwh")), 2),
                },
            )
            for r in rows[:MAX_RECORDS]
        ]
        total_kwh = round(sum(_to_float(r.get("period_kwh")) for r in rows), 2)
        summary = f"近{span}天共统计{len(rows)}台控制箱（已按日去重），合计用电量{total_kwh}kWh。"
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
                st = "抄表未回传"
            else:
                kwh = round(_to_float(r.get("daily_kwh")), 2)
                avg_kwh = _to_float(r.get("avg_kwh"))
                kwh_val = kwh
                if avg_kwh >= 5.0 and kwh <= avg_kwh * 0.5:
                    st = "骤降异常"
                elif avg_kwh >= 5.0 and kwh >= avg_kwh * 1.5:
                    st = "偏高异常"
                elif kwh == 0.0:
                    st = "零度/待核查"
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
        summary = f"查询到近{span}天共{len(rows)}条控制箱去重分日用电记录（展示前{len(records)}条）。"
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
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-poles-sun"),
            self._sql.query(
                build_q2_2_poles_sql(
                    road=road,
                    cabinet_code=cabinet_code,
                    pole_code=pole_code,
                    disposed_alarm_ids=disposed_raw,
                    limit=min(500, cap * 8),
                ),
                max_rows=min(500, cap * 8),
                request_id="tool-poles",
            ),
        )
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        records: list[dict[str, Any]] = []
        total_matching = 0

        for pole in pole_rows:
            converted = _convert_pole_row(
                pole,
                fallback_road=road or "",
                is_daytime=is_daytime,
                now_dt=self._now(),
                sunset_hhmm=sunset,
            )
            pcode = converted["pole_code"]
            sname = converted["road"]
            pole_is_fault = bool(converted["is_fault"])
            has_coplog = bool(converted["has_coplog"])
            arms = _parse_arms(pole.get("arms"))
            for arm in arms:
                eff_name = str(arm.get("lamp_effect_name") or "主道灯")
                if eff_filter and eff_filter not in eff_name:
                    continue
                live_online = _to_int(arm.get("is_online")) == 1
                was_lit = _to_int(arm.get("is_switch_on")) > 0
                dim = _to_int(arm.get("dimming_value"))
                power_w = round(_to_float(arm.get("active_power_w")), 1)
                rated_w = _to_float(arm.get("rated_w"))
                power_dev = was_lit and rated_w >= 40.0 and 0.0 < power_w < rated_w * 0.45

                is_abn = pole_is_fault or (has_coplog and not was_lit and converted["sub_status"] != "patrol_pending") or power_dev
                if only_abnormal and not is_abn:
                    continue

                if not has_coplog:
                    online_str = "无单控远传(常规直供)"
                    switch_str = "白天分闸" if is_daytime else "跟随箱变合闸"
                elif live_online:
                    online_str = "在线"
                    switch_str = "开" if was_lit else "关"
                elif is_daytime and was_lit:
                    online_str = "离线(白天断电)"
                    switch_str = "开(昨晚点亮)"
                else:
                    online_str = "离线"
                    switch_str = "开" if was_lit else "关"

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
                                "调光值(%)": dim,
                                "功率(W)": power_w,
                                "末次上报时间": str(arm.get("cop_date") or pole.get("last_telemetry_time") or "")[:19],
                            },
                        )
                    )

        day_hint = "（当前为白天断电时段，功率与开关反映昨晚末次带电巡测）" if is_daytime else ""
        summary = f"查询到{total_matching}条贺州单灯运行记录，展示前{len(records)}条{day_hint}。"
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

            is_abn = state != "online" or alarm_cnt > 0 or (rel_total > 0 and rel_en < rel_total)
            if only_abnormal and not is_abn:
                continue

            state_cn = {"online": "在线", "offline": "离线", "disabled": "停用"}.get(state, state)
            ext_note = f"(含{ext_cnt}路常电)" if ext_cnt > 0 else ""
            relay_desc = f"启用{rel_en}/{rel_total}路{ext_note}" if rel_total > 0 else "未配置支路"
            matched.append(
                make_record(
                    "smartlight_rtu_status",
                    {
                        "RTU编号": rcode,
                        "控制箱": cname or ccode,
                        "在线状态": state_cn,
                        "支路状态": relay_desc,
                        "A相电压(V)": round(_to_float(r.get("u_a")), 1),
                        "总电流(A)": round(_to_float(r.get("total_current_a")), 1),
                        "当前报警": alarm_names if alarm_names else "无",
                        "末次上报时间": str(r.get("last_patrol_time") or "")[:19],
                    },
                )
            )
        records = matched[:MAX_RECORDS]
        summary = f"查询到{len(matched)}台贺州控制箱/RTU实时状态，展示前{len(records)}台。"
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
        disposed_raw = self._disposed_raw_ids()
        sun_row, rate_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-diag-sun"),
            self._sql.query(Q1_2_STREET_RATES, max_rows=30, request_id="tool-diag-rates"),
        )
        target_road = (road or "").strip() or None
        target_cab = (cabinet_code or "").strip() or None
        if not target_road and not target_cab and rate_rows:
            target_road = str(rate_rows[0].get("street_name") or "桃源路")

        topo_rows = await self._sql.query(
            build_q2_3_causal_topology_sql(
                cabinet_codes=[target_cab] if target_cab else None,
                road=target_road,
                disposed_alarm_ids=disposed_raw,
            ),
            max_rows=150,
            request_id="tool-diag-topo",
        )
        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        is_daytime = bool(sun_row.get("is_daytime_cut"))

        cabs_seen: dict[str, dict[str, Any]] = {}
        disabled_relays = 0
        outage_loops = 0
        unlit_lamps = 0
        alarm_lamps = 0
        rtu_alarm_texts: set[str] = set()
        seen_loops: set[str] = set()
        seen_relays: set[str] = set()

        for r in topo_rows:
            rcode = str(r.get("rtu_code") or "")
            if rcode and rcode not in cabs_seen:
                cabs_seen[rcode] = r
            rel_id = str(r.get("rturelay_id") or "")
            if rel_id and rel_id not in seen_relays:
                seen_relays.add(rel_id)
                if _to_int(r.get("relay_enabled"), 1) == 0 and _to_int(r.get("downstream_lamps")) > 0:
                    disabled_relays += 1
            loop_id = str(r.get("rturoad_id") or "")
            if loop_id and loop_id not in seen_loops:
                seen_loops.add(loop_id)
                l_unlit = _to_int(r.get("unlit_lamps"))
                l_alarm = _to_int(r.get("alarm_lamps"))
                unlit_lamps += l_unlit
                alarm_lamps += l_alarm
                verdict = str(r.get("diagnosis_verdict") or "")
                if verdict in {"BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE", "RELAY_DISABLED_UNLIT"}:
                    outage_loops += 1
                    al_txt = str(r.get("active_rtu_alarms") or "").strip()
                    if al_txt and rcode:
                        rtu_alarm_texts.add(f"{rcode}:{al_txt}")

        offline_cabs = [code for code, info in cabs_seen.items() if info.get("rtu_state") != "online"]
        matched_streets = _filter_rows_by_exact_or_fuzzy_road(rate_rows, target_road, key="street_name")
        if matched_streets and unlit_lamps == 0 and is_daytime:
            unlit_lamps = max(unlit_lamps, _to_int(matched_streets[0].get("abnormal_close_count")))

        scope_label = target_road or target_cab or "目标路段"
        diag_rows = [
            {
                "诊断项": "昼夜供电时段核查",
                "结论": (
                    f"当前处于白天正常断电期（{sunrise}–{sunset}），结合昨晚带电巡测回溯"
                    if is_daytime
                    else f"当前处于夜间亮灯期（{sunset}–{sunrise}），实时带电诊断"
                ),
                "涉及数量": len(cabs_seen),
                "建议": "以夜间带电窗口实测开关/电压与控制箱支路状态作为根因依据，排除白天假离线",
            },
            {
                "诊断项": "上游配电箱与RTU通信",
                "结论": (
                    f"检出离线/停用终端：{', '.join(offline_cabs)}"
                    if offline_cabs
                    else f"关联{len(cabs_seen)}台配电箱RTU通信均在线（{', '.join(list(cabs_seen)[:3])}）"
                ),
                "涉及数量": len(offline_cabs),
                "建议": "优先恢复离线控制箱总进线电源与终端通信" if offline_cabs else "RTU主供电正常，继续向下排查接触器支路与回路",
            },
            {
                "诊断项": "接触器支路与供电回路",
                "结论": (
                    f"发现{disabled_relays}条支路未启用、{outage_loops}条回路成片失电（告警：{'; '.join(sorted(rtu_alarm_texts)) or '回路欠流/断路'}）"
                    if (disabled_relays or outage_loops)
                    else "所辖接触器支路与回路未见整路断路失电"
                ),
                "涉及数量": disabled_relays + outage_loops,
                "建议": (
                    "根因锁定在上游配电箱支路/交流接触器或出线空开，派单检修配电箱即可整段复亮"
                    if (disabled_relays or outage_loops)
                    else "上游支路供电正常，按零散单灯故障逐杆消缺"
                ),
            },
            {
                "诊断项": "下游单灯灭灯与硬件告警",
                "结论": f"涉及异常灭灯{unlit_lamps}盏、活跃单灯硬件告警{alarm_lamps}盏",
                "涉及数量": max(unlit_lamps, alarm_lamps),
                "建议": (
                    "先恢复上游支路合闸后再复测单灯，切勿盲目逐杆换灯"
                    if (disabled_relays or outage_loops)
                    else "针对孤立灭灯或漏电/欠流告警灯杆核查单灯控制器、驱动电源及接线绝缘"
                ),
            },
        ]
        records = [make_record("smartlight_diagnose_dark_area", r) for r in diag_rows]
        root_verdict = (
            "上游配电箱支路/回路级连片故障"
            if (offline_cabs or disabled_relays or outage_loops)
            else "零散单灯级硬件故障"
        )
        summary = f"已完成「{scope_label}」9层供电拓扑黑灯根因诊断：判定为{root_verdict}（涉及未亮灯具{unlit_lamps}盏）。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def data_health(self, *, severity: str | None = None) -> SmartLightReadResult:
        live_pages, energy_rows, cab_rows = await asyncio.gather(
            self._diag.get_live_node_pages(),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=200, request_id="tool-health-energy"),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="tool-health-cabs"),
        )
        drop_spike_cnt = sum(
            1 for r in energy_rows if str(r.get("energy_anomaly_type")) in {"DROP_GT_50PCT", "SPIKE_GT_50PCT"}
        )
        missing_upload_cnt = sum(
            1 for r in energy_rows if str(r.get("energy_anomaly_type")) == "MISSING_METER_UPLOAD"
        )
        sql_coord_cnt = sum(1 for r in cab_rows if bool(r.get("coord_anomaly")))

        def _live_total(node_key: str, fallback: int = 0) -> int:
            page = live_pages.get(node_key)
            return page[1] if page is not None else fallback

        power_dev_cnt = _live_total("power_deviation", 0)
        dim_zero_cnt = _live_total("dimming_zero", 0)
        no_patrol_cnt = _live_total("lamppost_coplog", 0)
        mutation_cnt = _live_total("electric_mutation", 0)
        coords_page = live_pages.get("coords_quality")
        coord_anom_cnt = coords_page[1] if coords_page is not None and coords_page[1] > 0 else sql_coord_cnt

        energy_note = (
            f"最新完整日去重抄表较前7日均值波动超过±50%共{drop_spike_cnt}台（另有{missing_upload_cnt}台待补抄未计入暴跌）"
            if missing_upload_cnt > 0
            else "最新完整日去重抄表电量较前7日均值波动超过±50%，需核查支路跳闸或白天常亮"
        )

        items = [
            {
                "体检项": "满亮有功功率严重偏离额定值",
                "异常数量": power_dev_cnt,
                "严重程度": "高" if power_dev_cnt > 0 else "低",
                "说明": "100%满亮指令下实测有功功率大幅低于额定值（如驱动电源或灯珠模组衰减）",
            },
            {
                "体检项": "控制箱日用电量断崖跌落/激增",
                "异常数量": drop_spike_cnt,
                "严重程度": "高" if drop_spike_cnt > 0 else "低",
                "说明": energy_note,
            },
            {
                "体检项": "夜间开灯期调光值为0%异常",
                "异常数量": dim_zero_cnt,
                "严重程度": "高" if dim_zero_cnt >= 20 else ("中" if dim_zero_cnt > 0 else "低"),
                "说明": "夜间带电窗口单灯有电压但调光值停留在0%，需下发策略同步修正",
            },
            {
                "体检项": "单灯控制器近30天无巡测上报",
                "异常数量": no_patrol_cnt,
                "严重程度": "中" if no_patrol_cnt > 0 else "低",
                "说明": "长期无巡测回传，建议分批核查通信模块与天线信号",
            },
            {
                "体检项": "供电回路电流日间突变",
                "异常数量": mutation_cnt,
                "严重程度": "中" if mutation_cnt > 0 else "低",
                "说明": "同一回路连续夜间巡测电流发生突变，提示负载变化或接线隐患",
            },
            {
                "体检项": "控制箱空间坐标缺失或越界",
                "异常数量": coord_anom_cnt,
                "严重程度": "低",
                "说明": "控制箱登记经纬度缺失或偏离贺州辖区范围，建议外业复核补录",
            },
        ]
        if severity in {"高", "中", "低"}:
            items = [it for it in items if it["严重程度"] == severity]
        records = [make_record("smartlight_data_health", it) for it in items]
        summary = f"已完成贺州照明设备与台账实时亚健康体检，共输出{len(records)}项重点指标。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def schedule(self, *, road: str | None = None) -> SmartLightReadResult:
        sun_row, plan_rows, cab_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-sched-sun"),
            self._sql.query(build_q3_3_street_plans_sql(street_name=road), max_rows=200, request_id="tool-sched-plans"),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="tool-sched-cabs"),
        )
        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")

        by_plan: dict[str, list[str]] = {}
        for r in plan_rows:
            pname = str(r.get("onoff_plan_name") or "夜间调光方案")
            st_time = _format_plan_step_time(r, sunrise=sunrise, sunset=sunset)
            effs = str(r.get("target_effects") or "照明灯具")
            act = str(r.get("action_label") or "")
            step_desc = f"{st_time} {effs}{act}".strip()
            steps = by_plan.setdefault(pname, [])
            if step_desc not in steps:
                steps.append(step_desc)

        raw_records: list[dict[str, Any]] = []
        for pname, steps in list(by_plan.items())[: MAX_RECORDS - 2]:
            raw_records.append(
                {
                    "对象": pname,
                    "今日开灯": sunset,
                    "今日关灯": sunrise,
                    "控制方式": clip("；".join(steps[:4]), 180) or "经纬度自动+分时调光",
                    "状态": "启用执行中",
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
                    "今日开灯": "00:00",
                    "今日关灯": "24:00",
                    "控制方式": "24小时常电保护锁死",
                    "状态": "常电保护",
                }
            )

        if not raw_records:
            raw_records.append(
                {
                    "对象": f"{road or '贺州全城常规回路'}基础时控",
                    "今日开灯": sunset,
                    "今日关灯": sunrise,
                    "控制方式": "日落合闸开灯、日出分闸断电",
                    "状态": "自动计划",
                }
            )

        records = [make_record("smartlight_schedule", r) for r in raw_records[:MAX_RECORDS]]
        summary = f"贺州今日日落开灯{sunset}、日出关灯{sunrise}，共匹配{len(records)}条未过期生效方案。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(by_plan) > MAX_RECORDS,
        )

    async def propose_operation(
        self,
        kind: OperationKind,
        params: dict[str, Any],
    ) -> OperationProposal:
        sun_row = await self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-prop-sun")
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        warnings: list[str] = []
        if not self._config.allow_live_control:
            warnings.append("当前实控开关未开启(allow_live_control=false)，确认后生成安全预演回执，不动现场电闸")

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
                raise SmartLightError("控灯范围 scope 仅支持 pole、cabinet 或 street。")
            if scope == "pole" and not pole_codes:
                raise SmartLightError("按灯杆控灯时必须提供灯杆编号（pole_codes）。")
            if scope == "cabinet" and not cab_code:
                raise SmartLightError("按配电箱控灯时必须提供控制箱/RTU编号（cabinet_code）。")
            if scope == "street" and not street:
                raise SmartLightError("按道路控灯时必须提供道路名称（street）。")

            lamps = await self._resolve_all_target_lamps(
                scope=scope,
                street=street or None,
                cabinet_code=cab_code or None,
                pole_codes=pole_codes or None,
                lamp_effect=effect,
                request_prefix="tool-prop-lamps",
            )
            if not lamps:
                target_desc = cab_code if scope == "cabinet" else (street or ",".join(pole_codes))
                raise SmartLightNotFoundError(f"未在贺州照明库中找到匹配的目标灯具：{target_desc}。")

            norm: dict[str, JsonValue] = {
                "scope": scope,
                "street": street or str(lamps[0].get("street_name") or "") or None,
                "cabinet_code": cab_code or str(lamps[0].get("rtu_code") or "") or None,
                "district": str(params.get("district") or "").strip() or None,
                "pole_codes": cast(JsonValue, sorted(set(pole_codes))),
                "lamp_effect": effect,
                "switch_on_mode": str(params.get("switch_on_mode") or "all").strip().lower(),
            }

            if kind == "lamp.control":
                action = str(params.get("action") or "").strip().lower()
                raw_dim = params.get("dimming")
                if action not in {"on", "off", "dim"}:
                    if raw_dim is not None:
                        action = "off" if int(raw_dim) == 0 else "dim"
                    else:
                        raise SmartLightError("单灯控制 action 必须为 on、off 或 dim。")
                dimming = 0 if action == "off" else (100 if action == "on" and raw_dim is None else int(raw_dim))  # type: ignore[arg-type]
                if dimming < 0 or dimming > 100:
                    raise SmartLightError("调光值 dimming 必须在 0 到 100 之间。")
                norm["action"] = "off" if dimming == 0 else action
                norm["dimming"] = dimming
                action_text = "关灯(0%)" if dimming == 0 else ("全亮(100%)" if dimming == 100 else f"调光至{dimming}%")
            else:
                dimming = 100
                action_text = "解除临时控制恢复原方案"

            if is_daytime:
                warnings.append("当前为白天断电静默期，常规回路未上电，远程指令待晚间合闸带电后生效")
            if effect:
                warnings.append(clip(f"双臂独立保护：仅控制「{effect}」，同杆其他灯臂保持原状态不变", 120))

            targets = [
                OperationTarget(
                    label=clip(f"{r.get('post_code')} ({r.get('effect_name')})", 80),
                    detail=clip(
                        f"{'开' if _to_int(r.get('is_switch_on')) > 0 else '关'} {_to_int(r.get('dimming_value'))}% -> {action_text}",
                        120,
                    ),
                )
                for r in lamps[:20]
            ]
            rev = compute_revision(
                [[r.get("lamp_id"), _to_int(r.get("is_switch_on")) > 0, _to_int(r.get("dimming_value"))] for r in lamps]
            )
            if scope == "cabinet":
                scope_label = f"配电箱{cab_code}"
            elif scope == "street":
                scope_label = street
            else:
                scope_label = "、".join(sorted({str(r.get("post_code")) for r in lamps})[:3])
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
                summary=clip(f"拟对贺州「{scope_label}{eff_part}」共{len(lamps)}盏灯具执行{action_text}。", 300),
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
            )
            return proposal

        if kind == "rtu.switch":
            query = str(params.get("rtu_code") or params.get("cabinet_code") or "").strip()
            action = str(params.get("action") or "").strip().lower()
            if action not in {"on", "off"}:
                raise SmartLightError("RTU支路操作 action 必须为 on 或 off。")
            if not query:
                raise SmartLightError("必须提供 rtu_code 或 cabinet_code。")

            rel_rows = await self._sql.query(
                build_resolve_rtu_relays_sql(query=query),
                max_rows=50,
                request_id="tool-prop-rtu",
            )
            if not rel_rows:
                raise SmartLightNotFoundError(f"未找到控制箱/RTU：{query}。")

            first_rtu_id = str(rel_rows[0].get("rtu_id") or "")
            rtu_relays = [r for r in rel_rows if str(r.get("rtu_id") or "") == first_rtu_id and r.get("rturelay_number") is not None]
            req_nums = [int(x) for x in cast(list[Any], params["relays"])] if isinstance(params.get("relays"), list) else None
            exclude_ext = bool(params.get("exclude_ext_power", True))
            switchable: list[dict[str, Any]] = []
            excluded: list[dict[str, Any]] = []
            for rel in rtu_relays:
                num = _to_int(rel.get("rturelay_number"))
                if req_nums is not None and num not in req_nums:
                    continue
                if _to_int(rel.get("external_power_flag")) == 1 and exclude_ext:
                    excluded.append(rel)
                else:
                    switchable.append(rel)
            if not switchable:
                raise SmartLightError("无可切换的常规照明支路（24小时外接电保护支路已自动锁定排除）。")
            if excluded:
                warnings.append("已自动锁定并排除24小时外接电保护支路，防止误断常电设备")

            rcode = str(rel_rows[0].get("rtu_code") or query)
            cname = str(rel_rows[0].get("control_cabinet_name") or rel_rows[0].get("control_cabinet_code") or rcode)
            action_cn = "合闸开灯" if action == "on" else "分闸关灯"
            norm_rtu: dict[str, JsonValue] = {
                "rtu_code": rcode,
                "cabinet_code": cname,
                "action": action,
                "relays": cast(JsonValue, sorted(_to_int(r.get("rturelay_number")) for r in switchable)),
                "exclude_ext_power": exclude_ext,
            }
            targets = [
                OperationTarget(
                    label=clip(f"{rcode} {r.get('rturelay_name')}", 80),
                    detail=clip(
                        f"{'启用' if _to_int(r.get('is_enabled'), 1) == 1 else '停用'} -> {action_cn}",
                        120,
                    ),
                )
                for r in switchable[:20]
            ]
            rev = compute_revision([rcode, [[_to_int(r.get("rturelay_number")), _to_int(r.get("is_enabled"), 1)] for r in switchable]])
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"{cname} 支路{action_cn}", 80),
                summary=clip(f"拟对贺州「{cname}（{rcode}）」共{len(switchable)}条支路执行{action_cn}。", 300),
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
                raise SmartLightError("请至少提供一条待处置的报警编号（alarm_ids）。")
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
            if not resolved:
                raise SmartLightNotFoundError("未找到对应的未处置报警，可能已处置或编号无效。")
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
                summary=clip(f"拟将贺州照明{len(resolved)}条未处置报警标记为已处置（备注：{remark}）。", 300),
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
            )
            return proposal

        raise SmartLightError(f"不支持的操作类型：{kind}")

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult:
        """Execute an OpenUI-confirmed operation (rehearsal ledger if allow_live_control=False, SmartWeb if True)."""
        ts = time.time()
        if proposal.source_mode != self.source_mode:
            return OperationResult(status="conflict", message="数据源模式已变化，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

        existing = self._ledger.get_operation(proposal.operation_id)
        if existing is not None and existing.status == "applied":
            return OperationResult(status="conflict", message="该操作单已确认执行，无需重复提交。", receipt_code=None, executed_at=ts, affected=0)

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
                message=clip(f"预演回执（实控开关未开启，未动现场电闸）：已记录「{proposal.title}」，覆盖{affected}项。", 300),
                receipt_code=receipt,
                executed_at=ts,
                affected=affected,
            )
            if existing is None:
                self._ledger.save_prepared_operation(proposal, target_type="chat", target=proposal.title, rehearsal=True)
            self._ledger.finalize_operation(proposal.operation_id, status="applied", result=result, rehearsal=True)
            return result

        # Live hardware control enabled (allow_live_control=True): dispatch via SmartWebClient!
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
                request_prefix="exec-lamps",
            )
            cur_rev = compute_revision(
                [[r.get("lamp_id"), _to_int(r.get("is_switch_on")) > 0, _to_int(r.get("dimming_value"))] for r in lamps]
            )
            if cur_rev != proposal.expected_revision:
                return OperationResult(status="conflict", message="目标灯具状态已变更，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

            control_mode = "STREET" if scope == "street" else "LAMPPOST"
            id_key = "street_id" if control_mode == "STREET" else "post_id"
            id_list = sorted({str(r.get(id_key)) for r in lamps if r.get(id_key)})
            effect_ids = sorted({str(r.get("effect_id")) for r in lamps if r.get("effect_id")})
            dimming = _to_int(proposal.params.get("dimming"), 100)
            param_list: list[dict[str, str]] = []
            for eff_id in effect_ids or ["default"]:
                if proposal.kind == "lamp.control":
                    op_mode = "OFF" if dimming == 0 else "ON"
                    energy_mode = "NONE" if dimming in (0, 100) else "DIMMING"
                    param_list.append(
                        {
                            "lampPostLampEffectId": eff_id,
                            "lampPostOperationMode": op_mode,
                            "lampPostEnergyMode": energy_mode,
                            "lampPostDimmingValue": str(dimming),
                        }
                    )
                else:
                    param_list.append(
                        {
                            "lampPostLampEffectId": eff_id,
                            "lampPostOperationMode": "ON",
                            "lampPostEnergyMode": "NONE",
                            "lampPostDimmingValue": "100",
                        }
                    )
            endpoint = "/singlelamp/switch" if proposal.kind == "lamp.control" else "/singlelamp/cancelSwitch"
            resp = await client.post_form(
                endpoint,
                {"controlMode": control_mode, "idList": id_list, "paramList": param_list, "onSpecialLamp": "0"},
                is_write=True,
            )
            if not (resp is True or str(resp).strip().lower() == "true"):
                return OperationResult(status="failed", message="照明实控接口返回执行未成功，请核查设备通信。", receipt_code=None, executed_at=time.time(), affected=0)
            result = OperationResult(
                status="applied",
                message=clip(f"已向贺州现场下发控灯指令，覆盖{len(lamps)}盏灯具。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=len(lamps),
            )
            if existing is None:
                self._ledger.save_prepared_operation(proposal, target_type=scope, target=proposal.title, rehearsal=False)
            self._ledger.finalize_operation(proposal.operation_id, status="applied", result=result, rehearsal=False)
            return result

        if proposal.kind == "rtu.switch":
            rcode = str(proposal.params.get("rtu_code") or "")
            relay_nums = [str(n) for n in cast(list[Any], proposal.params.get("relays") or [])]
            resp = await client.post_form(
                "/rtuCommand/rtuSwitch",
                {
                    "operateType": str(proposal.params.get("action") or "on"),
                    "operateParam": [{"rtuCode": rcode, "rturelayNumberList": relay_nums}],
                    "excludeExtPower": "1" if proposal.params.get("exclude_ext_power", True) else "0",
                },
                is_write=True,
            )
            resp_dict = cast(dict[str, Any], resp) if isinstance(resp, dict) else {}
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
            if existing is None:
                self._ledger.save_prepared_operation(proposal, target_type="rtu", target=rcode, rehearsal=False)
            self._ledger.finalize_operation(proposal.operation_id, status="applied", result=result, rehearsal=False)
            return result

        if proposal.kind == "alarm.dispose":
            rtu_ids = [str(x) for x in cast(list[Any], proposal.params.get("rtu_alarm_ids") or [])]
            lamp_ids = [str(x) for x in cast(list[Any], proposal.params.get("lamp_alarm_ids") or [])]
            remark = str(proposal.params.get("remark") or "运维确认已处置")
            now_str = self._now().strftime("%Y-%m-%d %H:%M:%S")
            affected = 0
            if rtu_ids:
                res_r = await client.post_form("/rHisHitchAlarm/setRtuConductStatusDisposed", {"json": ",".join(rtu_ids)}, is_write=True)
                affected += _to_int(res_r, len(rtu_ids))
            if lamp_ids:
                res_l = await client.post_form(
                    "/lHitchAlarmReport/handlingAlarm",
                    {"ids": ",".join(lamp_ids), "json": {"remark": remark, "conductDate": now_str}},
                    is_write=True,
                )
                affected += _to_int(res_l, len(lamp_ids))
            self._ledger.mark_alarms_disposed(
                [(aid, 1) for aid in (*rtu_ids, *lamp_ids)],
                remark=remark,
                rehearsal=False,
                disposed_at=now_str,
            )
            result = OperationResult(
                status="applied",
                message=clip(f"已完成{affected}条现场报警处置。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=affected,
            )
            if existing is None:
                self._ledger.save_prepared_operation(proposal, target_type="alarm", target="alarms", rehearsal=False)
            self._ledger.finalize_operation(proposal.operation_id, status="applied", result=result, rehearsal=False)
            return result

        return OperationResult(status="failed", message=f"不支持的操作类型：{proposal.kind}", receipt_code=None, executed_at=ts, affected=0)

    # ==================================================================
    # Part B: 8 Canvas WS RPC Methods (`LOCKED WIRE CONTRACT V3`)
    # ==================================================================

    async def _load_full_alarms_snapshot(self) -> dict[str, Any]:
        """Compute full unfiltered alarm clusters & filter-invariant funnel (shared by Briefing & Alarms)."""
        funnel_row, cab_rows, first_items = await asyncio.gather(
            self._sql.query_one(Q4_1_ALARM_FUNNEL, request_id="canvas-alm-q41"),
            self._sql.query(Q4_2_CABINET_CLUSTERS, max_rows=200, request_id="canvas-alm-q42"),
            self._sql.query(
                build_q4_3_isolated_and_recovered_sql(limit=SQL_MAX_ROWS_CEILING, offset=0),
                max_rows=SQL_MAX_ROWS_CEILING,
                request_id="canvas-alm-q43-p1",
            ),
        )
        item_rows = list(first_items)
        if len(first_items) == SQL_MAX_ROWS_CEILING:
            for page_idx in range(1, 5):
                more = await self._sql.query(
                    build_q4_3_isolated_and_recovered_sql(
                        limit=SQL_MAX_ROWS_CEILING,
                        offset=page_idx * SQL_MAX_ROWS_CEILING,
                    ),
                    max_rows=SQL_MAX_ROWS_CEILING,
                    request_id=f"canvas-alm-q43-p{page_idx + 1}",
                )
                item_rows.extend(more)
                if len(more) < SQL_MAX_ROWS_CEILING:
                    break

        disposed_map = self._ledger.get_disposed_map()
        disposed_raw = extract_disposed_raw_alarm_ids(disposed_map)

        all_clusters: list[dict[str, Any]] = []
        underlying_by_event: dict[str, dict[str, list[str]]] = {}

        for r in cab_rows:
            rcode = str(r.get("rtu_code") or r.get("control_cabinet_code") or "")
            event_id = f"CAB-{rcode}"
            sev_raw = str(r.get("cluster_severity") or "")
            if sev_raw.startswith("CRITICAL"):
                sev = "critical"
            elif sev_raw.startswith("HIGH"):
                sev = "high"
            else:
                sev = "medium"

            rtu_cnt = _to_int(r.get("rtu_alarm_count"))
            corr_cnt = _to_int(r.get("correlated_lamp_alarms"))
            raw_cnt = max(1, rtu_cnt + corr_cnt)
            cname = str(r.get("control_cabinet_name") or r.get("rtu_name") or rcode)
            rtu_types = str(r.get("rtu_alarm_types") or "支路供电异常")
            lamp_types = str(r.get("correlated_lamp_fault_types") or "")
            sample_raw = str(r.get("sample_poles") or "")
            samples = [s.strip() for s in sample_raw.split(",") if s.strip()][:5]

            rtu_ids = [x.strip() for x in str(r.get("rtu_alarm_ids_csv") or "").split(",") if x.strip()]
            lamp_rep_ids = [x.strip() for x in str(r.get("lamp_report_ids_csv") or "").split(",") if x.strip()]
            lamp_live_ids = [x.strip() for x in str(r.get("lamp_live_ids_csv") or "").split(",") if x.strip()]
            underlying_by_event[event_id] = {
                "rtu_ids": rtu_ids,
                "lamp_report_ids": lamp_rep_ids,
                "lamp_live_ids": lamp_live_ids,
            }

            all_sub_ids = [*rtu_ids, *lamp_rep_ids, *lamp_live_ids]
            all_subs_disposed = bool(all_sub_ids) and all(sid in disposed_raw for sid in all_sub_ids)
            is_disp = event_id in disposed_map or all_subs_disposed

            valid_road = str(
                r["valid_street_name"]
                if "valid_street_name" in r
                else (r.get("street_name") or "")
            ).strip()
            evidence = (
                f"配电箱报「{rtu_types}」（{rtu_cnt}条），下游同步共现 {corr_cnt} 条单灯「{lamp_types or '灭灯/无电'}」，"
                f"影响 {_to_int(r.get('affected_poles'))} 根灯杆。"
            )
            all_clusters.append(
                {
                    "event_id": event_id,
                    "kind": "cabinet",
                    "severity": sev,
                    "title": f"{cname}（{rcode}）· {rtu_types}",
                    "road": valid_road or cname,
                    "focus_road": valid_road,
                    "rtu_code": rcode,
                    "device_code": rcode,
                    "raw_count": raw_cnt,
                    "evidence": evidence,
                    "sample_poles": samples,
                    "recovered": False,
                    "disposed": is_disp,
                    "disposed_at": disposed_map.get(event_id),
                }
            )

        for it in item_rows:
            aid = str(it.get("alarm_id") or "")
            cat = str(it.get("item_category") or "")
            origin_tbl = str(it.get("origin_tbl") or "report")
            is_rec = cat == "SELF_RECOVERED"
            prefix = "REC" if is_rec else "LAMP"
            event_id = f"{prefix}-{aid}"
            rtu_code_val = str(it.get("rtu_code") or "")
            pcode = str(it.get("lamp_post_code") or "")
            if not rtu_code_val and pcode.startswith("0774"):
                rtu_code_val = pcode

            cab_pkg_key = f"CAB-{rtu_code_val}" if rtu_code_val else ""
            is_disp = (
                event_id in disposed_map
                or (not is_rec and aid in disposed_raw)
                or (not is_rec and bool(cab_pkg_key) and cab_pkg_key in disposed_map)
            )

            if not is_rec and aid:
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
            road_display = valid_road or str(it.get("street_name") or "") or rname
            sev_item = "recovered" if is_rec else ("high" if ("漏电" in hname or "过流" in hname) else "medium")

            all_clusters.append(
                {
                    "event_id": event_id,
                    "kind": "recovered" if is_rec else "lamp",
                    "severity": sev_item,
                    "title": f"{pcode or rname} {eff} · {hname}".strip(),
                    "road": road_display,
                    "focus_road": valid_road,
                    "rtu_code": rtu_code_val,
                    "device_code": pcode or rtu_code_val or aid,
                    "raw_count": 1,
                    "evidence": (
                        f"已于 {str(it.get('last_seen_time') or '')[:19]} 自动恢复消警，可一键归档。"
                        if is_rec
                        else f"所属箱变「{rname or '常规配电箱'}」供电正常，判定为单杆孤立故障（发生时间 {str(it.get('occur_time') or '')[:19]}）。"
                    ),
                    "sample_poles": [pcode] if (pcode and not pcode.startswith("0774")) else [],
                    "recovered": is_rec,
                    "disposed": is_disp,
                    "disposed_at": disposed_map.get(event_id) or disposed_map.get(aid) or (disposed_map.get(cab_pkg_key) if cab_pkg_key else None),
                }
            )

        cabinet_undisposed = sum(1 for c in all_clusters if c["kind"] == "cabinet" and not c["disposed"])
        lamp_undisposed = sum(1 for c in all_clusters if c["kind"] == "lamp" and not c["disposed"])
        recovered_undisposed = sum(1 for c in all_clusters if c["kind"] == "recovered" and not c["disposed"])
        disposed_total = sum(1 for c in all_clusters if c["disposed"])
        actionable_events = cabinet_undisposed + lamp_undisposed

        category_counts = {
            "all_active": actionable_events,
            "cabinet": cabinet_undisposed,
            "lamp": lamp_undisposed,
            "recovered": recovered_undisposed,
            "disposed": disposed_total,
        }

        funnel = {
            "raw_total": _to_int(funnel_row.get("stage1_combined_raw_total")),
            "daytime_or_transient_filtered": (
                _to_int(funnel_row.get("stage2_disabled_cabinet_noise"))
                + _to_int(funnel_row.get("stage2_daytime_offline_filtered"))
            ),
            "chronic_comm_offline": _to_int(funnel_row.get("stage2_chronic_offline_batch")),
            "self_recovered": (
                _to_int(funnel_row.get("rtu_self_recovered"))
                + _to_int(funnel_row.get("lamp_live_self_recovered"))
            ),
            "clustered_lamp_alarms": _to_int(funnel_row.get("stage3_lamps_absorbed_into_cabinet_clusters")),
            "active_clusters": cabinet_undisposed,
            "isolated_faults": lamp_undisposed,
            "actionable_events": actionable_events,
            "category_counts": category_counts,
        }
        return {
            "funnel": funnel,
            "category_counts": category_counts,
            "all_clusters": all_clusters,
            "underlying_by_event": underlying_by_event,
        }

    async def get_canvas_briefing(self) -> dict[str, Any]:
        """Tab 1: ``smartlight.canvas.briefing``."""
        disposed_raw = self._disposed_raw_ids()
        (
            cockpit,
            street_rates,
            catalog_rows,
            alarms_snap,
            energy_rows,
            power_dev_page,
        ) = await asyncio.gather(
            self._sql.query_one(build_q1_1_cockpit_summary_sql(disposed_raw), request_id="canvas-brief-q11"),
            self._sql.query(Q1_2_STREET_RATES, max_rows=20, request_id="canvas-brief-q12"),
            self._sql.query(build_q_streets_catalog_sql(disposed_raw), max_rows=150, request_id="canvas-brief-streets"),
            self._load_full_alarms_snapshot(),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=200, request_id="canvas-brief-q52"),
            self._diag.get_paged("/api/v0/light/power/deviation", page_num=1, page_size=1),
        )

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
        if aux_kw_city <= 0.0:
            total_kw = _to_float(cockpit.get("total_rated_kw"))
            aux_lamps = _to_int(cockpit.get("aux_road_lamps"))
            lamp_tot = max(1, _to_int(cockpit.get("lamp_total"), 1))
            aux_kw_city = round(total_kw * (aux_lamps / lamp_tot), 2) if (total_kw > 0 and aux_lamps > 0) else 380.0
        saving_kwh_month = int(round(aux_kw_city * 0.50 * midnight_hours * 30.0))

        reg_roads = _to_int(cockpit.get("street_total"), 99)
        active_roads = (
            _to_int(cockpit["active_street_total"])
            if "active_street_total" in cockpit and _to_int(cockpit["active_street_total"]) > 0
            else (len(catalog_rows) if len(catalog_rows) >= 50 else min(96, reg_roads))
        )
        active_plans = _to_int(cockpit.get("active_plans"), 26)

        # Insight 1: Critical Root-Cause Outage (cross-verify tonight's live status & NEVER glue unrelated cabinets!)
        live_by_road = {str(s.get("street_name") or ""): s for s in catalog_rows if s.get("street_name")}
        worst_street = street_rates[0] if street_rates else {}
        top_cluster = undisposed_cabs[0] if undisposed_cabs else {}

        crit_road = str(worst_street.get("street_name") or "")
        crit_unlit = _to_int(worst_street.get("abnormal_close_count"))
        crit_open = round(_to_float(worst_street.get("open_rate_pct")), 2)
        crit_online = round(_to_float(worst_street.get("online_rate_pct"), 95.0), 2)

        live_st = live_by_road.get(crit_road) if crit_road else None
        has_live_metrics = live_st is not None and "live_lit_poles" in live_st
        live_poles = _to_int(live_st.get("pole_count")) if live_st else 0
        live_lit = _to_int(live_st.get("live_lit_poles")) if live_st else 0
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
            if same_road_cluster is not None:
                sr_rtu = str(same_road_cluster.get("rtu_code") or "")
                sr_title = str(same_road_cluster.get("title") or sr_rtu)
                detail_txt = (
                    f"AI 9层拓扑推理：{crit_road}控制器在线率 {crit_online}% 但成片未亮，同路配电箱「{sr_title}」"
                    f"存在未处置根因告警（关联 {_to_int(same_road_cluster.get('raw_count'))} 条原始告警），派单修箱即可整段复亮。"
                )
                crit_focus: dict[str, Any] = {"road": crit_road, "cabinet_code": sr_rtu}
            else:
                live_note = (
                    f"今晚实时巡测仍检出 {live_faults}/{live_poles} 杆异常，"
                    if has_live_metrics and live_faults > 0
                    else ""
                )
                detail_txt = (
                    f"AI 9层拓扑推理：{crit_road}控制器在线率达 {crit_online}%，{live_note}"
                    "建议进入拓扑地图核查本路供电配电箱接触器支路与出线空开状态。"
                )
                crit_focus = {"road": crit_road}
            insight_crit = {
                "id": "insight-critical-outage",
                "level": "critical",
                "badge": "紧急 · 连片灭灯根因",
                "title": f"{crit_road}异常灭灯 {crit_unlit} 盏（昨夜考核亮灯率 {crit_open}% / 在线率 {crit_online}%）",
                "detail": detail_txt,
                "target_tab": "topology",
                "focus": crit_focus,
                "ask_prompt": f"帮我排查{crit_road}为什么大面积不亮，定位到具体配电箱支路并给出抢修方案",
            }
        elif top_cluster:
            tc_rtu = str(top_cluster.get("rtu_code") or "")
            tc_road = str(top_cluster.get("focus_road") or "")
            tc_title = str(top_cluster.get("title") or tc_rtu)
            rec_prefix = (
                f"（注：{crit_road}昨夜报表灭灯 {crit_unlit} 盏，今晚实时巡测已恢复 {live_lit}/{live_poles} 杆亮灯）"
                if (crit_road and crit_unlit >= 20 and recovered_tonight)
                else ""
            )
            insight_crit = {
                "id": "insight-critical-cluster",
                "level": "critical",
                "badge": "紧急 · 配电箱级根因",
                "title": f"待处置根因：{tc_title}",
                "detail": f"{top_cluster.get('evidence') or ''} {rec_prefix}".strip(),
                "target_tab": "topology",
                "focus": {
                    **({"road": tc_road} if tc_road else {}),
                    "cabinet_code": tc_rtu,
                    "scope_mode": "cabinet",
                },
                "ask_prompt": f"帮我深度诊断配电箱 {tc_rtu} 下游连片告警的拓扑根因",
            }
        else:
            fallback_road = crit_road or "桃源路"
            rec_note = (
                f"今晚实时巡测已恢复 {live_lit}/{live_poles} 杆正常亮灯，仅余 {live_faults} 杆零散异常。"
                if recovered_tonight
                else "当前全城配电箱级连片根因包已全部处置清零。"
            )
            insight_crit = {
                "id": "insight-critical-healthy",
                "level": "critical",
                "badge": "状态 · 重点路段复核",
                "title": f"{fallback_road}实时供电复核（昨夜报表灭灯 {crit_unlit} 盏）",
                "detail": rec_note,
                "target_tab": "topology",
                "focus": {"road": fallback_road},
                "ask_prompt": f"帮我核查{fallback_road}今晚实时亮灯与剩余异常灯杆情况",
            }

        # Insight 2: Night Dimming Energy Optimization (unified with Tab 3 saving math & active_plans=26)
        insight_saving = {
            "id": "insight-saving-dimming",
            "level": "saving",
            "badge": "AI 节能建议",
            "title": f"全城辅道灯下半夜精细化调光 50% 基准可月省 ~{saving_kwh_month:,} kWh",
            "detail": (
                f"对比贺州当前在运行 {active_plans} 套有效时控方案，下半夜（22:30–{sunrise}，共 {midnight_hours:g}h）"
                "保持主道灯 100% 保障国标照度、辅道灯调光至 50%，兼顾交通安全与节电降碳。"
            ),
            "target_tab": "control",
            "focus": {"road": "景观大道"},
            "ask_prompt": "帮我测算景观大道主道全亮、辅道调光50%的夜间节电收益并生成安全控灯预览",
        }

        # Insight 3: Predictive Sub-health
        drop_cabs = [r for r in energy_rows if str(r.get("energy_anomaly_type")) == "DROP_GT_50PCT"]
        spike_cabs = [r for r in energy_rows if str(r.get("energy_anomaly_type")) == "SPIKE_GT_50PCT"]
        missing_cabs = [r for r in energy_rows if str(r.get("energy_anomaly_type")) == "MISSING_METER_UPLOAD"]
        sample_pole = "爱莲西路001"
        sample_dev_desc = "如爱莲西路001额定220W实测仅8.59W（衰减96%）"
        if power_dev_page and power_dev_page[0]:
            p0 = power_dev_page[0][0]
            p_code = str(p0.get("灯杆编号") or "")
            if p_code:
                sample_pole = p_code
                rated_v = _to_float(p0.get("额定功率(W)"), 220.0)
                meas_v = _to_float(p0.get("实测功率(W)"), 8.59)
                sample_dev_desc = f"如{p_code}额定{rated_v:g}W实测仅{meas_v:g}W"

        missing_note = f"（另 {len(missing_cabs)} 台抄表未回传已剥离待补抄）" if missing_cabs else ""
        insight_subhealth = {
            "id": "insight-subhealth-audit",
            "level": "subhealth",
            "badge": "亚健康预测",
            "title": f"检出 {len(drop_cabs)} 台配电箱日电量骤降 >50%、{len(spike_cabs)} 台激增及多盏单灯功率衰减",
            "detail": f"去重日抄表稽核{missing_note}与 :5100 实时诊断识别出隐性故障（{sample_dev_desc}），建议纳入预防性消缺。",
            "target_tab": "audit",
            "focus": {"health_node": "power_deviation", "pole_code": sample_pole},
            "ask_prompt": "帮我梳理贺州全城日电量异常波动的控制箱和满亮功率严重衰减的单灯亚健康清单",
        }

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
                "relays": _to_int(cockpit.get("relay_total"), 434),
                "rated_kw": round(_to_float(cockpit.get("total_rated_kw")), 2),
                "active_plans": active_plans,
            },
            "kpis": {
                "open_rate_pct": round(_to_float(cockpit.get("open_rate_pct")), 2),
                "online_rate_pct": round(_to_float(cockpit.get("online_rate_pct")), 2),
                "report_date": str(cockpit.get("open_rate_date") or ""),
                "raw_alarms": raw_alarms,
                "root_cause_clusters": root_clusters,
                "isolated_faults": isolated_faults,
                "actionable_events": actionable_events,
                "noise_reduction_pct": noise_red_pct,
                "saving_potential_kwh_month": saving_kwh_month,
                "monthly_saving_kwh": saving_kwh_month,
            },
            "insights": [insight_crit, insight_saving, insight_subhealth],
        }

    async def get_canvas_topology(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        pole_code: str | None = None,
        search: str | None = None,
        scope_mode: Literal["road", "cabinet"] | None = None,
    ) -> dict[str, Any]:
        """Tab 2: ``smartlight.canvas.topology`` (Dual-scope cross-street GIS + 9-layer causal chain)."""
        disposed_raw = self._disposed_raw_ids()
        sun_row, street_rows, all_cab_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-topo-sun"),
            self._sql.query(build_q_streets_catalog_sql(disposed_raw), max_rows=150, request_id="canvas-topo-streets"),
            self._sql.query(build_q2_1_cabinets_sql(disposed_raw), max_rows=150, request_id="canvas-topo-cabs"),
        )
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        now_dt = self._now()

        sel_road = (road or "").strip()
        sel_cab = (cabinet_code or "").strip()
        sel_pole = (pole_code or "").strip()
        sel_search = (search or "").strip()
        origin_road = sel_road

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
            sel_road = str(worst[0].get("street_name") or "桃源路") if worst else "桃源路"
            origin_road = sel_road

        # Determine requested scope_mode ("cabinet" when cabinet_code/cabinet-search is given without road).
        searched_cab_raw = _match_focused_cabinet(all_cab_rows, sel_search) if (sel_search and not sel_road and not sel_cab) else None
        if searched_cab_raw is not None and not sel_cab:
            sel_cab = str(searched_cab_raw.get("rtu_code") or searched_cab_raw.get("control_cabinet_code") or "")

        effective_scope: Literal["road", "cabinet"] = (
            "cabinet"
            if (scope_mode == "cabinet" or (bool(sel_cab) and not sel_road))
            else "road"
        )

        focused_raw = _match_focused_cabinet(all_cab_rows, sel_cab) if sel_cab else None
        pole_rows: list[dict[str, Any]] = []

        if effective_scope == "cabinet":
            q_cab = (
                str(focused_raw.get("rtu_code") or focused_raw.get("control_cabinet_code") or sel_cab)
                if focused_raw is not None
                else sel_cab
            )
            if q_cab:
                pole_rows = await self._query_all_poles_q2_2(
                    cabinet_code=q_cab,
                    pole_code=sel_pole or None,
                    disposed_alarm_ids=disposed_raw,
                    request_prefix="canvas-topo-cab-poles",
                )
            elif sel_search:
                pole_rows = await self._query_all_poles_q2_2(
                    search=sel_search,
                    pole_code=sel_pole or None,
                    disposed_alarm_ids=disposed_raw,
                    request_prefix="canvas-topo-search-poles",
                )
        else:
            pole_rows = await self._query_all_poles_q2_2(
                road=sel_road or None,
                pole_code=sel_pole or None,
                search=sel_search or None,
                disposed_alarm_ids=disposed_raw,
                request_prefix="canvas-topo-road-poles",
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
                        request_prefix="canvas-topo-autopromote-poles",
                    )
                    effective_scope = "cabinet"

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
                    or (bool(sel_road) and any(str(item.get("road") or "") == sel_road and _to_int(item.get("poles")) > 0 for item in sb))
                )
                tot_p = _to_int(cab["downstream_pole_count"] if "downstream_pole_count" in cab else cab.get("pole_count"))
                if feeds_road:
                    fed_cabs.append(cab)
                elif sel_road and sname == sel_road:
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

        if not matched_cabs and all_cab_rows and not sel_road and not sel_search and not sel_pole:
            matched_cabs = all_cab_rows[:131]

        poles_out: list[dict[str, Any]] = [
            _convert_pole_row(
                p,
                fallback_road=sel_road,
                is_daytime=is_daytime,
                now_dt=now_dt,
                sunset_hhmm=sunset,
            )
            for p in pole_rows
        ]

        # Aggregate loaded poles per cabinet & road so CabinetNode road_poles / road_fault_poles are 100% exact.
        loaded_by_cab_road: dict[str, dict[str, dict[str, int]]] = {}
        for po, raw_p in zip(poles_out, pole_rows, strict=False):
            cab_k = str(raw_p.get("rtu_code") or po.get("cabinet_code") or raw_p.get("control_cabinet_code") or "")
            rd_k = str(po.get("road") or "")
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
        for c in matched_cabs[:131]:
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
            if cab_key in loaded_by_cab_road and target_road_for_counts in loaded_by_cab_road[cab_key]:
                road_poles = loaded_by_cab_road[cab_key][target_road_for_counts]["poles"]
                road_fault_poles = loaded_by_cab_road[cab_key][target_road_for_counts]["fault_poles"]
            else:
                sb_match = next((x for x in street_breakdown if x["road"] == target_road_for_counts), None)
                road_poles = int(sb_match["poles"]) if sb_match is not None else (0 if sel_road else downstream_poles)
                road_fault_poles = int(sb_match["fault_poles"]) if sb_match is not None else (0 if sel_road else downstream_faults)

            if online_state in {"offline", "disabled"}:
                cab_status = online_state
            elif rtu_alarms > 0:
                cab_status = "alarm"
            elif downstream_faults > 0:
                cab_status = "downstream_warn"
            else:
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
                    "u_a": round(_to_float(c.get("u_a")), 1),
                    "u_b": round(_to_float(c.get("u_b")), 1),
                    "u_c": round(_to_float(c.get("u_c")), 1),
                    "i_a": round(_to_float(c.get("i_a")), 2),
                    "i_b": round(_to_float(c.get("i_b")), 2),
                    "i_c": round(_to_float(c.get("i_c")), 2),
                    "total_current_a": round(_to_float(c.get("total_current_a")), 2),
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
            causal_rows = await self._sql.query(
                build_q2_3_causal_topology_sql(
                    cabinet_codes=[q23_cab_key] if q23_cab_key else None,
                    road=None,
                    disposed_alarm_ids=disposed_raw,
                ),
                max_rows=200,
                request_id="canvas-topo-q23",
            )
            causal_cabs = [focused_cab]
            causal_poles = scoped_poles
            scoped_to_cabinet = True
        else:
            target_cab_codes = [str(c.get("rtu_code") or "") for c in cabinets_out[:20] if c.get("rtu_code")]
            causal_rows = await self._sql.query(
                build_q2_3_causal_topology_sql(
                    cabinet_codes=target_cab_codes or None,
                    road=None if target_cab_codes else (effective_road or None),
                    disposed_alarm_ids=disposed_raw,
                ),
                max_rows=300,
                request_id="canvas-topo-q23",
            )
            causal_cabs = cabinets_out
            causal_poles = poles_out
            scoped_to_cabinet = False

        streets_out: list[dict[str, Any]] = []
        for s in street_rows:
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
            scope_mode=effective_scope,
            cross_street_note=cross_street_note,
        )

        selected_cab_code = (
            str(focused_cab.get("rtu_code") or focused_cab.get("cabinet_code") or "")
            if focused_cab is not None
            else (sel_cab or (cabinets_out[0]["rtu_code"] if (not sel_road and len(cabinets_out) == 1) else ""))
        )

        return {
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
        scope_mode: Literal["road", "cabinet"] = "road",
        cross_street_note: str = "",
    ) -> dict[str, Any]:
        """Construct the deterministic 9-layer supply causal topology chain (`b_street` -> `l_alonelamp`)."""
        single_cab_mode = scoped_to_cabinet or len(cabinets) == 1

        # Count poles, faulted poles & unlit poles per cabinet ON THIS CURRENT POLE SLICE (fixing D-05 false attribution!).
        poles_by_cab: dict[str, int] = {}
        faults_by_cab: dict[str, int] = {}
        unlit_by_cab: dict[str, int] = {}
        for p in poles:
            ck = str(p.get("cabinet_code") or "")
            if ck:
                poles_by_cab[ck] = poles_by_cab.get(ck, 0) + 1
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
        healthy_poles = max(0, total_poles - fault_poles)

        # In multi-cabinet road mode, ONLY allow a cabinet to claim road power-outage root-cause if it actually feeds >=1 UNLIT pole on this road
        # (a lit_alarm pole like 星光路三G001 on 0037 is energized & lit, so 0037's loop alarm on another street cannot explain 星光路's unlit poles!).
        def _cab_eligible_for_root(c: dict[str, Any]) -> bool:
            if single_cab_mode:
                return True
            ck = str(c.get("rtu_code") or c.get("cabinet_code") or "")
            if total_poles == 0:
                return True
            if fault_poles > 0:
                return unlit_by_cab.get(ck, 0) > 0
            return poles_by_cab.get(ck, 0) > 0 and len(cabinets) == 1

        eligible_rtu_codes = {
            str(c.get("rtu_code") or c.get("cabinet_code") or "")
            for c in cabinets
            if _cab_eligible_for_root(c)
        }
        eligible_rtu_codes.discard("")

        offline_cabs = [c for c in cabinets if c["status"] in {"offline", "disabled"} and _cab_eligible_for_root(c)]
        alarm_cabs = [
            c
            for c in cabinets
            if (c["status"] == "alarm" or _to_int(c.get("alarm_count")) > 0) and _cab_eligible_for_root(c)
        ]

        relays_seen: dict[str, dict[str, Any]] = {}
        switches_seen: set[str] = set()
        loops_seen: dict[str, dict[str, Any]] = {}
        rtu_alarm_names: set[str] = set()
        verdicts: set[str] = set()
        outage_rtu_codes: set[str] = set()

        for r in causal_rows:
            rcode = str(r.get("rtu_code") or "")
            rid = str(r.get("rturelay_id") or "")
            if rid:
                relays_seen[rid] = r
            swid = str(r.get("road_switch_id") or "")
            if swid:
                switches_seen.add(swid)
            lpid = str(r.get("rturoad_id") or "")
            if lpid:
                loops_seen[lpid] = r

            if not single_cab_mode and rcode and rcode not in eligible_rtu_codes:
                continue

            verdict = str(r.get("diagnosis_verdict") or "NORMAL")
            verdicts.add(verdict)
            if verdict in {"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT", "BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} and rcode:
                outage_rtu_codes.add(rcode)
            al = str(r.get("active_rtu_alarms") or "").strip()
            if al:
                rtu_alarm_names.add(al)

        disabled_relays = [
            r
            for r in relays_seen.values()
            if _to_int(r.get("relay_enabled"), 1) == 0
            and _to_int(r.get("downstream_lamps")) > 0
            and (single_cab_mode or str(r.get("rtu_code") or "") in eligible_rtu_codes)
        ]
        for r in disabled_relays:
            rcode = str(r.get("rtu_code") or "")
            if rcode:
                outage_rtu_codes.add(rcode)

        outage_loops = [
            r
            for r in loops_seen.values()
            if str(r.get("diagnosis_verdict")) in {"BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE", "RELAY_DISABLED_UNLIT"}
            and (single_cab_mode or str(r.get("rtu_code") or "") in eligible_rtu_codes)
        ]

        has_cab_root = bool(
            offline_cabs
            or alarm_cabs
            or rtu_alarm_names
            or disabled_relays
            or outage_loops
            or ({"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT", "BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} & verdicts)
        )

        if not cabinets:
            primary_cab: dict[str, Any] = {"cabinet_code": "-", "rtu_code": "-", "name": "配电箱", "u_a": 225.0, "u_b": 225.0, "u_c": 225.0}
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
            cab_scope_title = f"{cab_short} · 当前{road_name}段"
        else:
            cab_scope_title = cab_short
        cab_label = cab_scope_title if single_cab_mode else f"{cab_name_str}（共{len(cabinets)}箱）"

        fault_breakdown_txt = _format_fault_breakdown(unlit_only, lit_alarm_only)
        primary_cab_faults = faults_by_cab.get(cab_rtu_str, fault_poles if single_cab_mode else 0)

        if has_cab_root:
            verdict_level = "cabinet_root_cause"
            if offline_cabs:
                reason = (
                    f"终端停用（{offline_cabs[0]['rtu_code']}）"
                    if offline_cabs[0].get("status") == "disabled"
                    else f"终端离线（{offline_cabs[0]['rtu_code']}）"
                )
            elif disabled_relays:
                reason = f"{len(disabled_relays)}条接触器支路未启用"
            elif outage_loops:
                reason = f"{len(outage_loops)}条供电回路断路/欠流（{'、'.join(sorted(rtu_alarm_names)) or '支路失电'}）"
            else:
                reason = f"配电箱终端告警（{'、'.join(sorted(rtu_alarm_names)) or '回路异常'}）"

            scope_prefix = cab_scope_title if single_cab_mode else (road_name or cab_label)
            verdict_title = f"配电箱/支路级连片根因：{scope_prefix} {reason}"
            attributed_cnt = fault_poles if single_cab_mode else (primary_cab_faults or fault_poles)
            sibling_cnt = max(0, fault_poles - attributed_cnt)
            sibling_note = f"（另其余控制箱下辖 {sibling_cnt} 杆零散单灯异常）" if sibling_cnt > 0 else ""
            if fault_poles > 0:
                verdict_detail = (
                    f"AI 沿 9 层供电拓扑确认：下游 {attributed_cnt} 杆异常（{fault_breakdown_txt}）收敛至上游配电箱（RTU {cab_rtu_str}）{sibling_note}，"
                    "派单检修配电箱支路与接触器即可成片复亮，无需盲目逐杆换灯。"
                )
            else:
                verdict_detail = (
                    f"AI 沿 9 层供电拓扑确认：配电箱（RTU {cab_rtu_str}）存在现存终端告警"
                    f"（{'、'.join(sorted(rtu_alarm_names)) or '请核查终端电参'}），建议优先检修配电箱进出线与支路回路。"
                )
        elif fault_poles > 0:
            verdict_level = "isolated_lamp"
            if single_cab_mode:
                verdict_title = f"箱体供电正常·下游零散单灯异常：{cab_scope_title} 检出 {fault_poles} 杆异常（{fault_breakdown_txt}）"
                verdict_detail = (
                    f"配电箱（RTU {cab_rtu_str}）在线、三相电压正常且 0 终端告警；"
                    f"下游共 {fault_poles} 杆异常（{fault_breakdown_txt}），局限在个别灯杆单灯控制器、驱动电源或线路绝缘。"
                )
            else:
                fault_cab_parts = [
                    f"{ck}({cnt}杆)"
                    for ck, cnt in sorted(faults_by_cab.items(), key=lambda kv: (-kv[1], kv[0]))
                    if cnt > 0
                ]
                cab_dist = f"（分布于 {', '.join(fault_cab_parts[:4])}）" if fault_cab_parts else ""
                verdict_title = f"零散单灯硬件异常：上游配电箱供电正常，检出 {fault_poles} 杆异常（{fault_breakdown_txt}）"
                verdict_detail = f"关联配电箱三相电压与接触器支路供电正常，异常局限在下游 {fault_poles} 杆{cab_dist}单灯控制器、驱动电源或光源模组。"
        elif single_cab_mode:
            verdict_level = "healthy"
            if total_poles == 0:
                verdict_title = f"该配电箱运行正常：{cab_short} RTU 在线、三相电压正常、0 告警"
                verdict_detail = "该配电箱运行正常：RTU 在线、三相电压正常、0 告警（台账未挂载单灯控制器灯杆）"
            elif unmonitored_poles == total_poles:
                tot_i = _to_float(primary_cab.get("total_current_a"))
                i_txt = f"，总电流 {tot_i:.1f}A 正常带载" if tot_i > 0.5 else ""
                verdict_title = f"该配电箱及下游 {total_poles} 杆常规直供运行正常（{cab_scope_title}）"
                verdict_detail = (
                    f"配电箱（RTU {cab_rtu_str}）三相进线正常、0 告警{i_txt}；"
                    f"下辖 {total_poles} 杆为未装设单灯远传终端的常规回路灯杆，跟随配电箱支路运行正常。"
                )
            else:
                verdict_title = f"该配电箱及下游 {total_poles} 杆供电全部正常（{cab_scope_title}）"
                verdict_detail = (
                    f"配电箱（RTU {cab_rtu_str}）三相进线、接触器支路与回路均 0 告警，下游 {total_poles} 杆运行正常（当前为白天常规分闸静默期）。"
                    if is_daytime_cut
                    else f"从配电箱（RTU {cab_rtu_str}）三相进线、接触器支路、回路到下游 {total_poles} 杆双臂灯具供电全部正常。"
                )
        elif is_daytime_cut:
            verdict_level = "daytime_cut"
            verdict_title = f"白天断电静默期：{road_name or '当前路段'}昨晚 {lit_poles}/{total_poles} 杆正常点亮"
            verdict_detail = "当前处于日出至日落常规分闸断电时段，昨晚带电窗口单灯运行健康。"
        elif total_poles > 0 and unmonitored_poles == total_poles:
            verdict_level = "healthy"
            verdict_title = f"常规直供路段运行健康：{road_name or '当前路段'} {total_poles} 杆上游配电箱带电正常"
            verdict_detail = "该路段灯杆为常规直供（未配置单灯远传巡测记录），上游配电箱在线带载正常、0 告警。"
        else:
            verdict_level = "healthy"
            verdict_title = f"全链路供电健康：{road_name or '当前路段'} {lit_poles}/{total_poles} 杆正常运行"
            verdict_detail = "从配电箱三相进线、接触器支路、回路到双臂灯具全链路电参正常。"

        if cross_street_note:
            verdict_detail = f"{verdict_detail} {cross_street_note}".strip()

        # Layer 8 real controller telemetry counts & Layer 9 real alarming lamp head counts!
        monitored_poles = sum(1 for p in poles if p.get("has_coplog", True))
        live_online_poles = sum(1 for p in poles if p.get("live_online", False))
        patrol_pending_poles = sum(1 for p in poles if p.get("sub_status") == "patrol_pending")
        q23_online_ctrls = sum(_to_int(r.get("online_controllers")) for r in loops_seen.values())
        online_ctrls = max(live_online_poles, min(monitored_poles, q23_online_ctrls))

        q23_alarm_lamp_heads = sum(_to_int(r.get("alarm_lamps")) for r in loops_seen.values())
        pole_alarm_heads = sum(_to_int(p.get("alarm_count")) for p in poles)
        alarm_lamp_heads = (
            pole_alarm_heads
            if pole_alarm_heads > 0
            else (q23_alarm_lamp_heads if single_cab_mode else 0)
        )

        if total_poles == 0:
            layer7_sub = "台账未挂载单灯控制器灯杆"
        else:
            l7_parts = [f"正常 {healthy_poles - unmonitored_poles} 杆"]
            if unlit_only > 0 or lit_alarm_only == 0:
                l7_parts.append(f"未亮 {unlit_only} 杆")
            if lit_alarm_only > 0:
                l7_parts.append(f"带告警亮灯 {lit_alarm_only} 杆")
            if unmonitored_poles > 0:
                l7_parts.append(f"无远传/待回传 {unmonitored_poles} 杆")
            layer7_sub = " · ".join(l7_parts)

        if total_poles == 0:
            layer8_title = "单灯控制器 0 台"
            layer8_sub = "无挂载单灯终端（常规回路直供）"
        elif monitored_poles == 0:
            tot_i = _to_float(primary_cab.get("total_current_a"))
            layer8_title = f"未配置单控远传（{total_poles} 杆直供）"
            layer8_sub = f"跟随配电箱支路供电（总电流 {tot_i:.1f}A）" if tot_i > 0 else "常规直供无单灯巡测台账"
        elif is_daytime_cut:
            layer8_title = f"单灯控制器 {monitored_poles} 台"
            layer8_sub = "白天断电静默期保留昨晚末次电参"
        elif patrol_pending_poles > 0:
            layer8_title = f"单灯控制器 {monitored_poles} 台"
            layer8_sub = f"在线回传 {online_ctrls}/{monitored_poles} 台 · 首轮巡测回传中 {patrol_pending_poles} 台"
        else:
            layer8_title = f"单灯控制器 {monitored_poles} 台"
            layer8_sub = f"实时在线回传 {online_ctrls}/{monitored_poles} 台" + (
                f"（另 {total_poles - monitored_poles} 杆无远传）" if total_poles > monitored_poles else ""
            )

        layer1_title = (
            f"{cab_short}（跨 {len(cast(list[Any], primary_cab.get('street_breakdown') or []))} 条路全辖）"
            if (scope_mode == "cabinet" and len(cast(list[Any], primary_cab.get("street_breakdown") or [])) > 1)
            else (road_name or str(primary_cab.get("road") or "贺州选定路段"))
        )

        nodes: list[dict[str, str]] = [
            {
                "layer": "1. 道路走廊",
                "title": layer1_title,
                "subtitle": (
                    "单箱聚焦诊断（未挂载单灯杆台账）"
                    if (single_cab_mode and total_poles == 0)
                    else (
                        f"单箱下辖 {total_poles} 杆 / {total_arms} 盏灯具"
                        if single_cab_mode
                        else f"纳管 {total_poles} 杆 / {total_arms} 盏灯具"
                    )
                ),
                "status": "fault" if has_cab_root else ("warn" if fault_poles > 0 else "ok"),
            },
            {
                "layer": "2. 配电控制箱",
                "title": cab_name_str,
                "subtitle": (
                    f"单箱聚焦（编码 {cab_code_str}）"
                    if single_cab_mode
                    else f"本路供电 {len(cabinets)} 台控制箱（主责箱号 {cab_code_str}）"
                ),
                "status": "fault" if offline_cabs else ("warn" if alarm_cabs else "ok"),
            },
            {
                "layer": "3. 智能终端 RTU",
                "title": f"RTU {cab_rtu_str}",
                "subtitle": (
                    f"离线/停用 {len(offline_cabs)} 台"
                    if offline_cabs
                    else (
                        f"在线 · 三相 {primary_cab.get('u_a', 0)}/{primary_cab.get('u_b', 0)}/{primary_cab.get('u_c', 0)}V"
                        if single_cab_mode
                        else f"在线 · A相 {primary_cab.get('u_a', 0)}V"
                    )
                ),
                "status": "fault" if offline_cabs else ("warn" if (rtu_alarm_names or alarm_cabs) else "ok"),
            },
            {
                "layer": "4. 接触器支路",
                "title": f"共 {max(len(relays_seen), 1)} 路接触器支路",
                "subtitle": (
                    f"{len(disabled_relays)} 路支路停用/未吸合"
                    if disabled_relays
                    else "常规支路与常电保护配置正常"
                ),
                "status": "fault" if disabled_relays else "ok",
            },
            {
                "layer": "5. 路灯开关组",
                "title": f"开关组 {max(len(switches_seen), 1)} 组",
                "subtitle": "配电箱出线开关映射完整",
                "status": "warn" if outage_loops else "ok",
            },
            {
                "layer": "6. 供电回路",
                "title": f"监测回路 {max(len(loops_seen), 1)} 条",
                "subtitle": (
                    f"{'、'.join(sorted(rtu_alarm_names)) or f'{len(outage_loops)}条回路异常失电'}"
                    if (outage_loops or rtu_alarm_names)
                    else "各回路电流与漏电监测正常"
                ),
                "status": "fault" if outage_loops else ("warn" if rtu_alarm_names else "ok"),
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
                "status": "warn" if (lit_alarm_only > 0 or alarm_lamp_heads > 0) else "ok",
            },
            {
                "layer": "9. 双臂灯具光源",
                "title": f"主/辅道灯具 {total_arms} 盏",
                "subtitle": (
                    "0 告警（无单灯终端故障）"
                    if total_poles == 0 or alarm_lamp_heads == 0
                    else f"活跃单灯硬件告警 {alarm_lamp_heads} 盏"
                ),
                "status": "fault" if (has_cab_root and fault_poles > 0) else ("warn" if alarm_lamp_heads > 0 else "ok"),
            },
        ]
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
            "unmonitored_poles": unmonitored_poles,
            "nodes": nodes,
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
    ) -> dict[str, Any]:
        """Tab 3: ``smartlight.canvas.control_sim`` (supports street / cabinet / pole + all 96 streets)."""
        ttype: Literal["street", "cabinet", "pole"] = (
            "pole" if target_type == "pole" else ("cabinet" if target_type == "cabinet" else "street")
        )
        disposed_raw = self._disposed_raw_ids()
        sun_row, street_rows, cab_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-sim-sun"),
            self._sql.query(build_q_streets_catalog_sql(disposed_raw), max_rows=150, request_id="canvas-sim-streets"),
            self._sql.query(build_q2_1_cabinets_sql(disposed_raw), max_rows=150, request_id="canvas-sim-cabs"),
        )

        sel_target = (target or "").strip()
        if not sel_target:
            if ttype == "pole":
                sel_target = "平安西路002"
            elif ttype == "cabinet":
                first_with_poles = next(
                    (c for c in cab_rows if _to_int(c.get("downstream_pole_count") or c.get("pole_count")) > 0),
                    cab_rows[0] if cab_rows else {},
                )
                sel_target = str(first_with_poles.get("rtu_code") or "07740001")
            else:
                names = {str(s.get("street_name") or "") for s in street_rows}
                sel_target = "景观大道" if "景观大道" in names else (str(street_rows[0].get("street_name")) if street_rows else "景观大道")

        effect_rows = await self._sql.query(
            build_q3_1_target_effects_sql(target_type=ttype, target=sel_target),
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
        if ttype == "cabinet":
            relay_rows, plan_rows = await asyncio.gather(
                self._sql.query(build_q3_2_relays_blast_sql(cabinet_code=sel_target), max_rows=200, request_id="canvas-sim-q32"),
                self._sql.query(build_q3_3_street_plans_sql(cabinet_code=sel_target), max_rows=200, request_id="canvas-sim-q33"),
            )
        elif resolved_street:
            relay_rows, plan_rows = await asyncio.gather(
                self._sql.query(build_q3_2_relays_blast_sql(street_name=resolved_street), max_rows=200, request_id="canvas-sim-q32"),
                self._sql.query(build_q3_3_street_plans_sql(street_name=resolved_street), max_rows=200, request_id="canvas-sim-q33"),
            )

        distinct_poles = _to_int(effect_rows[0].get("total_target_poles")) if effect_rows else 0
        poles_max = distinct_poles
        main_lamps = 0
        main_w = 0.0
        aux_lamps = 0
        aux_w = 0.0
        other_lamps = 0
        other_w = 0.0

        for r in effect_rows:
            if distinct_poles <= 0:
                poles_max = max(poles_max, _to_int(r.get("pole_count")))
            eff_name = str(r.get("lamp_effect_name") or "")
            l_cnt = _to_int(r.get("lamp_count"))
            w_val = _to_float(r.get("total_rated_w"))
            if "主道" in eff_name:
                main_lamps += l_cnt
                main_w += w_val
            elif "辅道" in eff_name:
                aux_lamps += l_cnt
                aux_w += w_val
            else:
                other_lamps += l_cnt
                other_w += w_val

        main_kw = round(main_w / 1000.0, 2)
        aux_kw = round(aux_w / 1000.0, 2)
        other_kw = round(other_w / 1000.0, 2)

        sunrise = _fmt_hhmm(sun_row.get("sunrise_time"), "07:15")
        sunset = _fmt_hhmm(sun_row.get("sunset_time"), "17:53")
        is_daytime = bool(sun_row.get("is_daytime_cut"))

        m_dim = max(0, min(100, int(main_dimming)))
        a_dim = max(0, min(100, int(aux_dimming)))
        eff_main_pct = m_dim if main_enabled else 100
        eff_aux_pct = a_dim if aux_enabled else 100

        low_traffic_hours = _calc_midnight_hours(sunrise)
        cur_main_pct, cur_aux_pct = _extract_midnight_schedule_baseline(plan_rows)

        full_saved_kw = 0.0
        inc_saved_kw = 0.0
        if main_enabled:
            full_saved_kw += main_kw * max(0.0, (100 - m_dim) / 100.0)
            inc_saved_kw += main_kw * max(0.0, (cur_main_pct - m_dim) / 100.0)
        if aux_enabled:
            full_saved_kw += aux_kw * max(0.0, (100 - a_dim) / 100.0)
            inc_saved_kw += aux_kw * max(0.0, (cur_aux_pct - a_dim) / 100.0)

        full_nightly_kwh = round(full_saved_kw * low_traffic_hours, 2)
        full_monthly_kwh = round(full_nightly_kwh * 30.0, 1)
        full_monthly_cny = round(full_monthly_kwh * _TARIFF_CNY_PER_KWH, 1)

        inc_nightly_kwh = round(inc_saved_kw * low_traffic_hours, 2)
        inc_monthly_kwh = round(inc_nightly_kwh * 30.0, 1)
        inc_monthly_cny = round(inc_monthly_kwh * _TARIFF_CNY_PER_KWH, 1)

        relays_out = [
            {
                "rtu_code": str(r.get("rtu_code") or ""),
                "relay_no": _to_int(r.get("rturelay_number")),
                "name": str(r.get("rturelay_name") or f"支路{_to_int(r.get('rturelay_number'))}"),
                "state": "常电保护" if _to_int(r.get("external_power_flag")) == 1 else ("合闸启用" if _to_int(r.get("is_enabled"), 1) == 1 else "停用分闸"),
                "protected_24h": _to_int(r.get("external_power_flag")) == 1,
                "target_poles": _to_int(r.get("target_street_poles")),
                "target_lamps": _to_int(r.get("target_street_lamps")),
                "cross_street_poles": _to_int(r.get("cross_street_poles")),
                "cross_street_names": str(r.get("cross_street_names") or ""),
            }
            for r in relay_rows
        ]

        plans_grouped: dict[str, list[str]] = {}
        for pr in plan_rows:
            pname = str(pr.get("onoff_plan_name") or "")
            if not pname:
                continue
            st_time = _format_plan_step_time(pr, sunrise=sunrise, sunset=sunset)
            step_txt = f"{st_time} {pr.get('target_effects') or ''}{pr.get('action_label') or ''}".strip()
            bucket = plans_grouped.setdefault(pname, [])
            if step_txt and step_txt not in bucket:
                bucket.append(step_txt)

        existing_plans = [
            {"plan_name": k, "steps_summary": " → ".join(v[:6])}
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
            if c_poles <= 0 and rcode != sel_target and ccode != sel_target:
                continue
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
                    "label": f"{ccode or rcode[-4:]} {cname}（{road_tag + ' · ' if road_tag else ''}{c_poles}杆 / {c_lamps}灯）",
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
                    "label": f"{sel_target}（单杆 / {max(1, total_l)}灯）",
                    "poles": max(1, poles_max),
                    "lamps": max(1, total_l),
                },
            )

        curve = [
            {"time": sunset, "main_pct": 100, "aux_pct": 100},
            {"time": "20:00", "main_pct": 100, "aux_pct": 100},
            {"time": "22:30", "main_pct": eff_main_pct, "aux_pct": eff_aux_pct},
            {"time": "02:00", "main_pct": eff_main_pct, "aux_pct": eff_aux_pct},
            {"time": "05:30", "main_pct": eff_main_pct, "aux_pct": eff_aux_pct},
            {"time": sunrise, "main_pct": 0, "aux_pct": 0},
        ]

        return {
            "targets": targets_out,
            "streets": streets_catalog,
            "cabinets": cabinets_catalog,
            "selected_target": {
                "target_type": ttype,
                "target": sel_target,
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
                "nightly_saved_kwh": full_nightly_kwh,
                "monthly_saved_kwh": full_monthly_kwh,
                "monthly_saved_cny": full_monthly_cny,
                "full_baseline_saving_kwh_month": full_monthly_kwh,
                "incremental_nightly_saved_kwh": inc_nightly_kwh,
                "incremental_saving_kwh_month": inc_monthly_kwh,
                "incremental_saving_cny_month": inc_monthly_cny,
                "baseline_main_pct": cur_main_pct,
                "baseline_aux_pct": cur_aux_pct,
                "control_mode": "temporary_live_override",
                "curve": curve,
            },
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
                raise SmartLightError("控灯预演必须指定目标道路、配电箱或灯杆（target）。")
            if not main_enabled and not aux_enabled:
                raise SmartLightError("请至少勾选一路受控灯臂（主道灯或辅道灯）；未勾选灯臂默认锁定保持原状。")

            m_dim = max(0, min(100, int(main_dimming)))
            a_dim = max(0, min(100, int(aux_dimming)))
            sun_row, matched_lamps = await asyncio.gather(
                self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-act-sun"),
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
            if not matched_lamps:
                # Single-arm corridor fallback if effect naming differs (e.g. 景观灯/人行道 only)
                matched_lamps = await self._resolve_all_target_lamps(
                    scope=ttype,
                    street=clean_target if ttype == "street" else None,
                    cabinet_code=clean_target if ttype == "cabinet" else None,
                    pole_codes=[clean_target] if ttype == "pole" else None,
                    request_prefix="canvas-act-lamps-fallback",
                )
            if not matched_lamps:
                raise SmartLightNotFoundError(f"未在贺州照明库中找到目标：{clean_target}。")

            selected_lamps: list[dict[str, Any]] = []
            arm_actions: list[str] = []
            if main_enabled:
                arm_actions.append(f"主道灯{m_dim}%")
            if aux_enabled:
                arm_actions.append(f"辅道灯{a_dim}%")

            for lp in matched_lamps:
                eff_name = str(lp.get("effect_name") or "")
                if "主道" in eff_name and main_enabled:
                    selected_lamps.append({**lp, "_target_dimming": m_dim})
                elif "辅道" in eff_name and aux_enabled:
                    selected_lamps.append({**lp, "_target_dimming": a_dim})

            if not selected_lamps:
                fallback_dim = m_dim if main_enabled else a_dim
                selected_lamps = [{**lp, "_target_dimming": fallback_dim} for lp in matched_lamps]

            warnings: list[str] = []
            if not self._config.allow_live_control:
                warnings.append("安全预演模式（实控开关未开启）：确认后写入本地审计账本，不会动作现场电闸")
            if bool(sun_row.get("is_daytime_cut")):
                warnings.append("当前处于白天断电静默期，常规支路未带电")
            if not (main_enabled and aux_enabled):
                locked_arm = "辅道灯" if main_enabled else "主道灯"
                warnings.append(f"双臂防误关保护：未勾选的「{locked_arm}」及其他灯臂保持原状态不变")

            targets = [
                OperationTarget(
                    label=clip(f"{r.get('post_code')} ({r.get('effect_name')})", 80),
                    detail=clip(
                        f"{'开' if _to_int(r.get('is_switch_on')) > 0 else '关'} {_to_int(r.get('dimming_value'))}% -> 调光{r['_target_dimming']}%",
                        120,
                    ),
                )
                for r in selected_lamps[:20]
            ]
            rev = compute_revision(
                [
                    [r.get("lamp_id"), _to_int(r.get("is_switch_on")) > 0, _to_int(r.get("dimming_value"))]
                    for r in selected_lamps
                ]
            )
            action_summary = " + ".join(arm_actions)
            pole_cnt = len({str(r.get("post_id") or r.get("post_code")) for r in selected_lamps})
            target_prefix = f"配电箱{clean_target}" if ttype == "cabinet" else clean_target
            norm_params: dict[str, JsonValue] = {
                "scope": ttype,
                "target": clean_target,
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
                    f"拟对贺州「{target_prefix}」共{pole_cnt}杆/{len(selected_lamps)}盏受控灯具执行临时调光：{action_summary}。",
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
            )
            return {
                "stage": "prepared",
                "proposal": proposal.model_dump(mode="json"),
                "rehearsal": not self._config.allow_live_control,
            }

        if step == "confirm":
            if not operation_id:
                raise SmartLightError("确认执行必须提供预演生成的 operation_id。")
            stored = self._ledger.get_operation(operation_id)
            if stored is None:
                raise SmartLightNotFoundError(f"未找到待确认的操作单：{operation_id}。")
            if stored.status != "prepared":
                raise SmartLightConflictError(f"操作单当前状态为 {stored.status}，请重新生成预览后再确认。")

            ts = time.time()
            if not self._config.allow_live_control:
                receipt = f"REHEARSAL-{stored.operation_id[:8].upper()}"
                res = OperationResult(
                    status="applied",
                    message=clip(
                        f"预演回执（实控开关未开启，未动现场电闸）：已记录「{stored.proposal.title}」，覆盖{stored.proposal.target_count}盏灯具。",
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
            final_status = "applied" if res.status == "applied" else res.status
            self._ledger.finalize_operation(stored.operation_id, status=final_status, result=res, rehearsal=False)
            return {
                "stage": final_status,
                "proposal": stored.proposal.model_dump(mode="json"),
                "result": res.model_dump(mode="json"),
                "rehearsal": False,
            }

        if step == "revert":
            stored_rev = (
                self._ledger.get_operation(operation_id)
                if operation_id
                else self._ledger.get_latest_operation_for_target(ttype, clean_target)
            )
            eff_scope = stored_rev.target_type if (stored_rev and stored_rev.target_type in {"street", "cabinet", "pole"}) else ttype
            rev_target = clean_target or (stored_rev.target if stored_rev else "当前目标")
            if not self._config.allow_live_control:
                rec_code = f"REHEARSAL-REV-{(stored_rev.operation_id[:6] if stored_rev else uuid.uuid4().hex[:6]).upper()}"
                if stored_rev is not None:
                    self._ledger.mark_reverted(operation_id=stored_rev.operation_id, receipt_code=rec_code)
                return {
                    "stage": "reverted",
                    "operation_id": stored_rev.operation_id if stored_rev else operation_id,
                    "receipt_code": rec_code,
                    "rehearsal": True,
                    "message": f"预演回执（实控开关未开启，未动现场电闸）：已为「{rev_target}」记录解除临时控制并恢复原夜间方案。",
                }

            # Live cancelSwitch when allow_live_control=True
            client = self._smartweb_client()
            lamps = await self._resolve_all_target_lamps(
                scope=eff_scope,
                street=rev_target if eff_scope == "street" else None,
                cabinet_code=rev_target if eff_scope == "cabinet" else None,
                pole_codes=[rev_target] if eff_scope == "pole" else None,
                request_prefix="canvas-revert-lamps",
            )
            control_mode = "STREET" if eff_scope == "street" else "LAMPPOST"
            id_key = "street_id" if control_mode == "STREET" else "post_id"
            id_list = sorted({str(r.get(id_key)) for r in lamps if r.get(id_key)})
            eff_ids = sorted({str(r.get("effect_id")) for r in lamps if r.get("effect_id")})
            param_list = [
                {
                    "lampPostLampEffectId": eid,
                    "lampPostOperationMode": "ON",
                    "lampPostEnergyMode": "NONE",
                    "lampPostDimmingValue": "100",
                }
                for eid in (eff_ids or ["default"])
            ]
            await client.post_form(
                "/singlelamp/cancelSwitch",
                {"controlMode": control_mode, "idList": id_list, "paramList": param_list, "onSpecialLamp": "0"},
                is_write=True,
            )
            rec_code = f"LIVE-REV-{(stored_rev.operation_id[:6] if stored_rev else uuid.uuid4().hex[:6]).upper()}"
            if stored_rev is not None:
                self._ledger.mark_reverted(operation_id=stored_rev.operation_id, receipt_code=rec_code)
            return {
                "stage": "reverted",
                "operation_id": stored_rev.operation_id if stored_rev else operation_id,
                "receipt_code": rec_code,
                "rehearsal": False,
                "message": f"已向贺州现场下发「{rev_target}」解除临时控制指令，恢复自动时控方案。",
            }

        raise SmartLightError(f"不支持的控制步骤：{step}")

    async def _dispatch_live_canvas_control(self, proposal: OperationProposal) -> OperationResult:
        """Dispatch dual-arm safe ``/singlelamp/switch`` when ``allow_live_control=True``."""
        ts = time.time()
        client = self._smartweb_client()
        p = proposal.params
        scope = str(p.get("scope") or "street")
        target_val = str(p.get("target") or p.get("street") or "")
        cab_val = str(p.get("cabinet_code") or target_val)
        main_en = bool(p.get("main_enabled", True))
        main_dim = _to_int(p.get("main_dimming"), 100)
        aux_en = bool(p.get("aux_enabled", False))
        aux_dim = _to_int(p.get("aux_dimming"), 50)

        matched_lamps = await self._resolve_all_target_lamps(
            scope=scope,
            street=target_val if scope == "street" else None,
            cabinet_code=cab_val if scope == "cabinet" else None,
            pole_codes=[target_val] if scope == "pole" else None,
            main_enabled=main_en,
            aux_enabled=aux_en,
            request_prefix="canvas-live-lamps",
        )
        if not matched_lamps:
            matched_lamps = await self._resolve_all_target_lamps(
                scope=scope,
                street=target_val if scope == "street" else None,
                cabinet_code=cab_val if scope == "cabinet" else None,
                pole_codes=[target_val] if scope == "pole" else None,
                request_prefix="canvas-live-lamps-fb",
            )

        selected: list[dict[str, Any]] = []
        eff_dim_map: dict[str, int] = {}
        for lp in matched_lamps:
            eff_name = str(lp.get("effect_name") or "")
            eff_id = str(lp.get("effect_id") or "")
            if "主道" in eff_name and main_en:
                selected.append(lp)
                if eff_id:
                    eff_dim_map[eff_id] = main_dim
            elif "辅道" in eff_name and aux_en:
                selected.append(lp)
                if eff_id:
                    eff_dim_map[eff_id] = aux_dim

        if not selected:
            selected = matched_lamps
            for lp in selected:
                eid = str(lp.get("effect_id") or "default")
                eff_dim_map[eid] = main_dim if main_en else aux_dim

        cur_rev = compute_revision(
            [[r.get("lamp_id"), _to_int(r.get("is_switch_on")) > 0, _to_int(r.get("dimming_value"))] for r in selected]
        )
        if cur_rev != proposal.expected_revision:
            return OperationResult(status="conflict", message="目标灯具状态已变更，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

        control_mode = "STREET" if scope == "street" else "LAMPPOST"
        id_key = "street_id" if control_mode == "STREET" else "post_id"
        id_list = sorted({str(r.get(id_key)) for r in selected if r.get(id_key)})
        param_list: list[dict[str, str]] = []
        for eff_id, dim in sorted(eff_dim_map.items()):
            param_list.append(
                {
                    "lampPostLampEffectId": eff_id,
                    "lampPostOperationMode": "OFF" if dim == 0 else "ON",
                    "lampPostEnergyMode": "NONE" if dim in (0, 100) else "DIMMING",
                    "lampPostDimmingValue": str(dim),
                }
            )
        resp = await client.post_form(
            "/singlelamp/switch",
            {"controlMode": control_mode, "idList": id_list, "paramList": param_list, "onSpecialLamp": "0"},
            is_write=True,
        )
        if not (resp is True or str(resp).strip().lower() == "true"):
            return OperationResult(status="failed", message="照明实控接口返回失败。", receipt_code=None, executed_at=time.time(), affected=0)
        return OperationResult(
            status="applied",
            message=clip(f"已向贺州现场下发双臂控灯指令，覆盖{len(selected)}盏灯具。", 300),
            receipt_code=f"LIVE-{proposal.operation_id[:8].upper()}",
            executed_at=time.time(),
            affected=len(selected),
        )

    async def get_canvas_alarms(
        self,
        *,
        filter: Literal["all", "cabinet", "lamp", "recovered"] = "all",
    ) -> dict[str, Any]:
        """Tab 4: ``smartlight.canvas.alarms`` (filter-invariant funnel + full cluster metadata)."""
        snap = await self._load_full_alarms_snapshot()
        all_clusters = cast(list[dict[str, Any]], snap["all_clusters"])
        if filter in {"cabinet", "lamp", "recovered"}:
            visible_clusters = [c for c in all_clusters if c["kind"] == filter]
        else:
            visible_clusters = all_clusters

        return {
            "funnel": snap["funnel"],
            "category_counts": snap["category_counts"],
            "clusters": visible_clusters,
        }

    async def dispose_canvas_alarms(
        self,
        *,
        event_ids: list[str] | None = None,
        recovered_only: bool = False,
    ) -> dict[str, Any]:
        """Tab 4: ``smartlight.canvas.alarms_dispose`` (propagating CAB-* disposals to underlying RTU & lamp IDs)."""
        snap = await self._load_full_alarms_snapshot()
        clusters = cast(list[dict[str, Any]], snap["all_clusters"])
        underlying_by_event = cast(dict[str, dict[str, list[str]]], snap["underlying_by_event"])
        id_set = {e.strip() for e in (event_ids or []) if e and e.strip()}

        to_dispose: list[tuple[str, int]] = []
        rtu_raw_ids: list[str] = []
        lamp_report_ids: list[str] = []
        lamp_all_raw_ids: list[str] = []

        for c in clusters:
            if c.get("disposed"):
                continue
            eid = str(c.get("event_id") or "")
            match = (bool(recovered_only) and bool(c.get("recovered"))) or (bool(id_set) and eid in id_set)
            if not match:
                continue
            raw_cnt = max(1, _to_int(c.get("raw_count"), 1))
            to_dispose.append((eid, raw_cnt))

            under = underlying_by_event.get(eid)
            if under is not None:
                rtu_raw_ids.extend(under.get("rtu_ids") or [])
                lamp_report_ids.extend(under.get("lamp_report_ids") or [])
                lamp_all_raw_ids.extend(under.get("lamp_report_ids") or [])
                lamp_all_raw_ids.extend(under.get("lamp_live_ids") or [])
            elif eid.startswith("LAMP-"):
                lid = eid.removeprefix("LAMP-")
                lamp_report_ids.append(lid)
                lamp_all_raw_ids.append(lid)

        now_str = self._now().strftime("%Y-%m-%d %H:%M:%S")
        is_rehearsal = not self._config.allow_live_control
        disposed_count, raw_archived = self._ledger.mark_alarms_disposed(
            to_dispose,
            remark="照明工作台确认处置归档",
            rehearsal=is_rehearsal,
            disposed_at=now_str,
        )

        # Record underlying active RTU & lamp alarm IDs so Topology, Briefing, Overview & Agent Tools stay 100% synced!
        propagated_entries: list[tuple[str, int]] = []
        for rid in sorted(set(rtu_raw_ids)):
            propagated_entries.append((rid, 1))
        for lid in sorted(set(lamp_all_raw_ids)):
            propagated_entries.append((lid, 1))
            propagated_entries.append((f"LAMP-{lid}", 1))
        if propagated_entries:
            self._ledger.mark_alarms_disposed(
                propagated_entries,
                remark="照明工作台根因穿透归档",
                rehearsal=is_rehearsal,
                disposed_at=now_str,
            )

        if self._config.allow_live_control and self._config.api_base:
            uniq_rtu = sorted(set(rtu_raw_ids))
            uniq_lamp_rep = sorted(set(lamp_report_ids))
            if uniq_rtu or uniq_lamp_rep:
                client = self._smartweb_client()
                if uniq_rtu:
                    await client.post_form(
                        "/rHisHitchAlarm/setRtuConductStatusDisposed",
                        {"json": ",".join(uniq_rtu[:100])},
                        is_write=True,
                    )
                if uniq_lamp_rep:
                    await client.post_form(
                        "/lHitchAlarmReport/handlingAlarm",
                        {
                            "ids": ",".join(uniq_lamp_rep[:100]),
                            "json": {"remark": "AI工作台消警归档", "conductDate": now_str},
                        },
                        is_write=True,
                    )

        fresh = await self.get_canvas_alarms(filter="all")
        return {
            "disposed_count": disposed_count,
            "raw_archived": raw_archived,
            "rehearsal": is_rehearsal,
            "alarms": fresh,
        }

    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]:
        """Tab 5: ``smartlight.canvas.audit`` (all 96 roads, all 131 energy rows, live `:5100` paged totals)."""
        active_node = (health_node or "").strip() or None
        selected_spec: DiagnosisNodeSpec | None = DIAGNOSIS_NODE_BY_KEY.get(active_node) if active_node else None

        rate_rows, energy_rows, cab_rows, live_pages, node_detail_page = await asyncio.gather(
            self._sql.query(Q5_1_MULTI_DAY_RATES, max_rows=150, request_id="canvas-audit-q51"),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=200, request_id="canvas-audit-q52"),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="canvas-audit-cabs"),
            self._diag.get_live_node_pages(),
            (
                self._diag.get_paged(selected_spec.path, page_num=1, page_size=50)
                if (selected_spec is not None and selected_spec.node != "rtu_energy")
                else asyncio.sleep(0, result=None)
            ),
        )

        rate_ranking: list[dict[str, Any]] = []
        for r in rate_rows:
            open_pct = round(_to_float(r.get("latest_open_pct")), 2)
            online_pct = round(_to_float(r.get("latest_online_pct")), 2)
            unlit = _to_int(r.get("abnormal_close_count"))
            if open_pct < 80.0 or unlit >= 20:
                st = "critical"
            elif open_pct < 95.0 or unlit > 0:
                st = "warn"
            else:
                st = "ok"
            rate_ranking.append(
                {
                    "road": str(r.get("street_name") or ""),
                    "poles": _to_int(r.get("pole_count"), _to_int(r.get("lamp_count"))),
                    "open_rate_pct": open_pct,
                    "online_rate_pct": online_pct,
                    "unlit_count": unlit,
                    "status": st,
                }
            )

        energy_anomalies = [_format_energy_anomaly_row(r) for r in energy_rows]
        sql_energy_anom_cnt = sum(1 for x in energy_anomalies if x["flag"] in {"drop", "spike"})
        missing_upload_cnt = sum(1 for x in energy_anomalies if x["flag"] == "missing_upload")
        sql_coord_cnt = sum(1 for r in cab_rows if bool(r.get("coord_anomaly")))

        power_sample = live_pages.get("power_deviation")
        sample_pd_text = ""
        if power_sample and power_sample[0]:
            p0 = power_sample[0][0]
            sample_pd_text = (
                f"实测如{p0.get('灯杆编号')}额定{p0.get('额定功率(W)')}W实测{p0.get('实测功率(W)')}W，疑似驱动或灯珠老化"
            )

        health_cards: list[dict[str, Any]] = []
        for spec in FAST_DIAGNOSIS_NODES:
            if spec.node == "rtu_energy":
                cnt = sql_energy_anom_cnt
            elif spec.node == "coords_quality":
                c_page = live_pages.get("coords_quality")
                cnt = c_page[1] if (c_page is not None and c_page[1] > 0) else sql_coord_cnt
            else:
                n_page = live_pages.get(spec.node)
                cnt = n_page[1] if n_page is not None else 0

            if spec.node == "power_deviation" and sample_pd_text:
                desc = sample_pd_text
            elif spec.node == "rtu_energy" and missing_upload_cnt > 0:
                desc = f"{spec.default_desc}（另检出 {missing_upload_cnt} 台抄表未回传已单独归入待补抄）"
            else:
                desc = spec.default_desc

            health_cards.append(
                {
                    "node": spec.node,
                    "title": spec.title,
                    "count": cnt,
                    "severity": spec.severity,
                    "summary": desc,
                }
            )

        health_detail: dict[str, Any] | None = None
        if selected_spec is not None:
            detail_rows: list[dict[str, Any]] = []
            detail_total = 0
            if selected_spec.node == "rtu_energy":
                detail_rows = [
                    {
                        "RTU编号": x["rtu_code"],
                        "控制箱名称": x["name"],
                        "所属道路": x["road"],
                        "抄表日期": x["target_date"],
                        "前7日均电量(kWh)": x["prev_avg_kwh"],
                        "最新日电量(kWh)": x["latest_kwh"],
                        "变化率(%)": x["delta_pct"],
                        "状态说明": x["status_label"],
                    }
                    for x in energy_anomalies
                    if x["flag"] in {"drop", "spike"}
                ]
                detail_total = len(detail_rows)
            elif node_detail_page is not None:
                detail_rows = node_detail_page[0]
                detail_total = node_detail_page[1]
            elif selected_spec.node == "coords_quality" and sql_coord_cnt > 0:
                detail_rows = [
                    {
                        "RTU编号": str(c.get("rtu_code") or ""),
                        "控制箱名称": str(c.get("control_cabinet_name") or c.get("rtu_name") or ""),
                        "所属道路": str(c.get("street_name") or ""),
                        "GCJ经度": _to_float(c.get("gcj_lng")),
                        "GCJ纬度": _to_float(c.get("gcj_lat")),
                    }
                    for c in cab_rows
                    if bool(c.get("coord_anomaly"))
                ]
                detail_total = len(detail_rows)

            cols = list(detail_rows[0].keys()) if detail_rows else ["项目", "说明"]
            health_detail = {
                "node": selected_spec.node,
                "title": selected_spec.title,
                "columns": cols,
                "rows": detail_rows,
                "total_count": max(detail_total, len(detail_rows)),
            }

        return {
            "chart_mode": chart_mode,
            "rate_ranking": rate_ranking,
            "energy_anomalies": energy_anomalies,
            "health_cards": health_cards,
            "health_detail": health_detail,
        }

    async def export_canvas_xlsx(
        self,
        *,
        kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit"] = "repair_sheet",
        node: str | None = None,
    ) -> dict[str, Any]:
        """Tab 4 & 5: ``smartlight.canvas.export_xlsx`` (100% lossless full-table & full-page exports)."""
        today_str = self._now().date().isoformat()

        if kind == "repair_sheet":
            alarms_data = await self.get_canvas_alarms(filter="all")
            clusters = cast(list[dict[str, Any]], alarms_data.get("clusters") or [])
            export_items = [
                c
                for c in clusters
                if c.get("kind") != "recovered" and not c.get("recovered") and not c.get("disposed")
            ]
            columns = [
                "工单序号",
                "故障层级",
                "严重级别",
                "所属道路",
                "设备/RTU编号",
                "故障标题",
                "关联原始告警数",
                "代表故障灯杆",
                "AI根因研判与抢修建议",
                "处置状态",
            ]
            sev_cn = {"critical": "紧急", "high": "高", "medium": "中", "recovered": "已自愈"}
            kind_cn = {"cabinet": "配电箱/支路级根因", "lamp": "零散单灯故障"}
            rows = [
                {
                    "工单序号": idx,
                    "故障层级": kind_cn.get(str(c.get("kind")), "照明告警"),
                    "严重级别": sev_cn.get(str(c.get("severity")), "中"),
                    "所属道路": c.get("road") or "",
                    "设备/RTU编号": c.get("device_code") or "",
                    "故障标题": c.get("title") or "",
                    "关联原始告警数": _to_int(c.get("raw_count"), 1),
                    "代表故障灯杆": "、".join(cast(list[str], c.get("sample_poles") or [])),
                    "AI根因研判与抢修建议": c.get("evidence") or "",
                    "处置状态": "待派单消缺",
                }
                for idx, c in enumerate(export_items, start=1)
            ]
            return encode_xlsx_export_payload(
                filename=f"贺州照明现场抢修单_{today_str}.xlsx",
                sheet_title="贺州照明现场抢修单",
                columns=columns,
                rows=rows,
            )

        if kind == "subhealth_sheet":
            target_node = (node or "power_deviation").strip() or "power_deviation"
            spec = DIAGNOSIS_NODE_BY_KEY.get(target_node)

            if target_node == "rtu_energy":
                raw_energy = await self._sql.query(
                    Q5_2_DEDUP_ENERGY_ANOMALIES,
                    max_rows=200,
                    request_id="export-subhealth-energy",
                )
                formatted = [_format_energy_anomaly_row(r) for r in raw_energy]
                abn_rows = [
                    {
                        "RTU编号": x["rtu_code"],
                        "控制箱名称": x["name"],
                        "所属道路": x["road"],
                        "抄表日期": x["target_date"],
                        "前7日均电量(kWh)": x["prev_avg_kwh"],
                        "最新日电量(kWh)": x["latest_kwh"],
                        "变化率(%)": x["delta_pct"],
                        "状态说明": x["status_label"],
                    }
                    for x in formatted
                    if x["flag"] in {"drop", "spike", "missing_upload"}
                ]
                cols = ["RTU编号", "控制箱名称", "所属道路", "抄表日期", "前7日均电量(kWh)", "最新日电量(kWh)", "变化率(%)", "状态说明"]
                return encode_xlsx_export_payload(
                    filename=f"贺州照明亚健康整改台账_{today_str}.xlsx",
                    sheet_title="配电箱日用电量剧烈异动",
                    columns=cols,
                    rows=abn_rows,
                )

            if spec is not None:
                all_paged = await self._diag.get_all_paged(spec.path, page_size=100)
                if all_paged is not None and all_paged[0]:
                    d_rows = all_paged[0]
                    cols = [str(k) for k in d_rows[0].keys()]
                    return encode_xlsx_export_payload(
                        filename=f"贺州照明亚健康整改台账_{today_str}.xlsx",
                        sheet_title=spec.title,
                        columns=cols,
                        rows=d_rows,
                    )

            audit_data = await self.get_canvas_audit(health_node=target_node)
            detail = cast(dict[str, Any] | None, audit_data.get("health_detail"))
            if detail and detail.get("rows"):
                cols = [str(c) for c in cast(list[Any], detail.get("columns") or [])]
                d_rows = cast(list[dict[str, Any]], detail["rows"])
                title = str(detail.get("title") or "照明亚健康整改台账")
            else:
                cols = ["体检节点", "体检项", "异常数量", "严重级别", "整改说明"]
                cards = cast(list[dict[str, Any]], audit_data.get("health_cards") or [])
                d_rows = [
                    {
                        "体检节点": c.get("node"),
                        "体检项": c.get("title"),
                        "异常数量": c.get("count"),
                        "严重级别": c.get("severity"),
                        "整改说明": c.get("summary"),
                    }
                    for c in cards
                ]
                title = "贺州照明亚健康体检汇总"
            return encode_xlsx_export_payload(
                filename=f"贺州照明亚健康整改台账_{today_str}.xlsx",
                sheet_title=title,
                columns=cols,
                rows=d_rows,
            )

        # kind == "energy_audit" -> ALL 131 cabinets lossless!
        raw_energy = await self._sql.query(
            Q5_2_DEDUP_ENERGY_ANOMALIES,
            max_rows=200,
            request_id="export-energy-all",
        )
        e_rows = [_format_energy_anomaly_row(r) for r in raw_energy]
        columns = ["RTU编号", "控制箱名称", "所属道路", "抄表日期", "前7日日均电量(kWh)", "最新日电量(kWh)", "波动幅度(%)", "稽核标记"]
        rows = [
            {
                "RTU编号": r["rtu_code"],
                "控制箱名称": r["name"],
                "所属道路": r["road"],
                "抄表日期": r["target_date"],
                "前7日日均电量(kWh)": r["prev_avg_kwh"],
                "最新日电量(kWh)": "" if not r["has_reading"] else r["latest_kwh"],
                "波动幅度(%)": "" if not r["has_reading"] else r["delta_pct"],
                "稽核标记": r["status_label"],
            }
            for r in e_rows
        ]
        return encode_xlsx_export_payload(
            filename=f"贺州照明能耗稽核报表_{today_str}.xlsx",
            sheet_title="配电箱日用电异动稽核",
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


def _extract_midnight_schedule_baseline(plan_rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Derive active midnight (>=22:00 or <=05:00) dimming baseline ``(main_pct, aux_pct)`` from active schedules."""
    main_pct = 100
    aux_pct = 100
    for pr in plan_rows:
        st_raw = str(pr.get("start_time") or "").strip()
        hh = _hhmm_to_minutes(st_raw, -1) if st_raw else -1
        is_midnight_step = hh < 0 or hh >= 21 * 60 + 30 or hh <= 5 * 60
        if not is_midnight_step:
            continue
        act = str(pr.get("action_label") or "")
        if _to_int(pr.get("on_off_model")) == 3 or act in {"关灯", "隔杆关灯"}:
            pct = 0
        else:
            pct = max(0, min(100, _to_int(pr.get("dimming_pct"), 100)))
        effs = str(pr.get("target_effects") or "")
        if "主道" in effs:
            main_pct = min(main_pct, pct)
        if "辅道" in effs:
            aux_pct = min(aux_pct, pct)
        if not effs:
            main_pct = min(main_pct, pct)
            aux_pct = min(aux_pct, pct)
    return main_pct, aux_pct


def _format_energy_anomaly_row(r: dict[str, Any]) -> dict[str, Any]:
    anom = str(r.get("energy_anomaly_type") or "NORMAL")
    has_reading = bool(r.get("has_target_reading", anom != "MISSING_METER_UPLOAD"))
    if anom == "MISSING_METER_UPLOAD":
        flag = "missing_upload"
        label = "抄表未回传(待补抄)"
    elif anom == "DROP_GT_50PCT":
        flag = "drop"
        label = "电量骤降(>50%)"
    elif anom == "SPIKE_GT_50PCT":
        flag = "spike"
        label = "电量激增(>50%)"
    elif anom == "ZERO_METER_READING":
        flag = "normal"
        label = "零电量/停用"
    else:
        flag = "normal"
        label = "正常"
    return {
        "rtu_code": str(r.get("rtu_code") or r.get("control_cabinet_code") or ""),
        "name": str(r.get("control_cabinet_name") or r.get("rtu_name") or ""),
        "road": str(r.get("street_name") or ""),
        "target_date": str(r.get("target_date") or ""),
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

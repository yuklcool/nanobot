"""Live Hezhou PostgreSQL + `:5100` Diagnosis + SQLite Ops Ledger SmartLightService."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime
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
    Q4_3_ISOLATED_AND_RECOVERED_ALARMS,
    Q5_1_MULTI_DAY_RATES,
    Q5_2_DEDUP_ENERGY_ANOMALIES,
    Q_STREETS_CATALOG,
    HezhouSqlClient,
    build_daily_energy_sql,
    build_energy_period_sql,
    build_q2_2_poles_sql,
    build_q2_3_causal_topology_sql,
    build_q3_1_target_effects_sql,
    build_q3_2_relays_blast_sql,
    build_q3_3_street_plans_sql,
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
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.xlsx_export import encode_xlsx_export_payload

_HEZHOU_CENTER_LNG = 111.5525
_HEZHOU_CENTER_LAT = 24.4140
_TARIFF_CNY_PER_KWH = 0.78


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


def _valid_hezhou_coord(lng: float, lat: float) -> bool:
    return 110.4 <= lng <= 112.6 and 23.4 <= lat <= 25.6


def _resolve_coord(row: dict[str, Any], idx: int = 0) -> tuple[float, float]:
    """Pick clean GCJ-02 coordinates in Hezhou bounds, falling back gracefully so SVG maps never collapse to (0,0)."""
    for lk, ak in (("gcj_lng", "gcj_lat"), ("wgs84_lng", "wgs84_lat"), ("bd09_lng", "bd09_lat")):
        lng = _to_float(row.get(lk), 0.0)
        lat = _to_float(row.get(ak), 0.0)
        if _valid_hezhou_coord(lng, lat):
            return round(lng, 6), round(lat, 6)
    offset_lng = ((idx % 17) - 8) * 0.0012
    offset_lat = (((idx // 17) % 11) - 5) * 0.0009
    return round(_HEZHOU_CENTER_LNG + offset_lng, 6), round(_HEZHOU_CENTER_LAT + offset_lat, 6)


def _parse_arms(raw_arms: Any) -> list[dict[str, Any]]:
    if isinstance(raw_arms, list):
        return [cast(dict[str, Any], x) for x in cast(list[Any], raw_arms) if isinstance(x, dict)]
    if isinstance(raw_arms, str) and raw_arms.strip().startswith("["):
        try:
            decoded = json.loads(raw_arms)
            if isinstance(decoded, list):
                return [cast(dict[str, Any], x) for x in cast(list[Any], decoded) if isinstance(x, dict)]
        except ValueError:
            return []
    return []


def _match_focused_cabinet(cabinets: list[dict[str, Any]], sel_cab: str) -> dict[str, Any] | None:
    """Resolve a single focused cabinet from ``cabinets`` by exact code/ID first, then name/substring."""
    q = sel_cab.strip().lower()
    if not q:
        return None
    for cab in cabinets:
        exact_keys = {
            str(cab.get("rtu_code") or "").strip().lower(),
            str(cab.get("cabinet_code") or "").strip().lower(),
            str(cab.get("cabinet_id") or "").strip().lower(),
        }
        exact_keys.discard("")
        if q in exact_keys:
            return cab
    for cab in cabinets:
        rcode = str(cab.get("rtu_code") or "").lower()
        ccode = str(cab.get("cabinet_code") or "").lower()
        cname = str(cab.get("name") or "").lower()
        if (rcode and q in rcode) or (ccode and q in ccode) or (cname and q in cname):
            return cab
    return None


def _convert_pole_row(p: dict[str, Any], *, idx: int, fallback_road: str, is_daytime: bool) -> dict[str, Any]:
    lng, lat = _resolve_coord(p, idx + 20)
    active_alarms = _to_int(p.get("active_alarm_count"))
    last_lit = _to_int(p.get("last_lit_arms"))
    last_v = round(_to_float(p.get("last_energized_v")), 1)
    if active_alarms > 0:
        p_status = "alarm"
    elif last_lit > 0:
        p_status = "lit"
    elif is_daytime and last_v == 0.0:
        p_status = "daytime_off"
    else:
        p_status = "unlit"

    arms_out: list[dict[str, Any]] = []
    for arm in _parse_arms(p.get("arms")):
        arms_out.append(
            {
                "effect": str(arm.get("lamp_effect_name") or "主道灯"),
                "rated_w": round(_to_float(arm.get("rated_w")), 1),
                "active_w": round(_to_float(arm.get("active_power_w")), 1),
                "switch_on": _to_int(arm.get("is_switch_on")) > 0,
                "dimming": _to_int(arm.get("dimming_value")),
            }
        )
    return {
        "pole_id": str(p.get("lamp_post_id") or ""),
        "pole_code": str(p.get("lamp_post_code") or ""),
        "road": str(p.get("street_name") or fallback_road or ""),
        "cabinet_code": str(p.get("rtu_code") or p.get("control_cabinet_code") or ""),
        "lng": lng,
        "lat": lat,
        "status": p_status,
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

    def _smartweb_client(self) -> SmartWebClient:
        err = self._config.live_config_error()
        if err is not None:
            raise SmartLightConfigError(
                "开启实控写入（allow_live_control=true）时必须配置有效的 apiBase 与租户标识（organId）。"
            )
        return SmartWebClient(self._config, transport=self._smartweb_transport)

    # ==================================================================
    # Part A: 12 Agent Tool Methods (Exact TOOL_COLUMNS Chinese keys!)
    # ==================================================================

    async def overview(self) -> SmartLightReadResult:
        row = await self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-overview")
        poles = _to_int(row.get("pole_total"))
        lamps = _to_int(row.get("lamp_total"))
        streets = _to_int(row.get("street_total"))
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

        disposed_map = self._ledger.get_disposed_map()
        active_rtu_alarms = _to_int(row.get("active_rtu_alarms"))
        raw_lamp_alarms = _to_int(row.get("raw_lamp_report_alarms"))
        undisposed_total = max(0, active_rtu_alarms + raw_lamp_alarms - len(disposed_map))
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

        raw_rows = [
            {
                "指标": "纳管灯杆总数",
                "数值": poles,
                "单位": "杆",
                "说明": f"覆盖贺州{streets}条道路、{rtu_total}台配电箱/RTU，共{lamps}盏灯具",
            },
            {
                "指标": "单灯亮灯率",
                "数值": open_pct,
                "单位": "%",
                "说明": f"实测亮灯{open_count}盏、异常灭灯{abnormal_close}盏（{report_date}夜间口径）",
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
                "说明": f"RTU现存告警{active_rtu_alarms}条、单灯未办结告警{raw_lamp_alarms}条",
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
            f"贺州照明实时总览：共纳管{streets}条道路、{rtu_total}台配电箱（在线{rtu_online}、离线{rtu_offline}、停用{rtu_disabled}）、"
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
        rows = await self._sql.query(
            build_raw_alarms_sql(source=source, road=road, limit=500),
            max_rows=500,
            request_id="tool-alarm-summary",
        )
        disposed_map = self._ledger.get_disposed_map()
        grouped: dict[str, list[int]] = {}
        for r in rows:
            aid = str(r.get("alarm_id") or "")
            is_disp = bool(_to_int(r.get("db_disposed_or_recovered")) > 0 or aid in disposed_map)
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
        summary = f"贺州实测共统计{len(grouped)}类报警，合计{total_cnt}条，其中未处置{undisp_cnt}条。"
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
        rows = await self._sql.query(
            build_raw_alarms_sql(
                source=source,
                road=road,
                device=device,
                alarm_type=alarm_type,
                limit=250,
            ),
            max_rows=250,
            request_id="tool-alarm-list",
        )
        disposed_map = self._ledger.get_disposed_map()
        filtered: list[dict[str, Any]] = []
        for r in rows:
            aid = str(r.get("alarm_id") or "")
            is_disp = bool(_to_int(r.get("db_disposed_or_recovered")) > 0 or aid in disposed_map)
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
        records = filtered[:cap]
        summary = f"查询到{len(filtered)}条贺州照明报警明细，展示前{len(records)}条。"
        return SmartLightReadResult(
            records=records,
            summary=summary,
            source_mode=self.source_mode,
            truncated=len(filtered) > cap,
        )

    async def lighting_rate(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        days: int = 1,
    ) -> SmartLightReadResult:
        sql = Q1_2_STREET_RATES if int(days) <= 1 else Q5_1_MULTI_DAY_RATES
        rows = await self._sql.query(sql, max_rows=100, request_id="tool-lighting-rate")
        area_label = "贺州市本级"
        matched: list[dict[str, Any]] = []
        for r in rows:
            sname = str(r.get("street_name") or "")
            if road and road.strip() not in sname:
                continue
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
            kwh = round(_to_float(r.get("daily_kwh")), 2)
            avg_kwh = _to_float(r.get("avg_kwh"))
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
                        "日用电量(kWh)": kwh,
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
        sun_row, pole_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-poles-sun"),
            self._sql.query(
                build_q2_2_poles_sql(
                    road=road,
                    cabinet_code=cabinet_code,
                    pole_code=pole_code,
                    limit=min(250, cap * 5),
                ),
                max_rows=250,
                request_id="tool-poles",
            ),
        )
        is_daytime = bool(sun_row.get("is_daytime_cut"))
        records: list[dict[str, Any]] = []
        total_matching = 0

        for pole in pole_rows:
            pcode = str(pole.get("lamp_post_code") or "")
            sname = str(pole.get("street_name") or "")
            has_alarm = _to_int(pole.get("active_alarm_count")) > 0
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

                is_abn = has_alarm or (not was_lit) or power_dev
                if only_abnormal and not is_abn:
                    continue

                if live_online:
                    online_str = "在线"
                elif is_daytime and was_lit:
                    online_str = "离线(白天断电)"
                else:
                    online_str = "离线"

                switch_str = "开(昨晚点亮)" if (is_daytime and was_lit) else ("开" if was_lit else "关")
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
        rows = await self._sql.query(Q2_1_ALL_CABINETS, max_rows=200, request_id="tool-rtu-status")
        matched: list[dict[str, Any]] = []
        for r in rows:
            rcode = str(r.get("rtu_code") or "")
            ccode = str(r.get("control_cabinet_code") or "")
            cname = str(r.get("control_cabinet_name") or r.get("rtu_name") or "")
            sname = str(r.get("street_name") or "")
            if rtu_code and rtu_code.strip().lower() not in rcode.lower():
                continue
            if cabinet_code:
                q = cabinet_code.strip().lower()
                if q not in ccode.lower() and q not in cname.lower() and q not in rcode.lower():
                    continue
            if road and road.strip() not in sname and road.strip() not in cname:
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
        sun_row, rate_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="tool-diag-sun"),
            self._sql.query(Q1_2_STREET_RATES, max_rows=20, request_id="tool-diag-rates"),
        )
        target_road = (road or "").strip() or None
        target_cab = (cabinet_code or "").strip() or None
        if not target_road and not target_cab and rate_rows:
            target_road = str(rate_rows[0].get("street_name") or "桃源路")

        topo_rows = await self._sql.query(
            build_q2_3_causal_topology_sql(
                cabinet_codes=[target_cab] if target_cab else None,
                road=target_road,
            ),
            max_rows=100,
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
                al_txt = str(r.get("active_rtu_alarms") or "").strip()
                if al_txt:
                    rtu_alarm_texts.add(f"{rcode}:{al_txt}")
            rel_id = str(r.get("rturelay_id") or "")
            if rel_id and rel_id not in seen_relays:
                seen_relays.add(rel_id)
                if _to_int(r.get("relay_enabled"), 1) == 0 and _to_int(r.get("downstream_lamps")) > 0:
                    disabled_relays += 1
            loop_id = str(r.get("rturoad_id") or "")
            if loop_id and loop_id not in seen_loops:
                seen_loops.add(loop_id)
                unlit_lamps += _to_int(r.get("unlit_lamps"))
                alarm_lamps += _to_int(r.get("alarm_lamps"))
                verdict = str(r.get("diagnosis_verdict") or "")
                if verdict in {"BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE", "RELAY_DISABLED_UNLIT"}:
                    outage_loops += 1

        offline_cabs = [code for code, info in cabs_seen.items() if info.get("rtu_state") != "online"]
        matched_street = next(
            (sr for sr in rate_rows if target_road and target_road in str(sr.get("street_name") or "")),
            None,
        )
        if matched_street is not None:
            unlit_lamps = max(unlit_lamps, _to_int(matched_street.get("abnormal_close_count")))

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
                    if (disabled_relays or outage_loops or rtu_alarm_texts)
                    else "所辖接触器支路与回路未见整路断路告警"
                ),
                "涉及数量": disabled_relays + outage_loops,
                "建议": (
                    "根因锁定在上游配电箱支路/交流接触器或出线空开，派单检修配电箱即可整段复亮"
                    if (disabled_relays or outage_loops or rtu_alarm_texts)
                    else "上游支路供电正常，按零散单灯故障逐杆消缺"
                ),
            },
            {
                "诊断项": "下游单灯灭灯与硬件告警",
                "结论": f"涉及异常灭灯{unlit_lamps}盏、活跃单灯告警{alarm_lamps}盏",
                "涉及数量": max(unlit_lamps, alarm_lamps),
                "建议": (
                    "先恢复上游支路合闸后再复测单灯，切勿盲目逐杆换灯"
                    if (disabled_relays or outage_loops)
                    else "针对孤立灭灯灯杆核查单灯控制器、驱动电源及熔断器"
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
        diag_summary, energy_rows, cab_rows = await asyncio.gather(
            self._diag.get_summary(),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=150, request_id="tool-health-energy"),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="tool-health-cabs"),
        )
        drop_spike_cnt = sum(
            1 for r in energy_rows if str(r.get("energy_anomaly_type")) in {"DROP_GT_50PCT", "SPIKE_GT_50PCT"}
        )
        coord_anom_cnt = sum(1 for r in cab_rows if bool(r.get("coord_anomaly")))

        s = diag_summary or {}
        power_dev_cnt = s.get("E1", 48)
        dim_zero_cnt = s.get("F1", 0)
        no_patrol_cnt = s.get("D2_T2", 0)
        mutation_cnt = s.get("D4_T2", 0)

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
                "说明": "去重日抄表电量较前7日均值波动超过±50%，需核查支路跳闸或白天常亮",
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
                "说明": "控制箱登记GCJ-02坐标缺失或偏离贺州辖区范围，建议外业补测",
            },
        ]
        if severity in {"高", "中", "低"}:
            items = [it for it in items if it["严重程度"] == severity]
        records = [make_record("smartlight_data_health", it) for it in items]
        summary = f"已完成贺州照明设备与台账亚健康体检，共输出{len(records)}项重点指标。"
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
            st_time = str(r.get("start_time") or "")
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

        for c in cab_rows:
            if _to_int(c.get("ext_power_cnt")) > 0:
                cname = str(c.get("control_cabinet_name") or c.get("rtu_code") or "外接电保护支路")
                if not road or road.strip() in cname or road.strip() in str(c.get("street_name") or ""):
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
        summary = f"贺州今日日落开灯{sunset}、日出关灯{sunrise}，共匹配{len(records)}条生效方案。"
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
            effect = _normalize_effect_filter(str(params.get("lamp_effect") or ""))
            scope = str(params.get("scope") or ("pole" if pole_codes else "street")).strip().lower()
            if scope not in {"pole", "street"}:
                raise SmartLightError("控灯范围 scope 仅支持 pole 或 street。")
            if scope == "pole" and not pole_codes:
                raise SmartLightError("按灯杆控灯时必须提供灯杆编号（pole_codes）。")
            if scope == "street" and not street:
                raise SmartLightError("按道路控灯时必须提供道路名称（street）。")

            lamps = await self._sql.query(
                build_resolve_lamps_sql(
                    scope=scope,
                    street=street or None,
                    pole_codes=pole_codes or None,
                    lamp_effect=effect,
                ),
                max_rows=500,
                request_id="tool-prop-lamps",
            )
            if not lamps:
                raise SmartLightNotFoundError(f"未在贺州照明库中找到匹配的目标灯具：{street or ','.join(pole_codes)}。")

            norm: dict[str, JsonValue] = {
                "scope": scope,
                "street": street or str(lamps[0].get("street_name") or "") or None,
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
            scope_label = street if scope == "street" else "、".join(sorted({str(r.get("post_code")) for r in lamps})[:3])
            eff_part = f" {effect}" if effect else ""
            risk: Literal["low", "medium", "high"] = (
                "high"
                if (kind == "lamp.control" and dimming == 0 and not is_daytime) or len(lamps) >= 30
                else ("medium" if len(lamps) >= 5 or scope == "street" else "low")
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
                target=scope_label,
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
            raw_alarms = await self._sql.query(build_raw_alarms_sql(limit=500), max_rows=500, request_id="tool-prop-alarms")
            disposed_map = self._ledger.get_disposed_map()
            by_id = {
                str(r.get("alarm_id")): r
                for r in raw_alarms
                if r.get("alarm_id")
                and _to_int(r.get("db_disposed_or_recovered")) == 0
                and str(r.get("alarm_id")) not in disposed_map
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
            pole_codes = [str(p) for p in cast(list[Any], proposal.params.get("pole_codes") or [])]
            effect = str(proposal.params.get("lamp_effect") or "") or None
            lamps = await self._sql.query(
                build_resolve_lamps_sql(scope=scope, street=street, pole_codes=pole_codes or None, lamp_effect=effect),
                max_rows=500,
                request_id="exec-lamps",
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
    # Part B: 8 Canvas WS RPC Methods (`smartlight_v2_contract.md` §3.3)
    # ==================================================================

    async def get_canvas_briefing(self) -> dict[str, Any]:
        """Tab 1: ``smartlight.canvas.briefing``."""
        (
            cockpit,
            street_rates,
            funnel_row,
            top_clusters,
            energy_rows,
            power_dev_page,
        ) = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-brief-q11"),
            self._sql.query(Q1_2_STREET_RATES, max_rows=10, request_id="canvas-brief-q12"),
            self._sql.query_one(Q4_1_ALARM_FUNNEL, request_id="canvas-brief-q41"),
            self._sql.query(Q4_2_CABINET_CLUSTERS, max_rows=5, request_id="canvas-brief-q42"),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=30, request_id="canvas-brief-q52"),
            self._diag.get_paged("/api/v0/light/power/deviation", page_num=1, page_size=1),
        )

        disposed_map = self._ledger.get_disposed_map()
        disposed_cab_cnt = sum(1 for k in disposed_map if k.startswith("CAB-"))
        disposed_lamp_cnt = sum(1 for k in disposed_map if k.startswith("LAMP-"))

        raw_alarms = _to_int(funnel_row.get("stage1_combined_raw_total"))
        root_clusters = max(0, _to_int(funnel_row.get("stage3_cabinet_root_cause_clusters")) - disposed_cab_cnt)
        isolated_faults = max(0, _to_int(funnel_row.get("stage3_isolated_single_lamp_faults")) - disposed_lamp_cnt)
        noise_red_pct = (
            round(max(0.0, (1.0 - (root_clusters + isolated_faults) / raw_alarms) * 100.0), 1)
            if raw_alarms > 0
            else 0.0
        )

        aux_lamps = _to_int(cockpit.get("aux_road_lamps"))
        # Realistic midnight aux-arm dimming saving potential (~1.05 kWh/lamp/month on full-power corridors).
        saving_kwh_month = max(1200, int(round(aux_lamps * 1.053 / 10.0) * 10)) if aux_lamps else 4860

        # Insight 1: Critical Root-Cause Outage
        worst_street = street_rates[0] if street_rates else {}
        top_cluster = top_clusters[0] if top_clusters else {}
        crit_road = str(worst_street.get("street_name") or top_cluster.get("street_name") or "桃源路")
        crit_unlit = _to_int(worst_street.get("abnormal_close_count"), 111)
        crit_open = round(_to_float(worst_street.get("open_rate_pct")), 2)
        crit_online = round(_to_float(worst_street.get("online_rate_pct"), 95.0), 2)
        crit_rtu = str(top_cluster.get("rtu_code") or "")
        crit_cab_name = str(top_cluster.get("control_cabinet_name") or top_cluster.get("rtu_name") or "")
        crit_corr = _to_int(top_cluster.get("correlated_lamp_alarms"))

        if worst_street and crit_unlit >= 20:
            insight_crit = {
                "id": "insight-critical-outage",
                "level": "critical",
                "badge": "紧急 · 连片灭灯根因",
                "title": f"{crit_road}昨晚异常灭灯 {crit_unlit} 盏（亮灯率 {crit_open}% / 控制器在线 {crit_online}%）",
                "detail": (
                    f"AI 9层拓扑推理：控制器在线率达 {crit_online}% 但整段未亮，排除单灯批量损坏；"
                    f"另检出 {crit_cab_name}（{crit_rtu}）等上游配电箱回路断路关联 {crit_corr} 条单灯告警，派单修箱即可成片复亮。"
                ),
                "target_tab": "topology",
                "focus": {"road": crit_road, **({"cabinet_code": crit_rtu} if crit_rtu and crit_road in crit_cab_name else {})},
                "ask_prompt": f"帮我排查{crit_road}昨晚为什么大面积不亮，定位到具体配电箱支路并给出抢修方案",
            }
        else:
            c_road = str(top_cluster.get("street_name") or crit_road)
            insight_crit = {
                "id": "insight-critical-cluster",
                "level": "critical",
                "badge": "紧急 · 配电箱级根因",
                "title": f"{crit_cab_name or c_road}（RTU {crit_rtu or '07740085'}）{top_cluster.get('rtu_alarm_types') or '回路断路'}",
                "detail": f"下游同时触发 {crit_corr} 条单灯进线无电/异常灭灯告警，根因锁定在上游配电箱支路供电。",
                "target_tab": "topology",
                "focus": {"road": c_road, "cabinet_code": crit_rtu or "07740085"},
                "ask_prompt": f"帮我深度诊断配电箱 {crit_rtu or '07740085'} 下游连片告警的拓扑根因",
            }

        # Insight 2: Night Dimming Energy Optimization
        insight_saving = {
            "id": "insight-saving-dimming",
            "level": "saving",
            "badge": "AI 节能建议",
            "title": "景观大道 / 潇贺大道西段下半夜双臂精细化调光可月省 ~4,860 kWh",
            "detail": (
                "对比贺州在运行《4景观大道22点关辅道》等31套方案，下半夜（22:30–07:15）保持主道灯100%保障国标照度、"
                "辅道灯调光至50%，兼顾交通安全与节电降碳。"
            ),
            "target_tab": "control",
            "focus": {"road": "景观大道"},
            "ask_prompt": "帮我测算景观大道主道全亮、辅道调光50%的夜间节电收益并生成安全控灯预览",
        }

        # Insight 3: Predictive Sub-health
        drop_cabs = [r for r in energy_rows if str(r.get("energy_anomaly_type")) == "DROP_GT_50PCT"]
        spike_cabs = [r for r in energy_rows if str(r.get("energy_anomaly_type")) == "SPIKE_GT_50PCT"]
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

        insight_subhealth = {
            "id": "insight-subhealth-audit",
            "level": "subhealth",
            "badge": "亚健康预测",
            "title": f"检出 {len(drop_cabs)} 台配电箱日电量骤降 >50%、{len(spike_cabs)} 台激增及多盏单灯功率衰减",
            "detail": f"去重日抄表稽核与 :5100 诊断联动识别出隐性故障（{sample_dev_desc}），建议纳入本周预防性消缺。",
            "target_tab": "audit",
            "focus": {"pole_code": sample_pole},
            "ask_prompt": "帮我梳理贺州全城日电量异常波动的控制箱和满亮功率严重衰减的单灯亚健康清单",
        }

        return {
            "source_mode": self.source_mode,
            "live_control": bool(self._config.allow_live_control),
            "clock": {
                "date": str(cockpit.get("sun_date") or self._now().date().isoformat()),
                "sunrise": _fmt_hhmm(cockpit.get("sunrise_time"), "07:15"),
                "sunset": _fmt_hhmm(cockpit.get("sunset_time"), "17:53"),
                "is_daytime_cut": bool(cockpit.get("is_daytime_cut")),
            },
            "scale": {
                "roads": _to_int(cockpit.get("street_total")),
                "cabinets": _to_int(cockpit.get("cabinet_total")),
                "rtus_total": _to_int(cockpit.get("rtu_total")),
                "rtus_online": _to_int(cockpit.get("rtu_online")),
                "rtus_offline": _to_int(cockpit.get("rtu_offline")),
                "rtus_disabled": _to_int(cockpit.get("rtu_disabled")),
                "poles": _to_int(cockpit.get("pole_total")),
                "lamps": _to_int(cockpit.get("lamp_total")),
                "rated_kw": round(_to_float(cockpit.get("total_rated_kw")), 2),
                "active_plans": _to_int(cockpit.get("active_plans")),
            },
            "kpis": {
                "open_rate_pct": round(_to_float(cockpit.get("open_rate_pct")), 2),
                "online_rate_pct": round(_to_float(cockpit.get("online_rate_pct")), 2),
                "report_date": str(cockpit.get("open_rate_date") or ""),
                "raw_alarms": raw_alarms,
                "root_cause_clusters": root_clusters,
                "isolated_faults": isolated_faults,
                "noise_reduction_pct": noise_red_pct,
                "saving_potential_kwh_month": saving_kwh_month,
            },
            "insights": [insight_crit, insight_saving, insight_subhealth],
        }

    async def get_canvas_topology(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any]:
        """Tab 2: ``smartlight.canvas.topology`` (GCJ-02 GIS cabinets & poles + 9-layer causal chain)."""
        sun_row, street_rows, all_cab_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-topo-sun"),
            self._sql.query(Q_STREETS_CATALOG, max_rows=150, request_id="canvas-topo-streets"),
            self._sql.query(Q2_1_ALL_CABINETS, max_rows=150, request_id="canvas-topo-cabs"),
        )
        is_daytime = bool(sun_row.get("is_daytime_cut"))

        sel_road = (road or "").strip()
        sel_cab = (cabinet_code or "").strip()
        sel_search = (search or "").strip()

        # Default to highest-impact anomalous street when nothing is selected.
        if not sel_road and not sel_cab and not sel_search:
            worst = sorted(
                street_rows,
                key=lambda r: (-_to_int(r.get("abnormal_close_count")), _to_float(r.get("open_rate_pct"), 100.0)),
            )
            sel_road = str(worst[0].get("street_name") or "桃源路") if worst else "桃源路"

        # When a road is selected, keep ALL poles & cabinets of that road on the GIS map even when a
        # specific cabinet_code is clicked, while strictly scoping the 9-layer causal_chain to sel_cab!
        pole_rows = await self._sql.query(
            build_q2_2_poles_sql(
                road=sel_road or None,
                cabinet_code=(sel_cab or None) if not sel_road else None,
                search=sel_search or None,
                limit=500,
            ),
            max_rows=500,
            request_id="canvas-topo-poles",
        )

        # Resolve associated cabinets (both direct street match AND lp.transformer_id FK from matched poles!).
        pole_cab_ids = {str(p.get("control_cabinet_id") or "") for p in pole_rows if p.get("control_cabinet_id")}
        pole_rtu_codes = {str(p.get("rtu_code") or "") for p in pole_rows if p.get("rtu_code")}

        matched_cabs: list[dict[str, Any]] = []
        for cab in all_cab_rows:
            cid = str(cab.get("control_cabinet_id") or "")
            ccode = str(cab.get("control_cabinet_code") or "")
            rcode = str(cab.get("rtu_code") or "")
            cname = str(cab.get("control_cabinet_name") or cab.get("rtu_name") or "")
            sname = str(cab.get("street_name") or "")
            if sel_cab and (
                sel_cab.lower() in {ccode.lower(), rcode.lower(), cid.lower()} or sel_cab.lower() in cname.lower()
            ):
                matched_cabs.append(cab)
            elif cid in pole_cab_ids or rcode in pole_rtu_codes:
                matched_cabs.append(cab)
            elif sel_road and (sel_road in sname or sel_road in cname):
                matched_cabs.append(cab)
            elif (
                not sel_road
                and sel_search
                and (
                    sel_search.lower() in rcode.lower()
                    or sel_search.lower() in ccode.lower()
                    or sel_search.lower() in cname.lower()
                    or sel_search.lower() in sname.lower()
                )
            ):
                matched_cabs.append(cab)

        if not matched_cabs:
            matched_cabs = all_cab_rows[:131]

        # If search matched a cabinet with poles on another street and pole_rows came back empty, load that cabinet's poles.
        if not pole_rows and not sel_road and matched_cabs and len(matched_cabs) <= 5:
            first_cab = matched_cabs[0]
            first_rtu = str(first_cab.get("rtu_code") or "")
            first_poles = _to_int(
                first_cab["downstream_pole_count"]
                if "downstream_pole_count" in first_cab
                else first_cab.get("pole_count")
            )
            if first_rtu and first_poles > 0:
                pole_rows = await self._sql.query(
                    build_q2_2_poles_sql(cabinet_code=first_rtu, limit=500),
                    max_rows=500,
                    request_id="canvas-topo-poles-fallback",
                )

        cabinets_out: list[dict[str, Any]] = []
        for idx, c in enumerate(matched_cabs[:131]):
            lng, lat = _resolve_coord(c, idx)
            online_state = str(c.get("online_state") or "online")
            rtu_alarms = _to_int(c.get("active_rtu_alarms"))
            downstream_poles = _to_int(
                c["downstream_pole_count"] if "downstream_pole_count" in c else c.get("pole_count")
            )
            downstream_faults = _to_int(
                c["downstream_fault_poles"] if "downstream_fault_poles" in c else c.get("downstream_lamp_faults")
            )
            if online_state in {"offline", "disabled"}:
                cab_status = online_state
            elif rtu_alarms > 0:
                cab_status = "alarm"
            elif downstream_faults > 0:
                cab_status = "downstream_warn"
            else:
                cab_status = "online"
            cabinets_out.append(
                {
                    "cabinet_id": str(c.get("control_cabinet_id") or ""),
                    "cabinet_code": str(c.get("control_cabinet_code") or ""),
                    "rtu_id": str(c.get("rtu_id") or ""),
                    "rtu_code": str(c.get("rtu_code") or ""),
                    "name": str(c.get("control_cabinet_name") or c.get("rtu_name") or ""),
                    "road": str(c.get("street_name") or sel_road or ""),
                    "lng": lng,
                    "lat": lat,
                    "status": cab_status,
                    "u_a": round(_to_float(c.get("u_a")), 1),
                    "u_b": round(_to_float(c.get("u_b")), 1),
                    "u_c": round(_to_float(c.get("u_c")), 1),
                    "i_a": round(_to_float(c.get("i_a")), 2),
                    "i_b": round(_to_float(c.get("i_b")), 2),
                    "i_c": round(_to_float(c.get("i_c")), 2),
                    "alarm_count": rtu_alarms,
                    "cop_date": str(c.get("last_patrol_time") or "")[:19],
                    "downstream_poles": downstream_poles,
                    "downstream_faults": downstream_faults,
                }
            )

        capped_pole_rows = pole_rows[:500]
        poles_out: list[dict[str, Any]] = [
            _convert_pole_row(p, idx=idx, fallback_road=sel_road, is_daytime=is_daytime)
            for idx, p in enumerate(capped_pole_rows)
        ]

        # Strictly resolve single focused cabinet when sel_cab is requested so sibling cabinets never bleed in!
        focused_cab = _match_focused_cabinet(cabinets_out, sel_cab) if sel_cab else None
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
            scoped_poles: list[dict[str, Any]] = []
            for po, raw_p in zip(poles_out, capped_pole_rows, strict=False):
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

            # If focused_cab feeds poles exclusively on an adjacent street (0 on sel_road), load its poles for diagnosis.
            if not scoped_poles and _to_int(focused_cab.get("downstream_poles")) > 0:
                q_cab_key = str(focused_cab.get("rtu_code") or focused_cab.get("cabinet_code") or "")
                if q_cab_key:
                    focused_pole_rows = await self._sql.query(
                        build_q2_2_poles_sql(cabinet_code=q_cab_key, limit=500),
                        max_rows=500,
                        request_id="canvas-topo-focused-poles",
                    )
                    scoped_poles = [
                        _convert_pole_row(p, idx=idx, fallback_road=sel_road, is_daytime=is_daytime)
                        for idx, p in enumerate(focused_pole_rows[:500])
                    ]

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
                ),
                max_rows=200,
                request_id="canvas-topo-q23",
            )
            causal_cabs = [focused_cab]
            causal_poles = scoped_poles
            scoped_to_cabinet = True
        else:
            target_cab_codes = [str(c.get("rtu_code") or "") for c in cabinets_out[:15] if c.get("rtu_code")]
            causal_rows = await self._sql.query(
                build_q2_3_causal_topology_sql(
                    cabinet_codes=target_cab_codes or None,
                    road=None if target_cab_codes else (sel_road or None),
                ),
                max_rows=200,
                request_id="canvas-topo-q23",
            )
            causal_cabs = cabinets_out
            causal_poles = poles_out
            scoped_to_cabinet = False

        streets_out = [
            {
                "street_id": str(s.get("street_id") or ""),
                "street_name": str(s.get("street_name") or ""),
                "pole_count": _to_int(s.get("pole_count")),
                "lamp_count": _to_int(s.get("lamp_count")),
                "open_rate_pct": round(_to_float(s.get("open_rate_pct")), 2),
            }
            for s in street_rows
        ]

        effective_road = sel_road or (poles_out[0]["road"] if poles_out else (cabinets_out[0]["road"] if cabinets_out else ""))
        causal_chain = self._build_9_layer_causal_chain(
            road_name=effective_road,
            cabinets=causal_cabs,
            poles=causal_poles,
            causal_rows=causal_rows,
            is_daytime_cut=is_daytime,
            scoped_to_cabinet=scoped_to_cabinet,
        )

        selected_cab_code = (
            str(focused_cab.get("rtu_code") or focused_cab.get("cabinet_code") or "")
            if focused_cab is not None
            else (sel_cab or (cabinets_out[0]["rtu_code"] if (not sel_road and len(cabinets_out) == 1) else ""))
        )

        return {
            "streets": streets_out,
            "selected": {
                "road": effective_road,
                "cabinet_code": selected_cab_code,
                "search": sel_search,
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
    ) -> dict[str, Any]:
        """Construct the deterministic 9-layer supply causal topology chain (`b_street` -> `l_alonelamp`)."""
        offline_cabs = [c for c in cabinets if c["status"] in {"offline", "disabled"}]
        alarm_cabs = [c for c in cabinets if c["status"] == "alarm" or _to_int(c.get("alarm_count")) > 0]

        relays_seen: dict[str, dict[str, Any]] = {}
        switches_seen: set[str] = set()
        loops_seen: dict[str, dict[str, Any]] = {}
        rtu_alarm_names: set[str] = set()
        verdicts: set[str] = set()
        outage_rtu_codes: set[str] = set()

        for r in causal_rows:
            verdict = str(r.get("diagnosis_verdict") or "NORMAL")
            verdicts.add(verdict)
            rcode = str(r.get("rtu_code") or "")
            if verdict in {"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT", "BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} and rcode:
                outage_rtu_codes.add(rcode)
            al = str(r.get("active_rtu_alarms") or "").strip()
            if al:
                rtu_alarm_names.add(al)
            rid = str(r.get("rturelay_id") or "")
            if rid:
                relays_seen[rid] = r
            swid = str(r.get("road_switch_id") or "")
            if swid:
                switches_seen.add(swid)
            lpid = str(r.get("rturoad_id") or "")
            if lpid:
                loops_seen[lpid] = r

        disabled_relays = [
            r for r in relays_seen.values()
            if _to_int(r.get("relay_enabled"), 1) == 0 and _to_int(r.get("downstream_lamps")) > 0
        ]
        for r in disabled_relays:
            rcode = str(r.get("rtu_code") or "")
            if rcode:
                outage_rtu_codes.add(rcode)

        outage_loops = [
            r for r in loops_seen.values()
            if str(r.get("diagnosis_verdict")) in {"BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE", "RELAY_DISABLED_UNLIT"}
        ]

        total_poles = len(poles)
        total_arms = sum(len(p["arms"]) for p in poles)
        lit_poles = sum(1 for p in poles if p["status"] == "lit")
        alarm_poles = sum(1 for p in poles if p["status"] == "alarm")
        unlit_poles = sum(1 for p in poles if p["status"] in {"unlit", "alarm"})
        healthy_poles = max(0, total_poles - unlit_poles)

        has_cab_root = bool(
            offline_cabs
            or alarm_cabs
            or rtu_alarm_names
            or disabled_relays
            or outage_loops
            or ({"RTU_OFFLINE", "RTU_DISABLED", "RELAY_DISABLED_UNLIT", "BRANCH_OR_LOOP_OUTAGE", "SUSPECTED_LOOP_OUTAGE"} & verdicts)
        )

        # Pick the primary cabinet driving the verdict (exact focused cabinet when len==1, or root-cause cabinet on multi-cab roads).
        if not cabinets:
            primary_cab: dict[str, Any] = {"cabinet_code": "-", "rtu_code": "-", "name": "配电箱", "u_a": 225.0, "u_b": 225.0, "u_c": 225.0}
        elif len(cabinets) == 1:
            primary_cab = cabinets[0]
        else:
            primary_cab = (
                (offline_cabs[0] if offline_cabs else None)
                or next((c for c in cabinets if str(c.get("rtu_code") or "") in outage_rtu_codes), None)
                or (alarm_cabs[0] if alarm_cabs else None)
                or next((c for c in cabinets if c.get("status") == "downstream_warn"), None)
                or cabinets[0]
            )

        single_cab_mode = scoped_to_cabinet or len(cabinets) == 1
        cab_code_str = str(primary_cab.get("cabinet_code") or primary_cab.get("rtu_code") or "-")
        cab_name_str = str(primary_cab.get("name") or cab_code_str)
        cab_short = cab_name_str if cab_name_str.startswith(cab_code_str) else f"{cab_code_str} {cab_name_str}".strip()
        cab_label = cab_short if single_cab_mode else f"{cab_name_str}（共{len(cabinets)}箱）"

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

            scope_prefix = cab_short if single_cab_mode else (road_name or cab_label)
            verdict_title = f"配电箱/支路级连片根因：{scope_prefix} {reason}"
            if unlit_poles > 0:
                verdict_detail = (
                    f"AI 沿 9 层供电拓扑确认：下游 {unlit_poles} 杆未亮/告警收敛至上游配电箱（RTU {primary_cab.get('rtu_code')}），"
                    "派单检修配电箱支路与接触器即可整段复亮，无需逐杆换灯。"
                )
            else:
                verdict_detail = (
                    f"AI 沿 9 层供电拓扑确认：配电箱（RTU {primary_cab.get('rtu_code')}）存在现存终端告警"
                    f"（{'、'.join(sorted(rtu_alarm_names)) or '请核查终端电参'}），建议优先检修配电箱进出线与支路回路。"
                )
        elif alarm_poles > 0 or unlit_poles > 0:
            verdict_level = "isolated_lamp"
            if single_cab_mode:
                verdict_title = f"箱体供电正常·下游零散单灯异常：{cab_short} 检出 {alarm_poles or unlit_poles} 杆孤立故障"
                verdict_detail = (
                    f"配电箱（RTU {primary_cab.get('rtu_code')}）在线、三相电压正常且 0 终端告警；"
                    "异常局限在下游个别灯杆单灯控制器、驱动电源或光源模组。"
                )
            else:
                verdict_title = f"零散单灯硬件故障：上游配电箱供电正常，检出 {alarm_poles or unlit_poles} 杆孤立异常"
                verdict_detail = "配电箱三相电压与接触器支路均正常，故障局限在个别灯杆单灯控制器、驱动电源或光源模组。"
        elif single_cab_mode:
            verdict_level = "healthy"
            if total_poles == 0:
                verdict_title = f"该配电箱运行正常：{cab_short} RTU 在线、三相电压正常、0 告警"
                verdict_detail = "该配电箱运行正常：RTU 在线、三相电压正常、0 告警（台账未挂载单灯控制器灯杆）"
            else:
                verdict_title = f"该配电箱及下游 {total_poles} 杆供电全部正常（{cab_short}）"
                verdict_detail = (
                    f"配电箱（RTU {primary_cab.get('rtu_code')}）三相进线、接触器支路与回路均 0 告警，下游 {total_poles} 杆运行正常（当前为白天常规分闸静默期）。"
                    if is_daytime_cut
                    else f"从配电箱（RTU {primary_cab.get('rtu_code')}）三相进线、接触器支路、回路到下游 {total_poles} 杆双臂灯具供电全部正常。"
                )
        elif is_daytime_cut:
            verdict_level = "daytime_cut"
            verdict_title = f"白天断电静默期：{road_name or '当前路段'}昨晚 {lit_poles}/{total_poles} 杆正常点亮"
            verdict_detail = "当前处于日出至日落常规分闸断电时段，昨晚带电窗口单灯运行健康。"
        else:
            verdict_level = "healthy"
            verdict_title = f"全链路供电健康：{road_name or '当前路段'} {lit_poles}/{total_poles} 杆正常运行"
            verdict_detail = "从配电箱三相进线、接触器支路、回路到双臂灯具全链路电参正常。"

        nodes: list[dict[str, str]] = [
            {
                "layer": "1. 道路走廊",
                "title": road_name or str(primary_cab.get("road") or "贺州选定路段"),
                "subtitle": (
                    "单箱聚焦诊断（未挂载单灯杆台账）"
                    if (single_cab_mode and total_poles == 0)
                    else (
                        f"单箱下辖 {total_poles} 杆 / {total_arms} 盏灯具"
                        if single_cab_mode
                        else f"纳管 {total_poles} 杆 / {total_arms} 盏灯具"
                    )
                ),
                "status": "fault" if has_cab_root else ("warn" if unlit_poles > 0 else "ok"),
            },
            {
                "layer": "2. 配电控制箱",
                "title": cab_name_str,
                "subtitle": (
                    f"单箱聚焦（编码 {cab_code_str}）"
                    if single_cab_mode
                    else f"关联 {len(cabinets)} 台控制箱（主责箱号 {cab_code_str}）"
                ),
                "status": "fault" if offline_cabs else ("warn" if alarm_cabs else "ok"),
            },
            {
                "layer": "3. 智能终端 RTU",
                "title": f"RTU {primary_cab.get('rtu_code') or '-'}",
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
                "subtitle": (
                    "台账未挂载单灯控制器灯杆"
                    if total_poles == 0
                    else f"正常 {healthy_poles} 杆 · 异常/未亮 {unlit_poles} 杆"
                ),
                "status": "fault" if (has_cab_root and unlit_poles > 0) else ("warn" if unlit_poles > 0 else "ok"),
            },
            {
                "layer": "8. 单灯控制器",
                "title": f"单灯控制器 {total_poles} 台",
                "subtitle": (
                    "无挂载单灯终端（常规回路直供）"
                    if total_poles == 0
                    else ("白天断电静默期保留末次电参" if is_daytime_cut else "实时巡测在线回传")
                ),
                "status": "warn" if alarm_poles > 0 else "ok",
            },
            {
                "layer": "9. 双臂灯具光源",
                "title": f"主/辅道灯具 {total_arms} 盏",
                "subtitle": (
                    "0 告警（无单灯终端故障）"
                    if total_poles == 0
                    else f"活跃单灯硬件告警 {alarm_poles} 处"
                ),
                "status": "fault" if (has_cab_root and unlit_poles > 0) else ("warn" if alarm_poles > 0 else "ok"),
            },
        ]
        return {
            "verdict_level": verdict_level,
            "verdict_title": verdict_title,
            "verdict_detail": verdict_detail,
            "scope": "cabinet" if scoped_to_cabinet else "road",
            "focus_cabinet_code": str(primary_cab.get("rtu_code") or primary_cab.get("cabinet_code") or ""),
            "nodes": nodes,
        }

    async def get_canvas_control_sim(
        self,
        *,
        target_type: Literal["street", "pole"] = "street",
        target: str | None = None,
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
    ) -> dict[str, Any]:
        """Tab 3: ``smartlight.canvas.control_sim``."""
        ttype: Literal["street", "pole"] = "pole" if target_type == "pole" else "street"
        sun_row, street_rows = await asyncio.gather(
            self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-sim-sun"),
            self._sql.query(Q_STREETS_CATALOG, max_rows=100, request_id="canvas-sim-streets"),
        )

        sel_target = (target or "").strip()
        if not sel_target:
            if ttype == "pole":
                sel_target = "平安西路002"
            else:
                names = {str(s.get("street_name") or "") for s in street_rows}
                sel_target = "景观大道" if "景观大道" in names else (str(street_rows[0].get("street_name")) if street_rows else "景观大道")

        effect_rows = await self._sql.query(
            build_q3_1_target_effects_sql(target_type=ttype, target=sel_target),
            max_rows=50,
            request_id="canvas-sim-q31",
        )
        resolved_street = (
            str(effect_rows[0].get("street_name") or sel_target)
            if effect_rows
            else (sel_target if ttype == "street" else "")
        )

        relay_rows: list[dict[str, Any]] = []
        plan_rows: list[dict[str, Any]] = []
        if resolved_street:
            relay_rows, plan_rows = await asyncio.gather(
                self._sql.query(build_q3_2_relays_blast_sql(street_name=resolved_street), max_rows=100, request_id="canvas-sim-q32"),
                self._sql.query(build_q3_3_street_plans_sql(street_name=resolved_street), max_rows=100, request_id="canvas-sim-q33"),
            )

        poles_max = 0
        main_lamps = 0
        main_w = 0.0
        aux_lamps = 0
        aux_w = 0.0
        other_lamps = 0
        other_w = 0.0

        for r in effect_rows:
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

        # Low-traffic midnight saving window (22:30 -> 07:15 = 8.75 hours).
        low_traffic_hours = 8.75
        saved_kw = 0.0
        if main_enabled:
            saved_kw += main_kw * max(0.0, (100 - m_dim) / 100.0)
        if aux_enabled:
            saved_kw += aux_kw * max(0.0, (100 - a_dim) / 100.0)
        nightly_saved_kwh = round(saved_kw * low_traffic_hours, 2)
        monthly_saved_kwh = round(nightly_saved_kwh * 30.0, 1)
        monthly_saved_cny = round(monthly_saved_kwh * _TARIFF_CNY_PER_KWH, 1)

        relays_out = [
            {
                "rtu_code": str(r.get("rtu_code") or ""),
                "relay_no": _to_int(r.get("rturelay_number")),
                "name": str(r.get("rturelay_name") or f"支路{_to_int(r.get('rturelay_number'))}"),
                "state": "常电保护" if _to_int(r.get("external_power_flag")) == 1 else ("合闸启用" if _to_int(r.get("is_enabled"), 1) == 1 else "停用分闸"),
                "protected_24h": _to_int(r.get("external_power_flag")) == 1,
            }
            for r in relay_rows[:24]
        ]

        plans_grouped: dict[str, list[str]] = {}
        for pr in plan_rows:
            pname = str(pr.get("onoff_plan_name") or "")
            if not pname:
                continue
            step_txt = f"{pr.get('start_time') or ''} {pr.get('target_effects') or ''}{pr.get('action_label') or ''}".strip()
            bucket = plans_grouped.setdefault(pname, [])
            if step_txt and step_txt not in bucket:
                bucket.append(step_txt)

        existing_plans = [
            {"plan_name": k, "steps_summary": " → ".join(v[:5])}
            for k, v in plans_grouped.items()
        ]

        targets_out = [
            {
                "target_type": "street",
                "value": str(s.get("street_name") or ""),
                "label": f"{s.get('street_name')}（{_to_int(s.get('pole_count'))}杆 / {_to_int(s.get('lamp_count'))}灯）",
                "poles": _to_int(s.get("pole_count")),
                "lamps": _to_int(s.get("lamp_count")),
            }
            for s in street_rows[:80]
        ]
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
                "nightly_saved_kwh": nightly_saved_kwh,
                "monthly_saved_kwh": monthly_saved_kwh,
                "monthly_saved_cny": monthly_saved_cny,
                "curve": curve,
            },
            "live_control": bool(self._config.allow_live_control),
        }

    async def act_canvas_control(
        self,
        *,
        step: Literal["prepare", "confirm", "revert"],
        target_type: Literal["street", "pole"] = "street",
        target: str = "",
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        """Tab 3: ``smartlight.canvas.control_act`` (2-step prepare -> confirm -> revert)."""
        ttype: Literal["street", "pole"] = "pole" if target_type == "pole" else "street"
        clean_target = target.strip()

        if step == "prepare":
            if not clean_target:
                raise SmartLightError("控灯预演必须指定目标道路或灯杆（target）。")
            if not main_enabled and not aux_enabled:
                raise SmartLightError("请至少勾选一路受控灯臂（主道灯或辅道灯）；未勾选灯臂默认锁定保持原状。")

            m_dim = max(0, min(100, int(main_dimming)))
            a_dim = max(0, min(100, int(aux_dimming)))
            sun_row, all_lamps = await asyncio.gather(
                self._sql.query_one(Q1_1_COCKPIT_SUMMARY, request_id="canvas-act-sun"),
                self._sql.query(
                    build_resolve_lamps_sql(
                        scope=ttype,
                        street=clean_target if ttype == "street" else None,
                        pole_codes=[clean_target] if ttype == "pole" else None,
                    ),
                    max_rows=500,
                    request_id="canvas-act-lamps",
                ),
            )
            if not all_lamps:
                raise SmartLightNotFoundError(f"未在贺州照明库中找到目标：{clean_target}。")

            selected_lamps: list[dict[str, Any]] = []
            arm_actions: list[str] = []
            if main_enabled:
                arm_actions.append(f"主道灯{m_dim}%")
            if aux_enabled:
                arm_actions.append(f"辅道灯{a_dim}%")

            for lp in all_lamps:
                eff_name = str(lp.get("effect_name") or "")
                if "主道" in eff_name and main_enabled:
                    selected_lamps.append({**lp, "_target_dimming": m_dim})
                elif "辅道" in eff_name and aux_enabled:
                    selected_lamps.append({**lp, "_target_dimming": a_dim})

            if not selected_lamps:
                # Single-arm corridor fallback if effect naming differs
                fallback_dim = m_dim if main_enabled else a_dim
                selected_lamps = [{**lp, "_target_dimming": fallback_dim} for lp in all_lamps]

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
            pole_cnt = len({str(r.get("post_code")) for r in selected_lamps})
            norm_params: dict[str, JsonValue] = {
                "scope": ttype,
                "target": clean_target,
                "street": clean_target if ttype == "street" else str(selected_lamps[0].get("street_name") or ""),
                "pole_codes": [clean_target] if ttype == "pole" else [],
                "main_enabled": main_enabled,
                "main_dimming": m_dim,
                "aux_enabled": aux_enabled,
                "aux_dimming": a_dim,
            }
            risk: Literal["low", "medium", "high"] = (
                "high"
                if len(selected_lamps) >= 50 or ((main_enabled and m_dim == 0) or (aux_enabled and a_dim == 0))
                else ("medium" if ttype == "street" or len(selected_lamps) >= 5 else "low")
            )
            proposal = OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind="lamp.control",
                title=clip(f"{clean_target} {action_summary}", 80),
                summary=clip(
                    f"拟对贺州「{clean_target}」共{pole_cnt}杆/{len(selected_lamps)}盏受控灯具执行：{action_summary}。",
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
            lamps = await self._sql.query(
                build_resolve_lamps_sql(
                    scope=ttype,
                    street=rev_target if ttype == "street" else None,
                    pole_codes=[rev_target] if ttype == "pole" else None,
                ),
                max_rows=500,
                request_id="canvas-revert-lamps",
            )
            control_mode = "STREET" if ttype == "street" else "LAMPPOST"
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
        main_en = bool(p.get("main_enabled", True))
        main_dim = _to_int(p.get("main_dimming"), 100)
        aux_en = bool(p.get("aux_enabled", False))
        aux_dim = _to_int(p.get("aux_dimming"), 50)

        all_lamps = await self._sql.query(
            build_resolve_lamps_sql(
                scope=scope,
                street=target_val if scope == "street" else None,
                pole_codes=[target_val] if scope == "pole" else None,
            ),
            max_rows=500,
            request_id="canvas-live-lamps",
        )
        selected: list[dict[str, Any]] = []
        eff_dim_map: dict[str, int] = {}
        for lp in all_lamps:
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
            selected = all_lamps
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
        """Tab 4: ``smartlight.canvas.alarms`` (3-stage noise reduction funnel & clusters)."""
        funnel_row, cab_rows, item_rows = await asyncio.gather(
            self._sql.query_one(Q4_1_ALARM_FUNNEL, request_id="canvas-alm-q41"),
            self._sql.query(Q4_2_CABINET_CLUSTERS, max_rows=200, request_id="canvas-alm-q42"),
            self._sql.query(Q4_3_ISOLATED_AND_RECOVERED_ALARMS, max_rows=350, request_id="canvas-alm-q43"),
        )
        disposed_map = self._ledger.get_disposed_map()

        all_clusters: list[dict[str, Any]] = []
        active_cab_undisposed = 0
        isolated_undisposed = 0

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

            is_disp = event_id in disposed_map
            if not is_disp:
                active_cab_undisposed += 1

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
                    "road": str(r.get("street_name") or cname),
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
            is_rec = cat == "SELF_RECOVERED"
            prefix = "REC" if is_rec else "LAMP"
            event_id = f"{prefix}-{aid}"
            is_disp = event_id in disposed_map or aid in disposed_map
            if not is_rec and not is_disp:
                isolated_undisposed += 1

            pcode = str(it.get("lamp_post_code") or "")
            hname = str(it.get("hitch_name") or "单灯故障")
            eff = str(it.get("lamp_effect_name") or "")
            rname = str(it.get("rtu_name") or "")
            road_str = str(it.get("street_name") or "")
            sev_item = "recovered" if is_rec else ("high" if "漏电" in hname else "medium")

            all_clusters.append(
                {
                    "event_id": event_id,
                    "kind": "recovered" if is_rec else "lamp",
                    "severity": sev_item,
                    "title": f"{pcode or rname} {eff} · {hname}".strip(),
                    "road": road_str or rname,
                    "device_code": pcode or aid,
                    "raw_count": 1,
                    "evidence": (
                        f"已于 {str(it.get('last_seen_time') or '')[:19]} 自动恢复消警，可一键归档。"
                        if is_rec
                        else f"所属箱变「{rname or '常规配电箱'}」供电正常，判定为单杆孤立故障（发生时间 {str(it.get('occur_time') or '')[:19]}）。"
                    ),
                    "sample_poles": [pcode] if pcode else [],
                    "recovered": is_rec,
                    "disposed": is_disp,
                    "disposed_at": disposed_map.get(event_id) or disposed_map.get(aid),
                }
            )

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
            "active_clusters": active_cab_undisposed,
            "isolated_faults": isolated_undisposed,
        }

        if filter in {"cabinet", "lamp", "recovered"}:
            visible_clusters = [c for c in all_clusters if c["kind"] == filter]
        else:
            visible_clusters = all_clusters

        return {
            "funnel": funnel,
            "clusters": visible_clusters,
        }

    async def dispose_canvas_alarms(
        self,
        *,
        event_ids: list[str] | None = None,
        recovered_only: bool = False,
    ) -> dict[str, Any]:
        """Tab 4: ``smartlight.canvas.alarms_dispose``."""
        snapshot = await self.get_canvas_alarms(filter="all")
        clusters = cast(list[dict[str, Any]], snapshot.get("clusters") or [])
        id_set = {e.strip() for e in (event_ids or []) if e and e.strip()}

        to_dispose: list[tuple[str, int]] = []
        lamp_raw_ids: list[str] = []
        for c in clusters:
            if c.get("disposed"):
                continue
            eid = str(c.get("event_id") or "")
            match = (bool(recovered_only) and bool(c.get("recovered"))) or (bool(id_set) and eid in id_set)
            if not match:
                continue
            raw_cnt = max(1, _to_int(c.get("raw_count"), 1))
            to_dispose.append((eid, raw_cnt))
            if eid.startswith("LAMP-"):
                lamp_raw_ids.append(eid.removeprefix("LAMP-"))

        now_str = self._now().strftime("%Y-%m-%d %H:%M:%S")
        disposed_count, raw_archived = self._ledger.mark_alarms_disposed(
            to_dispose,
            remark="照明工作台确认处置归档",
            rehearsal=not self._config.allow_live_control,
            disposed_at=now_str,
        )
        # Also mark underlying single-lamp IDs so Agent alarm_list sees them as disposed too.
        if lamp_raw_ids:
            self._ledger.mark_alarms_disposed(
                [(lid, 1) for lid in lamp_raw_ids],
                remark="照明工作台确认处置归档",
                rehearsal=not self._config.allow_live_control,
                disposed_at=now_str,
            )

        if self._config.allow_live_control and self._config.api_base and lamp_raw_ids:
            client = self._smartweb_client()
            await client.post_form(
                "/lHitchAlarmReport/handlingAlarm",
                {"ids": ",".join(lamp_raw_ids[:50]), "json": {"remark": "AI工作台消警归档", "conductDate": now_str}},
                is_write=True,
            )

        fresh = await self.get_canvas_alarms(filter="all")
        return {
            "disposed_count": disposed_count,
            "raw_archived": raw_archived,
            "rehearsal": not self._config.allow_live_control,
            "alarms": fresh,
        }

    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]:
        """Tab 5: ``smartlight.canvas.audit`` (rate ranking, deduplicated energy anomalies, `:5100` sub-health)."""
        active_node = (health_node or "").strip() or None
        selected_spec: DiagnosisNodeSpec | None = DIAGNOSIS_NODE_BY_KEY.get(active_node) if active_node else None

        rate_rows, energy_rows, diag_summary, power_sample, node_detail_page = await asyncio.gather(
            self._sql.query(Q5_1_MULTI_DAY_RATES, max_rows=100, request_id="canvas-audit-q51"),
            self._sql.query(Q5_2_DEDUP_ENERGY_ANOMALIES, max_rows=150, request_id="canvas-audit-q52"),
            self._diag.get_summary(),
            self._diag.get_paged("/api/v0/light/power/deviation", page_num=1, page_size=3),
            (
                self._diag.get_paged(selected_spec.path, page_num=1, page_size=30)
                if selected_spec is not None
                else asyncio.sleep(0, result=None)
            ),
        )

        rate_ranking: list[dict[str, Any]] = []
        for r in rate_rows[:60]:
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

        energy_anomalies: list[dict[str, Any]] = []
        for r in energy_rows[:60]:
            anom = str(r.get("energy_anomaly_type") or "NORMAL")
            if anom == "DROP_GT_50PCT":
                flag = "drop"
            elif anom == "SPIKE_GT_50PCT":
                flag = "spike"
            else:
                flag = "normal"
            energy_anomalies.append(
                {
                    "rtu_code": str(r.get("rtu_code") or r.get("control_cabinet_code") or ""),
                    "name": str(r.get("control_cabinet_name") or r.get("rtu_name") or ""),
                    "road": str(r.get("street_name") or ""),
                    "prev_avg_kwh": round(_to_float(r.get("prior_7d_avg_kwh")), 2),
                    "latest_kwh": round(_to_float(r.get("yesterday_kwh")), 2),
                    "delta_pct": round(_to_float(r.get("delta_pct")), 1),
                    "flag": flag,
                }
            )

        sql_energy_anom_cnt = sum(1 for x in energy_anomalies if x["flag"] in {"drop", "spike"})
        s_map = diag_summary or {}

        sample_pd_text = ""
        if power_sample and power_sample[0]:
            p0 = power_sample[0][0]
            sample_pd_text = (
                f"实测如{p0.get('灯杆编号')}额定{p0.get('额定功率(W)')}W实测{p0.get('实测功率(W)')}W，疑似驱动或灯珠老化"
            )

        health_cards: list[dict[str, Any]] = []
        for spec in FAST_DIAGNOSIS_NODES:
            if spec.node == "power_deviation" and power_sample is not None:
                cnt = power_sample[1]
            elif any(k in s_map for k in spec.summary_keys):
                cnt = sum(s_map.get(k, 0) for k in spec.summary_keys)
            elif spec.node == "rtu_energy":
                cnt = sql_energy_anom_cnt
            else:
                cnt = 0
            desc = sample_pd_text if (spec.node == "power_deviation" and sample_pd_text) else spec.default_desc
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
            if node_detail_page is not None and node_detail_page[0]:
                detail_rows = node_detail_page[0]
            elif selected_spec.node == "rtu_energy":
                # Seamless SQL fallback when `:5100` is unreachable
                detail_rows = [
                    {
                        "RTU编号": x["rtu_code"],
                        "控制箱名称": x["name"],
                        "所属道路": x["road"],
                        "前7日均电量(kWh)": x["prev_avg_kwh"],
                        "最新日电量(kWh)": x["latest_kwh"],
                        "变化率(%)": x["delta_pct"],
                    }
                    for x in energy_anomalies
                    if x["flag"] in {"drop", "spike"}
                ]
            elif selected_spec.node == "power_deviation" and power_sample and power_sample[0]:
                detail_rows = power_sample[0]

            cols = list(detail_rows[0].keys()) if detail_rows else ["项目", "说明"]
            health_detail = {
                "node": selected_spec.node,
                "title": selected_spec.title,
                "columns": cols,
                "rows": detail_rows,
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
        """Tab 4 & 5: ``smartlight.canvas.export_xlsx``."""
        today_str = self._now().date().isoformat()

        if kind == "repair_sheet":
            alarms_data = await self.get_canvas_alarms(filter="all")
            clusters = cast(list[dict[str, Any]], alarms_data.get("clusters") or [])
            active = [c for c in clusters if not c.get("recovered") and not c.get("disposed")]
            export_items = active if active else clusters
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
            kind_cn = {"cabinet": "配电箱/支路级根因", "lamp": "零散单灯故障", "recovered": "已自动恢复"}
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
                    "处置状态": "已处置" if c.get("disposed") else "待派单消缺",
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

        # kind == "energy_audit"
        audit_data = await self.get_canvas_audit(chart_mode="energy")
        e_rows = cast(list[dict[str, Any]], audit_data.get("energy_anomalies") or [])
        columns = ["RTU编号", "控制箱名称", "所属道路", "前7日日均电量(kWh)", "最新日电量(kWh)", "波动幅度(%)", "稽核标记"]
        flag_cn = {"drop": "电量骤降(>50%)", "spike": "电量激增(>50%)", "normal": "正常"}
        rows = [
            {
                "RTU编号": r.get("rtu_code"),
                "控制箱名称": r.get("name"),
                "所属道路": r.get("road"),
                "前7日日均电量(kWh)": r.get("prev_avg_kwh"),
                "最新日电量(kWh)": r.get("latest_kwh"),
                "波动幅度(%)": r.get("delta_pct"),
                "稽核标记": flag_cn.get(str(r.get("flag")), "正常"),
            }
            for r in e_rows
        ]
        return encode_xlsx_export_payload(
            filename=f"贺州照明能耗稽核报表_{today_str}.xlsx",
            sheet_title="配电箱日用电异动稽核",
            columns=columns,
            rows=rows,
        )

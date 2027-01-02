"""Verified read-only Hezhou PostgreSQL HTTP query client and SQL builders.

All SQL statements strictly adhere to ``hezhou_verified_queries.md`` and V3 invariants:
- Explicit ``sl.<table_name>`` qualification on every relation.
- ``X-Login-Id: hezhou`` header mandatory for PostgreSQL Row-Level Security.
- Explicit UTF-8 JSON ``Content-Length`` bytes body (``http_sql_server.py``
  rejects chunked or empty-length bodies with HTTP 400).
- ``1 <= max_rows <= 500`` hard ceiling enforced on every call (with ``OFFSET``
  pagination helpers for >500-row pole/lamp/alarm queries).
- Strict SQL literal escaping (``'`` -> ``''``) since ``/v1/query`` takes raw SQL.
- Exact road match precedence: exact ``sl.b_street.street_name`` match never appends
  substring ``ILIKE`` (preventing ``潇贺大道`` from dragging in ``潇贺大道西段``).
- Unified 5-state orthogonal pole classifier (``lit``, ``lit_alarm``, ``unlit``,
  ``unmonitored``, ``daytime_off``) shared across ``Q_STREETS_CATALOG``, ``Q2.1``,
  and ``Q2.2`` so counts never diverge by even 1 pole.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, cast

import httpx

from nanobot.smartlight.errors import SmartLightConfigError, SmartLightUnavailableError

SQL_MAX_ROWS_CEILING = 500

# One row per affected road keeps every native anchor within the gateway row limit.
COORDINATE_ROADS = """
WITH points AS (
SELECT lp.lamp_post_code AS pole_code, COALESCE(s.street_name, '') AS road, COALESCE(r.rtu_code, cc.control_cabinet_code) AS cabinet_code,
       lp.gcjx_tude::float8 AS lng, lp.gcjy_tude::float8 AS lat,
       cc.gcjx_tude::float8 AS cabinet_lng, cc.gcjy_tude::float8 AS cabinet_lat,
       r.gcjx_tude::float8 AS rtu_lng, r.gcjy_tude::float8 AS rtu_lat
FROM sl.l_lamppost lp
LEFT JOIN sl.b_street s ON s.street_id=lp.street_id
LEFT JOIN sl.r_control_cabinet cc ON cc.control_cabinet_id=lp.transformer_id
LEFT JOIN sl.r_rtu r ON r.control_cabinet_id=cc.control_cabinet_id
)
SELECT road, json_agg(points) AS entries FROM points GROUP BY road
HAVING bool_or(NOT COALESCE(lng BETWEEN 110.5 AND 112.5 AND lat BETWEEN 23.5 AND 25.5, false))
"""


def sql_quote(value: str) -> str:
    """Safely quote a string literal for read-only PostgreSQL queries."""
    cleaned = value.replace("\x00", "")
    escaped = cleaned.replace("'", "''")
    return f"'{escaped}'"


def sql_ilike_contains(keyword: str) -> str:
    """Return ``'<escaped>' ESCAPE '\\'`` for safe ``ILIKE`` substring filters."""
    cleaned = keyword.replace("\x00", "").strip()
    escaped_wild = (
        cleaned.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    quoted = sql_quote(f"%{escaped_wild}%")
    return f"{quoted} ESCAPE '\\'"


def sql_street_match_expr(column: str, road: str) -> str:
    """Exact street-name match precedence; falls back to ``ILIKE`` only when 0 exact streets exist."""
    rd = road.strip()
    q_rd = sql_quote(rd)
    pat_rd = sql_ilike_contains(rd)
    return (
        f"({column} = {q_rd} OR ("
        f"NOT EXISTS (SELECT 1 FROM sl.b_street bs_exact WHERE bs_exact.street_name = {q_rd}) "
        f"AND {column} ILIKE {pat_rd}))"
    )


def sql_cabinet_match_expr(cab_alias: str, rtu_alias: str, query: str) -> str:
    """Exact cabinet/RTU code/ID/name precedence; falls back to ``ILIKE`` only on fuzzy keywords."""
    cab = query.strip()
    q_cab = sql_quote(cab)
    pat_cab = sql_ilike_contains(cab)
    exact_expr = (
        f"({rtu_alias}.rtu_code = {q_cab} OR {cab_alias}.control_cabinet_code = {q_cab} "
        f"OR {cab_alias}.control_cabinet_id = {q_cab} OR {cab_alias}.control_cabinet_name = {q_cab} "
        f"OR {rtu_alias}.rtu_name = {q_cab})"
    )
    exists_exact = (
        f"EXISTS (SELECT 1 FROM sl.r_control_cabinet c_ex "
        f"JOIN sl.r_rtu r_ex ON r_ex.control_cabinet_id = c_ex.control_cabinet_id "
        f"WHERE r_ex.rtu_code = {q_cab} OR c_ex.control_cabinet_code = {q_cab} "
        f"OR c_ex.control_cabinet_id = {q_cab} OR c_ex.control_cabinet_name = {q_cab} "
        f"OR r_ex.rtu_name = {q_cab})"
    )
    return (
        f"({exact_expr} OR (NOT {exists_exact} AND ("
        f"{rtu_alias}.rtu_code ILIKE {pat_cab} OR {cab_alias}.control_cabinet_code ILIKE {pat_cab} "
        f"OR {cab_alias}.control_cabinet_name ILIKE {pat_cab} OR {rtu_alias}.rtu_name ILIKE {pat_cab})))"
    )


def _clean_disposed_sql_list(disposed_alarm_ids: Iterable[str]) -> str:
    cleaned = sorted({s.strip() for s in disposed_alarm_ids if s and s.strip()})
    if not cleaned:
        return ""
    return ", ".join(sql_quote(item) for item in cleaned)


class HezhouSqlClient:
    """Async client for ``nanobot-http-sql-server`` (``POST /v1/query``)."""

    def __init__(
        self,
        *,
        query_url: str,
        login_id: str = "hezhou",
        api_token: str = "",
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        url = query_url.strip()
        login = login_id.strip()
        if not url:
            raise SmartLightConfigError("照明数据服务尚未配置。")
        if not login:
            raise SmartLightConfigError("照明数据服务尚未授权。")
        self._query_url = url
        self._login_id = login
        self._api_token = api_token.strip()
        self._timeout = timeout_seconds
        self._transport = transport
        # A single refresh fans out into several panels sharing the same SQL gateway.
        self._slots = asyncio.Semaphore(5)
        # Reuse the verified trust store instead of loading CA certificates for each keystroke.
        self._tls = httpx.create_ssl_context(trust_env=False) if transport is None else True
        self._client_loop: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None

    def _shared_client(self) -> httpx.AsyncClient | None:
        if self._transport is not None:
            return None
        loop = asyncio.get_running_loop()
        if self._client_loop is not None:
            prev_loop, prev_client = self._client_loop
            if prev_loop is loop and not prev_client.is_closed:
                return prev_client
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout),
            trust_env=False,
            verify=self._tls,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=6),
        )
        self._client_loop = (loop, client)
        return client

    def _headers(self, content_length: int) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Content-Length": str(content_length),
            "X-Login-Id": self._login_id,
        }
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    async def query(
        self,
        sql: str,
        *,
        max_rows: int = SQL_MAX_ROWS_CEILING,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a read-only SQL query and return the ``rows`` array."""
        bounded_max = max(1, min(int(max_rows), SQL_MAX_ROWS_CEILING))
        payload: dict[str, Any] = {
            "sql": sql.strip(),
            "max_rows": bounded_max,
        }
        if request_id:
            payload["request_id"] = request_id
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        try:
            shared = self._shared_client()
            if shared is not None:
                async with self._slots:
                    response = await shared.post(
                        self._query_url,
                        content=body_bytes,
                        headers=self._headers(len(body_bytes)),
                    )
            else:
                async with self._slots, httpx.AsyncClient(
                    timeout=httpx.Timeout(self._timeout),
                    trust_env=False,
                    transport=self._transport,
                    verify=self._tls,
                ) as client:
                    response = await client.post(
                        self._query_url,
                        content=body_bytes,
                        headers=self._headers(len(body_bytes)),
                    )
        except httpx.TimeoutException as exc:
            raise SmartLightUnavailableError("照明实时数据查询超时，请稍后重试。") from exc
        except httpx.HTTPError as exc:
            raise SmartLightUnavailableError("照明实时数据连接失败，请稍后重试。") from exc

        if response.status_code == 401:
            raise SmartLightUnavailableError("照明数据服务未授权，请联系管理员。")
        if response.status_code >= 500:
            raise SmartLightUnavailableError("照明数据服务查询执行异常，请稍后重试。")
        if response.status_code >= 400:
            raise SmartLightUnavailableError("照明业务系统拒绝了查询请求，请稍后重试。")

        try:
            parsed = response.json()
        except ValueError as exc:
            raise SmartLightUnavailableError("照明数据服务返回的数据格式异常。") from exc

        if not isinstance(parsed, dict):
            raise SmartLightUnavailableError("照明数据服务查询未成功返回结果。")
        parsed_dict = cast(dict[str, Any], parsed)
        if not parsed_dict.get("ok"):
            raise SmartLightUnavailableError("照明数据服务查询未成功返回结果。")

        raw_rows = parsed_dict.get("rows")
        if not isinstance(raw_rows, list):
            return []
        return [cast(dict[str, Any], row) for row in cast(list[Any], raw_rows) if isinstance(row, dict)]

    async def query_one(
        self,
        sql: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        rows = await self.query(sql, max_rows=1, request_id=request_id)
        return rows[0] if rows else {}


# ======================================================================
# Shared Single-Source-of-Truth CTEs (Pole State Machine & Unified Alarms)
# ======================================================================


def build_dedup_active_lamp_alarms_ctes_sql(disposed_alarm_ids: Iterable[str] = ()) -> str:
    """Deduplicated union of ``sl.l_hitch_alarm_report (is_conduct=0)`` and ``sl.l_hitch_alarm (alarm_state=0)``."""
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    # Filtering before dedup makes an archived report reappear under its live mirror.
    visible = f"WHERE alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    # Match equipment IDs bytewise, without locale-aware sorting of thousands of Chinese pole codes.
    report_key = '''
        COALESCE(lp.lamp_post_code, lr.lamp_post_code, lr.lamp_hitch_alarm_id) COLLATE "C",
        COALESCE(NULLIF(lr.lamp_effect_id, ''), COALESCE(lr.lamp_effect, '')) COLLATE "C",
        COALESCE(lr.hitch_dic_id, '') COLLATE "C"
    '''
    live_key = '''
        COALESCE(lp.lamp_post_code, la.lamp_post_id, la.hitch_alarm_id) COLLATE "C",
        COALESCE(la.lamp_effect_id, al.lamp_effect_id, '') COLLATE "C",
        COALESCE(la.hitch_dic_id, '') COLLATE "C"
    '''
    return f"""
active_lamp_rep_dedup AS (
    SELECT DISTINCT ON ({report_key})
           lr.lamp_hitch_alarm_id AS alarm_id,
           'report'::text AS origin_tbl,
           COALESCE(lr.hitch_dic_id, '') AS hitch_dic_id,
           COALESCE(d.hitch_name, lr.hitch_name, '单灯故障') AS hitch_name,
           lp.lamp_post_id AS resolved_lamp_post_id,
           COALESCE(lp.lamp_post_code, lr.lamp_post_code, '') AS lamp_post_code,
           COALESCE(lr.lamp_effect_id, '') AS lamp_effect_id,
           COALESCE(eff.lamp_effect_name, lr.lamp_effect, '') AS lamp_effect_name,
           COALESCE(s.street_name, '') AS valid_street_name,
           COALESCE(s.street_name, lr.street_name, '') AS street_name,
           COALESCE(lr.rtu_id, r_by_pole.rtu_id) AS resolved_rtu_id,
           COALESCE(r_direct.rtu_code, r_by_pole.rtu_code, '') AS resolved_rtu_code,
           COALESCE(lr.rtu_name, r_direct.rtu_name, r_by_pole.rtu_name, '') AS rtu_name,
           lr.occur_date AS occur_date,
           COALESCE(lr.last_date, lr.occur_date) AS last_date,
           COALESCE(NULLIF(lr.hitch_intro, ''), d.hitch_name, lr.hitch_name, '单灯运行告警') AS alarm_info
    FROM sl.l_hitch_alarm_report lr
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = lr.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
    LEFT JOIN sl.r_rtu r_direct ON r_direct.rtu_id = lr.rtu_id
    LEFT JOIN sl.r_rtu r_by_pole ON r_by_pole.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lp.street_id, lr.street_id)
    LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = lr.lamp_effect_id
    WHERE COALESCE(lr.is_conduct, 0) = 0
    ORDER BY {report_key},
             lr.last_date DESC NULLS LAST, lr.lamp_hitch_alarm_id
),
active_lamp_live_only AS (
    SELECT DISTINCT ON ({live_key})
           la.hitch_alarm_id AS alarm_id,
           'live'::text AS origin_tbl,
           COALESCE(la.hitch_dic_id, '') AS hitch_dic_id,
           COALESCE(d.hitch_name, '单灯故障') AS hitch_name,
           COALESCE(la.lamp_post_id, lp.lamp_post_id) AS resolved_lamp_post_id,
           COALESCE(lp.lamp_post_code, '') AS lamp_post_code,
           COALESCE(la.lamp_effect_id, al.lamp_effect_id, '') AS lamp_effect_id,
           COALESCE(eff.lamp_effect_name, '') AS lamp_effect_name,
           COALESCE(s.street_name, '') AS valid_street_name,
           COALESCE(s.street_name, '') AS street_name,
           r.rtu_id AS resolved_rtu_id,
           COALESCE(r.rtu_code, '') AS resolved_rtu_code,
           COALESCE(r.rtu_name, '') AS rtu_name,
           la.alarm_add_date AS occur_date,
           COALESCE(la.last_date, la.alarm_add_date) AS last_date,
           COALESCE(NULLIF(la.hitch_intro, ''), d.hitch_name, '单灯实时硬件告警') AS alarm_info
    FROM sl.l_hitch_alarm la
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.l_alonelamp al ON al.alone_lamp_id = la.alone_lamp_id
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lp.street_id, la.street_id)
    LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = COALESCE(la.lamp_effect_id, al.lamp_effect_id)
    WHERE la.alarm_state = 0
      AND NOT EXISTS (
          SELECT 1
          FROM active_lamp_rep_dedup alu
          WHERE alu.lamp_post_code <> ''
            AND alu.lamp_post_code = COALESCE(lp.lamp_post_code, '')
            AND alu.hitch_dic_id = COALESCE(la.hitch_dic_id, '')
            AND (
                alu.lamp_effect_id = ''
                OR COALESCE(la.lamp_effect_id, al.lamp_effect_id, '') = ''
                OR alu.lamp_effect_id = COALESCE(la.lamp_effect_id, al.lamp_effect_id, '')
            )
      )
    ORDER BY {live_key},
             la.last_date DESC NULLS LAST, la.hitch_alarm_id
),
merged_active_lamp_alarms AS (
    SELECT * FROM active_lamp_rep_dedup {visible}
    UNION ALL
    SELECT * FROM active_lamp_live_only {visible}
)"""


# Exclude active mirrors before counting non-current alarms in both the briefing and the full snapshot.
_RECOVERED_LAMP_KEY = """
        COALESCE(NULLIF(lp.lamp_post_code, ''), la.hitch_alarm_id) COLLATE "C",
        COALESCE(la.hitch_dic_id, '') COLLATE "C",
        COALESCE(la.lamp_effect_id, al.lamp_effect_id, '') COLLATE "C"
""".strip()
_RECOVERED_LAMP_SELECTION = f"""
    WHERE la.alarm_state = 1
      AND NOT EXISTS (
          SELECT 1 FROM merged_active_lamp_alarms m
          WHERE m.lamp_post_code <> ''
            AND m.lamp_post_code = COALESCE(lp.lamp_post_code, '')
            AND m.hitch_dic_id = COALESCE(la.hitch_dic_id, '')
            AND (m.lamp_effect_id = ''
                 OR COALESCE(la.lamp_effect_id, al.lamp_effect_id, '') = ''
                 OR m.lamp_effect_id = COALESCE(la.lamp_effect_id, al.lamp_effect_id, ''))
      )
    ORDER BY {_RECOVERED_LAMP_KEY},
             COALESCE(la.conduct_date, la.last_date) DESC NULLS LAST, la.hitch_alarm_id
"""


@dataclass(frozen=True)
class ReplayWindow:
    start: datetime
    end: datetime

    @classmethod
    def at(cls, now: datetime, *, sunset_minutes: int = 18 * 60) -> ReplayWindow:
        local = now.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None, microsecond=0)
        evening = local.replace(hour=18, minute=30, second=0)
        until = evening + timedelta(hours=4)
        sunset = evening.replace(hour=sunset_minutes // 60, minute=sunset_minutes % 60)
        if evening <= local <= until and local > sunset:
            return cls(max(sunset, local - timedelta(hours=2)), local)
        if local < evening or local <= sunset:
            until -= timedelta(days=1)
        return cls(until - timedelta(minutes=150), until)

    @property
    def label(self) -> str:
        return f"{self.start:%Y-%m-%d %H:%M}~{self.end:%H:%M}"

    @property
    def bounds(self) -> str:
        return f"BETWEEN TIMESTAMP '{self.start}' AND TIMESTAMP '{self.end}'"

    def phases(self) -> str:
        # One successful sample per RTU, including the vector of relay states and currents.
        return f"""(SELECT DISTINCT ON (h.rtu_id) h.* FROM sl.r_his_coplog_phase h
            WHERE h.cop_date {self.bounds} AND h.is_succeeded=1
            ORDER BY h.rtu_id, h.relay_current_sum DESC NULLS LAST, h.phase_current_sum DESC NULLS LAST,
                     h.cop_date DESC, h.phase_id)"""

    def roads(self) -> str:
        return f"""(SELECT h.rtu_id,h.rtu_road_id,h.rtu_relay_id, NULLIF(h.road_isp,-1) AS road_isp,
                     NULLIF(h.leak_current,-1) AS leak_current,h.on_off_status
            FROM sl.r_his_coplog h JOIN {self.phases()} picked USING (rtu_id,cop_date)
            WHERE h.cop_date {self.bounds} AND h.is_succeeded=1)"""

    def lamps(self, scope: str) -> str:
        # Keep the time-index scan bounded. OFFSET 0 prevents flattening the
        # eligible IDs into repeated probes of an entire monthly partition.
        # The sample flag diagnoses failed polls independently of live connectivity.
        return f"""window_samples AS MATERIALIZED (
            SELECT DISTINCT ON (h.alone_lamp_id COLLATE "C") h.alone_lamp_id, h.cop_date, FALSE AS restored,
                   h.is_online AS sample_online,
                   NULLIF(h.voltage,-1) AS voltage, NULLIF(h.lamp_isp,-1) AS lamp_isp,
                   NULLIF(h.active_power,-1) AS active_power, NULLIF(h.power_factor,-1) AS power_factor,
                   NULLIF(h.is_switch_on,-1) AS is_switch_on, NULLIF(h.dimming_value,-1) AS dimming_value
            FROM sl.l_his_coplog h
            WHERE h.cop_date {self.bounds} AND h.alone_lamp_id COLLATE "C" IN (
                SELECT lc.alone_lamp_id COLLATE "C" FROM sl.l_alonelamp lc {scope} OFFSET 0
            )
            ORDER BY h.alone_lamp_id COLLATE "C", h.cop_date DESC, h.his_coplog_id
        ), lamp_readings AS MATERIALIZED (
            SELECT sample.*, live.is_online FROM window_samples sample
            LEFT JOIN sl.l_coplog live USING (alone_lamp_id)
        )"""


def _lamp_readings(*, scope: str = "", replay: ReplayWindow | None = None) -> str:
    """Restore only cleared snapshots. Batch equal timestamps for partition/index lookups.

    The parent has a date index, not a composite lamp/date index. OFFSET 0 keeps the
    lookup parameterized. Never choose between conflicting samples for the same key.
    """
    if replay:
        return replay.lamps(scope)
    return f"""
cleared_times AS MATERIALIZED (
    SELECT lc.cop_date, ARRAY_AGG(lc.alone_lamp_id) AS lamps
    FROM sl.l_coplog lc
    {scope}
    WHERE lc.is_online = 0 AND COALESCE(lc.voltage, 0) = 0
      AND COALESCE(lc.active_power, 0) = 0 AND COALESCE(lc.is_switch_on, 0) = 0
      AND lc.cop_date IS NOT NULL
    GROUP BY lc.cop_date
),
history_match AS MATERIALIZED (
    SELECT h.alone_lamp_id, h.cop_date,
           MAX(h.voltage) AS voltage, MAX(h.lamp_isp) AS lamp_isp, MAX(h.active_power) AS active_power,
           MAX(h.power_factor) AS power_factor, MAX(h.is_switch_on) AS is_switch_on,
           MAX(h.dimming_value) AS dimming_value
    FROM cleared_times t
    LEFT JOIN LATERAL (
        SELECT alone_lamp_id, cop_date, voltage, lamp_isp, active_power, power_factor, is_switch_on, dimming_value
        FROM sl.l_his_coplog h
        WHERE h.cop_date = t.cop_date AND h.alone_lamp_id = ANY(t.lamps)
        OFFSET 0
    ) h ON TRUE
    WHERE h.alone_lamp_id IS NOT NULL
    GROUP BY h.alone_lamp_id, h.cop_date
    HAVING COUNT(*) = 1 AND BOOL_OR(h.voltage <> 0 OR h.lamp_isp <> 0 OR h.active_power <> 0
                                    OR h.power_factor <> 0 OR h.is_switch_on <> 0)
),
-- A -1 telemetry sentinel is neither measured zero nor evidence of a power cut.
lamp_readings AS NOT MATERIALIZED (
    SELECT lc.alone_lamp_id, lc.cop_date, lc.is_online, h.alone_lamp_id IS NOT NULL AS restored,
           NULLIF(COALESCE(h.voltage, lc.voltage), -1) AS voltage, NULLIF(COALESCE(h.lamp_isp, lc.lamp_isp), -1) AS lamp_isp,
           NULLIF(COALESCE(h.active_power, lc.active_power), -1) AS active_power,
           NULLIF(COALESCE(h.power_factor, lc.power_factor), -1) AS power_factor,
           COALESCE(h.is_switch_on, lc.is_switch_on) AS is_switch_on,
           NULLIF(COALESCE(h.dimming_value, lc.dimming_value), -1) AS dimming_value
    FROM sl.l_coplog lc
    LEFT JOIN history_match h ON h.alone_lamp_id = lc.alone_lamp_id AND h.cop_date = lc.cop_date
)"""


# A night starts at sunset and ends just before sunrise. Keep that evidence throughout the day.
_SUN_CTES = """sun_today AS (
    SELECT stamp, stamp::date AS today,
           COALESCE((SELECT sunrise_time::time FROM sl.b_sunrise_set WHERE sunrise_set_date = stamp::date LIMIT 1),
                    '07:15'::time) AS sunrise_t,
           COALESCE((SELECT sunset_time::time FROM sl.b_sunrise_set WHERE sunrise_set_date = stamp::date LIMIT 1),
                    '17:53'::time) AS sunset_t
    FROM (SELECT NOW() AT TIME ZONE 'Asia/Shanghai' AS stamp) local_clock
),
sun AS (
    SELECT today::text AS sun_date, sunrise_t::text AS sunrise_time, sunset_t::text AS sunset_time,
           stamp::time >= sunrise_t AND stamp::time < sunset_t AS is_daytime_cut
    FROM sun_today
)"""
SUN_CLOCK_SQL = f"WITH {_SUN_CTES} SELECT * FROM sun"


def build_pole_classified_cte_sql(disposed_alarm_ids: Iterable[str] = (), *, scoped: bool = False, replay: ReplayWindow | None = None) -> str:
    """Canonical 5-state orthogonal pole classification CTE shared across Q_STREETS_CATALOG, Q2.1, and Q2.2."""
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    ra_disp_filter = f"AND ra.hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    scope = (
        "JOIN sl.l_alonelamp head ON head.alone_lamp_id = lc.alone_lamp_id "
        "JOIN target_poles tp ON tp.lamp_post_id = head.lamp_post_id"
    ) if scoped else ""
    # Sunrise does not turn a stale switch reading into evidence for an active alarm.
    stale_reading = (
        "pob.has_coplog AND NOT pob.fresh_tonight AND ("
        "(NOT pob.is_daytime_cut AND NOT pob.in_patrol_window) OR "
        "(pob.is_daytime_cut AND NOT COALESCE(pob.daytime_sample, FALSE) AND "
        "(pob.active_hw_alarms > 0 OR pob.has_dark_alarm OR pob.has_daytime_fault)))"
    ) if not replay else "FALSE"
    sun_window = f"""{_SUN_CTES},
sun_window AS (
    SELECT st.*, sun.is_daytime_cut,
           st.today + st.sunrise_t AS sunrise_ts,
           CASE WHEN st.stamp::time < st.sunset_t THEN
               st.today - 1 + COALESCE(
                   (SELECT sunset_time::time FROM sl.b_sunrise_set WHERE sunrise_set_date = st.today - 1 LIMIT 1),
                   st.sunset_t)
               ELSE st.today + st.sunset_t
           END AS sunset_ts
    FROM sun_today st CROSS JOIN sun
)"""
    if replay:
        sun_window = f"""sun_window AS (
            SELECT TIMESTAMP '{replay.end}' AS stamp, TIME '{replay.start.time()}' AS sunset_t,
                   TIMESTAMP '{replay.start}' AS sunset_ts, TIMESTAMP '{replay.end}' AS sunrise_ts,
                   (SELECT sunrise_time::time FROM sl.b_sunrise_set
                    WHERE sunrise_set_date = DATE '{replay.start.date()}' + 1 LIMIT 1) AS sunrise_t,
                   FALSE AS is_daytime_cut
        )"""
    return f"""
{_lamp_readings(scope=scope, replay=replay)},
{sun_window},
disabled_rtus_pole AS (
    SELECT r.rtu_id, r.control_cabinet_id
    FROM sl.r_rtu r
    WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
),
{build_dedup_active_lamp_alarms_ctes_sql(disposed_alarm_ids)},
merged_pole_hw_raw AS (
    SELECT resolved_lamp_post_id AS lamp_post_id,
           COALESCE(NULLIF(lamp_effect_id, ''), lamp_effect_name) AS eff_key, hitch_dic_id, hitch_name
    FROM merged_active_lamp_alarms
    WHERE resolved_lamp_post_id IS NOT NULL AND hitch_dic_id NOT IN ('htch028', 'htch045')
),
pole_hw_agg AS (
    SELECT m.lamp_post_id,
           COUNT(*) AS active_hw_alarms,
           BOOL_OR(m.hitch_dic_id IN ('htch007', 'htch074')) AS has_dark_alarm,
           BOOL_OR(m.hitch_dic_id IN ('htch006', 'htch050', 'htch049')) AS has_daytime_fault,
           STRING_AGG(DISTINCT m.hitch_name, '、') AS active_alarm_names
    FROM merged_pole_hw_raw m
    JOIN sl.l_lamppost lp ON lp.lamp_post_id = m.lamp_post_id
    WHERE COALESCE(lp.transformer_id, '') NOT IN (SELECT control_cabinet_id FROM disabled_rtus_pole WHERE control_cabinet_id IS NOT NULL)
    GROUP BY m.lamp_post_id
),
disabled_relay_poles AS (
    SELECT DISTINCT al.lamp_post_id
    FROM sl.r_rturelay rl
    JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id
    JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
    JOIN sl.l_alonelamp al ON al.rtu_road_id = rd.rturoad_id
    WHERE COALESCE(rl.is_enabled, 1) = 0
),
cab_live_supply AS (
    SELECT c.control_cabinet_id,
           CASE
               WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
               WHEN p.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online'
               ELSE 'offline'
           END AS cab_state,
           COALESCE(p.phase_current_sum, 0)::float8 AS i_sum,
           TRIM(COALESCE(p.on_relay_ids, '')) <> '' AS has_on_relay,
           EXISTS (
               SELECT 1 FROM sl.r_hitch_alarm ra
               WHERE ra.rtu_id = r.rtu_id AND ra.conduct_statue = 0 {ra_disp_filter}
           ) AS has_rtu_alarm
    FROM sl.r_control_cabinet c
    JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
),
pole_coplog_agg AS (
    SELECT al.lamp_post_id COLLATE "C" AS lamp_post_id,
           COUNT(al.alone_lamp_id) AS arm_count,
           COUNT(lc.alone_lamp_id) > 0 AS has_coplog,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_online, 0) = 1) AS live_online_arms,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_switch_on, 0) > 0) AS lit_arms,
           MAX(lc.cop_date) AS max_cop_date,
           MAX(lc.cop_date) FILTER (WHERE lc.is_switch_on > 0) AS last_lit_date,
           BOOL_OR(obs.daytime_live) AS daytime_live_sample,
           COUNT(*) FILTER (WHERE obs.daytime_live AND lc.is_switch_on > 0) AS daytime_lit_arms,
           COUNT(*) FILTER (WHERE obs.in_night) AS night_samples,
           COUNT(*) FILTER (WHERE obs.in_night AND lc.is_switch_on > 0
                            {"AND lc.voltage > 0 AND lc.active_power > 0" if replay else ""}) AS night_lit,
           COUNT(*) FILTER (WHERE obs.in_night AND lc.is_switch_on = 0
                            AND lc.active_power = 0 AND lc.voltage >= 0) AS night_off,
           BOOL_OR(lc.active_power > 0) FILTER (WHERE obs.in_night) AS has_watts,
           BOOL_OR(lc.voltage > 0) FILTER (WHERE obs.in_night) AS has_volts,
           BOOL_AND(COALESCE(lc.{"sample_online" if replay else "is_online"}, 0) = 0
                    AND lc.voltage IS NULL AND lc.lamp_isp IS NULL AND lc.active_power IS NULL)
               FILTER (WHERE obs.in_night) AS night_offline_poll,
           BOOL_OR(lc.active_power IS NULL OR lc.voltage IS NULL OR lc.is_switch_on IS DISTINCT FROM 0)
               FILTER (WHERE obs.in_night) AS uncertain_off
    FROM sl.l_alonelamp al
    {"JOIN target_poles tp ON tp.lamp_post_id = al.lamp_post_id" if scoped else ""}
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
    CROSS JOIN sun_window sw
    CROSS JOIN LATERAL (
        -- A late lights-on report can close the night. A sunrise switch-off never counts as a night outage.
        SELECT lc.cop_date BETWEEN sw.sunset_ts AND sw.stamp
               AND (NOT sw.is_daytime_cut OR lc.cop_date < sw.sunrise_ts
                    OR (lc.is_switch_on > 0 AND lc.cop_date <= sw.sunrise_ts + INTERVAL '60 minutes')) AS in_night,
               sw.is_daytime_cut AND lc.cop_date > sw.sunrise_ts + INTERVAL '60 minutes'
                   AND lc.cop_date <= sw.stamp AS daytime_live
    ) obs
    GROUP BY al.lamp_post_id COLLATE "C"
),
pole_obs_base AS (
    SELECT lp.lamp_post_id, lp.lamp_post_code,
           lp.street_id,
           lp.transformer_id AS control_cabinet_id,
           COALESCE(pca.arm_count, 0) AS arm_count,
           COALESCE(pca.has_coplog, FALSE) AS has_coplog,
           COALESCE(pca.live_online_arms, 0) AS live_online_arms,
           CASE WHEN pca.daytime_live_sample THEN pca.daytime_lit_arms
                WHEN pca.night_samples > 0 THEN pca.night_lit
                WHEN sw.is_daytime_cut AND pca.max_cop_date BETWEEN sw.sunrise_ts AND sw.stamp THEN 0
                ELSE COALESCE(pca.lit_arms, 0) END AS lit_arms,
           COALESCE(cls.cab_state = 'offline', FALSE) AS box_offline,
           pca.max_cop_date, pca.has_watts, pca.has_volts, pca.uncertain_off,
           pca.night_offline_poll,
           COALESCE(pha.active_hw_alarms, 0) AS active_hw_alarms,
           COALESCE(pha.has_dark_alarm, FALSE) AS has_dark_alarm,
           COALESCE(pha.has_daytime_fault, FALSE) AS has_daytime_fault,
           COALESCE(pha.active_alarm_names, '') AS active_alarm_names,
           COALESCE(pca.night_samples > 0, FALSE) AS fresh_tonight,
           (NOT sw.is_daytime_cut
            AND sw.stamp::time >= sw.sunset_t
            AND sw.stamp::time <= (sw.sunset_t + INTERVAL '45 minutes')
            AND pca.max_cop_date IS NOT NULL AND pca.max_cop_date >= NOW() - INTERVAL '24 hours'
            AND pca.max_cop_date < sw.sunset_ts
            AND (pca.last_lit_date >= NOW() - INTERVAL '24 hours' OR pca.lit_arms = 0)
            AND drp.lamp_post_id IS NULL AND COALESCE(cls.cab_state, '') <> 'disabled'
           ) AS in_patrol_window,
           (NOT sw.is_daytime_cut
            AND sw.stamp::time >= sw.sunset_t
            AND sw.stamp::time < '22:00'::time
            AND COALESCE(pca.night_lit, 0) > 0
            AND COALESCE(pca.night_off, 0) > 0
           ) AS partial_arm_dark,
           CASE
               WHEN drp.lamp_post_id IS NOT NULL THEN FALSE
               WHEN cls.control_cabinet_id IS NULL THEN TRUE
               WHEN cls.cab_state <> 'online' THEN FALSE
               WHEN sw.is_daytime_cut OR cls.i_sum > 0.5 OR cls.has_on_relay OR NOT cls.has_rtu_alarm THEN TRUE
               ELSE FALSE
           END AS upstream_energized,
           sw.is_daytime_cut, (pca.max_cop_date BETWEEN sw.sunrise_ts AND sw.stamp) AS daytime_sample,
           COALESCE(pca.daytime_live_sample, FALSE) AS daytime_live_sample
    FROM sl.l_lamppost lp
    {"JOIN target_poles tp ON tp.lamp_post_id = lp.lamp_post_id" if scoped else ""}
    CROSS JOIN sun_window sw
    LEFT JOIN pole_coplog_agg pca ON pca.lamp_post_id = lp.lamp_post_id
    LEFT JOIN pole_hw_agg pha ON pha.lamp_post_id = lp.lamp_post_id
    LEFT JOIN disabled_relay_poles drp ON drp.lamp_post_id = lp.lamp_post_id
    LEFT JOIN cab_live_supply cls ON cls.control_cabinet_id = lp.transformer_id
),
pole_night_eval AS (
    SELECT pob.*,
           CASE
               {"WHEN NOT pob.has_coplog THEN 'unmonitored'" if replay else ""}
               WHEN pob.active_hw_alarms = 0 AND NOT pob.has_dark_alarm AND NOT pob.has_daytime_fault
                    AND pob.is_daytime_cut AND pob.has_coplog AND pob.daytime_sample
                    AND (pob.daytime_live_sample OR NOT pob.fresh_tonight) THEN 'lit'
               WHEN pob.active_hw_alarms = 0 AND NOT pob.has_dark_alarm AND NOT pob.has_daytime_fault
                    AND (NOT pob.has_coplog OR (pob.is_daytime_cut AND NOT pob.fresh_tonight)) THEN 'unmonitored'
               WHEN pob.in_patrol_window AND pob.active_hw_alarms = 0 AND NOT pob.has_dark_alarm
                    AND (pob.lit_arms > 0 OR pob.upstream_energized) THEN 'unmonitored'
               WHEN {stale_reading} THEN 'unlit'
               WHEN pob.lit_arms > 0 AND (pob.fresh_tonight OR (pob.is_daytime_cut AND pob.upstream_energized)) THEN
                   CASE
                       WHEN pob.active_hw_alarms > 0 OR pob.partial_arm_dark THEN 'lit_alarm'
                       ELSE 'lit'
                   END
               WHEN NOT pob.upstream_energized OR pob.has_dark_alarm THEN 'unlit'
               WHEN pob.in_patrol_window AND pob.active_hw_alarms > 0 THEN 'unlit'
               WHEN pob.has_coplog AND pob.lit_arms = 0 THEN 'unlit'
               WHEN NOT pob.has_coplog AND pob.active_hw_alarms > 0 THEN 'unlit'
               ELSE 'unmonitored'
           END AS last_night_status,
           CASE
               {"WHEN NOT pob.has_coplog THEN 'no_controller'" if replay else ""}
               WHEN NOT pob.has_coplog AND pob.active_hw_alarms = 0 AND NOT pob.has_dark_alarm THEN 'no_controller'
               WHEN pob.in_patrol_window AND pob.active_hw_alarms = 0 AND NOT pob.has_dark_alarm
                    AND (pob.lit_arms > 0 OR pob.upstream_energized) THEN 'patrol_pending'
               WHEN {stale_reading} THEN
                   CASE
                       WHEN NOT pob.upstream_energized THEN
                           CASE WHEN pob.box_offline THEN 'box_offline' ELSE 'upstream_deenergized' END
                       WHEN pob.has_dark_alarm THEN 'dark_alarm'
                       WHEN COALESCE(pob.live_online_arms, 0) = 0 THEN 'controller_offline'
                       ELSE 'old_record'
                   END
               WHEN pob.lit_arms > 0 AND (pob.fresh_tonight OR (pob.is_daytime_cut AND pob.upstream_energized)) THEN
                   CASE
                       WHEN pob.active_hw_alarms > 0 THEN 'hw_alarm'
                       WHEN pob.partial_arm_dark THEN 'partial_arm_dark'
                       ELSE 'normal'
                   END
               WHEN NOT pob.has_coplog AND pob.active_hw_alarms > 0 THEN 'no_coplog_alarm'
               WHEN pob.fresh_tonight AND pob.lit_arms = 0 THEN
                   CASE WHEN pob.has_watts THEN 'off_with_power'
                        WHEN COALESCE(pob.night_offline_poll, FALSE) THEN 'controller_offline'
                        WHEN pob.uncertain_off THEN 'invalid_reading'
                        WHEN NOT pob.has_volts THEN 'no_voltage'
                        WHEN pob.is_daytime_cut THEN 'night_off' ELSE 'coplog_off' END
               WHEN pob.box_offline THEN 'box_offline'
               WHEN NOT pob.upstream_energized THEN 'upstream_deenergized'
               WHEN pob.has_dark_alarm THEN 'dark_alarm'
               WHEN pob.in_patrol_window AND pob.active_hw_alarms > 0 THEN 'hw_alarm'
               WHEN pob.has_coplog AND pob.lit_arms = 0 THEN 'coplog_off'
               ELSE 'no_controller'
           END AS base_sub_status
    FROM pole_obs_base pob
),
pole_classified AS (
    SELECT pne.*,
           CASE
               WHEN pne.is_daytime_cut THEN
                   CASE
                       WHEN pne.has_daytime_fault AND (NOT pne.has_coplog OR pne.fresh_tonight OR pne.daytime_sample)
                           THEN CASE WHEN pne.lit_arms > 0 THEN 'lit_alarm' ELSE 'unlit' END
                       WHEN pne.last_night_status IN ('unlit', 'lit_alarm') THEN pne.last_night_status
                       ELSE 'daytime_off'
                   END
               ELSE pne.last_night_status
           END AS pole_status,
           CASE
               WHEN pne.is_daytime_cut
                    AND NOT pne.has_daytime_fault
                    AND pne.last_night_status NOT IN ('unlit', 'lit_alarm')
                   THEN CASE
                       WHEN pne.last_night_status = 'unmonitored' THEN 'daytime_unmonitored'
                       WHEN pne.daytime_live_sample AND pne.lit_arms > 0 THEN 'daytime_energized'
                       WHEN pne.daytime_sample AND (pne.daytime_live_sample OR NOT pne.fresh_tonight) THEN 'daytime_off'
                       ELSE 'daytime_lit'
                   END
               ELSE pne.base_sub_status
           END AS sub_status
    FROM pole_night_eval pne
)"""


# ======================================================================
# Tab 1: AI Briefing Cockpit (Q1.1 & Q1.2)
# ======================================================================

_SETTLED_PERIOD = """period AS (
    SELECT COALESCE(TO_DATE(MAX(read_date_time), 'YYYY-MM-DD'), (NOW() AT TIME ZONE 'Asia/Shanghai')::date - 1) AS last_day
    FROM sl.r_energy_report WHERE report_type = 'D' AND LENGTH(read_date_time) = 10
      AND read_date_time < TO_CHAR(NOW() AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD')
)"""

# A settlement may be retransmitted. If amounts differ, only a unique closing
# reading confirmed by the following day's opening register resolves the tie.
def _daily_meters(days: int = 14) -> str:
    return f"""
meter_values AS MATERIALIZED (
    SELECT DISTINCT e.rtu_id, e.read_date_time AS dt, TO_CHAR(p.last_day - offset_day + 1, 'YYYY-MM-DD') AS next_dt,
           e.start_electric_energy AS opening,
           e.end_electric_energy AS closing,
           CASE WHEN e.all_electric_energy >= 0
                     AND e.end_electric_energy - e.start_electric_energy = e.all_electric_energy
                THEN e.all_electric_energy END AS amount
    FROM period p CROSS JOIN GENERATE_SERIES(0, {days - 1}) offset_day CROSS JOIN sl.r_energy_report e
    WHERE e.read_date_time = TO_CHAR(p.last_day - offset_day, 'YYYY-MM-DD') AND e.report_type = 'D' AND LENGTH(e.read_date_time) = 10
      AND e.read_date_time BETWEEN TO_CHAR(p.last_day - {days - 1}, 'YYYY-MM-DD') AND TO_CHAR(p.last_day, 'YYYY-MM-DD')
),
daily AS (
    SELECT m.rtu_id, m.dt,
           CASE WHEN COUNT(m.amount) = COUNT(*) AND MIN(m.amount) = MAX(m.amount) THEN MAX(m.amount)
                WHEN COUNT(DISTINCT m.amount) FILTER (WHERE m.closing = n.opening) = 1
                THEN MAX(m.amount) FILTER (WHERE m.closing = n.opening)
           END AS kwh
    FROM meter_values m
    LEFT JOIN meter_values n ON n.rtu_id = m.rtu_id AND n.opening = m.closing
      AND m.next_dt = n.dt
    GROUP BY m.rtu_id, m.dt
)"""


def build_q1_1_cockpit_summary_sql(disposed_alarm_ids: Iterable[str] = (), *, watts: str = "al.lamp_power") -> str:
    """Build Q1.1 cockpit summary with non-expired plans (26), active road count (96), and deduplicated active alarms."""
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    ra_disp_filter = f"AND hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    # Local archives affect pending counts only, never the cross-table exclusion.
    lamp_disp_filter = f"AND alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    return f"""
WITH {build_dedup_active_lamp_alarms_ctes_sql()},
self_recovered_lamp AS (
    SELECT DISTINCT ON ({_RECOVERED_LAMP_KEY}) la.hitch_alarm_id
    FROM sl.l_hitch_alarm la
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.l_alonelamp al ON al.alone_lamp_id = la.alone_lamp_id AND al.lamp_post_id = la.lamp_post_id
    {_RECOVERED_LAMP_SELECTION}
),
disabled_rtus_q1 AS (
    SELECT r.rtu_id FROM sl.r_rtu r WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
),
{_SUN_CTES},
rtu_agg AS (
    SELECT COUNT(DISTINCT c.control_cabinet_id) AS cabinet_total,
           COUNT(r.rtu_id) AS rtu_total,
           COUNT(r.rtu_id) FILTER (WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0) AS rtu_disabled,
           COUNT(r.rtu_id) FILTER (
               WHERE NOT (r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0)
                 AND p.cop_date >= NOW() - INTERVAL '2 hours'
           ) AS rtu_online,
           COUNT(r.rtu_id) FILTER (
               WHERE NOT (r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0)
                 AND (p.cop_date IS NULL OR p.cop_date < NOW() - INTERVAL '2 hours')
           ) AS rtu_offline,
           (SELECT COUNT(*) FROM sl.r_rturelay) AS relay_total
    FROM sl.r_rtu r
    LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
),
lamp_agg AS (
    SELECT (SELECT COUNT(*) FROM sl.b_street) AS street_total,
           (SELECT COUNT(DISTINCT street_id) FROM sl.l_lamppost WHERE street_id IS NOT NULL) AS active_street_total,
           (SELECT COUNT(*) FROM sl.l_lamppost) AS pole_total,
           (SELECT COUNT(*) FROM sl.l_alonelamp_control) AS controller_total,
           COUNT(*) AS lamp_total,
           ROUND(SUM(COALESCE({watts}, 0)) / 1000.0, 2)::float8 AS total_rated_kw,
           ROUND(COALESCE(SUM({watts}) FILTER (WHERE e.lamp_effect_name = '主道灯'), 0) / 1000.0, 2)::float8 AS main_road_kw,
           ROUND(COALESCE(SUM({watts}) FILTER (WHERE e.lamp_effect_name = '辅道灯'), 0) / 1000.0, 2)::float8 AS aux_road_kw,
           COUNT(*) FILTER (WHERE e.lamp_effect_name = '主道灯') AS main_road_lamps,
           COUNT(*) FILTER (WHERE e.lamp_effect_name = '辅道灯') AS aux_road_lamps,
           COUNT(*) FILTER (WHERE e.lamp_effect_name = '人行道') AS sidewalk_lamps,
           COUNT(*) FILTER (WHERE e.lamp_effect_name LIKE '景观灯%') AS landscape_lamps
    FROM sl.l_alonelamp al
    LEFT JOIN sl.b_alonelamp_effect e ON e.lamp_effect_id = al.lamp_effect_id
),
latest_open AS (
    SELECT COALESCE(MAX(report_date)::text, '') AS open_rate_date,
           COALESCE(
               (SELECT ROUND(open_rate * 100.0, 2)::float8
                FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0.0
           ) AS open_rate_pct,
           COALESCE(
               (SELECT lamp_count FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS lamp_count,
           COALESCE(
               (SELECT plan_open_count FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS plan_open_count,
           COALESCE(
               (SELECT open_count FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS open_count,
           COALESCE(
               (SELECT abnormal_close_count FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS abnormal_close_count,
           COALESCE(
               (SELECT non_calc_count FROM sl.open_rate
                WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS non_calc_count
    FROM sl.open_rate
    WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
),
latest_online AS (
    SELECT COALESCE(MAX(report_date)::text, '') AS online_rate_date,
           COALESCE(
               (SELECT ROUND(online_rate * 100.0, 2)::float8
                FROM sl.l_lamp_online_rate
                WHERE report_type = 'total' AND date_type = 'D'
                ORDER BY report_date DESC LIMIT 1),
               0.0
           ) AS online_rate_pct,
           COALESCE(
               (SELECT alone_lamp_control_count FROM sl.l_lamp_online_rate
                WHERE report_type = 'total' AND date_type = 'D'
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS alone_lamp_control_count,
           COALESCE(
               (SELECT online_count FROM sl.l_lamp_online_rate
                WHERE report_type = 'total' AND date_type = 'D'
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS online_count,
           COALESCE(
               (SELECT online_lamp_count FROM sl.l_lamp_online_rate
                WHERE report_type = 'total' AND date_type = 'D'
                ORDER BY report_date DESC LIMIT 1),
               0
           ) AS online_lamp_count
    FROM sl.l_lamp_online_rate
    WHERE report_type = 'total' AND date_type = 'D'
),
plans AS (
    SELECT COUNT(*) AS total_plans,
           COUNT(*) FILTER (
               WHERE is_enable = 1
                 AND (end_date IS NULL OR end_date >= (NOW() AT TIME ZONE 'Asia/Shanghai')::date)
           ) AS active_plans,
           COUNT(*) FILTER (
               WHERE is_enable = 1 AND end_date BETWEEN (NOW() AT TIME ZONE 'Asia/Shanghai')::date AND (NOW() AT TIME ZONE 'Asia/Shanghai')::date + 7
           ) AS expiring_plans,
           COUNT(*) FILTER (
               WHERE is_enable = 1 AND end_date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
           ) AS expiring_today,
           COUNT(*) FILTER (
               WHERE is_enable = 1 AND end_date IS NOT NULL AND end_date < (NOW() AT TIME ZONE 'Asia/Shanghai')::date
           ) AS expired_plans
    FROM sl.l_onoff_plan
),
alarms AS (
    SELECT (SELECT COUNT(*) FROM sl.r_hitch_alarm) AS raw_rtu_alarms,
           (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 0) AS active_rtu_alarms,
           (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 0 AND rtu_id NOT IN (SELECT rtu_id FROM disabled_rtus_q1) {ra_disp_filter}) AS undisposed_active_rtu_alarms,
           (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 1) AS recovered_rtu_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm_report WHERE COALESCE(is_conduct, 0) = 0) AS raw_lamp_report_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm WHERE alarm_state = 0) AS active_lamp_live_alarms,
           (SELECT COUNT(*) FROM merged_active_lamp_alarms WHERE COALESCE(resolved_rtu_id, '') NOT IN (SELECT rtu_id FROM disabled_rtus_q1) {lamp_disp_filter}) AS undisposed_dedup_lamp_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm_report WHERE COALESCE(is_conduct, 0) = 0 AND hitch_dic_id IN ('htch028', 'htch045')) AS lamp_offline_noise,
           (SELECT COUNT(*) FROM merged_active_lamp_alarms WHERE hitch_dic_id NOT IN ('htch028', 'htch045') AND COALESCE(resolved_rtu_id, '') NOT IN (SELECT rtu_id FROM disabled_rtus_q1) {lamp_disp_filter}) AS actionable_lamp_report_alarms,
           (SELECT COUNT(*) FROM self_recovered_lamp) AS self_recovered_lamp_alarms,
           (SELECT COUNT(DISTINCT rtu_id) FROM sl.r_hitch_alarm WHERE conduct_statue = 0) AS fault_rtu_clusters
),
{_SETTLED_PERIOD}, {_daily_meters()},
yesterday_energy AS (
    SELECT ROUND(SUM(d.kwh), 2)::float8 AS yesterday_total_kwh, MAX(d.dt) AS latest_energy_date
    FROM daily d JOIN sl.r_rtu r ON r.rtu_id = d.rtu_id
    JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    WHERE d.dt = (SELECT last_day::text FROM period) AND r.rtu_id NOT IN (SELECT rtu_id FROM disabled_rtus_q1)
)
SELECT * FROM sun, rtu_agg, lamp_agg, latest_open, latest_online, plans, alarms, yesterday_energy;
"""


Q1_1_COCKPIT_SUMMARY = build_q1_1_cockpit_summary_sql()

Q1_2_STREET_RATES = """
WITH max_dt AS (
    SELECT MAX(report_date) AS dt
    FROM sl.open_rate
    WHERE report_type = 'street' AND date_type = 'D' AND calc_mode = 2
),
st_poles AS (
    SELECT street_id, COUNT(*) AS pole_count
    FROM sl.l_lamppost
    GROUP BY street_id
)
SELECT s.street_id,
       s.street_name,
       COALESCE(sp.pole_count, 0) AS pole_count,
       o.report_date::text AS report_date,
       o.lamp_count,
       o.plan_open_count,
       (o.plan_open_count - o.non_calc_count) AS effective_eval_lamps,
       o.open_count,
       o.abnormal_close_count,
       o.non_calc_count,
       ROUND(o.open_rate * 100.0, 2)::float8 AS open_rate_pct,
       ROUND(COALESCE(l.online_rate, 0) * 100.0, 2)::float8 AS online_rate_pct,
       COALESCE(l.online_count, 0) AS online_controllers,
       COALESCE(l.alone_lamp_control_count, 0) AS total_controllers
FROM st_poles sp
JOIN sl.b_street s ON s.street_id = sp.street_id
LEFT JOIN sl.open_rate o
       ON o.report_key_id = s.street_id
      AND o.report_date = (SELECT dt FROM max_dt)
      AND o.report_type = 'street'
      AND o.date_type = 'D'
      AND o.calc_mode = 2
LEFT JOIN sl.l_lamp_online_rate l
       ON l.report_key_id = s.street_id
      AND l.report_date = (SELECT dt FROM max_dt)
      AND l.report_type = 'street'
      AND l.date_type = 'D'
WHERE COALESCE(sp.pole_count, 0) > 0
ORDER BY COALESCE(o.abnormal_close_count, 0) DESC, COALESCE(o.open_rate, 1) ASC, s.street_name
LIMIT 150;
"""


def build_q_streets_catalog_sql(disposed_alarm_ids: Iterable[str] = (), *, replay: ReplayWindow | None = None) -> str:
    """Build streets catalog combining live per-pole state counts with dated yesterday report metrics."""
    pole_cte = build_pole_classified_cte_sql(disposed_alarm_ids, replay=replay)
    return f"WITH {pole_cte}, {_STREET_CATALOG};"


_STREET_CATALOG = """
max_dt AS (
    SELECT MAX(report_date) AS dt
    FROM sl.open_rate
    WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
),
st_assets AS (
    SELECT pc.street_id,
           COUNT(*) AS pole_count,
           COALESCE(SUM(pc.arm_count), 0)::bigint AS lamp_count,
           COUNT(*) FILTER (WHERE pc.pole_status IN ('unlit', 'lit_alarm')) AS live_fault_poles,
           COUNT(*) FILTER (WHERE pc.pole_status = 'unlit') AS live_unlit_poles,
           COUNT(*) FILTER (WHERE pc.pole_status = 'lit_alarm') AS live_lit_alarm_poles,
           COUNT(*) FILTER (
               WHERE pc.pole_status = 'lit'
                  OR (pc.pole_status = 'daytime_off' AND pc.last_night_status = 'lit')
           ) AS live_lit_poles,
           COUNT(*) FILTER (
               WHERE pc.pole_status = 'unmonitored'
                  OR (pc.pole_status = 'daytime_off' AND pc.last_night_status = 'unmonitored')
           ) AS unmonitored_poles
    FROM pole_classified pc
    GROUP BY pc.street_id
)
SELECT s.street_id,
       s.street_name,
       COALESCE(sa.pole_count, 0) AS pole_count,
       COALESCE(sa.lamp_count, 0) AS lamp_count,
       COALESCE(sa.live_fault_poles, 0) AS live_fault_poles,
       COALESCE(sa.live_unlit_poles, 0) AS live_unlit_poles,
       COALESCE(sa.live_lit_alarm_poles, 0) AS live_lit_alarm_poles,
       COALESCE(sa.live_lit_poles, 0) AS live_lit_poles,
       COALESCE(sa.unmonitored_poles, 0) AS unmonitored_poles,
       ROUND(COALESCE(o.open_rate, 0) * 100.0, 2)::float8 AS open_rate_pct,
       ROUND(COALESCE(o.open_rate, 0) * 100.0, 2)::float8 AS report_open_rate_pct,
       ROUND(l.online_rate * 100, 2)::float8 AS report_online_rate_pct,
       COALESCE(o.report_date::text, (SELECT dt::text FROM max_dt), '') AS report_date,
       COALESCE(o.non_calc_count, 0) AS non_calc_lamps,
       COALESCE(o.abnormal_close_count, 0) AS abnormal_close_count
FROM sl.b_street s
LEFT JOIN st_assets sa ON sa.street_id = s.street_id
LEFT JOIN sl.open_rate o
       ON o.report_key_id = s.street_id
      AND o.report_date = (SELECT dt FROM max_dt)
      AND o.report_type = 'street'
      AND o.date_type = 'D'
      AND o.calc_mode = 2
LEFT JOIN sl.l_lamp_online_rate l ON l.report_key_id = s.street_id
      AND l.report_date = (SELECT dt FROM max_dt) AND l.report_type = 'street' AND l.date_type = 'D'
WHERE COALESCE(sa.pole_count, 0) > 0
ORDER BY COALESCE(sa.pole_count, 0) DESC, s.street_name
LIMIT 150
"""


Q_STREETS_CATALOG = build_q_streets_catalog_sql()


# ======================================================================
# Tab 2: 9-Layer Topology & GIS Spatial Map (Q2.1, Q2.2, Q2.3)
# ======================================================================


def build_directory_sql(disposed: Iterable[str], query: str = "", limit: int = 8, *, replay: ReplayWindow | None = None) -> str:
    """Share the topology classifier across road, cabinet and pole results in one pass."""
    excluded = _clean_disposed_sql_list(disposed)
    alarm_filter = f"AND hitch_alarm_id NOT IN ({excluded})" if excluded else ""
    la_alarm_filter = f"AND la.hitch_alarm_id NOT IN ({excluded})" if excluded else ""
    pattern = sql_ilike_contains(query)
    matches = targets = restrict = ""
    if query:
        restrict = "WHERE c.control_cabinet_id IN (SELECT id FROM matched_boxes)"
        targets = f"""
matched_boxes AS MATERIALIZED (
    SELECT c.control_cabinet_id AS id
    FROM sl.r_control_cabinet c JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    WHERE c.control_cabinet_code ILIKE {pattern} OR r.rtu_code ILIKE {pattern}
       OR c.control_cabinet_name ILIKE {pattern} OR r.rtu_name ILIKE {pattern} OR s.street_name ILIKE {pattern}
    UNION
    SELECT lp.transformer_id FROM sl.l_lamppost lp JOIN sl.b_street s ON s.street_id = lp.street_id
    WHERE s.street_name ILIKE {pattern}
), target_poles AS MATERIALIZED (
    SELECT lp.lamp_post_id FROM sl.l_lamppost lp LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
    WHERE lp.transformer_id IN (SELECT id FROM matched_boxes) OR s.street_name ILIKE {pattern}
       OR lp.lamp_post_code ILIKE {pattern}
),"""
        matches = f""",
streets AS (
    SELECT s.street_name AS road, COUNT(DISTINCT p.lamp_post_id) AS pole_count,
           COUNT(DISTINCT p.lamp_post_id) FILTER (WHERE p.pole_status IN ('unlit', 'lit_alarm')) AS fault_poles,
           ROUND(MAX(o.open_rate) * 100, 2)::float8 AS open_rate_pct, MAX(o.report_date)::text AS report_date
    FROM poles p JOIN sl.b_street s ON s.street_id = p.street_id
    LEFT JOIN sl.open_rate o ON o.report_key_id = s.street_id AND o.report_type = 'street'
        AND o.date_type = 'D' AND o.calc_mode = 2 AND o.report_date = (SELECT MAX(report_date) FROM sl.open_rate WHERE report_type = 'street'
            AND date_type = 'D' AND calc_mode = 2 AND report_date < CURRENT_DATE)
    WHERE s.street_name ILIKE {pattern}
    GROUP BY s.street_id, s.street_name ORDER BY LENGTH(s.street_name), s.street_name LIMIT {int(limit)}
), matched AS (
    SELECT p.lamp_post_code AS pole_code, s.street_name AS road, c.control_cabinet_code AS cabinet_code,
           lp.gcjx_tude::float8 AS lng, lp.gcjy_tude::float8 AS lat,
           r.rtu_code, p.pole_status AS status, p.active_alarm_names AS alarms,
           (
               SELECT COALESCE(STRING_AGG(DISTINCT d.hitch_name, '、'), '')
               FROM sl.l_hitch_alarm la
               JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
               WHERE la.lamp_post_id = p.lamp_post_id
                 AND la.alarm_state = 1 {la_alarm_filter}
           ) AS non_current_alarms,
           p.sub_status, p.active_hw_alarms AS alarm_count, p.max_cop_date::text AS last_report_at,
           CASE WHEN p.sub_status = 'controller_offline' AND p.fresh_tonight THEN ARRAY(
               SELECT a.alone_lamp_id FROM sl.l_alonelamp a WHERE a.lamp_post_id = p.lamp_post_id
           ) END AS alone_lamp_ids,
           p.has_coplog, p.has_coplog AND p.sub_status NOT IN ('daytime_energized', 'daytime_off')
               AND (p.is_daytime_cut OR NOT p.fresh_tonight) AS historical_reading
    FROM poles p LEFT JOIN sl.b_street s ON s.street_id = p.street_id
    JOIN sl.l_lamppost lp ON lp.lamp_post_id=p.lamp_post_id
    LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = p.control_cabinet_id
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = p.control_cabinet_id
    WHERE p.lamp_post_code ILIKE {pattern}
    ORDER BY LENGTH(p.lamp_post_code), p.lamp_post_code LIMIT {int(limit)}
)"""
    return f"""
WITH {targets} {build_pole_classified_cte_sql(disposed, scoped=bool(query), replay=replay)},
poles AS MATERIALIZED (
    SELECT pc.control_cabinet_id, pc.street_id, pc.pole_status
           {", pc.lamp_post_id, pc.active_alarm_names, pc.lamp_post_code, pc.has_coplog, pc.sub_status, pc.fresh_tonight, pc.is_daytime_cut, pc.active_hw_alarms, pc.max_cop_date" if query else ""}
    FROM pole_classified pc
), coverage AS (
    SELECT p.control_cabinet_id, COUNT(*) AS downstream_poles,
           COUNT(*) FILTER (WHERE p.pole_status IN ('unlit','lit_alarm')) AS downstream_faults,
           ARRAY_AGG(DISTINCT s.street_name ORDER BY s.street_name) FILTER (WHERE s.street_name IS NOT NULL) AS roads
    FROM poles p LEFT JOIN sl.b_street s ON s.street_id = p.street_id GROUP BY 1
), alarms AS (
    SELECT rtu_id, COUNT(*) AS alarm_count FROM sl.r_hitch_alarm WHERE conduct_statue = 0 {alarm_filter} GROUP BY 1
), cabinets AS (
    SELECT c.control_cabinet_code AS cabinet_code, r.rtu_code, c.control_cabinet_name AS name,
           c.gcjx_tude::float8 AS gcj_lng, c.gcjy_tude::float8 AS gcj_lat,
           r.gcjx_tude::float8 AS rtu_gcj_lng, r.gcjy_tude::float8 AS rtu_gcj_lat,
           s.street_name AS registered_road, cp.roads, cp.downstream_poles, cp.downstream_faults, a.alarm_count,
           cs.cab_state AS online_state, p.rtu_scale_u1::float8 AS u_a, p.rtu_scale_u2::float8 AS u_b,
           p.rtu_scale_u3::float8 AS u_c, p.rtu_scale_isp1::float8 AS i_a, p.rtu_scale_isp2::float8 AS i_b,
           p.rtu_scale_isp3::float8 AS i_c, p.phase_current_sum::float8 AS total_current_a,
           p.road_power_types, p.road_rating_isps, p.road_isps, p.relay_current_sum::float8 AS outgoing_a,
           p.road_realy_ids, p.on_relay_ids, p.off_relay_ids,
           ({"p.cop_date IS NOT NULL" if replay else "p.cop_date BETWEEN NOW() - INTERVAL '2 hours' AND NOW()"}) IS TRUE AS relay_patrol_fresh,
           TO_CHAR(p.cop_date, 'YYYY-MM-DD HH24:MI:SS') AS cop_date
    FROM sl.r_rtu r JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    JOIN cab_live_supply cs ON cs.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id LEFT JOIN coverage cp ON cp.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN {replay.phases() if replay else "sl.r_coplog_phase"} p ON p.rtu_id = r.rtu_id LEFT JOIN alarms a ON a.rtu_id = r.rtu_id
    {restrict}
    ORDER BY r.rtu_code
){matches}
SELECT (SELECT JSON_AGG(cabinets) FROM cabinets) AS cabinets
       {", (SELECT JSON_AGG(streets) FROM streets) AS streets, (SELECT JSON_AGG(matched) FROM matched) AS poles" if query else ""}
       {", is_daytime_cut, sunset_ts::text AS starts, (CASE WHEN is_daytime_cut THEN sunrise_ts ELSE stamp END)::text AS ends FROM sun_window" if query else ""}
"""


def _effective_lamps(bindings: dict[str, str] | None) -> str:
    if not bindings:
        return "sl.l_alonelamp"
    pairs = ",".join(f"({sql_quote(head)},{sql_quote(line)})" for head, line in bindings.items())
    return f"""(SELECT h.alone_lamp_id,h.lamp_post_id,h.alone_lamp_control_id,h.lamp_power,
                COALESCE(NULLIF(h.rtu_road_id,''),local_line.target) AS rtu_road_id
                FROM sl.l_alonelamp h LEFT JOIN (VALUES {pairs}) local_line(head,target)
                ON local_line.head=h.alone_lamp_id)"""


def build_rating_check_sql(bindings: dict[str, str]) -> str:
    return f"""
SELECT r.rtu_code AS "RTU编号", b.control_cabinet_name AS "配电箱",
       concat(coalesce(rl.rturelay_number,sw.road_switch_number),'-',rd.power_type,'-',rd.rturoad_number) AS "回路",
       count(a.alone_lamp_id) AS "挂灯数", rd.rturoad_id AS line_key
FROM sl.r_rturoad rd JOIN sl.r_road_switch sw USING(road_switch_id)
JOIN sl.r_rtu r ON r.control_cabinet_id=sw.control_cabinet_id
LEFT JOIN sl.r_rturelay rl ON rl.rturelay_id=sw.rturelay_id AND rl.rtu_id=r.rtu_id
JOIN sl.r_control_cabinet b ON b.control_cabinet_id=r.control_cabinet_id
JOIN {_effective_lamps(bindings)} a ON a.rtu_road_id=rd.rturoad_id
WHERE COALESCE(rd.rtu_rating_isp,0)=0 GROUP BY 1,2,3,5 ORDER BY 1,3
"""


def build_wiring_sql(rtu_codes: list[str], bindings: dict[str, str] | None = None, *, end: datetime | None = None,
                     replay: ReplayWindow | None = None) -> str:
    """Fetch all circuits for the displayed cabinets in one batch, including empty relays."""
    codes = ", ".join(sql_quote(code) for code in rtu_codes)
    until = f"TIMESTAMP '{end}'" if end else "localtimestamp"
    since = f"TIMESTAMP '{end - timedelta(hours=48)}'" if end else "localtimestamp - interval '48 hours'"
    if replay:
        since, until = f"TIMESTAMP '{replay.start}'", f"TIMESTAMP '{replay.end}'"
    return f"""
WITH peaks AS (
    SELECT h.rtu_id, trim(x.num) num, trim(x.branch) branch, trim(x.phase) phase,
           max(CASE WHEN trim(x.amps) ~ '^[0-9]+([.][0-9]+)?$' THEN x.amps::float8 END) AS peak_a
    FROM sl.r_his_coplog_phase h JOIN sl.r_rtu box USING(rtu_id)
    CROSS JOIN LATERAL unnest(string_to_array(h.road_ids,','),string_to_array(h.road_realy_ids,','),
        string_to_array(h.road_power_types,','),string_to_array(h.road_isps,',')) x(num,branch,phase,amps)
    WHERE h.is_succeeded=1 AND h.cop_date BETWEEN {since} AND {until} AND box.rtu_code IN ({codes})
    GROUP BY 1,2,3,4
), wiring_roads AS (
    SELECT rl.rtu_id, rl.rturelay_number AS relay_no, rl.rturelay_name AS relay_name,
           rl.is_enabled, rl.external_power_flag, rs.road_switch_id, rd.rturoad_number AS circuit_no,
           rd.rturoad_id, rd.rturoad_name AS circuit_name, rd.power_type AS phase,
           COUNT(DISTINCT al.alone_lamp_id) FILTER (WHERE lp.lamp_post_id IS NOT NULL) AS lamp_count,
           rd.rtu_rating_isp::float8 AS rated_a, rc.road_isp::float8 AS current_a,
           rc.leak_current::float8 AS leak_ma,
           BOOL_OR(lp.lamp_post_id IS NOT NULL) AS has_lamps,
           ARRAY_AGG(DISTINCT lp.lamp_post_code ORDER BY lp.lamp_post_code)
               FILTER (WHERE lp.lamp_post_code IS NOT NULL) AS pole_codes,
           ARRAY_AGG(DISTINCT lp.lamp_post_code || ':' || al.alone_lamp_id::text)
               FILTER (WHERE lp.lamp_post_code IS NOT NULL AND al.alone_lamp_id IS NOT NULL) AS lamp_poles
    FROM sl.r_rturelay rl
    JOIN sl.r_rtu r ON r.rtu_id = rl.rtu_id
    LEFT JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id AND rs.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
    LEFT JOIN {replay.roads() if replay else "sl.r_coplog"} rc ON rc.rtu_id = rl.rtu_id AND rc.rtu_road_id = rd.rturoad_id
    LEFT JOIN {_effective_lamps(bindings)} al ON al.rtu_road_id = rd.rturoad_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = al.lamp_post_id AND lp.transformer_id = r.control_cabinet_id
    WHERE r.rtu_code IN ({codes})
    GROUP BY rl.rtu_id, rl.rturelay_number, rl.rturelay_name, rl.is_enabled, rl.external_power_flag,
             rs.road_switch_id, rd.rturoad_id, rd.rturoad_number, rd.rturoad_name, rd.power_type, rd.rtu_rating_isp,
             rc.road_isp, rc.leak_current
)
SELECT w.rtu_id, JSON_AGG(to_jsonb(w) || jsonb_build_object('peak_a',p.peak_a)
                          ORDER BY w.relay_no, w.circuit_no) AS wiring_rows
FROM wiring_roads w LEFT JOIN peaks p ON p.rtu_id=w.rtu_id AND p.num=w.circuit_no::text
    AND p.branch=w.relay_no::text AND p.phase=w.phase GROUP BY w.rtu_id;
"""


def build_q2_1_cabinets_sql(disposed_alarm_ids: Iterable[str] = (), *, replay: ReplayWindow | None = None) -> str:
    """Build Q2.1 all-cabinets query using canonical per-pole state classification & cross-street breakdown."""
    pole_cte = build_pole_classified_cte_sql(disposed_alarm_ids, replay=replay)
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    ra_disp_filter = f"AND a.hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    return f"""
WITH {pole_cte},
rtu_al AS (
    SELECT a.rtu_id,
           STRING_AGG(DISTINCT a.hitch_intro, ';' ORDER BY a.hitch_intro)
               FILTER (WHERE a.conduct_statue = 0 {ra_disp_filter}) AS alarm_details,
           json_agg(json_build_object('id', a.hitch_alarm_id, 'name', d.hitch_name))
               FILTER (WHERE a.conduct_statue = 0 {ra_disp_filter}) AS current_events,
           COUNT(*) FILTER (WHERE a.conduct_statue = 0 {ra_disp_filter}) AS active_rtu_alarms,
           STRING_AGG(DISTINCT d.hitch_name, '、') FILTER (WHERE a.conduct_statue = 0 {ra_disp_filter}) AS rtu_alarm_names
    FROM sl.r_hitch_alarm a
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    GROUP BY a.rtu_id
),
cab_street_agg AS (
    SELECT pc.control_cabinet_id,
           COALESCE(s.street_name, '未标注路段') AS road_name,
           COUNT(*) AS poles,
           COALESCE(SUM(pc.arm_count), 0)::bigint AS lamp_cnt,
           COUNT(*) FILTER (WHERE pc.pole_status IN ('unlit', 'lit_alarm')) AS fault_poles,
           COUNT(*) FILTER (WHERE pc.pole_status = 'unlit') AS unlit,
           COUNT(*) FILTER (WHERE pc.pole_status = 'lit_alarm') AS lit_alarm,
           COUNT(*) FILTER (
               WHERE pc.pole_status = 'lit'
                  OR (pc.pole_status = 'daytime_off' AND pc.last_night_status = 'lit')
           ) AS lit,
           COUNT(*) FILTER (
               WHERE pc.pole_status = 'unmonitored'
                  OR (pc.pole_status = 'daytime_off' AND pc.last_night_status = 'unmonitored')
           ) AS unmonitored,
           COALESCE(SUM(pc.active_hw_alarms), 0)::bigint AS hw_alarms
    FROM pole_classified pc
    LEFT JOIN sl.b_street s ON s.street_id = pc.street_id
    WHERE pc.control_cabinet_id IS NOT NULL
    GROUP BY pc.control_cabinet_id, COALESCE(s.street_name, '未标注路段')
),
cab_poles AS (
    SELECT csa.control_cabinet_id,
           SUM(csa.poles)::bigint AS pole_count,
           SUM(csa.fault_poles)::bigint AS downstream_fault_poles,
           SUM(csa.unlit)::bigint AS unlit_poles,
           SUM(csa.lit_alarm)::bigint AS lit_alarm_poles,
           SUM(csa.lit)::bigint AS lit_poles,
           SUM(csa.unmonitored)::bigint AS unmonitored_poles,
           SUM(csa.lamp_cnt)::bigint AS lamp_count,
           SUM(csa.hw_alarms)::bigint AS lamp_fault_alarms,
           json_agg(
               json_build_object(
                   'road', csa.road_name,
                   'poles', csa.poles,
                   'fault_poles', csa.fault_poles,
                   'unlit', csa.unlit,
                   'lit_alarm', csa.lit_alarm,
                   'lit', csa.lit,
                   'unmonitored', csa.unmonitored
               ) ORDER BY csa.poles DESC, csa.road_name
           ) AS street_breakdown
    FROM cab_street_agg csa
    GROUP BY csa.control_cabinet_id
),
rel_agg AS (
    SELECT rl.rtu_id,
           COUNT(*) AS relay_total,
           COUNT(*) FILTER (WHERE COALESCE(rl.is_enabled, 1) = 1) AS relay_enabled_cnt,
           COUNT(*) FILTER (WHERE COALESCE(rl.external_power_flag, 0) = 1) AS ext_power_cnt
    FROM sl.r_rturelay rl
    GROUP BY rl.rtu_id
)
SELECT c.control_cabinet_id,
       c.control_cabinet_code,
       c.control_cabinet_name,
       r.rtu_id,
       r.rtu_code,
       r.rtu_name,
       c.street_id,
       COALESCE(s.street_name, '') AS street_name,
       c.gcjx_tude::float8 AS gcj_lng, c.gcjy_tude::float8 AS gcj_lat,
       r.gcjx_tude::float8 AS rtu_gcj_lng, r.gcjy_tude::float8 AS rtu_gcj_lat,
       COALESCE(c.wgs84x_tude, r.wgs84x_tude)::float8 AS wgs84_lng,
       COALESCE(c.wgs84y_tude, r.wgs84y_tude)::float8 AS wgs84_lat,
       COALESCE(c.x_tude, r.x_tude)::float8 AS bd09_lng,
       COALESCE(c.y_tude, r.y_tude)::float8 AS bd09_lat,
       (COALESCE(c.gcjx_tude, 0) NOT BETWEEN 110.5 AND 112.5
        OR COALESCE(c.gcjy_tude, 0) NOT BETWEEN 23.5 AND 25.5) AS coord_anomaly,
       CASE
           WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
           WHEN {"live" if replay else "p"}.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online'
           ELSE 'offline'
       END AS online_state,
       p.rtu_scale_u1::float8 AS u_a,
       p.rtu_scale_u2::float8 AS u_b,
       p.rtu_scale_u3::float8 AS u_c,
       p.rtu_scale_isp1::float8 AS i_a,
       p.rtu_scale_isp2::float8 AS i_b,
       p.rtu_scale_isp3::float8 AS i_c,
       p.phase_current_sum::float8 AS total_current_a, p.relay_current_sum::float8 AS outgoing_a,
       p.road_ids, p.road_power_types, p.road_rating_isps, p.road_isps, p.road_realy_ids,
       ratings.periods IS NOT NULL AS time_based_rating, ratings.periods AS rating_periods,
       ra.alarm_details, p.relay_ids, p.relay_isps, p.a_power_factor, p.b_power_factor, p.c_power_factor,
       p.on_relay_ids,
       p.off_relay_ids,
       ({"p.cop_date IS NOT NULL" if replay else "p.cop_date BETWEEN NOW() - INTERVAL '2 hours' AND NOW()"}) IS TRUE AS relay_patrol_fresh,
       p.cop_date::text AS last_patrol_time,
       COALESCE(cp.pole_count, 0) AS pole_count,
       COALESCE(cp.pole_count, 0) AS downstream_pole_count,
       COALESCE(cp.downstream_fault_poles, 0) AS downstream_fault_poles,
       COALESCE(cp.unlit_poles, 0) AS unlit_poles,
       COALESCE(cp.lit_alarm_poles, 0) AS lit_alarm_poles,
       COALESCE(cp.lit_poles, 0) AS lit_poles,
       COALESCE(cp.unmonitored_poles, 0) AS unmonitored_poles,
       COALESCE(cp.street_breakdown, '[]'::json) AS street_breakdown,
       COALESCE(cp.lamp_count, 0) AS lamp_count,
       ra.current_events, COALESCE(ra.active_rtu_alarms, 0) AS active_rtu_alarms,
       COALESCE(ra.rtu_alarm_names, '') AS rtu_alarm_names,
       COALESCE(cp.lamp_fault_alarms, 0) AS downstream_lamp_faults,
       COALESCE(cp.lamp_fault_alarms, 0) AS downstream_lamp_alarms_raw,
       COALESCE(rg.relay_total, 0) AS relay_total,
       COALESCE(rg.relay_enabled_cnt, 0) AS relay_enabled_cnt,
       COALESCE(rg.ext_power_cnt, 0) AS ext_power_cnt
FROM sl.r_control_cabinet c
JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
LEFT JOIN sl.b_street s ON s.street_id = c.street_id
{"LEFT JOIN sl.r_coplog_phase live ON live.rtu_id = r.rtu_id" if replay else ""}
LEFT JOIN {replay.phases() if replay else "sl.r_coplog_phase"} p ON p.rtu_id = r.rtu_id
LEFT JOIN rtu_al ra ON ra.rtu_id = r.rtu_id
LEFT JOIN cab_poles cp ON cp.control_cabinet_id = c.control_cabinet_id
LEFT JOIN rel_agg rg ON rg.rtu_id = r.rtu_id
LEFT JOIN (
    SELECT rtu_id, JSON_AGG(JSON_BUILD_OBJECT(
        'start_type', start_time_type, 'start', start_time, 'end_type', end_time_type, 'end', end_time,
        'roads', road_isp
    ) ORDER BY data_sort) AS periods
    FROM sl.r_road_rating_set GROUP BY rtu_id
) ratings ON ratings.rtu_id = r.rtu_id
ORDER BY r.rtu_code;
"""


Q2_1_ALL_CABINETS = build_q2_1_cabinets_sql()


def build_q2_2_poles_sql(
    *,
    replay: ReplayWindow | None = None,
    ranked_catalog: bool = False,
    road: str | None = None,
    cabinet_code: str | None = None,
    pole_code: str | None = None,
    search: str | None = None,
    disposed_alarm_ids: Iterable[str] = (),
    limit: int = 500,
    offset: int = 0,
) -> str:
    """Build Q2.2 poles GIS + dual-arm JSON_AGG query using canonical pole classification & OFFSET pagination."""
    clauses: list[str] = []
    if cabinet_code and cabinet_code.strip():
        clauses.append(sql_cabinet_match_expr("cc", "r", cabinet_code))
    if road and road.strip():
        clauses.append(sql_street_match_expr("s.street_name", road))
    if pole_code and pole_code.strip():
        p_raw = pole_code.strip()
        q_pole = sql_quote(p_raw)
        pat_pole = sql_ilike_contains(p_raw)
        clauses.append(
            f"(lp.lamp_post_code = {q_pole} OR ("
            f"NOT EXISTS (SELECT 1 FROM sl.l_lamppost lp_ex WHERE lp_ex.lamp_post_code = {q_pole}) "
            f"AND lp.lamp_post_code ILIKE {pat_pole}))"
        )
    if search and search.strip():
        s_raw = search.strip()
        pat_s = sql_ilike_contains(s_raw)
        clauses.append(
            f"({sql_street_match_expr('s.street_name', s_raw)} OR lp.lamp_post_code ILIKE {pat_s} "
            f"OR r.rtu_code ILIKE {pat_s} OR cc.control_cabinet_code ILIKE {pat_s} "
            f"OR cc.control_cabinet_name ILIKE {pat_s})"
        )

    if ranked_catalog:
        clauses.append("s.street_name = (SELECT street_name FROM preferred)")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cap = max(1, min(int(limit), SQL_MAX_ROWS_CEILING))
    off = max(0, int(offset))
    offset_sql = f"OFFSET {off}" if off > 0 else ""
    pole_cte = build_pole_classified_cte_sql(disposed_alarm_ids, scoped=not ranked_catalog, replay=replay)
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    nc_disp_filter = f"AND la.hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""

    poles = f"""
WITH target_poles AS (
    SELECT lp.lamp_post_id,
           lp.lamp_post_code,
           lp.lamp_post_number,
           lp.street_side_id, lp.street_id,
           COALESCE(s.street_name, '') AS street_name,
           lp.transformer_id AS control_cabinet_id,
           COALESCE(cc.control_cabinet_code, '') AS control_cabinet_code,
           COALESCE(cc.control_cabinet_name, '') AS control_cabinet_name,
           COALESCE(r.rtu_id, '') AS rtu_id,
           COALESCE(r.rtu_code, '') AS rtu_code,
           lp.gcjx_tude::float8 AS gcj_lng,
           lp.gcjy_tude::float8 AS gcj_lat,
           lp.wgs84x_tude::float8 AS wgs84_lng,
           lp.wgs84y_tude::float8 AS wgs84_lat,
           lp.x_tude::float8 AS bd09_lng,
           lp.y_tude::float8 AS bd09_lat
    FROM sl.l_lamppost lp
    LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
    LEFT JOIN sl.r_control_cabinet cc ON cc.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = cc.control_cabinet_id
    {where_sql}
    ORDER BY lp.lamp_post_number NULLS LAST, lp.lamp_post_code, lp.lamp_post_id
    LIMIT {cap} {offset_sql}
),
{"" if ranked_catalog else pole_cte + ","}
{_PLAN_CTES},
night_actions AS (
    SELECT al.alone_lamp_id, t.action_label,
           DENSE_RANK() OVER (PARTITION BY al.alone_lamp_id ORDER BY at_time DESC) AS seq
    FROM target_poles tp
    JOIN sl.l_alonelamp al USING (lamp_post_id)
    JOIN lamp_readings lc USING (alone_lamp_id)
    JOIN steps t ON tp.street_id = ANY(t.streets)
        AND (t.sides IS NULL OR tp.street_side_id = ANY(t.sides))
        AND (t.numbers IS NULL OR tp.lamp_post_number::text = ANY(t.numbers))
        AND (t.effects IS NULL OR al.lamp_effect_id = ANY(t.effects))
    CROSS JOIN sun_window sw
    CROSS JOIN LATERAL (
        SELECT sw.sunset_ts::date + t.start_time::time
            + CASE WHEN t.start_time::time < sw.sunrise_t THEN INTERVAL '1 day' ELSE INTERVAL '0' END AS at_time
    ) a
    WHERE lc.is_switch_on = 0 AND lc.active_power = 0 AND lc.voltage > 100
        AND t.strat_time_type = 0 AND t.pole_group IS NULL AND t.start_adjust_min = 0
        AND lc.cop_date BETWEEN sw.sunset_ts AND NOW() AND at_time BETWEEN sw.sunset_ts AND lc.cop_date
),
planned_off AS (
    SELECT alone_lamp_id FROM night_actions WHERE seq = 1
    GROUP BY alone_lamp_id HAVING BOOL_AND(action_label = '关灯')
),
controller_counts AS (
    SELECT ctrl.lamp_post_id,
           COUNT(DISTINCT ctrl.alone_lamp_control_id) AS registered_controllers,
           COUNT(DISTINCT ctrl.alone_lamp_control_id) FILTER (WHERE lc.alone_lamp_id IS NOT NULL) AS reporting_controllers,
           COUNT(DISTINCT ctrl.alone_lamp_control_id) FILTER (
               WHERE lc.cop_date BETWEEN NOW() - INTERVAL '24 hours' AND NOW()
           ) AS recent_controllers
    FROM target_poles tp
    JOIN sl.l_alonelamp_control ctrl ON ctrl.lamp_post_id = tp.lamp_post_id
    LEFT JOIN sl.l_alonelamp al ON al.alone_lamp_control_id = ctrl.alone_lamp_control_id
                               AND al.lamp_post_id = ctrl.lamp_post_id
    LEFT JOIN {"lamp_readings" if replay else "sl.l_coplog"} lc ON lc.alone_lamp_id = al.alone_lamp_id
    GROUP BY ctrl.lamp_post_id
),
arm_faults AS (
    SELECT lamp_post_id, eff_key, STRING_AGG(DISTINCT hitch_name, '、') AS names
    FROM merged_pole_hw_raw WHERE eff_key <> '' GROUP BY lamp_post_id, eff_key
),
raw_non_current AS (
    SELECT la.lamp_post_id,
           COALESCE(la.lamp_effect_id, al_nc.lamp_effect_id, '') AS eff_key,
           COALESCE(d.hitch_name, '单灯故障') AS hitch_name
    FROM target_poles tp
    JOIN sl.l_hitch_alarm la ON la.lamp_post_id = tp.lamp_post_id
    LEFT JOIN sl.l_alonelamp al_nc ON al_nc.alone_lamp_id = la.alone_lamp_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
    WHERE la.alarm_state = 1 {nc_disp_filter}
),
arm_non_current AS (
    SELECT lamp_post_id, eff_key, STRING_AGG(DISTINCT hitch_name, '、') AS names
    FROM raw_non_current WHERE eff_key <> '' GROUP BY lamp_post_id, eff_key
),
pole_non_current AS (
    SELECT lamp_post_id, STRING_AGG(DISTINCT hitch_name, '、') AS names
    FROM raw_non_current GROUP BY lamp_post_id
)
SELECT tp.*,
       COALESCE(MAX(cnt.registered_controllers), 0) AS registered_controllers,
       COALESCE(MAX(cnt.reporting_controllers), 0) AS reporting_controllers,
       COALESCE(MAX(cnt.recent_controllers), 0) AS recent_controllers,
       MAX(lc.cop_date)::text AS last_report_at,
       COALESCE(pc.arm_count, COUNT(al.alone_lamp_id)) AS arm_count,
       COALESCE(pc.has_coplog, COUNT(lc.alone_lamp_id) > 0) AS has_coplog,
       COALESCE(pc.live_online_arms, COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_online, 0) = 1)) AS live_online_arms,
       COALESCE(pc.lit_arms, COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_switch_on, 0) > 0)) AS last_lit_arms,
       COALESCE(SUM(al.lamp_power), 0)::float8 AS total_rated_w,
       ROUND(MAX(COALESCE(lc.voltage, 0)), 1)::float8 AS last_energized_v,
       ROUND(SUM(COALESCE(lc.lamp_isp, 0)), 2)::float8 AS last_energized_i,
       ROUND(SUM(COALESCE(lc.active_power, 0)), 1)::float8 AS last_energized_w,
       MAX(lc.cop_date)::text AS last_telemetry_time,
       COALESCE(pc.active_hw_alarms, 0) AS active_alarm_count,
       COALESCE(pc.active_hw_alarms, 0) AS active_hw_alarms,
       COALESCE(pc.active_alarm_names, '') AS active_alarm_names,
       COALESCE(pnc.names, '') AS non_current_alarm_names,
       COALESCE(pc.has_dark_alarm, FALSE) AS has_dark_alarm,
       COALESCE(pc.has_daytime_fault, FALSE) AS has_daytime_fault,
       COALESCE(pc.upstream_energized, TRUE) AS upstream_energized,
       COALESCE(pc.box_offline, FALSE) AS box_offline,
       COALESCE(pc.in_patrol_window, FALSE) AS in_patrol_window,
       pc.is_daytime_cut, pc.daytime_sample, pc.daytime_live_sample,
       COALESCE(pc.fresh_tonight, FALSE) AS fresh_tonight,
       COALESCE(pc.partial_arm_dark, FALSE) AS partial_arm_dark,
       pc.has_coplog AND pc.sub_status NOT IN ('daytime_energized', 'daytime_off')
           AND (pc.is_daytime_cut OR NOT pc.fresh_tonight) AS historical_reading,
       COALESCE(pc.pole_status, 'unmonitored') AS pole_status,
       COALESCE(pc.sub_status, 'no_controller') AS sub_status,
       COALESCE(pc.last_night_status, 'unmonitored') AS last_night_status,
       COALESCE(
           JSON_AGG(
               JSON_BUILD_OBJECT(
                   'alone_lamp_id', al.alone_lamp_id,
                   'arm_no', al.alone_lamp_number,
                   'channel_code', al.alone_lamp_code,
                   'lamp_effect_id', al.lamp_effect_id,
                   'lamp_effect_name', COALESCE(eff.lamp_effect_name, '未分类'),
                   'lamp_type_name', lt.enum_item_name,
                   'rated_w', COALESCE(al.lamp_power, 0)::float8,
                   'rtu_road_id', al.rtu_road_id,
                   'is_online', COALESCE(lc.is_online, 0),
                   'restored', lc.restored,
                   'scheduled_off', po.alone_lamp_id IS NOT NULL,
                   'measured_dimming', lc.dimming_value,
                   'is_switch_on', COALESCE(lc.is_switch_on, 0),
                   'dimming_value', {"lc.dimming_value" if replay else "COALESCE(lc.dimming_value, al.dimming_value, 0)"},
                   'voltage_v', COALESCE(lc.voltage, 0)::float8,
                   'current_a', COALESCE(lc.lamp_isp, 0)::float8,
                   'active_power_w', COALESCE(lc.active_power, 0)::float8,
                   'measured_v', lc.voltage::float8,
                   'measured_a', lc.lamp_isp::float8,
                   'power_factor', lc.power_factor::float8,
                   'has_power', lc.active_power IS NOT NULL,
                   'alarm_names', af.names,
                   'non_current_alarms', anc.names,
                   'last_energized_at', (CASE WHEN lc.voltage > 0 THEN lc.cop_date
                                              {"" if replay else "WHEN le.voltage > 0 THEN le.cop_date"} END)::text,
                   'last_lit_at', (CASE WHEN lc.voltage > 80 AND lc.lamp_isp >= 0.05 THEN lc.cop_date END)::text,
                   'legacy_elecparam_at', {"NULL" if replay else "le.cop_date::text"},
                   'legacy_elecparam_v', {"NULL" if replay else "le.voltage::float8"},
                   'legacy_elecparam_a', {"NULL" if replay else "le.lamp_isp::float8"},
                   'legacy_elecparam_pf', {"NULL" if replay else "le.power_factor::float8"},
                   'cop_date', lc.cop_date::text,
                   'controller_no', ctrl.product_number,
                   'protocol', ctrl.networking_way,
                   'power_curb', COALESCE(ctrl.power_curb, '0')
               ) ORDER BY al.alone_lamp_number NULLS LAST, al.alone_lamp_code
           ) FILTER (WHERE al.alone_lamp_id IS NOT NULL),
           '[]'::json
       ) AS arms
FROM target_poles tp
LEFT JOIN controller_counts cnt ON cnt.lamp_post_id = tp.lamp_post_id
LEFT JOIN pole_classified pc ON pc.lamp_post_id = tp.lamp_post_id
LEFT JOIN pole_non_current pnc ON pnc.lamp_post_id = tp.lamp_post_id
LEFT JOIN sl.l_alonelamp al ON al.lamp_post_id = tp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.b_enum_item lt ON lt.enum_item_id = al.lamp_type_id
LEFT JOIN arm_faults af ON af.lamp_post_id = al.lamp_post_id AND af.eff_key = al.lamp_effect_id
LEFT JOIN arm_non_current anc ON anc.lamp_post_id = al.lamp_post_id AND anc.eff_key = al.lamp_effect_id
LEFT JOIN sl.l_alonelamp_control ctrl ON ctrl.alone_lamp_control_id = al.alone_lamp_control_id
LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
LEFT JOIN planned_off po ON po.alone_lamp_id = al.alone_lamp_id
{"" if replay else "LEFT JOIN sl.l_alonelamp_last_elecparam le ON le.alone_lamp_id = al.alone_lamp_id"}
GROUP BY tp.lamp_post_id, tp.lamp_post_code, tp.lamp_post_number, tp.street_side_id, tp.street_id, tp.street_name,
         tp.control_cabinet_id, tp.control_cabinet_code, tp.control_cabinet_name, tp.rtu_id, tp.rtu_code,
         tp.gcj_lng, tp.gcj_lat, tp.wgs84_lng, tp.wgs84_lat, tp.bd09_lng, tp.bd09_lat,
         pc.arm_count, pc.has_coplog, pc.live_online_arms, pc.lit_arms,
         pc.active_hw_alarms, pc.active_alarm_names, pnc.names, pc.has_dark_alarm, pc.has_daytime_fault,
         pc.upstream_energized, pc.box_offline, pc.in_patrol_window, pc.is_daytime_cut, pc.daytime_sample,
         pc.daytime_live_sample, pc.fresh_tonight, pc.partial_arm_dark,
         pc.pole_status, pc.sub_status, pc.last_night_status
ORDER BY tp.lamp_post_number NULLS LAST, tp.lamp_post_code
"""
    if not ranked_catalog:
        return poles + ";"
    # No explicit selection: reuse the city patrol CTE for both the ranking
    # and its first road. Do not scan the monthly partition a second time.
    return f"""
WITH {pole_cte},
streets AS MATERIALIZED (WITH {_STREET_CATALOG}),
preferred AS (
    SELECT street_name FROM streets
    ORDER BY live_fault_poles DESC, abnormal_close_count DESC, open_rate_pct, pole_count DESC, street_name
    LIMIT 1
),
details AS ({poles})
SELECT (SELECT json_agg(streets) FROM streets) AS streets,
       (SELECT street_name FROM preferred) AS road,
       (SELECT json_agg(details) FROM details) AS poles
"""


def build_q2_3_causal_topology_sql(
    *,
    replay: ReplayWindow | None = None,
    bindings: dict[str, str] | None = None,
    cabinet_codes: list[str] | None = None,
    pole_ids: list[str] | None = None,
    road: str | None = None,
    disposed_alarm_ids: Iterable[str] = (),
) -> str:
    """Build Q2.3 9-layer causal topology & branch/loop outage diagnosis query (including orphan rtu_road_id fallback)."""
    conds: list[str] = []
    if cabinet_codes:
        clean_codes = [sql_quote(c.strip()) for c in cabinet_codes if c.strip()]
        if clean_codes:
            joined = ", ".join(clean_codes)
            conds.append(
                f"(r.rtu_code IN ({joined}) OR c.control_cabinet_code IN ({joined}) OR c.control_cabinet_id IN ({joined}))"
            )
    if road and road.strip():
        s_match_c = sql_street_match_expr("s.street_name", road)
        s_match_p = sql_street_match_expr("s2.street_name", road)
        conds.append(
            f"(EXISTS ("
            f"SELECT 1 FROM sl.l_lamppost lp2 JOIN sl.b_street s2 ON s2.street_id = lp2.street_id "
            f"WHERE lp2.transformer_id = c.control_cabinet_id AND {s_match_p}) "
            f"OR ({s_match_c} AND NOT EXISTS (SELECT 1 FROM sl.l_lamppost lp_any WHERE lp_any.transformer_id = c.control_cabinet_id)))"
        )
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else "LIMIT 10"
    limit_tail = "LIMIT 40" if conds else ""
    pole_filter = ""
    if pole_ids is not None:
        ids = ", ".join(sql_quote(i) for i in pole_ids if i)
        pole_filter = f"AND al.lamp_post_id IN ({ids})" if ids else "AND FALSE"

    if replay:
        # Historical loads already come from the wiring and pole queries. Only
        # unbound heads are missing there. Never infer a past outage from live alarms.
        return f"""
WITH target_cabs AS (
    SELECT c.control_cabinet_id FROM sl.r_control_cabinet c
    JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    {where_sql} {limit_tail}
)
SELECT 'UNBOUND_LAMPS' AS diagnosis_verdict, COUNT(*) AS downstream_lamps
FROM target_cabs tc JOIN sl.l_lamppost lp ON lp.transformer_id = tc.control_cabinet_id
JOIN {_effective_lamps(bindings)} al USING (lamp_post_id)
LEFT JOIN sl.r_rturoad rd ON rd.rturoad_id = al.rtu_road_id
LEFT JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id
    AND rs.control_cabinet_id = tc.control_cabinet_id
WHERE rs.road_switch_id IS NULL {pole_filter}
"""

    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    ra_disp = f"AND a.hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    la_disp = f"AND la.hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""
    lr_disp = f"AND lr.lamp_hitch_alarm_id NOT IN ({disp_csv})" if disp_csv else ""

    scope = (
        "JOIN sl.l_alonelamp head ON head.alone_lamp_id = lc.alone_lamp_id "
        "JOIN sl.l_lamppost p ON p.lamp_post_id = head.lamp_post_id "
        "JOIN target_cabs c ON c.control_cabinet_id = p.transformer_id"
    )
    return f"""
WITH target_cabs AS (
    SELECT c.control_cabinet_id, c.control_cabinet_code, c.control_cabinet_name,
           c.street_id, COALESCE(s.street_name, '') AS cabinet_street_name,
           r.rtu_id, r.rtu_code, r.rtu_name,
           CASE
               WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
               WHEN p.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online'
               ELSE 'offline'
           END AS rtu_state,
           COALESCE(p.rtu_scale_u1, 0)::float8 AS u_a,
           COALESCE(p.rtu_scale_u2, 0)::float8 AS u_b,
           COALESCE(p.rtu_scale_u3, 0)::float8 AS u_c,
           p.cop_date::text AS rtu_cop_date
    FROM sl.r_control_cabinet c
    JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
    {where_sql}
    {limit_tail}
),
{_lamp_readings(scope=scope)},
rtu_alarms AS (
    SELECT a.rtu_id,
           STRING_AGG(DISTINCT d.hitch_name, '、') FILTER (WHERE a.conduct_statue = 0 {ra_disp}) AS active_rtu_alarms,
           COUNT(*) FILTER (WHERE a.conduct_statue = 0 {ra_disp}) AS rtu_alarm_cnt
    FROM sl.r_hitch_alarm a
    JOIN target_cabs tc ON tc.rtu_id = a.rtu_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    GROUP BY a.rtu_id
),
merged_lamp_hw AS (
    SELECT la.alone_lamp_id, la.hitch_dic_id
    FROM sl.l_hitch_alarm la
    WHERE la.alone_lamp_id IS NOT NULL AND la.alarm_state = 0
      AND COALESCE(la.hitch_dic_id, '') NOT IN ('htch028', 'htch045')
      {la_disp}
    UNION ALL
    SELECT al.alone_lamp_id, la.hitch_dic_id
    FROM sl.l_hitch_alarm la
    JOIN sl.l_alonelamp al ON al.lamp_post_id = la.lamp_post_id
        AND (la.lamp_effect_id IS NULL OR al.lamp_effect_id = la.lamp_effect_id)
    WHERE la.alone_lamp_id IS NULL AND la.alarm_state = 0
      AND COALESCE(la.hitch_dic_id, '') NOT IN ('htch028', 'htch045')
      {la_disp}
    UNION ALL
    SELECT al.alone_lamp_id, lr.hitch_dic_id
    FROM sl.l_hitch_alarm_report lr
    JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
    JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
         AND (COALESCE(lr.lamp_effect_id, '') = '' OR al.lamp_effect_id = lr.lamp_effect_id)
    WHERE COALESCE(lr.is_conduct, 0) = 0
      AND COALESCE(lr.hitch_dic_id, '') NOT IN ('htch028', 'htch045')
      {lr_disp}
),
lamp_hw_by_head AS (
    SELECT alone_lamp_id,
           TRUE AS has_hw_alarm,
           BOOL_OR(hitch_dic_id IN ('htch003', 'htch007', 'htch042', 'htch074', 'htch075')) AS has_power_or_dark,
           BOOL_OR(hitch_dic_id IN ('htch019', 'htch050', 'htch049')) AS has_hw_fault
    FROM merged_lamp_hw
    GROUP BY alone_lamp_id
),
mapped_loop_lamps AS (
    SELECT al.rtu_road_id,
           COUNT(DISTINCT al.lamp_post_id) AS downstream_poles,
           COUNT(DISTINCT al.alone_lamp_control_id) AS downstream_controllers,
           COUNT(DISTINCT al.alone_lamp_control_id) FILTER (WHERE COALESCE(lc.is_online, 0) = 1) AS online_controllers,
           COUNT(al.alone_lamp_id) AS downstream_lamps,
           COALESCE(SUM(al.lamp_power), 0)::float8 AS loop_rated_w,
           COUNT(al.alone_lamp_id) FILTER (WHERE lc.is_switch_on = 0 AND lc.voltage = 0 AND lc.active_power = 0) AS unlit_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_hw_alarm, FALSE)) AS alarm_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_power_or_dark, FALSE)) AS power_or_dark_alarm_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_hw_fault, FALSE)) AS hw_fault_lamps
    FROM {_effective_lamps(bindings)} al
    JOIN sl.r_rturoad rd ON rd.rturoad_id = al.rtu_road_id
    JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id
    JOIN target_cabs tc ON tc.control_cabinet_id = rs.control_cabinet_id {pole_filter}
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
    LEFT JOIN lamp_hw_by_head lhh ON lhh.alone_lamp_id = al.alone_lamp_id
    GROUP BY al.rtu_road_id
),
orphan_cab_lamps AS (
    SELECT tc.control_cabinet_id,
           COUNT(DISTINCT al.lamp_post_id) AS downstream_poles,
           COUNT(DISTINCT al.alone_lamp_control_id) AS downstream_controllers,
           COUNT(DISTINCT al.alone_lamp_control_id) FILTER (WHERE COALESCE(lc.is_online, 0) = 1) AS online_controllers,
           COUNT(al.alone_lamp_id) AS downstream_lamps,
           COALESCE(SUM(al.lamp_power), 0)::float8 AS loop_rated_w,
           COUNT(al.alone_lamp_id) FILTER (WHERE lc.is_switch_on = 0 AND lc.voltage = 0 AND lc.active_power = 0) AS unlit_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_hw_alarm, FALSE)) AS alarm_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_power_or_dark, FALSE)) AS power_or_dark_alarm_lamps,
           COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lhh.has_hw_fault, FALSE)) AS hw_fault_lamps
    FROM sl.l_lamppost lp
    JOIN target_cabs tc ON tc.control_cabinet_id = lp.transformer_id
    JOIN {_effective_lamps(bindings)} al ON al.lamp_post_id = lp.lamp_post_id
    LEFT JOIN sl.r_rturoad rd ON rd.rturoad_id = al.rtu_road_id
    LEFT JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id AND rs.control_cabinet_id = tc.control_cabinet_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
    LEFT JOIN lamp_hw_by_head lhh ON lhh.alone_lamp_id = al.alone_lamp_id
    WHERE (rd.rturoad_id IS NULL OR rs.road_switch_id IS NULL) {pole_filter}
    GROUP BY tc.control_cabinet_id
),
combined_rows AS (
    SELECT tc.cabinet_street_name,
           tc.control_cabinet_id,
           tc.control_cabinet_code,
           tc.control_cabinet_name,
           tc.rtu_id,
           tc.rtu_code,
           tc.rtu_name,
           tc.rtu_state,
           tc.u_a, tc.u_b, tc.u_c,
           tc.rtu_cop_date,
           COALESCE(ra.rtu_alarm_cnt, 0) AS rtu_alarm_cnt,
           COALESCE(ra.active_rtu_alarms, '') AS active_rtu_alarms,
           rl.rturelay_id,
           rl.rturelay_number,
           COALESCE(rl.rturelay_name, '支路' || COALESCE(rl.rturelay_number::text, '')) AS rturelay_name,
           COALESCE(rl.is_enabled, 1) AS relay_enabled,
           COALESCE(rl.external_power_flag, 0) AS external_power_flag,
           rs.road_switch_id,
           rs.road_switch_number,
           rd.rturoad_id,
           rd.rturoad_number,
           COALESCE(rd.rturoad_name, '回路' || COALESCE(rd.rturoad_number::text, '')) AS rturoad_name,
           COALESCE(rd.power_type, '') AS phase,
           COALESCE(rd.rtu_rating_isp, 0)::float8 AS rated_current_a,
           COALESCE(rc.road_isp, 0)::float8 AS live_loop_current_a,
           COALESCE(rc.on_off_status, 0) AS live_relay_on,
           COALESCE(rc.leak_current, 0)::float8 AS leak_current_ma,
           COALESCE(ll.downstream_poles, 0) AS downstream_poles,
           COALESCE(ll.downstream_controllers, 0) AS downstream_controllers,
           COALESCE(ll.online_controllers, 0) AS online_controllers,
           COALESCE(ll.downstream_lamps, 0) AS downstream_lamps,
           COALESCE(ll.loop_rated_w, 0) AS loop_rated_w,
           COALESCE(ll.unlit_lamps, 0) AS unlit_lamps,
           COALESCE(ll.alarm_lamps, 0) AS alarm_lamps,
           COALESCE(ll.power_or_dark_alarm_lamps, 0) AS power_or_dark_alarm_lamps,
           COALESCE(ll.hw_fault_lamps, 0) AS hw_fault_lamps
    FROM target_cabs tc
    LEFT JOIN rtu_alarms ra ON ra.rtu_id = tc.rtu_id
    LEFT JOIN sl.r_rturelay rl ON rl.rtu_id = tc.rtu_id
    LEFT JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id AND rs.control_cabinet_id = tc.control_cabinet_id
    LEFT JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
    LEFT JOIN sl.r_coplog rc ON rc.rtu_id = tc.rtu_id AND rc.rtu_road_id = rd.rturoad_id
    LEFT JOIN mapped_loop_lamps ll ON ll.rtu_road_id = rd.rturoad_id
    {"WHERE ll.downstream_lamps > 0" if pole_ids is not None else ""}

    UNION ALL

    SELECT tc.cabinet_street_name,
           tc.control_cabinet_id,
           tc.control_cabinet_code,
           tc.control_cabinet_name,
           tc.rtu_id,
           tc.rtu_code,
           tc.rtu_name,
           tc.rtu_state,
           tc.u_a, tc.u_b, tc.u_c,
           tc.rtu_cop_date,
           COALESCE(ra.rtu_alarm_cnt, 0) AS rtu_alarm_cnt,
           COALESCE(ra.active_rtu_alarms, '') AS active_rtu_alarms,
           NULL::text AS rturelay_id,
           99 AS rturelay_number,
           '未绑定回路汇总'::text AS rturelay_name,
           1 AS relay_enabled,
           0 AS external_power_flag,
           NULL::text AS road_switch_id,
           99 AS road_switch_number,
           NULL::text AS rturoad_id,
           99 AS rturoad_number,
           '未绑定回路/直供汇总'::text AS rturoad_name,
           ''::text AS phase,
           0.0::float8 AS rated_current_a,
           0.0::float8 AS live_loop_current_a,
           1 AS live_relay_on,
           0.0::float8 AS leak_current_ma,
           ocl.downstream_poles,
           ocl.downstream_controllers,
           ocl.online_controllers,
           ocl.downstream_lamps,
           ocl.loop_rated_w,
           ocl.unlit_lamps,
           ocl.alarm_lamps,
           ocl.power_or_dark_alarm_lamps,
           ocl.hw_fault_lamps
    FROM orphan_cab_lamps ocl
    JOIN target_cabs tc ON tc.control_cabinet_id = ocl.control_cabinet_id
    LEFT JOIN rtu_alarms ra ON ra.rtu_id = tc.rtu_id
    WHERE ocl.downstream_lamps > 0
)
SELECT cr.*,
       CASE
           WHEN cr.rturoad_id IS NULL AND cr.downstream_lamps > 0 THEN 'UNBOUND_LAMPS'
           WHEN cr.rtu_state = 'disabled' THEN 'RTU_DISABLED'
           WHEN cr.rtu_state = 'offline' THEN 'RTU_OFFLINE'
           WHEN COALESCE(cr.relay_enabled, 1) = 0 AND COALESCE(cr.downstream_lamps, 0) > 0 THEN 'RELAY_DISABLED_UNLIT'
           WHEN COALESCE(cr.downstream_lamps, 0) >= 4
                AND (COALESCE(cr.unlit_lamps, 0)::numeric / GREATEST(cr.downstream_lamps, 1) >= 0.5
                     OR COALESCE(cr.power_or_dark_alarm_lamps, 0) >= 5)
                AND COALESCE(cr.rtu_alarm_cnt, 0) > 0 THEN 'BRANCH_OR_LOOP_OUTAGE'
           WHEN COALESCE(cr.downstream_lamps, 0) >= 4
                AND COALESCE(cr.unlit_lamps, 0)::numeric / GREATEST(cr.downstream_lamps, 1) >= 0.6 THEN 'SUSPECTED_LOOP_OUTAGE'
           WHEN COALESCE(cr.alarm_lamps, 0) > 0 OR COALESCE(cr.unlit_lamps, 0) > 0 THEN 'ISOLATED_LAMP_FAULTS'
           ELSE 'NORMAL'
       END AS diagnosis_verdict
FROM combined_rows cr
ORDER BY cr.rtu_code, cr.rturelay_number NULLS LAST, cr.rturoad_number NULLS LAST
LIMIT 300;
"""


# ======================================================================
# Tab 3: Safe Control & Night Strategy Simulator (Q3.1, Q3.2, Q3.3)
# ======================================================================


def _controller_response_sql(lamp: str, clock: str) -> str:
    """A daytime power cut clears the online flag even after a valid night response."""
    return f"""(NULLIF({lamp}.alone_lamp_control_id,'') IS NOT NULL
             AND lc.cop_date BETWEEN {clock} - INTERVAL '48 hours' AND {clock}
             AND (lc.is_online = 1 OR lc.voltage > 0 OR lc.active_power > 0)) IS TRUE"""


def build_q3_1_target_effects_sql(*, target_type: str, target: str, watts: str = "al.lamp_power") -> str:
    code = sql_quote(target.strip())
    if target_type == "pole":
        where_clause = f"WHERE lp.lamp_post_code = {code}"
    elif target_type == "cabinet":
        where_clause = f"WHERE r.rtu_code = {code} OR cc.control_cabinet_code = {code}"
    else:
        where_clause = f"WHERE s.street_name = {code}"

    return f"""
WITH {_lamp_readings()},
target_lamps AS (
    SELECT lp.lamp_post_id,
           COALESCE(s.street_id, '') AS street_id,
           COALESCE(s.street_name, '') AS street_name,
           COALESCE(r.rtu_code, '') AS rtu_code,
           COALESCE(cc.control_cabinet_name, '') AS cabinet_name,
           al.alone_lamp_id,
           al.alone_lamp_control_id,
           al.lamp_effect_id,
           COALESCE(eff.lamp_effect_name, '未分类') AS lamp_effect_name,
           COALESCE({watts}, 0)::float8 AS lamp_power,
           {_controller_response_sql("al", "(NOW() AT TIME ZONE 'Asia/Shanghai')")} AS recent_online,
           COALESCE(lc.is_switch_on, 0) AS is_switch_on,
           COALESCE(lc.active_power, 0)::float8 AS active_power
    FROM sl.l_lamppost lp
    LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
    LEFT JOIN sl.r_control_cabinet cc ON cc.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = cc.control_cabinet_id
    JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
    LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
    {where_clause}
),
tot AS (
    SELECT COUNT(DISTINCT lamp_post_id) AS total_target_poles
    FROM target_lamps
)
SELECT MIN(tl.street_id) AS street_id,
       (ARRAY_AGG(tl.street_name ORDER BY tl.street_name) FILTER (WHERE tl.street_name <> ''))[1] AS street_name,
       MIN(tl.rtu_code) AS rtu_code,
       MIN(tl.cabinet_name) AS cabinet_name,
       (SELECT total_target_poles FROM tot) AS total_target_poles,
       tl.lamp_effect_id,
       tl.lamp_effect_name,
       COUNT(DISTINCT tl.lamp_post_id) AS pole_count,
       COUNT(DISTINCT tl.alone_lamp_control_id) AS controller_count,
       COUNT(tl.alone_lamp_id) AS lamp_count,
       COUNT(*) FILTER (WHERE tl.recent_online) AS online_lamps,
       COUNT(*) FILTER (WHERE tl.lamp_power <= 0) AS missing_rated_power,
       COALESCE(SUM(tl.lamp_power), 0)::float8 AS total_rated_w,
       ROUND((COALESCE(SUM(tl.lamp_power), 0) / 1000.0)::numeric, 2)::float8 AS total_rated_kw,
       ROUND(COALESCE(AVG(tl.lamp_power), 0)::numeric, 1)::float8 AS avg_lamp_w,
       COUNT(tl.alone_lamp_id) FILTER (WHERE tl.is_switch_on > 0) AS last_lit_lamps,
       ROUND((COALESCE(SUM(tl.active_power), 0) / 1000.0)::numeric, 2)::float8 AS last_measured_kw
FROM target_lamps tl
GROUP BY tl.lamp_effect_id, tl.lamp_effect_name
ORDER BY lamp_count DESC;
"""


def build_q3_2_relays_blast_sql(
    *,
    watts: str = "al.lamp_power",
    street_name: str | None = None,
    pole_code: str | None = None,
    cabinet_code: str | None = None,
) -> str:
    """Build Q3.2 relay blast-radius query supporting street or cabinet targets."""
    if cabinet_code and cabinet_code.strip():
        cab_where = sql_cabinet_match_expr("c", "r", cabinet_code)
        target_pole_cond = f"lp.lamp_post_code = {sql_quote(pole_code)}" if pole_code else "TRUE"
        where_cabs = f"WHERE {cab_where}"
    else:
        st = (street_name or "").strip()
        s_match = sql_street_match_expr("s.street_name", st)
        s2_match = sql_street_match_expr("s2.street_name", st)
        target_pole_cond = s_match
        where_cabs = f"""
WHERE EXISTS (
    SELECT 1
    FROM sl.l_lamppost lp2
    JOIN sl.b_street s2 ON s2.street_id = lp2.street_id
    WHERE lp2.transformer_id = c.control_cabinet_id
      AND {s2_match}
)"""

    return f"""
WITH target_cabs AS (
    SELECT c.control_cabinet_id, c.control_cabinet_code, c.control_cabinet_name,
           r.rtu_id, r.rtu_code, r.rtu_name
    FROM sl.r_control_cabinet c
    JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    {where_cabs}
),
lamp_relay_map AS (
    SELECT tc.control_cabinet_id,
           rl.rturelay_id,
           lp.lamp_post_id,
           al.alone_lamp_id,
           COALESCE({watts}, 0)::float8 AS lamp_power,
           COALESCE(s.street_name, '') AS street_name,
           ({target_pole_cond}) AS in_target
    FROM sl.l_lamppost lp
    JOIN target_cabs tc ON tc.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
    JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
    LEFT JOIN sl.r_rturoad rd ON rd.rturoad_id = al.rtu_road_id
    LEFT JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id AND rs.control_cabinet_id = tc.control_cabinet_id
    LEFT JOIN sl.r_rturelay rl ON rl.rturelay_id = rs.rturelay_id AND rl.rtu_id = tc.rtu_id
)
SELECT tc.rtu_id,
       tc.rtu_code,
       tc.rtu_name,
       tc.control_cabinet_id,
       tc.control_cabinet_code,
       tc.control_cabinet_name,
       rl.rturelay_id,
       rl.rturelay_number,
       COALESCE(rl.rturelay_name, '支路' || COALESCE(rl.rturelay_number::text, '')) AS rturelay_name,
       COALESCE(rl.is_enabled, 1) AS is_enabled,
       COALESCE(rl.external_power_flag, 0) AS external_power_flag,
       COUNT(DISTINCT lrm.lamp_post_id) FILTER (WHERE lrm.in_target) AS target_street_poles,
       COUNT(lrm.alone_lamp_id) FILTER (WHERE lrm.in_target) AS target_street_lamps,
       COUNT(DISTINCT lrm.lamp_post_id) FILTER (WHERE NOT lrm.in_target AND lrm.lamp_post_id IS NOT NULL) AS cross_street_poles,
       STRING_AGG(DISTINCT CASE WHEN NOT lrm.in_target THEN lrm.street_name END, '、') AS cross_street_names,
       COALESCE(SUM(lrm.lamp_power) FILTER (WHERE lrm.in_target), 0)::float8 AS target_rated_w
FROM target_cabs tc
JOIN sl.r_rturelay rl ON rl.rtu_id = tc.rtu_id
LEFT JOIN lamp_relay_map lrm
       ON lrm.control_cabinet_id = tc.control_cabinet_id
      AND lrm.rturelay_id = rl.rturelay_id
GROUP BY tc.rtu_id, tc.rtu_code, tc.rtu_name, tc.control_cabinet_id, tc.control_cabinet_code, tc.control_cabinet_name,
         rl.rturelay_id, rl.rturelay_number, rl.rturelay_name, rl.is_enabled, rl.external_power_flag
ORDER BY tc.rtu_code, rl.rturelay_number
LIMIT 200;
"""


_PLAN_ACTION_SQL = """CASE
           WHEN u.on_off_model = 3 THEN 0
           ELSE COALESCE(u.change_light, 100)
       END AS dimming_pct,
       CASE
           WHEN u.on_off_model = 3 THEN '关灯'
           WHEN u.on_off_model = 1 THEN '隔一亮一 ' || COALESCE(u.change_light, 100)::text || '%'
           WHEN u.on_off_model = 2 THEN '隔二亮一 ' || COALESCE(u.change_light, 100)::text || '%'
           WHEN COALESCE(u.on_off_model, 0) = 0 AND COALESCE(u.power_model, 0) <> 0 AND COALESCE(u.change_light, 100) = 0 THEN '关灯'
           WHEN COALESCE(u.power_model, 0) = 0 OR COALESCE(u.change_light, 100) >= 100 THEN '全亮 100%'
           ELSE '调光 ' || COALESCE(u.change_light, 0)::text || '%'
       END AS action_label"""


_PLAN_CTES = f"""
enabled AS (
    SELECT onoff_plan_id AS plan_id, onoff_plan_name AS name, end_date::text AS end_date,
           end_date - (NOW() AT TIME ZONE 'Asia/Shanghai')::date AS days_left,
           (end_date BETWEEN (NOW() AT TIME ZONE 'Asia/Shanghai')::date AND (NOW() AT TIME ZONE 'Asia/Shanghai')::date + 7) IS TRUE AS expiring
    FROM sl.l_onoff_plan
    WHERE is_enable = 1 AND (end_date IS NULL OR end_date >= (NOW() AT TIME ZONE 'Asia/Shanghai')::date)
), steps AS MATERIALIZED (
    SELECT p.plan_id, u.control_unit_id AS unit, t.start_time, t.strat_time_type, COALESCE(t.start_adjust_time, 0) AS start_adjust_min,
           u.on_off_model, u.power_model,
           {_PLAN_ACTION_SQL},
           string_to_array(f.street_filter, ',') AS streets, string_to_array(f.street_side_filter, ',') AS sides,
           string_to_array(f.lamp_effect_filter, ',') AS effects, string_to_array(f.lamppost_number_filter, ',') AS numbers,
           f.lamppost_group_filter AS pole_group
    FROM enabled p JOIN sl.l_onoff_time t ON t.onoff_plan_id = p.plan_id
    JOIN sl.l_control_unit u USING (onoff_time_id)
    JOIN sl.control_unit_filter f USING (filter_id)
    WHERE COALESCE(t.is_enabled, 1) = 1
    ORDER BY t.index, u.index NULLS LAST, u.control_unit_id
)"""


def build_circuit_governance_sql(end: datetime) -> str:
    """Aggregate the 48-hour evidence on the server, including unregistered physical loads."""
    start = end - timedelta(hours=48)
    return f"""
WITH {_PLAN_CTES}, dim_roads AS (
    SELECT DISTINCT unnest(streets) street FROM steps WHERE dimming_pct<100
      AND (start_time>='22:00' OR start_time<'04:00')
), samples AS (
    SELECT h.rtu_id, h.cop_date, trim(x.num) num, trim(x.branch) branch, trim(x.phase) phase,
           CASE WHEN trim(x.amps) ~ '^[0-9]+([.][0-9]+)?$' THEN x.amps::float8 END amps,
           CASE trim(x.phase) WHEN 'A' THEN rtu_scale_u1 WHEN 'B' THEN rtu_scale_u2 WHEN 'C' THEN rtu_scale_u3 END volts
    FROM sl.r_his_coplog_phase h
    CROSS JOIN LATERAL unnest(string_to_array(h.road_ids,','),string_to_array(h.road_realy_ids,','),
        string_to_array(h.road_power_types,','),string_to_array(h.road_isps,',')) x(num,branch,phase,amps)
    WHERE h.is_succeeded=1 AND h.cop_date BETWEEN TIMESTAMP '{start}' AND TIMESTAMP '{end}'
), bands AS (
    SELECT *, cop_date::time >= '19:00' AND cop_date::time < '22:00' AS early,
           cop_date::time >= '01:00' AND cop_date::time < '04:00' AS late
    FROM samples
), readings AS (
    SELECT rtu_id, num, branch, phase, max(amps) AS peak_a,
           count(amps) FILTER (WHERE early AND volts BETWEEN 195 AND 255) AS n,
           count(amps) FILTER (WHERE late AND volts BETWEEN 195 AND 255) AS dn,
           percentile_cont(0.5) WITHIN GROUP(ORDER BY amps) FILTER(WHERE early AND volts BETWEEN 195 AND 255) AS full_a,
           percentile_cont(0.5) WITHIN GROUP(ORDER BY amps) FILTER(WHERE late AND volts BETWEEN 195 AND 255) AS dim_a,
           min(amps) FILTER (WHERE early) AS lo, max(amps) FILTER (WHERE early) AS hi,
           min(amps) FILTER (WHERE late) AS dlo, max(amps) FILTER (WHERE late) AS dhi,
           bool_and(COALESCE(volts BETWEEN 195 AND 255,false) AND amps IS NOT NULL)
               FILTER(WHERE early) AS healthy
    FROM bands GROUP BY 1,2,3,4
), lamps AS (
    SELECT lp.transformer_id, json_agg(json_build_array(a.alone_lamp_id,lp.lamp_post_code,s.street_name,
           a.rtu_road_id,a.lamp_power,lp.street_id IN (SELECT street FROM dim_roads),
           a.alone_lamp_number, a.alone_lamp_code) ORDER BY lp.lamp_post_code, a.alone_lamp_number) heads
    FROM sl.l_alonelamp a JOIN sl.l_lamppost lp USING(lamp_post_id)
    LEFT JOIN sl.b_street s USING(street_id) GROUP BY 1
), circuits AS (
    SELECT box.rtu_id,rd.rturoad_id,concat(coalesce(rl.rturelay_number,sw.road_switch_number),'-',rd.power_type,'-',rd.rturoad_number) AS addr,
           rd.rtu_rating_isp::float8 AS rated_a, rd.warn_enabled_i=1 AS warn_enabled,
           rl.external_power_flag=1 AS protected, (rl.rtu_id IS NULL OR rl.is_enabled=0) AS disabled, rc.road_isp::float8 AS current_a,
           rd.power_type AS phase, e.peak_a,e.n,e.dn,e.full_a,e.dim_a,e.lo,e.hi,e.dlo,e.dhi,e.healthy
    FROM sl.r_rturoad rd JOIN sl.r_road_switch sw USING(road_switch_id)
    JOIN sl.r_rtu box ON box.control_cabinet_id=sw.control_cabinet_id
    LEFT JOIN sl.r_rturelay rl ON rl.rturelay_id=sw.rturelay_id AND box.rtu_id=rl.rtu_id
    LEFT JOIN sl.r_coplog rc ON rc.rtu_id=box.rtu_id AND rc.rtu_road_id=rd.rturoad_id
    LEFT JOIN readings e ON e.rtu_id=rl.rtu_id AND e.num=rd.rturoad_number::text
       AND e.branch=rl.rturelay_number::text AND e.phase=rd.power_type
), groups AS (
    SELECT rtu_id,json_agg(c ORDER BY addr) lines FROM circuits c GROUP BY 1
)
SELECT r.rtu_code, b.control_cabinet_name AS name, s.street_name AS road, g.lines, l.heads,
       p.rtu_scale_u1 AS u_a,p.rtu_scale_u2 AS u_b,p.rtu_scale_u3 AS u_c,
       p.road_ids,p.road_isps,p.road_realy_ids,p.road_power_types,
       p.cop_date BETWEEN TIMESTAMP '{end}' - interval '2 hours' AND TIMESTAMP '{end}' AS fresh,
       r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type,0)<>0 AS disabled,
       EXISTS (SELECT 1 FROM sl.r_hitch_alarm a WHERE a.rtu_id=r.rtu_id
         AND a.conduct_statue=0 AND a.hitch_dic_id IN ('htch047','htch049','htch050')) AS leakage,
       EXISTS (SELECT 1 FROM sl.r_road_rating_set t WHERE t.rtu_id=r.rtu_id) AS timed,
       b.street_id IN (SELECT street FROM dim_roads) AS dimmed
FROM sl.r_rtu r JOIN sl.r_control_cabinet b USING(control_cabinet_id)
LEFT JOIN sl.b_street s ON s.street_id=b.street_id
LEFT JOIN groups g ON g.rtu_id=r.rtu_id
LEFT JOIN lamps l ON l.transformer_id=b.control_cabinet_id
LEFT JOIN sl.r_coplog_phase p ON p.rtu_id=r.rtu_id ORDER BY r.rtu_code
"""


def build_plans_overview_sql(watts: str = "a.lamp_power") -> str:
    return f"""
WITH {_PLAN_CTES}, {_lamp_readings()}, local_time AS (
    SELECT NOW() AT TIME ZONE 'Asia/Shanghai' AS stamp
), poles AS (
    SELECT lp.lamp_post_id, lp.street_id, lp.street_side_id, s.street_name AS road, ROW_NUMBER() OVER () AS pole,
           CASE WHEN (lp.street_id, lp.lamp_post_number::text) IN (
               SELECT street, UNNEST(numbers) FROM steps CROSS JOIN LATERAL UNNEST(streets) street WHERE numbers IS NOT NULL
           )
                THEN lp.lamp_post_number::text END AS number
    FROM sl.l_lamppost lp JOIN sl.b_street s USING (street_id)
), inventory AS (
    SELECT p.street_id, p.road, p.street_side_id AS side, p.number, a.lamp_effect_id AS effect_id,
           e.lamp_effect_name AS effect, ARRAY_AGG(DISTINCT p.pole) AS poles, COUNT(*) AS lamps,
           {_controller_response_sql("a", "stamp")} AS online,
           ARRAY_AGG(DISTINCT NULLIF(a.alone_lamp_control_id,'')) AS controllers,
           SUM({watts})::float8 AS watts, BOOL_AND(COALESCE(a.lamp_power,0) > 0) AS rated,
           JSON_AGG(JSON_BUILD_ARRAY(
               TO_CHAR(lc.cop_date, 'HH24:MI'),
               CASE WHEN lc.is_switch_on = 0 AND lc.active_power = 0 THEN 0
                    WHEN lc.is_switch_on > 0 AND lc.active_power > 0 AND lc.dimming_value BETWEEN 1 AND 100
                    THEN lc.dimming_value END
           )) FILTER (WHERE lc.is_online = 1 AND lc.voltage > 100
               AND lc.cop_date BETWEEN stamp - INTERVAL '1 hour' AND stamp) AS samples
    FROM poles p JOIN sl.l_alonelamp a USING (lamp_post_id)
    LEFT JOIN sl.b_alonelamp_effect e USING (lamp_effect_id)
    LEFT JOIN lamp_readings lc USING (alone_lamp_id)
    CROSS JOIN local_time
    GROUP BY 1,2,3,4,5,6,9
)
SELECT (SELECT TO_CHAR(stamp, 'YYYY-MM-DD HH24:MI') FROM local_time) AS as_of,
       (SELECT JSON_OBJECT_AGG(lamp_effect_id,lamp_effect_name) FROM sl.b_alonelamp_effect) AS effects,
       (SELECT JSON_AGG(enabled ORDER BY name) FROM enabled) AS plans,
       (SELECT JSON_AGG(steps) FROM steps) AS steps,
       (SELECT JSON_AGG(inventory) FROM inventory) AS inventory,
       (SELECT JSON_OBJECT_AGG(street_side_id,street_side_name) FROM sl.b_street_side) AS sides,
       (SELECT COUNT(*) FROM sl.l_onoff_plan WHERE is_enable IS DISTINCT FROM 1) AS disabled,
       (SELECT COUNT(*) FROM sl.l_onoff_plan WHERE is_enable = 1 AND end_date < (NOW() AT TIME ZONE 'Asia/Shanghai')::date) AS expired,
       (SELECT JSON_AGG(expired_plan ORDER BY end_date DESC, name) FROM (
           SELECT p.onoff_plan_id AS plan_id, p.onoff_plan_name AS name, p.end_date::text AS end_date,
                  (NOW() AT TIME ZONE 'Asia/Shanghai')::date - p.end_date AS days_expired,
                  ARRAY(
                      SELECT DISTINCT s.street_name
                      FROM sl.l_onoff_time t
                      JOIN sl.l_control_unit u USING (onoff_time_id)
                      JOIN sl.control_unit_filter f USING (filter_id)
                      JOIN sl.b_street s ON s.street_id = ANY(string_to_array(f.street_filter, ','))
                      WHERE t.onoff_plan_id = p.onoff_plan_id AND COALESCE(t.is_enabled, 1) = 1
                      ORDER BY s.street_name
                  ) AS roads
           FROM sl.l_onoff_plan p
           WHERE p.is_enable = 1 AND p.end_date < (NOW() AT TIME ZONE 'Asia/Shanghai')::date
             AND NOT EXISTS (SELECT 1 FROM enabled e WHERE e.plan_id = p.onoff_plan_id)
       ) expired_plan) AS expired_list,
       (SELECT sunset_time FROM sl.b_sunrise_set WHERE sunrise_set_date = (SELECT stamp::date FROM local_time) LIMIT 1) AS sunset,
       (SELECT sunrise_time FROM sl.b_sunrise_set WHERE sunrise_set_date = (SELECT stamp::date FROM local_time) LIMIT 1) AS sunrise
"""


PLANS_OVERVIEW_SQL = build_plans_overview_sql()


def include_renewed(sql: str, renewed: list[str], prefix: str = "") -> str:
    if not renewed:
        return sql
    condition = f"{prefix}end_date >= (NOW() AT TIME ZONE 'Asia/Shanghai')::date"
    ids = ",".join(sql_quote(key) for key in renewed)
    return sql.replace(condition, f"{condition} OR {prefix}onoff_plan_id IN ({ids})", 1)


def build_q3_3_street_plans_sql(
    *,
    watts: str = "al.lamp_power",
    street_name: str | None = None,
    pole_code: str | None = None,
    cabinet_code: str | None = None,
) -> str:
    """Build Q3.3 active non-expired schedule query with exact road match & accurate on_off_model=3 OFF decoding."""
    if cabinet_code and cabinet_code.strip():
        cab_cond = sql_cabinet_match_expr("c", "r", cabinet_code)
        street_cte = f"""
WITH target_cab AS (
    SELECT r.rtu_id, c.control_cabinet_id
    FROM sl.r_control_cabinet c
    JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
    WHERE {cab_cond}
    LIMIT 5
),
target_street AS (
    SELECT DISTINCT s.street_id, s.street_name
    FROM sl.l_lamppost lp
    JOIN target_cab tc ON tc.control_cabinet_id = lp.transformer_id
    JOIN sl.b_street s ON s.street_id = lp.street_id
)
"""
        join_filter = "FROM target_street ts JOIN sl.control_unit_filter f ON ts.street_id = ANY(string_to_array(f.street_filter, ','))"
        sel_street = "ts.street_name"
    elif street_name and street_name.strip():
        st_match = sql_street_match_expr("street_name", street_name)
        street_cte = f"""
WITH target_street AS (
    SELECT street_id, street_name
    FROM sl.b_street
    WHERE {st_match}
    LIMIT 10
)
"""
        join_filter = "FROM target_street ts JOIN sl.control_unit_filter f ON ts.street_id = ANY(string_to_array(f.street_filter, ','))"
        sel_street = "ts.street_name"
    else:
        street_cte = ""
        join_filter = "FROM sl.control_unit_filter f"
        sel_street = "''::text AS street_name"

    matches = ""
    matched_column = ""
    if street_cte:
        scope = "AND lp.transformer_id IN (SELECT control_cabinet_id FROM target_cab)" if cabinet_code else ""
        if pole_code:
            scope += f" AND lp.lamp_post_code = {sql_quote(pole_code)}"
        street_cte += f""", scoped_lamps AS MATERIALIZED (
    SELECT lp.street_id, lp.street_side_id, lp.lamp_post_number, al.lamp_effect_id, e.lamp_effect_name,
           {watts} AS lamp_power, ROW_NUMBER() OVER () AS lamp
    FROM sl.l_lamppost lp JOIN sl.l_alonelamp al USING (lamp_post_id)
    JOIN target_street ts ON lp.street_id = ts.street_id
    LEFT JOIN sl.b_alonelamp_effect e USING (lamp_effect_id)
    WHERE TRUE {scope}
)"""
        matches = """
JOIN LATERAL (
    SELECT JSON_AGG(JSON_BUILD_ARRAY(lp.lamp, lp.lamp_effect_name, lp.lamp_power)) AS lamps
    FROM scoped_lamps lp WHERE lp.street_id = ts.street_id
      AND (NULLIF(f.street_side_filter, '') IS NULL OR lp.street_side_id = ANY(string_to_array(f.street_side_filter, ',')))
      AND (NULLIF(f.lamppost_number_filter, '') IS NULL OR lp.lamp_post_number::text = ANY(string_to_array(f.lamppost_number_filter, ',')))
      AND (NULLIF(f.lamp_effect_filter, '') IS NULL OR lp.lamp_effect_id = ANY(string_to_array(f.lamp_effect_filter, ',')))
) hit ON hit.lamps IS NOT NULL"""
        matched_column = "hit.lamps AS matched_lamps,"

    return f"""
{street_cte}
SELECT {sel_street}, {matched_column}
       p.onoff_plan_id,
       p.onoff_plan_name,
       p.is_enable,
       p.end_date::text AS end_date,
       p.plan_type,
       p.send_state,
       t.onoff_time_id,
       t.index AS step_index,
       t.start_time,
       t.strat_time_type,
       COALESCE(t.start_adjust_time, 0) AS start_adjust_min,
       u.control_unit_id,
       u.on_off_model,
       u.power_model,
       {_PLAN_ACTION_SQL},
       f.lamp_effect_filter,
       (
           SELECT STRING_AGG(e.lamp_effect_name, '、' ORDER BY e.lamp_effect_name)
           FROM sl.b_alonelamp_effect e
           WHERE e.lamp_effect_id = ANY(string_to_array(f.lamp_effect_filter, ','))
       ) AS target_effects
{join_filter}
{matches}
JOIN sl.l_control_unit u ON u.filter_id = f.filter_id
JOIN sl.l_onoff_time t ON t.onoff_time_id = u.onoff_time_id
JOIN sl.l_onoff_plan p ON p.onoff_plan_id = t.onoff_plan_id
WHERE p.is_enable = 1
  AND (p.end_date IS NULL OR p.end_date >= (NOW() AT TIME ZONE 'Asia/Shanghai')::date)
  AND COALESCE(t.is_enabled, 1) = 1
ORDER BY p.onoff_plan_name, t.index, u.index NULLS LAST
LIMIT 200;
"""


# ======================================================================
# Tab 4: AI Alarm Noise-Reduction Funnel & Root-Cause Clusters (Q4.1–Q4.3)
# ======================================================================


# One SQL statement keeps the ledger, eligibility evidence and counts on one database snapshot.
# Both real-time feeds use 0 for current and 1 for non-current. The latter
# is NOT a verified repair. Keep the existing RPC field names for consumers.
_NIGHT_CTE = """night AS MATERIALIZED (
    SELECT CASE WHEN stamp::time >= sunset_t THEN today + sunset_t
                ELSE today - 1 + COALESCE((SELECT sunset_time::time FROM sl.b_sunrise_set
                                           WHERE sunrise_set_date = today - 1 LIMIT 1), sunset_t) END AS starts,
           CASE WHEN stamp::time >= sunset_t THEN stamp ELSE LEAST(stamp,today + sunrise_t) END AS ends
    FROM sun_today
)"""
NIGHT_CLOCK_SQL = f"WITH {_SUN_CTES}, {_NIGHT_CTE} SELECT starts::text, ends::text FROM night"
TOPOLOGY_CLOCK_SQL = f"WITH {_SUN_CTES}, {_NIGHT_CTE} SELECT * FROM sun CROSS JOIN night"


def build_alarm_snapshot_sql(bindings: dict[str, str] | None = None) -> str:
    heads = "effective_heads" if bindings else "sl.l_alonelamp"
    return f"""
WITH {build_dedup_active_lamp_alarms_ctes_sql()},
{f"effective_heads AS MATERIALIZED {_effective_lamps(bindings)}," if bindings else ""}
{_lamp_readings()},
{_SUN_CTES},
{_NIGHT_CTE},
dark_posts AS MATERIALIZED (
    SELECT DISTINCT al.lamp_post_id
    FROM sl.l_alonelamp al JOIN lamp_readings lc USING (alone_lamp_id)
    CROSS JOIN night n
    WHERE lc.cop_date BETWEEN n.starts AND n.ends AND lc.voltage > 100 AND lc.active_power = 0
),
rating_status AS MATERIALIZED (
    SELECT r.rtu_id, EXISTS (SELECT 1 FROM sl.r_road_rating_set t WHERE t.rtu_id = r.rtu_id) AS configured,
           r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 AS disabled
    FROM sl.r_rtu r
),
cab_pole_counts AS (
    SELECT transformer_id, COUNT(*) AS pole_count
    FROM sl.l_lamppost GROUP BY transformer_id
),
cabinet_alarms AS MATERIALIZED (
    SELECT a.hitch_alarm_id AS alarm_id, a.rtu_id, a.hitch_dic_id, a.occur_date, a.last_date,
           r.rtu_code, c.control_cabinet_name, s.street_name, d.hitch_name,
           CASE WHEN r.control_cabinet_id IS NOT NULL THEN COALESCE(pc.pole_count, 0) END AS pole_count,
           c.gcjx_tude::float8 AS gcj_lng, c.gcjy_tude::float8 AS gcj_lat,
           r.gcjx_tude::float8 AS rtu_gcj_lng, r.gcjy_tude::float8 AS rtu_gcj_lat,
           r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 AS disabled,
           a.hitch_intro, a.conduct_statue, p.cop_date AS patrol_at,
           (SELECT configured FROM rating_status WHERE rtu_id = a.rtu_id) AS timed_rating,
           (SELECT sunrise_time::time FROM sl.b_sunrise_set WHERE sunrise_set_date = a.occur_date::date LIMIT 1) AS sunrise,
           (SELECT sunset_time::time FROM sl.b_sunrise_set WHERE sunrise_set_date = a.occur_date::date LIMIT 1) AS sunset,
           (p.cop_date BETWEEN NOW() - INTERVAL '2 hours' AND NOW()) IS TRUE AS relay_patrol_fresh,
           p.road_ids, p.road_isps, p.road_realy_ids, p.road_power_types, p.road_rating_isps,
           p.relay_ids, p.relay_isps, p.on_relay_ids, p.off_relay_ids,
           p.rtu_scale_u1 AS u_a, p.rtu_scale_u2 AS u_b, p.rtu_scale_u3 AS u_c,
           p.rtu_scale_isp1 AS i_a, p.rtu_scale_isp2 AS i_b, p.rtu_scale_isp3 AS i_c,
           p.phase_current_sum AS incoming_a, p.relay_current_sum AS outgoing_a
    FROM sl.r_hitch_alarm a
    LEFT JOIN sl.r_coplog_phase p USING (rtu_id)
    LEFT JOIN sl.r_rtu r USING (rtu_id)
    LEFT JOIN cab_pole_counts pc ON pc.transformer_id = r.control_cabinet_id
    LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    WHERE a.conduct_statue IN (0, 1)
),
circuits AS MATERIALIZED (
    SELECT DISTINCT a.alarm_id, a.occur_date, a.rtu_id, rd.rturoad_id,
           rl.rturelay_number AS branch, rd.power_type AS phase, rd.rturoad_number AS circuit
    FROM cabinet_alarms a
    JOIN sl.r_hitch_alarm_single sa ON sa.rtu_id = a.rtu_id AND sa.occur_date = a.occur_date
        AND sa.hitch_dic_id = a.hitch_dic_id AND sa.conduct_statue = a.conduct_statue AND sa.hitch_intro = a.hitch_name || '(' || sa.alarmnumber || ')'
    JOIN sl.r_rturoad rd ON rd.rturoad_id = sa.rtu_road_id
    JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id
    JOIN sl.r_rturelay rl ON rl.rturelay_id = rs.rturelay_id AND rl.rtu_id = a.rtu_id
        AND rl.rturelay_id = sa.rtu_relay_id
    JOIN sl.r_rtu r ON r.rtu_id = a.rtu_id AND r.control_cabinet_id = rs.control_cabinet_id
    WHERE a.conduct_statue = 0 AND a.hitch_name IN ('回路断路', '电源停电', '缺相') AND NOT a.disabled
      AND sa.alarmnumber = CONCAT(rl.rturelay_number, '-', rd.power_type, '-', rd.rturoad_number)
      AND sa.alarmnumber = ANY(string_to_array(REPLACE(split_part(split_part(a.hitch_intro,'(',2),')',1),' ',''), ','))
),
recent_samples AS MATERIALIZED (
    SELECT t.occur_date, h.*
    FROM (SELECT DISTINCT occur_date FROM circuits WHERE occur_date >= NOW() - INTERVAL '36 hours') t
    CROSS JOIN LATERAL (
        SELECT alone_lamp_id, cop_date, voltage, active_power, is_online
        FROM sl.l_his_coplog
        WHERE cop_date BETWEEN t.occur_date - INTERVAL '30 minutes' AND t.occur_date + INTERVAL '30 minutes'
          AND cop_date <= NOW()
        OFFSET 0
    ) h
    JOIN {heads} al ON al.alone_lamp_id=h.alone_lamp_id
    JOIN circuits cl ON cl.rturoad_id=al.rtu_road_id AND cl.occur_date=t.occur_date
),
underload AS (
    SELECT a.alarm_id, CONCAT(rl.rturelay_number, '-', rd.power_type, '-', rd.rturoad_number) AS address,
           COUNT(al.alone_lamp_id) AS heads, MAX(rd.lamp_count) AS declared_heads,
           MAX(rd.lamp_post_count) AS declared_poles,
           COUNT(*) FILTER (WHERE lc.voltage BETWEEN 180 AND 255 AND lc.active_power >= 5 AND lc.is_switch_on > 0
                            AND lc.cop_date >= n.ends - INTERVAL '60 minutes') AS lit,
           BOOL_OR(lc.voltage = 0 AND lc.active_power = 0) AS lost,
           COUNT(*) FILTER (WHERE lc.active_power=0 OR lc.voltage < 100) AS dark
    FROM cabinet_alarms a
    JOIN sl.r_rturelay rl ON rl.rtu_id = a.rtu_id
    JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id
    JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
    CROSS JOIN night n
    LEFT JOIN {heads} al ON al.rtu_road_id = rd.rturoad_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
        AND lc.cop_date BETWEEN GREATEST(a.occur_date,n.starts) AND n.ends
    WHERE a.hitch_name IN ('回路欠电流','相欠电流','回路断路','回路过电流')
      AND (a.conduct_statue = 0 OR a.occur_date >= NOW() - INTERVAL '36 hours')
    GROUP BY a.alarm_id, 2, rd.rturoad_id
),
observations AS (
    SELECT c.alarm_id, c.rturoad_id, c.branch, c.phase, c.circuit, al.alone_lamp_id,
           BOOL_OR(h.cop_date < c.occur_date AND h.voltage > 0 AND h.active_power > 0) AS before_on,
           MIN(h.cop_date) FILTER (WHERE h.cop_date >= c.occur_date AND h.voltage = 0
                                   AND h.active_power = 0 AND h.is_online = 1) AS loss_at,
           BOOL_OR((h.cop_date >= c.occur_date AND (h.voltage > 0 OR h.active_power > 0))
                OR (lc.cop_date >= c.occur_date AND (lc.voltage > 0 OR lc.active_power > 0))) AS energized,
           BOOL_OR(h.cop_date >= c.occur_date AND h.voltage > 0 AND h.active_power > 0) AS powered
    FROM circuits c
    LEFT JOIN {heads} al ON al.rtu_road_id = c.rturoad_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id=al.alone_lamp_id
    LEFT JOIN recent_samples h ON h.alone_lamp_id=al.alone_lamp_id AND h.occur_date = c.occur_date
       AND h.cop_date BETWEEN c.occur_date - INTERVAL '30 minutes' AND c.occur_date + INTERVAL '30 minutes'
    GROUP BY c.alarm_id, c.rturoad_id, c.branch, c.phase, c.circuit, al.alone_lamp_id
),
lamp_items AS (
    SELECT m.alarm_id, m.origin_tbl, m.hitch_name, m.hitch_dic_id, m.valid_street_name,
           m.street_name, m.lamp_post_code, m.lamp_effect_name, m.resolved_rtu_id AS rtu_id,
           m.resolved_rtu_code AS rtu_code, m.rtu_name, m.occur_date::text AS occur_time,
           m.last_date::text AS last_seen_time, lp.gcjx_tude::float8 AS gcj_lng, lp.gcjy_tude::float8 AS gcj_lat,
           CASE WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type,0) <> 0 THEN 'disabled'
                WHEN m.hitch_dic_id IN ('htch028','htch045') AND m.occur_date <= NOW() - INTERVAL '72 hours'
                    THEN 'chronic'
                WHEN m.hitch_dic_id IN ('htch028','htch045') AND m.occur_date <= NOW() THEN 'recent'
                ELSE 'active' END AS bucket,
           FLOOR(EXTRACT(EPOCH FROM (NOW() - m.occur_date))/3600)::int AS elapsed_hours,
           lp.lamp_post_id IS NOT NULL AS has_pole, head.alone_lamp_id,
           CASE WHEN lp.lamp_post_id IS NULL THEN COALESCE(NULLIF(rep.lamp_code, ''),
               (SELECT al.alone_lamp_code FROM sl.l_alonelamp al WHERE al.alone_lamp_id=live.alone_lamp_id))
           END AS orphan_controller,
           event_sun.sunrise_time AS alarm_sunrise, event_sun.sunset_time AS alarm_sunset,
           CASE WHEN m.hitch_dic_id IN ('htch074', 'htch006') THEN
              (SELECT MIN(t.off_time1) FROM sl.r_rturoad rd JOIN sl.r_road_switch sw USING(road_switch_id)
               JOIN sl.r_rturelay rl ON rl.rturelay_id=sw.rturelay_id AND rl.rtu_id=r.rtu_id
               JOIN sl.r_onoff_real_time t ON t.rtu_id=rl.rtu_id AND t.rtu_relay_id=rl.rturelay_id
               WHERE rd.rturoad_id=rated.rtu_road_id AND rl.external_power_flag=0 AND rl.is_enabled=1
                 AND t.on_off_date=m.last_date::date HAVING COUNT(DISTINCT t.off_time1)=1)
           END AS planned_off,
           dark.lamp_post_id IS NOT NULL AS dark_arm, lc.is_online, lc.dimming_value,
           lc.power_factor, (lc.voltage > 100 AND lc.active_power = 0) IS TRUE AS arm_dark,
           lt.enum_item_name AS lamp_type_name,
           rated.lamp_power AS rated_w, lc.cop_date AS sample_at, lc.voltage, lc.active_power, lc.lamp_isp, lc.is_switch_on
    FROM merged_active_lamp_alarms m
    LEFT JOIN LATERAL (
        SELECT sunrise_time, sunset_time FROM sl.b_sunrise_set
        WHERE m.hitch_dic_id IN ('htch074', 'htch006') AND sunrise_set_date = m.last_date::date
        LIMIT 1
    ) event_sun ON TRUE
    LEFT JOIN sl.r_rtu r ON r.rtu_id = m.resolved_rtu_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = m.resolved_lamp_post_id
    LEFT JOIN sl.l_hitch_alarm live ON m.origin_tbl='live' AND live.hitch_alarm_id=m.alarm_id
    LEFT JOIN sl.l_hitch_alarm_report rep ON m.origin_tbl='report' AND rep.lamp_hitch_alarm_id=m.alarm_id
    LEFT JOIN LATERAL (
        SELECT MIN(al.alone_lamp_id) AS alone_lamp_id FROM sl.l_alonelamp al
        WHERE al.lamp_post_id = lp.lamp_post_id AND lp.transformer_id = r.control_cabinet_id
          AND al.lamp_effect_id = m.lamp_effect_id
          AND (al.alone_lamp_id = live.alone_lamp_id OR (m.origin_tbl='report'
               AND (NULLIF(rep.lamp_code,'') IS NULL OR al.alone_lamp_code=rep.lamp_code)))
        HAVING COUNT(*) = 1
    ) head ON TRUE
    LEFT JOIN dark_posts dark ON dark.lamp_post_id = lp.lamp_post_id
    LEFT JOIN sl.l_alonelamp rated ON rated.alone_lamp_id = head.alone_lamp_id
    LEFT JOIN sl.b_enum_item lt ON lt.enum_item_id = rated.lamp_type_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = CASE WHEN lp.lamp_post_id IS NULL
         THEN COALESCE(head.alone_lamp_id, live.alone_lamp_id) ELSE head.alone_lamp_id END
),
self_recovered_lamp AS (
    SELECT DISTINCT ON ({_RECOVERED_LAMP_KEY})
           la.hitch_alarm_id AS alarm_id,
           'live'::text AS origin_tbl,
           'SELF_RECOVERED'::text AS item_category,
           COALESCE(la.hitch_dic_id, '') AS hitch_dic_id,
           COALESCE(d.hitch_name, '单灯告警') AS hitch_name,
           COALESCE(s.street_name, '') AS valid_street_name,
           COALESCE(s.street_name, '') AS street_name,
           COALESCE(lp.lamp_post_code, '') AS lamp_post_code,
           COALESCE(eff.lamp_effect_name, '') AS lamp_effect_name,
           COALESCE(r.rtu_code, '') AS rtu_code,
           COALESCE(r.rtu_name, '') AS rtu_name,
           la.alone_lamp_id, la.alarm_add_date::text AS occur_time,
           COALESCE(la.conduct_date, la.last_date)::text AS last_seen_time,
           FLOOR(EXTRACT(EPOCH FROM (NOW() - la.alarm_add_date))/3600)::int AS elapsed_hours,
           lc.is_online, lc.power_factor, (lc.voltage > 100 AND lc.active_power = 0) IS TRUE AS arm_dark,
           lp.lamp_post_id IS NOT NULL AS has_pole,
           r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 AS disabled,
           lt.enum_item_name AS lamp_type_name,
           al.lamp_power AS rated_w, lc.cop_date AS sample_at, lc.voltage, lc.active_power, lc.lamp_isp,
           lc.is_switch_on, lc.dimming_value
    FROM sl.l_hitch_alarm la
    LEFT JOIN sl.l_alonelamp al ON al.alone_lamp_id = la.alone_lamp_id AND al.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.b_enum_item lt ON lt.enum_item_id = al.lamp_type_id
    LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lp.street_id, la.street_id)
    LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = COALESCE(la.lamp_effect_id, al.lamp_effect_id)
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = lp.transformer_id
    {_RECOVERED_LAMP_SELECTION}
)
SELECT
    clock.stamp::text AS snapshot_at,
    solar.sunrise_time::text AS today_sunrise, solar.sunset_time::text AS today_sunset,
    (SELECT COUNT(DISTINCT (h.lamp_post_id, h.lamp_effect_id))
     FROM sl.l_his_hitch_alarm h
     WHERE h.hitch_dic_id = 'htch003'
       AND h.conduct_date >= COALESCE(clock.today + solar.sunset_time::time - INTERVAL '45 minutes',
                                      clock.today + TIME '17:00')
       AND h.conduct_date <= clock.stamp) AS dimming_evening_cleared_arms,
    plans.active_plans, plans.expired_plans,
    (SELECT starts::text FROM night) AS night_start, (SELECT ends::text FROM night) AS night_end,
    (SELECT COUNT(*) FROM rating_status WHERE NOT configured) AS unrated_boxes,
    (SELECT COUNT(*) FROM rating_status WHERE NOT configured AND disabled) AS unrated_disabled,
    (SELECT JSON_OBJECT_AGG(param_code, param_value) FROM sl.b_alonelamp_alarm_param WHERE hitch_code = 'htch003') AS undercurrent_params,
    (SELECT system_config_value FROM sl.b_system_config
     WHERE system_config_code = 'abnormalLightingIgnoreTimeThreshold' LIMIT 1) AS grey_zone_min,
    (SELECT JSON_BUILD_OBJECT('delay_time', delay_time, 'delay_time_enable', delay_time_enable)
     FROM sl.l_alarm_enable WHERE hitch_dic_id = 'htch006' LIMIT 1) AS daylit_delay_cfg,
    (SELECT JSON_AGG(u) FROM underload u) AS underload,
    (SELECT JSON_AGG(a ORDER BY a.occur_date DESC, a.alarm_id) FROM cabinet_alarms a
     WHERE a.conduct_statue = 0) AS cabinets,
    (SELECT JSON_AGG(o) FROM observations o) AS observations,
    (SELECT JSON_AGG(m ORDER BY m.occur_time DESC, m.alarm_id) FROM lamp_items m) AS lamps,
    (SELECT JSON_AGG(x ORDER BY x.last_seen_time DESC, x.alarm_id) FROM self_recovered_lamp x) AS recovered,
    (SELECT JSON_AGG(a ORDER BY a.occur_date DESC, a.alarm_id) FROM cabinet_alarms a
     WHERE a.conduct_statue = 1) AS recovered_cabinets
FROM sun_today clock
CROSS JOIN LATERAL (
    SELECT COUNT(*) FILTER (WHERE is_enable = 1 AND (end_date IS NULL OR end_date >= clock.today)) AS active_plans,
           COUNT(*) FILTER (WHERE is_enable = 1 AND end_date IS NOT NULL AND end_date < clock.today) AS expired_plans
    FROM sl.l_onoff_plan
) plans
LEFT JOIN LATERAL (
    SELECT sunrise_time, sunset_time FROM sl.b_sunrise_set WHERE sunrise_set_date = clock.today LIMIT 1
) solar ON TRUE;
"""


Q4_ALARM_SNAPSHOT = build_alarm_snapshot_sql()


# ======================================================================
# Tab 5: Energy Audit & 7-Day Multi-Street Ranking (Q5.1 & Q5.2)
# ======================================================================

Q5_1_MULTI_DAY_RATES = """
WITH max_d AS MATERIALIZED (
    SELECT MAX(report_date) AS latest_dt
    FROM sl.open_rate
    WHERE report_type = 'total' AND date_type = 'D' AND calc_mode = 2
),
st_poles AS (
    SELECT street_id, COUNT(*) AS pole_count
    FROM sl.l_lamppost
    WHERE street_id IS NOT NULL
    GROUP BY street_id
),
open_7d AS (
    SELECT o.report_key_id AS street_id,
           MAX(o.open_rate) FILTER (WHERE o.report_date = (SELECT latest_dt FROM max_d)) AS latest_open_rate,
           MAX(o.lamp_count) FILTER (WHERE o.report_date = (SELECT latest_dt FROM max_d)) AS lamp_count,
           MAX(o.open_count) FILTER (WHERE o.report_date = (SELECT latest_dt FROM max_d)) AS open_count,
           MAX(o.abnormal_close_count) FILTER (WHERE o.report_date = (SELECT latest_dt FROM max_d)) AS abnormal_close_count,
           MAX(o.non_calc_count) FILTER (WHERE o.report_date = (SELECT latest_dt FROM max_d)) AS non_calc_count,
           AVG(o.open_rate) FILTER (WHERE o.report_date < (SELECT latest_dt FROM max_d)) AS prev_7d_open_rate
    FROM sl.open_rate o
    WHERE o.report_type = 'street'
      AND o.date_type = 'D'
      AND o.calc_mode = 2
      AND o.report_date >= (SELECT latest_dt - 7 FROM max_d)
      AND o.report_date <= (SELECT latest_dt FROM max_d)
    GROUP BY o.report_key_id
),
online_7d AS (
    SELECT l.report_key_id AS street_id,
           MAX(l.online_rate) FILTER (WHERE l.report_date = (SELECT latest_dt FROM max_d)) AS latest_online_rate,
           MAX(l.online_count) FILTER (WHERE l.report_date = (SELECT latest_dt FROM max_d)) AS online_controllers,
           MAX(l.alone_lamp_control_count) FILTER (WHERE l.report_date = (SELECT latest_dt FROM max_d)) AS total_controllers,
           AVG(l.online_rate) FILTER (WHERE l.report_date < (SELECT latest_dt FROM max_d)) AS prev_7d_online_rate
    FROM sl.l_lamp_online_rate l
    WHERE l.report_type = 'street'
      AND l.date_type = 'D'
      AND l.report_date >= (SELECT latest_dt - 7 FROM max_d)
      AND l.report_date <= (SELECT latest_dt FROM max_d)
    GROUP BY l.report_key_id
)
SELECT s.street_id,
       s.street_name,
       COALESCE(sp.pole_count, 0) AS pole_count,
       (SELECT latest_dt::text FROM max_d) AS report_date,
       o.lamp_count,
       COALESCE(o.open_count, 0) AS open_count,
       o.abnormal_close_count,
       COALESCE(o.non_calc_count, 0) AS non_calc_count,
       ROUND(o.latest_open_rate * 100.0, 2)::float8 AS latest_open_pct,
       ROUND(COALESCE(o.prev_7d_open_rate, 0) * 100.0, 2)::float8 AS prev_7d_open_pct,
       ROUND((COALESCE(o.latest_open_rate, 0) - COALESCE(o.prev_7d_open_rate, o.latest_open_rate, 0)) * 100.0, 2)::float8 AS open_delta_pct,
       ROUND(l.latest_online_rate * 100.0, 2)::float8 AS latest_online_pct,
       ROUND(COALESCE(l.prev_7d_online_rate, 0) * 100.0, 2)::float8 AS prev_7d_online_pct,
       ROUND((COALESCE(l.latest_online_rate, 0) - COALESCE(l.prev_7d_online_rate, l.latest_online_rate, 0)) * 100.0, 2)::float8 AS online_delta_pct
FROM st_poles sp
JOIN sl.b_street s ON s.street_id = sp.street_id
LEFT JOIN open_7d o ON o.street_id = s.street_id
LEFT JOIN online_7d l ON l.street_id = s.street_id
WHERE COALESCE(sp.pole_count, 0) > 0
ORDER BY COALESCE(o.abnormal_close_count, 0) DESC, open_delta_pct ASC, s.street_name
LIMIT 150;
"""

def build_trend_days_sql(cabinet_code: str | None) -> str:
    """Fourteen completed local dates. Keep reported zeroes and leave absent readings null."""
    where = "WHERE r.rtu_name NOT LIKE '停用%' AND COALESCE(r.usage_type, 0) = 0"
    if cabinet_code:
        key = sql_quote(cabinet_code)
        where = f"WHERE r.rtu_code = {key} OR c.control_cabinet_code = {key}"
    return f"""
WITH targets AS MATERIALIZED (
    SELECT r.rtu_id, r.rtu_code, c.control_cabinet_name,
           CASE WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
                WHEN p.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online' ELSE 'offline' END AS state
    FROM sl.r_rtu r JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
    {where}
), period AS (
    SELECT (NOW() AT TIME ZONE 'Asia/Shanghai')::date - 1 AS last_day
), {_daily_meters()}, calendar AS (
    SELECT last_day - i AS day FROM period CROSS JOIN GENERATE_SERIES(0, 13) i
)
SELECT day::text AS day, TO_CHAR((NOW() AT TIME ZONE 'Asia/Shanghai') + INTERVAL '1 hour', 'YYYY-MM-DD HH24:00') AS end_hour,
       COUNT(*) AS cabinet_count, MIN(t.rtu_id) AS rtu_id, MIN(t.control_cabinet_name) AS name,
       MIN(t.rtu_code) AS rtu_code, MIN(t.state) AS cabinet_state, COUNT(*) FILTER (WHERE d.dt IS NULL) AS missing,
       COUNT(*) FILTER (WHERE d.dt IS NOT NULL AND d.kwh IS NULL) AS invalid,
       SUM(d.kwh)::float8 AS kwh,
       (SELECT ROUND(MAX(o.open_rate) * 100, 2)::float8 FROM sl.open_rate o
        WHERE o.report_date = day AND o.report_type = 'total' AND o.date_type = 'D' AND o.calc_mode = 2) AS open_pct,
       (SELECT ROUND(MAX(l.online_rate) * 100, 2)::float8 FROM sl.l_lamp_online_rate l
        WHERE l.report_date = day AND l.report_type = 'total' AND l.date_type = 'D') AS online_pct
FROM calendar CROSS JOIN targets t
LEFT JOIN daily d ON d.rtu_id = t.rtu_id AND d.dt = TO_CHAR(day, 'YYYY-MM-DD')
GROUP BY day ORDER BY day
"""


def build_cut_samples_sql(heads: set[str], first: datetime, last: datetime) -> str:
    return f"""SELECT json_agg(h ORDER BY cop_date DESC) AS samples FROM (
        SELECT alone_lamp_id, cop_date, NULLIF(voltage,-1) AS voltage,
               NULLIF(active_power,-1) AS active_power, is_switch_on
        FROM sl.l_his_coplog WHERE alone_lamp_id IN ({_clean_disposed_sql_list(heads)})
          AND cop_date BETWEEN TIMESTAMP '{first}' AND TIMESTAMP '{last}'
    ) h"""


def build_alarm_patrol_sql(lamps: set[str], boxes: set[str], start: datetime, end: datetime) -> str:
    """Only candidate assets. Literal local bounds allow static history partition pruning."""
    since = max(start, end - timedelta(minutes=90))
    heads = "NULL"
    phases = "NULL"
    if lamps:
        heads = f"""(SELECT JSON_AGG(h ORDER BY h.cop_date) FROM (
            SELECT alone_lamp_id, cop_date, voltage, lamp_isp, active_power, is_switch_on, NULLIF(dimming_value,-1) AS dimming
            FROM sl.l_his_coplog
            WHERE alone_lamp_id IN ({_clean_disposed_sql_list(lamps)})
              AND cop_date BETWEEN TIMESTAMP '{since}' AND TIMESTAMP '{end}'
        ) h)"""
    if boxes:
        phases = f"""(SELECT JSON_AGG(p ORDER BY p.cop_date) FROM (
            SELECT rtu_id, cop_date, road_ids, road_realy_ids, road_power_types, road_isps,
                   road_rating_isps, rtu_scale_u1 AS u_a, rtu_scale_u2 AS u_b, rtu_scale_u3 AS u_c
            FROM sl.r_his_coplog_phase
            WHERE rtu_id IN ({_clean_disposed_sql_list(boxes)}) AND is_succeeded=1
              AND (cop_date BETWEEN TIMESTAMP '{since}' AND TIMESTAMP '{end}'
                OR cop_date BETWEEN TIMESTAMP '{since - timedelta(days=1)}' AND TIMESTAMP '{end - timedelta(days=1)}')
        ) p)"""
    return f"SELECT {heads} AS heads, {phases} AS phases"


def build_pole_live_alarms_sql(post_id: str) -> str:
    """Read the current round even when a pending report owns the citywide event."""
    return f"""
SELECT la.hitch_alarm_id AS alarm_id, la.alone_lamp_id, la.hitch_dic_id,
       COALESCE(d.hitch_name, '单灯故障') AS hitch_name,
       eff.lamp_effect_name, la.alarm_state, la.alarm_add_date::text AS occur_time,
       la.last_date::text AS last_seen_time
FROM sl.l_hitch_alarm la
LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
LEFT JOIN sl.l_alonelamp al ON al.alone_lamp_id = la.alone_lamp_id AND al.lamp_post_id = la.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = COALESCE(la.lamp_effect_id, al.lamp_effect_id)
WHERE la.lamp_post_id = {sql_quote(post_id)} AND la.alarm_state IN (0, 1)
ORDER BY la.alarm_add_date DESC NULLS LAST, la.hitch_alarm_id
"""


def build_pole_patrol_sql(post_id: str, windows: list[tuple[datetime, datetime]]) -> str:
    """Literal local bounds let PostgreSQL eliminate unrelated inherited partitions."""
    # Each disjoint time range must be prunable on its own. A single OR
    # across two months can make the planner scan the inherited partitions.
    queries: list[str] = []
    for start, end in windows:
        queries.append(f"""
    SELECT alone_lamp_id, cop_date, NULLIF(is_switch_on, -1) > 0 AS switch_on,
           NULLIF(dimming_value, -1) AS dimming, NULLIF(voltage, -1) AS voltage_v,
           NULLIF(lamp_isp, -1) AS current_a, NULLIF(active_power, -1) AS active_w,
           NULLIF(power_factor, -1) AS power_factor
    FROM sl.l_his_coplog
    WHERE lamp_post_id = {sql_quote(post_id)}
      AND cop_date >= TIMESTAMP '{start}' AND cop_date <= TIMESTAMP '{end}'""")
    return f"""
SELECT COALESCE(JSON_AGG(x ORDER BY x.cop_date), '[]') AS samples FROM (
    {" UNION ALL ".join(queries)}
) x
"""


def build_pole_arms_meta_sql(pole_code: str) -> str:
    """Resolve one pole's lamp arms and legacy last-elecparam snapshots."""
    return f"""
SELECT lp.lamp_post_id, lp.lamp_post_code,
       al.alone_lamp_id, al.alone_lamp_number,
       COALESCE(eff.lamp_effect_name, '未分类') AS lamp_effect_name,
       le.cop_date::text AS legacy_elecparam_at,
       le.voltage::float8 AS legacy_elecparam_v,
       le.lamp_isp::float8 AS legacy_elecparam_a,
       le.power_factor::float8 AS legacy_elecparam_pf
FROM sl.l_lamppost lp
LEFT JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.l_alonelamp_last_elecparam le ON le.alone_lamp_id = al.alone_lamp_id
WHERE lp.lamp_post_code = {sql_quote(pole_code)}
ORDER BY al.alone_lamp_number NULLS LAST, al.alone_lamp_code
"""


def build_night_interrupted_recovery_sql(alone_lamp_ids: list[str], start: datetime, end: datetime) -> str:
    """Read one bounded slice, keeping all measurements from the same last lit sample."""
    ids = ", ".join(sql_quote(key) for key in alone_lamp_ids) or "NULL"
    return f"""
WITH samples AS MATERIALIZED (
    SELECT h.alone_lamp_id, h.cop_date, h.his_coplog_id, h.voltage, h.lamp_isp,
           h.active_power, h.power_factor, h.dimming_value, h.is_switch_on,
           h.voltage > 80 AND h.lamp_isp >= 0.05 AS lit,
           COALESCE(h.is_online, 0) = 0 AND h.voltage = -1 AS missed
    FROM sl.l_his_coplog h
    WHERE h.alone_lamp_id IN ({ids})
      AND h.cop_date >= TIMESTAMP '{start:%Y-%m-%d %H:%M:%S}'
      AND h.cop_date <= TIMESTAMP '{end:%Y-%m-%d %H:%M:%S}'
), lit AS (
    SELECT DISTINCT ON (alone_lamp_id) alone_lamp_id, cop_date AS valid_at, voltage, lamp_isp,
           active_power, power_factor, dimming_value, is_switch_on
    FROM samples WHERE lit
    ORDER BY alone_lamp_id, cop_date DESC, his_coplog_id
)
SELECT lit.alone_lamp_id, lit.valid_at::text, lit.voltage AS voltage_v, lit.lamp_isp AS current_a,
       NULLIF(lit.active_power, -1) AS active_w, NULLIF(lit.power_factor, -1) AS power_factor,
       NULLIF(lit.dimming_value, -1) AS dimming, lit.is_switch_on,
       COUNT(DISTINCT m.cop_date) AS missed_polls,
       MIN(m.cop_date)::text AS first_missed_at, MAX(m.cop_date)::text AS last_missed_at
FROM lit LEFT JOIN samples m ON m.alone_lamp_id = lit.alone_lamp_id AND m.missed AND m.cop_date > lit.valid_at
GROUP BY lit.alone_lamp_id, lit.valid_at, lit.voltage, lit.lamp_isp, lit.active_power,
         lit.power_factor, lit.dimming_value, lit.is_switch_on
"""


def build_pole_last_lit_window_sql(alone_lamp_ids: list[str], start: datetime, end: datetime) -> str:
    """Scan one month-bounded slice of sl.l_his_coplog using the alone_lamp_id index."""
    ids = ", ".join(sql_quote(x) for x in alone_lamp_ids)
    return f"""
SELECT h.alone_lamp_id,
       MAX(h.cop_date) FILTER (WHERE h.voltage > 80 AND h.lamp_isp >= 0.05)::text AS last_lit_at,
       MAX(h.cop_date) FILTER (WHERE h.voltage > 80)::text AS last_energized_at,
       MAX(NULLIF(h.voltage, -1))::float8 AS max_voltage_v,
       MAX(NULLIF(h.lamp_isp, -1))::float8 AS max_current_a,
       COUNT(*)::int AS sample_count,
       COUNT(*) FILTER (WHERE NULLIF(h.voltage, -1) IS NOT NULL OR NULLIF(h.lamp_isp, -1) IS NOT NULL)::int AS valid_sample_count
FROM sl.l_his_coplog h
WHERE h.alone_lamp_id IN ({ids})
  AND h.cop_date >= TIMESTAMP '{start:%Y-%m-%d %H:%M:%S}'
  AND h.cop_date <= TIMESTAMP '{end:%Y-%m-%d %H:%M:%S}'
GROUP BY h.alone_lamp_id
"""


def build_pole_last_lit_detail_sql(pairs: list[tuple[str, str]]) -> str:
    """Fetch exact electrical readings at each arm's discovered last-lit timestamp."""
    ids = ", ".join(sql_quote(aid) for aid, _ in dict.fromkeys(pairs))
    conds = " OR ".join(
        f"(h.alone_lamp_id = {sql_quote(aid)} AND h.cop_date = TIMESTAMP {sql_quote(ts)})"
        for aid, ts in pairs
    )
    stamps = [ts for _, ts in pairs]
    return f"""
SELECT DISTINCT ON (h.alone_lamp_id COLLATE "C")
       h.alone_lamp_id,
       h.cop_date::text AS cop_date,
       NULLIF(h.voltage, -1)::float8 AS voltage_v,
       NULLIF(h.lamp_isp, -1)::float8 AS current_a,
       NULLIF(h.active_power, -1)::float8 AS active_w,
       NULLIF(h.power_factor, -1)::float8 AS power_factor,
       NULLIF(h.dimming_value, -1)::int AS dimming
FROM sl.l_his_coplog h
WHERE h.alone_lamp_id IN ({ids})
  AND h.cop_date >= TIMESTAMP {sql_quote(min(stamps))}
  AND h.cop_date <= TIMESTAMP {sql_quote(max(stamps))}
  AND ({conds})
ORDER BY h.alone_lamp_id COLLATE "C", h.cop_date DESC, h.his_coplog_id DESC
"""


ALARM_PARAMS_SQL = """
SELECT param_code, param_value FROM sl.b_alonelamp_alarm_param
WHERE hitch_code IN ('htch002','htch003','htch006','htch019','htch041','htch042','htch054','htch055')
  AND param_code NOT LIKE '%-pct'
ORDER BY param_code
"""


def build_past_undercurrent_sql(post_id: str, start: datetime, end: datetime) -> str:
    """At the next switch-on the source moves resolved threshold alarms out of the live feed."""
    return f"""
SELECT a.his_hitch_alarm_id AS alarm_id, a.alone_lamp_id, a.hitch_dic_id, d.hitch_name, e.lamp_effect_name,
       a.alarm_add_date AS occur_time, a.last_date AS last_seen_time,
       a.conduct_date AS cleared_time,
       a.add_elecparam, a.last_elecparam, a.conduct_elecparam
FROM sl.l_his_hitch_alarm a
JOIN sl.b_hitch_dic d USING (hitch_dic_id)
LEFT JOIN sl.b_alonelamp_effect e ON e.lamp_effect_id = a.lamp_effect_id
WHERE a.lamp_post_id = {sql_quote(post_id)} AND d.hitch_name = '欠流报警' AND a.alarm_state = 2
  AND COALESCE(a.conduct_date, a.last_date, a.alarm_add_date) >= TIMESTAMP '{start}'
  AND a.alarm_add_date <= TIMESTAMP '{end}'
ORDER BY a.alarm_add_date DESC
"""


def build_dimming_lookup_sql(keys: list[tuple[str, datetime]]) -> str:
    ids = _clean_disposed_sql_list(key for key, _ in keys)
    times = [stamp for _, stamp in keys]
    pairs = ",".join(f"({sql_quote(key)}, TIMESTAMP '{stamp}')" for key, stamp in keys)
    return f"""
SELECT h.alone_lamp_id, h.cop_date::text AS cop_date, MAX(h.dimming_value) AS dimming
FROM sl.l_his_coplog h
JOIN (VALUES {pairs}) AS requested(id, stamp)
  ON h.alone_lamp_id = requested.id AND h.cop_date = requested.stamp
WHERE h.alone_lamp_id IN ({ids}) AND h.cop_date >= TIMESTAMP '{min(times)}' AND h.cop_date <= TIMESTAMP '{max(times)}'
GROUP BY h.alone_lamp_id, h.cop_date
HAVING COUNT(*) = 1 AND MAX(h.dimming_value) BETWEEN 0 AND 100
"""


def build_hourly_current_sql(rtu_id: str, end: datetime) -> str:
    """Literal local timestamps let PostgreSQL exclude old inherited monthly tables."""
    key = sql_quote(rtu_id)
    start = end - timedelta(hours=48)
    return f"""
WITH patrol AS MATERIALIZED (
    SELECT cop_date, rtu_scale_isp1, rtu_scale_isp2, rtu_scale_isp3, phase_current_sum, relay_current_sum,
           relay_leak_currents, relay_leak_ids
    FROM sl.r_his_coplog_phase
    WHERE rtu_id = {key} AND is_succeeded = 1
      AND cop_date >= TIMESTAMP '{start:%Y-%m-%d %H:00:00}'
      AND cop_date < TIMESTAMP '{end:%Y-%m-%d %H:00:00}'
), samples AS (
    SELECT p.*, CASE WHEN TRIM(ch.val) ~ '^[0-9]+([.][0-9]+)?$' THEN TRIM(ch.val)::float8 END AS leak,
           TRIM((STRING_TO_ARRAY(p.relay_leak_ids, ','))[ch.pos]) AS relay_no
    FROM patrol p
    LEFT JOIN LATERAL UNNEST(STRING_TO_ARRAY(p.relay_leak_currents, ',')) WITH ORDINALITY ch(val, pos) ON TRUE
)
SELECT TO_CHAR(DATE_TRUNC('hour', s.cop_date), 'YYYY-MM-DD HH24:00') AS hour,
       MAX(s.rtu_scale_isp1)::float8 AS a, MAX(s.rtu_scale_isp2)::float8 AS b,
       MAX(s.rtu_scale_isp3)::float8 AS c, MAX(s.phase_current_sum)::float8 AS total,
       MAX(s.relay_current_sum)::float8 AS outgoing,
       BOOL_OR(s.phase_current_sum = 0 AND s.relay_current_sum > 0) AS feedback_mismatch,
       MAX(s.leak) AS leak_ma, BOOL_OR(s.leak > r.leakalarm_current) AS over_limit
FROM samples s LEFT JOIN sl.r_rturelay r ON r.rtu_id = {key} AND r.leakalarm_enabled = 1
    AND r.leakalarm_current > 0 AND r.rturelay_number::text = s.relay_no
GROUP BY 1 ORDER BY 1
"""


Q5_2_DEDUP_ENERGY_ANOMALIES = f"""
WITH {_SETTLED_PERIOD}, {_daily_meters()}, history AS (
    SELECT d.rtu_id, COUNT(d.kwh) AS prior_days, COUNT(*) FILTER (WHERE d.kwh > 0) AS nonzero_prior_days,
           ROUND(AVG(d.kwh), 2) AS prior_7d_avg_kwh
    FROM daily d CROSS JOIN period p
    WHERE d.dt BETWEEN TO_CHAR(p.last_day - 7, 'YYYY-MM-DD') AND TO_CHAR(p.last_day - 1, 'YYYY-MM-DD')
    GROUP BY d.rtu_id
), compared AS (
    SELECT c.control_cabinet_code, c.control_cabinet_name, r.rtu_id, r.rtu_code, r.rtu_name,
           COALESCE(s.street_name, '') AS street_name, p.last_day::text AS target_date,
           d.kwh IS NOT NULL AS has_target_reading, d.kwh::float8 AS yesterday_kwh,
           COALESCE(h.prior_days, 0) AS prior_days, COALESCE(h.nonzero_prior_days, 0) AS nonzero_prior_days,
           h.prior_7d_avg_kwh::float8 AS prior_7d_avg_kwh,
           ROUND(d.kwh - h.prior_7d_avg_kwh, 2)::float8 AS delta_kwh,
           CASE WHEN h.prior_7d_avg_kwh >= 5 AND h.prior_days >= 4 AND h.nonzero_prior_days >= 4
                THEN ROUND((d.kwh - h.prior_7d_avg_kwh) * 100 / h.prior_7d_avg_kwh, 1)::float8 END AS delta_pct,
           CASE WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'DISABLED'
                WHEN d.dt IS NULL THEN 'MISSING_METER_UPLOAD'
                WHEN d.kwh IS NULL THEN 'INVALID_METER_READING'
                WHEN COALESCE(h.prior_days, 0) < 4 THEN 'INSUFFICIENT_HISTORY'
                WHEN d.kwh = 0 AND h.prior_7d_avg_kwh = 0 THEN 'ZERO_METER_READING'
                WHEN h.prior_7d_avg_kwh < 5 OR h.nonzero_prior_days < 4 THEN 'LOW_BASELINE'
                WHEN d.kwh <= h.prior_7d_avg_kwh * 0.5 THEN 'DROP_GT_50PCT'
                WHEN d.kwh >= h.prior_7d_avg_kwh * 1.5 THEN 'SPIKE_GT_50PCT'
                ELSE 'NORMAL' END AS energy_anomaly_type
    FROM sl.r_rtu r JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    CROSS JOIN period p
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    LEFT JOIN history h ON h.rtu_id = r.rtu_id
    LEFT JOIN daily d ON d.rtu_id = r.rtu_id AND d.dt = p.last_day::text
)
SELECT * FROM compared
ORDER BY CASE WHEN energy_anomaly_type IN ('DROP_GT_50PCT', 'SPIKE_GT_50PCT', 'INVALID_METER_READING') THEN 0
              WHEN energy_anomaly_type = 'MISSING_METER_UPLOAD' THEN 1
              WHEN energy_anomaly_type = 'DISABLED' THEN 3 ELSE 2 END,
         ABS(delta_kwh) DESC NULLS LAST, prior_7d_avg_kwh DESC NULLS LAST, rtu_code
LIMIT 200;
"""


# ======================================================================
# Additional Verified Read-Only Tool Queries (Agent Tools 1–12)
# ======================================================================


def build_energy_period_sql(
    *,
    days: int = 7,
    cabinet_code: str | None = None,
    road: str | None = None,
) -> str:
    """Sum only verified settlements from active cabinets."""
    span = max(1, min(int(days), 30))
    filters = ["r.rtu_name NOT LIKE '停用%'", "COALESCE(r.usage_type, 0) = 0"]
    if cabinet_code and cabinet_code.strip():
        filters.append(sql_cabinet_match_expr("c", "r", cabinet_code))
    if road and road.strip():
        pat_r = sql_ilike_contains(road.strip())
        filters.append(f"({sql_street_match_expr('s.street_name', road)} OR r.rtu_name ILIKE {pat_r})")
    where_extra = f"WHERE {' AND '.join(filters)}" if filters else ""
    return f"""
WITH {_SETTLED_PERIOD}, {_daily_meters(span)}, summed AS (
    SELECT rtu_id, ROUND(SUM(kwh), 2)::float8 AS period_kwh, COUNT(kwh) AS days_reported
    FROM daily GROUP BY rtu_id
)
SELECT c.control_cabinet_code,
       c.control_cabinet_name,
       r.rtu_code,
       r.rtu_name,
       COALESCE(NULLIF(s.street_name, ''), c.control_cabinet_name, r.rtu_name, '未标注') AS street_name,
       sm.period_kwh, (SELECT last_day::text FROM period) AS target_date,
       COALESCE(sm.days_reported, 0) AS days_reported
FROM sl.r_rtu r
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.b_street s ON s.street_id = c.street_id
LEFT JOIN summed sm ON sm.rtu_id = r.rtu_id
{where_extra}
ORDER BY COALESCE(sm.period_kwh, 0) DESC, r.rtu_code
LIMIT 150;
"""


def build_daily_energy_sql(
    *,
    days: int = 7,
    cabinet_code: str | None = None,
) -> str:
    """Deduplicated daily kWh rows with explicit missing-upload detection."""
    span = max(1, min(int(days), 30))
    cab_filter = f"AND {sql_cabinet_match_expr('c', 'r', cabinet_code)}" if cabinet_code else ""
    return f"""
WITH {_SETTLED_PERIOD}, {_daily_meters(span + 7)}, history AS (
    SELECT r.rtu_code, c.control_cabinet_code, i,
           TO_CHAR(p.last_day - i, 'YYYY-MM-DD') AS report_date, d.kwh,
           d.dt IS NOT NULL AND d.kwh IS NULL AS invalid,
           ROUND(AVG(d.kwh) OVER prior, 2)::float8 AS avg_kwh,
           COUNT(d.kwh) FILTER (WHERE d.kwh > 0) OVER prior AS positive_days
    FROM sl.r_rtu r JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    CROSS JOIN period p CROSS JOIN GENERATE_SERIES(0, {span + 6}) i
    LEFT JOIN daily d ON d.rtu_id = r.rtu_id AND d.dt = TO_CHAR(p.last_day - i, 'YYYY-MM-DD')
    WHERE r.rtu_name NOT LIKE '停用%' AND COALESCE(r.usage_type, 0) = 0 {cab_filter}
    WINDOW prior AS (PARTITION BY r.rtu_id ORDER BY i DESC ROWS BETWEEN 7 PRECEDING AND 1 PRECEDING)
)
SELECT report_date, rtu_code, control_cabinet_code, kwh IS NOT NULL AS has_reading,
       kwh::float8 AS daily_kwh, invalid, avg_kwh, positive_days
FROM history WHERE i < {span}
ORDER BY i, rtu_code LIMIT 200;
"""


def _build_unified_raw_alarms_inner_sql(
    *,
    source: str | None = None,
    road: str | None = None,
    device: str | None = None,
    alarm_type: str | None = None,
    status: str | None = None,
    disposed_alarm_ids: Iterable[str] = (),
) -> tuple[str, str]:
    """Shared CTE + filtered union relation for full-table ``alarm_summary`` and ``alarm_list``."""
    src = (source or "").strip().lower()
    include_rtu = src not in {"lamp", "单灯"}
    include_lamp = src not in {"rtu", "控制箱"}
    disp_csv = _clean_disposed_sql_list(disposed_alarm_ids)
    in_disp_expr = f" OR u.alarm_id IN ({disp_csv})" if disp_csv else ""

    conds: list[str] = []
    if road and road.strip():
        pat_r = sql_ilike_contains(road.strip())
        conds.append(f"({sql_street_match_expr('u.valid_road_name', road)} OR u.road_name ILIKE {pat_r} OR u.device_name ILIKE {pat_r})")
    if device and device.strip():
        pat_d = sql_ilike_contains(device.strip())
        conds.append(f"(u.device_code ILIKE {pat_d} OR u.device_name ILIKE {pat_d})")
    if alarm_type and alarm_type.strip():
        q_t = sql_quote(alarm_type.strip())
        pat_t = sql_ilike_contains(alarm_type.strip())
        conds.append(f"(u.alarm_type ILIKE {pat_t} OR u.hitch_dic_id = {q_t})")
    if status == "未处置":
        conds.append(f"NOT (u.db_disposed_or_recovered > 0{in_disp_expr})")
    elif status == "已处置":
        conds.append(f"(u.db_disposed_or_recovered > 0{in_disp_expr})")

    parts: list[str] = []
    if include_rtu:
        parts.append(
            """
            SELECT ra.hitch_alarm_id AS alarm_id,
                   'rtu'::text AS source,
                   COALESCE(ra.hitch_dic_id, '') AS hitch_dic_id,
                   COALESCE(d.hitch_name, 'RTU报警') AS alarm_type,
                   COALESCE(r.rtu_code, ra.rtu_id, '') AS device_code,
                   COALESCE(r.rtu_name, '') AS device_name,
                   COALESCE(s.street_name, '') AS valid_road_name,
                   COALESCE(s.street_name, r.rtu_name, '') AS road_name,
                   COALESCE(ra.occur_date, ra.last_date)::text AS occur_time,
                   CASE WHEN ra.conduct_statue = 1 THEN 1 ELSE 0 END AS db_disposed_or_recovered,
                   CASE WHEN ra.conduct_statue = 1 THEN 1 ELSE 0 END AS non_current_unresolved,
                   CASE WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 1 ELSE 0 END AS is_disabled_device,
                   COALESCE(NULLIF(ra.hitch_intro, ''), d.hitch_name, '控制箱终端告警') AS alarm_info
            FROM sl.r_hitch_alarm ra
            LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = ra.hitch_dic_id
            LEFT JOIN sl.r_rtu r ON r.rtu_id = ra.rtu_id
            LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
            LEFT JOIN sl.b_street s ON s.street_id = c.street_id
            """
        )
    if include_lamp:
        parts.append(
            """
            SELECT m.alarm_id,
                   'lamp'::text AS source,
                   m.hitch_dic_id,
                   m.hitch_name AS alarm_type,
                   COALESCE(NULLIF(m.lamp_post_code, ''), m.alarm_id) AS device_code,
                   m.rtu_name AS device_name,
                   m.valid_street_name AS valid_road_name,
                   COALESCE(NULLIF(m.street_name, ''), m.rtu_name, '') AS road_name,
                   COALESCE(m.occur_date, m.last_date)::text AS occur_time,
                   0 AS db_disposed_or_recovered,
                   0 AS non_current_unresolved,
                   CASE WHEN m.rtu_name LIKE '停用%' OR EXISTS (
                       SELECT 1 FROM sl.r_rtu rx
                       WHERE rx.rtu_id = m.resolved_rtu_id
                         AND (rx.rtu_name LIKE '停用%' OR COALESCE(rx.usage_type, 0) <> 0)
                   ) THEN 1 ELSE 0 END AS is_disabled_device,
                   m.alarm_info
            FROM merged_active_lamp_alarms m
            UNION ALL
            SELECT lr.lamp_hitch_alarm_id AS alarm_id,
                   'lamp'::text AS source,
                   COALESCE(lr.hitch_dic_id, '') AS hitch_dic_id,
                   COALESCE(d.hitch_name, lr.hitch_name, '单灯报警') AS alarm_type,
                   COALESCE(lr.lamp_post_code, lr.alone_lamp_control_code, '') AS device_code,
                   COALESCE(lr.rtu_name, '') AS device_name,
                   COALESCE(s.street_name, '') AS valid_road_name,
                   COALESCE(lr.street_name, s.street_name, '') AS road_name,
                   COALESCE(lr.occur_date, lr.last_date)::text AS occur_time,
                   1 AS db_disposed_or_recovered,
                   0 AS non_current_unresolved,
                   0 AS is_disabled_device,
                   COALESCE(NULLIF(lr.hitch_intro, ''), d.hitch_name, lr.hitch_name, '单灯运行告警') AS alarm_info
            FROM sl.l_hitch_alarm_report lr
            LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = lr.hitch_dic_id
            LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
            LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lp.street_id, lr.street_id)
            WHERE COALESCE(lr.is_conduct, 0) >= 1
            UNION ALL
            SELECT la.hitch_alarm_id AS alarm_id,
                   'lamp'::text AS source,
                   COALESCE(la.hitch_dic_id, '') AS hitch_dic_id,
                   COALESCE(d.hitch_name, '单灯报警') AS alarm_type,
                   COALESCE(lp.lamp_post_code, '') AS device_code,
                   COALESCE(r.rtu_name, '') AS device_name,
                   COALESCE(s.street_name, '') AS valid_road_name,
                   COALESCE(s.street_name, r.rtu_name, '') AS road_name,
                   COALESCE(la.alarm_add_date, la.last_date)::text AS occur_time,
                   1 AS db_disposed_or_recovered,
                   1 AS non_current_unresolved,
                   CASE WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 1 ELSE 0 END AS is_disabled_device,
                   COALESCE(NULLIF(la.hitch_intro, ''), d.hitch_name, '非当前单灯告警') AS alarm_info
            FROM sl.l_hitch_alarm la
            LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
            LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = la.lamp_post_id
            LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lp.street_id, la.street_id)
            LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = lp.transformer_id
            WHERE la.alarm_state = 1
            """
        )

    union_sql = "\nUNION ALL\n".join(parts)
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    dedup_ctes = build_dedup_active_lamp_alarms_ctes_sql() if include_lamp else "dummy_cte AS (SELECT 1)"
    cte_and_from = f"""
WITH {dedup_ctes},
unified_alarms AS (
    SELECT u.*,
           CASE WHEN (u.db_disposed_or_recovered > 0{in_disp_expr}) THEN 1 ELSE 0 END AS is_disposed_final
    FROM (
        {union_sql}
    ) u
    {where_sql}
)"""
    return cte_and_from, disp_csv


def build_alarm_summary_sql(
    *,
    source: str | None = None,
    road: str | None = None,
    only_undisposed: bool = False,
    disposed_alarm_ids: Iterable[str] = (),
) -> str:
    """Full-table SQL ``GROUP BY`` alarm summary (never truncates at LIMIT 500 before summing)."""
    cte_sql, _ = _build_unified_raw_alarms_inner_sql(
        source=source,
        road=road,
        status="未处置" if only_undisposed else None,
        disposed_alarm_ids=disposed_alarm_ids,
    )
    return f"""
{cte_sql}
SELECT COALESCE(NULLIF(alarm_type, ''), '未分类报警') AS alarm_type,
       COUNT(*) AS total_count,
       COUNT(*) FILTER (WHERE is_disposed_final = 0) AS undisposed_count,
       COUNT(*) FILTER (WHERE is_disposed_final = 0 AND COALESCE(is_disabled_device, 0) > 0) AS disabled_undisposed_count
FROM unified_alarms
GROUP BY COALESCE(NULLIF(alarm_type, ''), '未分类报警')
ORDER BY undisposed_count DESC, total_count DESC, alarm_type ASC
LIMIT 200;
"""


def build_raw_alarms_sql(
    *,
    source: str | None = None,
    road: str | None = None,
    device: str | None = None,
    alarm_type: str | None = None,
    status: str | None = None,
    disposed_alarm_ids: Iterable[str] = (),
    limit: int = 200,
) -> str:
    """Unified RTU + deduplicated single-lamp raw alarms query with ``COUNT(*) OVER()`` real total."""
    cte_sql, _ = _build_unified_raw_alarms_inner_sql(
        source=source,
        road=road,
        device=device,
        alarm_type=alarm_type,
        status=status,
        disposed_alarm_ids=disposed_alarm_ids,
    )
    cap = max(1, min(int(limit), SQL_MAX_ROWS_CEILING))
    return f"""
{cte_sql}
SELECT alarm_id,
       source,
       hitch_dic_id,
       alarm_type,
       device_code,
       device_name,
       road_name,
       occur_time,
       is_disposed_final AS db_disposed_or_recovered,
       non_current_unresolved,
       alarm_info,
       COUNT(*) OVER() AS total_matching_count
FROM unified_alarms
ORDER BY is_disposed_final ASC, occur_time DESC NULLS LAST, alarm_id ASC
LIMIT {cap};
"""


def build_active_alarm_ids_overview_sql() -> str:
    """Count exact active RTU and deduplicated active single-lamp alarms for ``smartlight_overview``."""
    dedup_ctes = build_dedup_active_lamp_alarms_ctes_sql()
    return f"""
WITH {dedup_ctes},
disabled_rtus AS (
    SELECT r.rtu_id FROM sl.r_rtu r WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
)
SELECT 'rtu'::text AS src, ra.hitch_alarm_id AS alarm_id, COALESCE(r.rtu_code, '') AS rtu_code
FROM sl.r_hitch_alarm ra
LEFT JOIN sl.r_rtu r ON r.rtu_id = ra.rtu_id
WHERE ra.conduct_statue = 0
  AND ra.rtu_id NOT IN (SELECT rtu_id FROM disabled_rtus)
UNION ALL
SELECT 'lamp'::text AS src, m.alarm_id, m.resolved_rtu_code AS rtu_code
FROM merged_active_lamp_alarms m
WHERE COALESCE(m.resolved_rtu_id, '') NOT IN (SELECT rtu_id FROM disabled_rtus)
LIMIT 500;
"""


def build_resolve_lamps_sql(
    *,
    scope: str,
    street: str | None = None,
    cabinet_code: str | None = None,
    pole_codes: list[str] | None = None,
    lamp_effect: str | None = None,
    main_enabled: bool | None = None,
    aux_enabled: bool | None = None,
    limit: int = 500,
    offset: int = 0,
) -> str:
    """Resolve real Hezhou lamps for ``propose_operation`` and ``act_canvas_control`` with OFFSET pagination."""
    conds: list[str] = []
    if scope == "pole" and pole_codes:
        clean_p = [c.strip() for c in pole_codes if c.strip()]
        exact = ", ".join(sql_quote(c) for c in clean_p)
        if exact:
            conds.append(f"lp.lamp_post_code IN ({exact})")
    elif scope == "cabinet" and cabinet_code and cabinet_code.strip():
        code = sql_quote(cabinet_code.strip())
        conds.append(f"(r.rtu_code = {code} OR cc.control_cabinet_code = {code})")
    elif scope == "street" and street and street.strip():
        conds.append(f"s.street_name = {sql_quote(street.strip())}")

    if not conds:
        raise ValueError("A control target is required")
    if lamp_effect and lamp_effect.strip():
        conds.append(f"eff.lamp_effect_name = {sql_quote(lamp_effect.strip())}")
    elif main_enabled is not None and aux_enabled is not None and not (main_enabled and aux_enabled):
        if main_enabled and not aux_enabled:
            conds.append("COALESCE(eff.lamp_effect_name, '') LIKE '%主道%'")
        elif aux_enabled and not main_enabled:
            conds.append("COALESCE(eff.lamp_effect_name, '') LIKE '%辅道%'")

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else "WHERE FALSE"
    cap = max(1, min(int(limit), SQL_MAX_ROWS_CEILING))
    off = max(0, int(offset))
    offset_sql = f"OFFSET {off}" if off > 0 else ""

    return f"""
WITH {_lamp_readings()}
SELECT al.alone_lamp_id AS lamp_id,
       lp.lamp_post_id AS post_id,
       lp.lamp_post_code AS post_code,
       COALESCE(lp.lamp_post_number, 0) AS post_number,
       COALESCE(s.street_id, '') AS street_id,
       COALESCE(s.street_name, '') AS street_name,
       COALESCE(r.rtu_code, '') AS rtu_code,
       COALESCE(cc.control_cabinet_code, '') AS cabinet_code,
       COALESCE(al.lamp_effect_id, '') AS effect_id,
       COALESCE(eff.lamp_effect_name, '') AS effect_name,
       COALESCE(al.lamp_power, 0)::float8 AS rated_w,
       COALESCE(lc.is_online, 0) AS is_online,
       COALESCE(lc.restored, FALSE) AS restored,
       COALESCE(lc.is_switch_on, 0) AS is_switch_on,
       lc.dimming_value AS live_dimming,
       lc.active_power::float8 AS live_active_w,
       COALESCE(lc.dimming_value, al.dimming_value, 100) AS dimming_value,
       CASE WHEN COALESCE(ctrl.power_curb, '0') = '1' THEN 1 ELSE 0 END AS power_curb
FROM sl.l_lamppost lp
LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
LEFT JOIN sl.r_control_cabinet cc ON cc.control_cabinet_id = lp.transformer_id
LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = cc.control_cabinet_id
JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.l_alonelamp_control ctrl ON ctrl.alone_lamp_control_id = al.alone_lamp_control_id
LEFT JOIN lamp_readings lc ON lc.alone_lamp_id = al.alone_lamp_id
{where_sql}
ORDER BY lp.lamp_post_number NULLS LAST, lp.lamp_post_code, al.alone_lamp_number NULLS LAST, al.alone_lamp_id
LIMIT {cap} {offset_sql};
"""


def build_resolve_rtu_relays_sql(*, query: str) -> str:
    code = sql_quote(query.strip())
    cab_where = f"r.rtu_code = {code} OR c.control_cabinet_code = {code}"
    return f"""
SELECT r.rtu_id,
       r.rtu_code,
       r.rtu_name,
       c.control_cabinet_id,
       c.control_cabinet_code,
       c.control_cabinet_name,
       CASE
           WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
           WHEN p.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online'
           ELSE 'offline'
       END AS online_state,
       p.on_relay_ids,
       p.off_relay_ids,
       p.relay_ids,
       p.relay_isps,
       (p.cop_date >= NOW() - INTERVAL '2 hours') IS TRUE AS relay_patrol_fresh,
       rl.rturelay_id,
       rl.rturelay_number,
       COALESCE(rl.rturelay_name, '支路' || COALESCE(rl.rturelay_number::text, '')) AS rturelay_name,
       COALESCE(rl.is_enabled, 1) AS is_enabled,
       rl.external_power_flag AS external_power_flag
FROM sl.r_rtu r
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
LEFT JOIN sl.r_rturelay rl ON rl.rtu_id = r.rtu_id
WHERE {cab_where}
ORDER BY r.rtu_code, rl.rturelay_number
LIMIT 50;
"""

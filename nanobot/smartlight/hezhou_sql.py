"""Verified read-only Hezhou PostgreSQL HTTP query client and SQL builders.

All SQL statements strictly adhere to ``hezhou_verified_queries.md``:
- Explicit ``sl.<table_name>`` qualification on every relation.
- ``X-Login-Id: hezhou`` header mandatory for PostgreSQL Row-Level Security.
- Explicit UTF-8 JSON ``Content-Length`` bytes body (``http_sql_server.py``
  rejects chunked or empty-length bodies with HTTP 400).
- ``1 <= max_rows <= 500`` hard ceiling enforced on every call.
- Strict SQL literal escaping (``'`` -> ``''``) since ``/v1/query`` takes raw SQL.
- All 10 Hezhou schema rules enforced (``lp.transformer_id = cc.control_cabinet_id``,
  ``r_energy_report`` ``MAX(all_electric_energy)`` dedup & string date compare,
  ``open_rate`` ``calc_mode = 2`` & ``* 100.0``, ``l_coplog.is_switch_on = 100``,
  ``l_onoff_time.strat_time_type``, ``r_hitch_alarm.conduct_statue``).
"""

from __future__ import annotations

import json
from typing import Any, cast

import httpx

from nanobot.smartlight.errors import SmartLightConfigError, SmartLightUnavailableError

SQL_MAX_ROWS_CEILING = 500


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
            raise SmartLightConfigError("Hezhou SQL 模式缺少 sqlQueryUrl 配置。")
        if not login:
            raise SmartLightConfigError("Hezhou SQL 模式缺少 sqlLoginId（X-Login-Id 租户标识）。")
        self._query_url = url
        self._login_id = login
        self._api_token = api_token.strip()
        self._timeout = timeout_seconds
        self._transport = transport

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
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout),
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._query_url,
                    content=body_bytes,
                    headers=self._headers(len(body_bytes)),
                )
        except httpx.TimeoutException as exc:
            raise SmartLightUnavailableError("照明实时数据库查询超时，请稍后重试。") from exc
        except httpx.HTTPError as exc:
            raise SmartLightUnavailableError("照明实时数据库连接失败，请检查数据网关服务状态。") from exc

        if response.status_code == 401:
            raise SmartLightUnavailableError("照明数据库访问鉴权未通过，请核查网关凭证配置。")
        if response.status_code >= 500:
            raise SmartLightUnavailableError("照明数据库查询执行异常，请稍后重试。")
        if response.status_code >= 400:
            raise SmartLightUnavailableError(f"照明数据库拒绝了查询请求（HTTP {response.status_code}）。")

        try:
            parsed = response.json()
        except ValueError as exc:
            raise SmartLightUnavailableError("照明数据库返回了非 JSON 响应。") from exc

        if not isinstance(parsed, dict):
            raise SmartLightUnavailableError("照明数据库查询未成功返回结果。")
        parsed_dict = cast(dict[str, Any], parsed)
        if not parsed_dict.get("ok"):
            raise SmartLightUnavailableError("照明数据库查询未成功返回结果。")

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
# Tab 1: AI Briefing Cockpit (Q1.1 & Q1.2)
# ======================================================================

Q1_1_COCKPIT_SUMMARY = """
WITH sun AS (
    SELECT COALESCE(
               (SELECT sunrise_set_date::text FROM sl.b_sunrise_set WHERE sunrise_set_date = CURRENT_DATE LIMIT 1),
               CURRENT_DATE::text
           ) AS sun_date,
           COALESCE(
               (SELECT sunrise_time FROM sl.b_sunrise_set WHERE sunrise_set_date = CURRENT_DATE LIMIT 1),
               '07:15'
           ) AS sunrise_time,
           COALESCE(
               (SELECT sunset_time FROM sl.b_sunrise_set WHERE sunrise_set_date = CURRENT_DATE LIMIT 1),
               '17:53'
           ) AS sunset_time,
           COALESCE(
               (SELECT (CURRENT_TIME BETWEEN sunrise_time::time AND sunset_time::time)
                FROM sl.b_sunrise_set WHERE sunrise_set_date = CURRENT_DATE LIMIT 1),
               (CURRENT_TIME BETWEEN '07:15'::time AND '17:53'::time)
           ) AS is_daytime_cut
),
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
           ) AS rtu_offline
    FROM sl.r_rtu r
    LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
),
lamp_agg AS (
    SELECT (SELECT COUNT(*) FROM sl.b_street) AS street_total,
           (SELECT COUNT(*) FROM sl.l_lamppost) AS pole_total,
           (SELECT COUNT(*) FROM sl.l_alonelamp_control) AS controller_total,
           COUNT(*) AS lamp_total,
           ROUND(SUM(COALESCE(al.lamp_power, 0)) / 1000.0, 2)::float8 AS total_rated_kw,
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
           COUNT(*) FILTER (WHERE is_enable = 1) AS active_plans
    FROM sl.l_onoff_plan
),
alarms AS (
    SELECT (SELECT COUNT(*) FROM sl.r_hitch_alarm) AS raw_rtu_alarms,
           (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 1) AS active_rtu_alarms,
           (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 0) AS recovered_rtu_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm_report WHERE is_conduct = 0) AS raw_lamp_report_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm_report WHERE is_conduct = 0 AND hitch_dic_id IN ('htch028', 'htch045')) AS lamp_offline_noise,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm_report WHERE is_conduct = 0 AND hitch_dic_id NOT IN ('htch028', 'htch045')) AS actionable_lamp_report_alarms,
           (SELECT COUNT(*) FROM sl.l_hitch_alarm WHERE alarm_state = 0) AS self_recovered_lamp_alarms,
           (SELECT COUNT(DISTINCT rtu_id) FROM sl.r_hitch_alarm WHERE conduct_statue = 1) AS fault_rtu_clusters
),
yesterday_energy AS (
    SELECT COALESCE(ROUND(SUM(d.daily_kwh), 2)::float8, 0.0) AS yesterday_total_kwh,
           COALESCE(MAX(d.dt_str), '') AS latest_energy_date
    FROM (
        SELECT e.rtu_id,
               e.read_date_time AS dt_str,
               MAX(COALESCE(e.all_electric_energy, 0)) AS daily_kwh
        FROM sl.r_energy_report e
        WHERE e.report_type = 'D'
          AND LENGTH(e.read_date_time) = 10
          AND e.read_date_time = (
              SELECT TO_CHAR(TO_DATE(MAX(read_date_time), 'YYYY-MM-DD') - 1, 'YYYY-MM-DD')
              FROM sl.r_energy_report
              WHERE report_type = 'D' AND LENGTH(read_date_time) = 10
          )
        GROUP BY e.rtu_id, e.read_date_time
    ) d
)
SELECT * FROM sun, rtu_agg, lamp_agg, latest_open, latest_online, plans, alarms, yesterday_energy;
"""

Q1_2_STREET_RATES = """
WITH max_dt AS (
    SELECT MAX(report_date) AS dt
    FROM sl.open_rate
    WHERE report_type = 'street' AND date_type = 'D' AND calc_mode = 2
)
SELECT s.street_id,
       s.street_name,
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
FROM sl.open_rate o
JOIN max_dt m ON o.report_date = m.dt
JOIN sl.b_street s ON s.street_id = o.report_key_id
LEFT JOIN sl.l_lamp_online_rate l
       ON l.report_key_id = o.report_key_id
      AND l.report_date = o.report_date
      AND l.report_type = 'street'
      AND l.date_type = 'D'
WHERE o.report_type = 'street'
  AND o.date_type = 'D'
  AND o.calc_mode = 2
  AND o.lamp_count > 0
ORDER BY o.abnormal_close_count DESC, o.open_rate ASC
LIMIT 100;
"""

Q_STREETS_CATALOG = """
WITH max_dt AS (
    SELECT MAX(report_date) AS dt
    FROM sl.open_rate
    WHERE report_type = 'street' AND date_type = 'D' AND calc_mode = 2
),
st_assets AS (
    SELECT lp.street_id,
           COUNT(DISTINCT lp.lamp_post_id) AS pole_count,
           COUNT(al.alone_lamp_id) AS lamp_count
    FROM sl.l_lamppost lp
    LEFT JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
    GROUP BY lp.street_id
)
SELECT s.street_id,
       s.street_name,
       COALESCE(sa.pole_count, 0) AS pole_count,
       COALESCE(sa.lamp_count, 0) AS lamp_count,
       ROUND(COALESCE(o.open_rate, 0) * 100.0, 2)::float8 AS open_rate_pct,
       COALESCE(o.abnormal_close_count, 0) AS abnormal_close_count
FROM sl.b_street s
LEFT JOIN st_assets sa ON sa.street_id = s.street_id
LEFT JOIN sl.open_rate o
       ON o.report_key_id = s.street_id
      AND o.report_date = (SELECT dt FROM max_dt)
      AND o.report_type = 'street'
      AND o.date_type = 'D'
      AND o.calc_mode = 2
WHERE COALESCE(sa.pole_count, 0) > 0
ORDER BY COALESCE(sa.pole_count, 0) DESC, s.street_name
LIMIT 150;
"""


# ======================================================================
# Tab 2: 9-Layer Topology & GIS Spatial Map (Q2.1, Q2.2, Q2.3)
# ======================================================================

Q2_1_ALL_CABINETS = """
WITH rtu_al AS (
    SELECT a.rtu_id,
           COUNT(*) FILTER (WHERE a.conduct_statue = 1) AS active_rtu_alarms,
           STRING_AGG(DISTINCT d.hitch_name, '、') FILTER (WHERE a.conduct_statue = 1) AS rtu_alarm_names
    FROM sl.r_hitch_alarm a
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    GROUP BY a.rtu_id
),
lamp_al AS (
    SELECT rtu_id,
           COUNT(*) FILTER (WHERE COALESCE(is_conduct, 0) = 0) AS lamp_report_alarms,
           COUNT(*) FILTER (WHERE COALESCE(is_conduct, 0) = 0 AND hitch_dic_id NOT IN ('htch028', 'htch045')) AS lamp_fault_alarms
    FROM sl.l_hitch_alarm_report
    WHERE rtu_id IS NOT NULL
    GROUP BY rtu_id
),
disabled_relay_poles AS (
    SELECT DISTINCT al.lamp_post_id
    FROM sl.r_rturelay rl
    JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id
    JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
    JOIN sl.l_alonelamp al ON al.rtu_road_id = rd.rturoad_id
    WHERE COALESCE(rl.is_enabled, 1) = 0
),
report_alarm_poles AS (
    SELECT DISTINCT lr.lamp_post_code
    FROM sl.l_hitch_alarm_report lr
    WHERE COALESCE(lr.is_conduct, 0) = 0
      AND lr.lamp_post_code IS NOT NULL
),
lamp_per_pole AS (
    SELECT lamp_post_id, COUNT(*) AS lamp_cnt
    FROM sl.l_alonelamp
    GROUP BY lamp_post_id
),
cab_poles AS (
    SELECT lp.transformer_id AS control_cabinet_id,
           COUNT(*) AS pole_count,
           COUNT(*) FILTER (
               WHERE rap.lamp_post_code IS NOT NULL OR drp.lamp_post_id IS NOT NULL
           ) AS downstream_fault_poles,
           COALESCE(SUM(lpp.lamp_cnt), 0)::bigint AS lamp_count
    FROM sl.l_lamppost lp
    LEFT JOIN lamp_per_pole lpp ON lpp.lamp_post_id = lp.lamp_post_id
    LEFT JOIN report_alarm_poles rap ON rap.lamp_post_code = lp.lamp_post_code
    LEFT JOIN disabled_relay_poles drp ON drp.lamp_post_id = lp.lamp_post_id
    GROUP BY lp.transformer_id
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
       COALESCE(c.gcjx_tude, r.gcjx_tude)::float8 AS gcj_lng,
       COALESCE(c.gcjy_tude, r.gcjy_tude)::float8 AS gcj_lat,
       COALESCE(c.wgs84x_tude, r.wgs84x_tude)::float8 AS wgs84_lng,
       COALESCE(c.wgs84y_tude, r.wgs84y_tude)::float8 AS wgs84_lat,
       COALESCE(c.x_tude, r.x_tude)::float8 AS bd09_lng,
       COALESCE(c.y_tude, r.y_tude)::float8 AS bd09_lat,
       (COALESCE(c.gcjx_tude, 0) NOT BETWEEN 110.5 AND 112.5
        OR COALESCE(c.gcjy_tude, 0) NOT BETWEEN 23.5 AND 25.5) AS coord_anomaly,
       CASE
           WHEN r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0 THEN 'disabled'
           WHEN p.cop_date >= NOW() - INTERVAL '2 hours' THEN 'online'
           ELSE 'offline'
       END AS online_state,
       COALESCE(p.rtu_scale_u1, 0)::float8 AS u_a,
       COALESCE(p.rtu_scale_u2, 0)::float8 AS u_b,
       COALESCE(p.rtu_scale_u3, 0)::float8 AS u_c,
       COALESCE(p.rtu_scale_isp1, 0)::float8 AS i_a,
       COALESCE(p.rtu_scale_isp2, 0)::float8 AS i_b,
       COALESCE(p.rtu_scale_isp3, 0)::float8 AS i_c,
       COALESCE(p.phase_current_sum, 0)::float8 AS total_current_a,
       p.on_relay_ids,
       p.off_relay_ids,
       p.cop_date::text AS last_patrol_time,
       COALESCE(cp.pole_count, 0) AS pole_count,
       COALESCE(cp.pole_count, 0) AS downstream_pole_count,
       COALESCE(cp.downstream_fault_poles, 0) AS downstream_fault_poles,
       COALESCE(cp.lamp_count, 0) AS lamp_count,
       COALESCE(ra.active_rtu_alarms, 0) AS active_rtu_alarms,
       COALESCE(ra.rtu_alarm_names, '') AS rtu_alarm_names,
       COALESCE(la.lamp_fault_alarms, 0) AS downstream_lamp_faults,
       COALESCE(la.lamp_report_alarms, 0) AS downstream_lamp_alarms_raw,
       COALESCE(rg.relay_total, 0) AS relay_total,
       COALESCE(rg.relay_enabled_cnt, 0) AS relay_enabled_cnt,
       COALESCE(rg.ext_power_cnt, 0) AS ext_power_cnt
FROM sl.r_control_cabinet c
JOIN sl.r_rtu r ON r.control_cabinet_id = c.control_cabinet_id
LEFT JOIN sl.b_street s ON s.street_id = c.street_id
LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
LEFT JOIN rtu_al ra ON ra.rtu_id = r.rtu_id
LEFT JOIN lamp_al la ON la.rtu_id = r.rtu_id
LEFT JOIN cab_poles cp ON cp.control_cabinet_id = c.control_cabinet_id
LEFT JOIN rel_agg rg ON rg.rtu_id = r.rtu_id
ORDER BY r.rtu_code;
"""


def build_q2_2_poles_sql(
    *,
    road: str | None = None,
    cabinet_code: str | None = None,
    pole_code: str | None = None,
    search: str | None = None,
    limit: int = 500,
) -> str:
    """Build Q2.2 poles GIS + dual-arm JSON_AGG query (capped <= 500 poles)."""
    clauses: list[str] = []
    if cabinet_code and cabinet_code.strip():
        cab = cabinet_code.strip()
        q_cab = sql_quote(cab)
        pat_cab = sql_ilike_contains(cab)
        clauses.append(
            f"(r.rtu_code = {q_cab} OR cc.control_cabinet_code = {q_cab} "
            f"OR cc.control_cabinet_id = {q_cab} OR cc.control_cabinet_name ILIKE {pat_cab})"
        )
    if road and road.strip():
        rd = road.strip()
        q_rd = sql_quote(rd)
        pat_rd = sql_ilike_contains(rd)
        clauses.append(f"(s.street_name = {q_rd} OR s.street_name ILIKE {pat_rd})")
    if pole_code and pole_code.strip():
        pat_pole = sql_ilike_contains(pole_code.strip())
        clauses.append(f"lp.lamp_post_code ILIKE {pat_pole}")
    if search and search.strip():
        pat_s = sql_ilike_contains(search.strip())
        clauses.append(
            f"(s.street_name ILIKE {pat_s} OR lp.lamp_post_code ILIKE {pat_s} "
            f"OR r.rtu_code ILIKE {pat_s} OR cc.control_cabinet_code ILIKE {pat_s} "
            f"OR cc.control_cabinet_name ILIKE {pat_s})"
        )

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cap = max(1, min(int(limit), SQL_MAX_ROWS_CEILING))
    return f"""
WITH target_poles AS (
    SELECT lp.lamp_post_id,
           lp.lamp_post_code,
           lp.lamp_post_number,
           lp.street_id,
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
    ORDER BY lp.lamp_post_number NULLS LAST, lp.lamp_post_code
    LIMIT {cap}
),
pole_alarms AS (
    SELECT la.lamp_post_id,
           COUNT(*) FILTER (WHERE la.alarm_state = 1) AS active_alarm_count,
           STRING_AGG(DISTINCT d.hitch_name, '、') FILTER (WHERE la.alarm_state = 1) AS active_alarm_names
    FROM sl.l_hitch_alarm la
    JOIN target_poles tp ON tp.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
    GROUP BY la.lamp_post_id
)
SELECT tp.*,
       COUNT(al.alone_lamp_id) AS arm_count,
       COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_online, 0) = 1) AS live_online_arms,
       COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_switch_on, 0) > 0) AS last_lit_arms,
       COALESCE(SUM(al.lamp_power), 0)::float8 AS total_rated_w,
       ROUND(MAX(COALESCE(NULLIF(lc.voltage, 0), le.voltage, 0)), 1)::float8 AS last_energized_v,
       ROUND(SUM(COALESCE(NULLIF(lc.lamp_isp, 0), le.lamp_isp, 0)), 2)::float8 AS last_energized_i,
       ROUND(SUM(COALESCE(lc.active_power, 0)), 1)::float8 AS last_energized_w,
       MAX(COALESCE(lc.cop_date, le.cop_date))::text AS last_telemetry_time,
       COALESCE(pa.active_alarm_count, 0) AS active_alarm_count,
       COALESCE(pa.active_alarm_names, '') AS active_alarm_names,
       COALESCE(
           JSON_AGG(
               JSON_BUILD_OBJECT(
                   'alone_lamp_id', al.alone_lamp_id,
                   'arm_no', al.alone_lamp_number,
                   'channel_code', al.alone_lamp_code,
                   'lamp_effect_id', al.lamp_effect_id,
                   'lamp_effect_name', COALESCE(eff.lamp_effect_name, '未分类'),
                   'rated_w', COALESCE(al.lamp_power, 0)::float8,
                   'rtu_road_id', al.rtu_road_id,
                   'is_online', COALESCE(lc.is_online, 0),
                   'is_switch_on', COALESCE(lc.is_switch_on, 0),
                   'dimming_value', COALESCE(lc.dimming_value, al.dimming_value, 0),
                   'voltage_v', COALESCE(NULLIF(lc.voltage, 0), le.voltage, 0)::float8,
                   'current_a', COALESCE(NULLIF(lc.lamp_isp, 0), le.lamp_isp, 0)::float8,
                   'active_power_w', COALESCE(lc.active_power, 0)::float8,
                   'cop_date', COALESCE(lc.cop_date, le.cop_date)::text,
                   'controller_no', ctrl.product_number,
                   'protocol', ctrl.networking_way,
                   'power_curb', COALESCE(ctrl.power_curb, '0')
               ) ORDER BY al.alone_lamp_number NULLS LAST, al.alone_lamp_code
           ) FILTER (WHERE al.alone_lamp_id IS NOT NULL),
           '[]'::json
       ) AS arms
FROM target_poles tp
LEFT JOIN sl.l_alonelamp al ON al.lamp_post_id = tp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.l_alonelamp_control ctrl ON ctrl.alone_lamp_control_id = al.alone_lamp_control_id
LEFT JOIN sl.l_coplog lc ON lc.alone_lamp_id = al.alone_lamp_id
LEFT JOIN sl.l_alonelamp_last_elecparam le ON le.alone_lamp_id = al.alone_lamp_id
LEFT JOIN pole_alarms pa ON pa.lamp_post_id = tp.lamp_post_id
GROUP BY tp.lamp_post_id, tp.lamp_post_code, tp.lamp_post_number, tp.street_id, tp.street_name,
         tp.control_cabinet_id, tp.control_cabinet_code, tp.control_cabinet_name, tp.rtu_id, tp.rtu_code,
         tp.gcj_lng, tp.gcj_lat, tp.wgs84_lng, tp.wgs84_lat, tp.bd09_lng, tp.bd09_lat,
         pa.active_alarm_count, pa.active_alarm_names
ORDER BY tp.lamp_post_number NULLS LAST, tp.lamp_post_code;
"""


def build_q2_3_causal_topology_sql(
    *,
    cabinet_codes: list[str] | None = None,
    road: str | None = None,
) -> str:
    """Build Q2.3 9-layer causal topology & branch/loop outage diagnosis query."""
    conds: list[str] = []
    if cabinet_codes:
        clean_codes = [sql_quote(c.strip()) for c in cabinet_codes if c.strip()]
        if clean_codes:
            joined = ", ".join(clean_codes)
            conds.append(
                f"(r.rtu_code IN ({joined}) OR c.control_cabinet_code IN ({joined}) OR c.control_cabinet_id IN ({joined}))"
            )
    if road and road.strip():
        rd = road.strip()
        q_rd = sql_quote(rd)
        pat_rd = sql_ilike_contains(rd)
        conds.append(
            f"(s.street_name = {q_rd} OR s.street_name ILIKE {pat_rd} OR EXISTS ("
            f"SELECT 1 FROM sl.l_lamppost lp2 JOIN sl.b_street s2 ON s2.street_id = lp2.street_id "
            f"WHERE lp2.transformer_id = c.control_cabinet_id AND (s2.street_name = {q_rd} OR s2.street_name ILIKE {pat_rd})))"
        )
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else "LIMIT 10"
    limit_tail = "LIMIT 40" if conds else ""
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
rtu_alarms AS (
    SELECT a.rtu_id,
           STRING_AGG(DISTINCT d.hitch_name, '、') FILTER (WHERE a.conduct_statue = 1) AS active_rtu_alarms,
           COUNT(*) FILTER (WHERE a.conduct_statue = 1) AS rtu_alarm_cnt
    FROM sl.r_hitch_alarm a
    JOIN target_cabs tc ON tc.rtu_id = a.rtu_id
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    GROUP BY a.rtu_id
),
loop_lamps AS (
    SELECT al.rtu_road_id,
           COUNT(DISTINCT al.lamp_post_id) AS downstream_poles,
           COUNT(DISTINCT al.alone_lamp_control_id) AS downstream_controllers,
           COUNT(al.alone_lamp_id) AS downstream_lamps,
           COALESCE(SUM(al.lamp_power), 0)::float8 AS loop_rated_w,
           COUNT(al.alone_lamp_id) FILTER (WHERE lc.alone_lamp_id IS NOT NULL AND COALESCE(lc.is_switch_on, 0) = 0) AS unlit_lamps,
           COUNT(DISTINCT la.alone_lamp_id) FILTER (WHERE la.alarm_state = 1) AS alarm_lamps,
           COUNT(DISTINCT la.alone_lamp_id) FILTER (WHERE la.alarm_state = 1 AND la.hitch_dic_id IN ('htch003', 'htch007', 'htch042')) AS power_or_dark_alarm_lamps,
           COUNT(DISTINCT la.alone_lamp_id) FILTER (WHERE la.alarm_state = 1 AND la.hitch_dic_id IN ('htch019', 'htch050', 'htch049')) AS hw_fault_lamps
    FROM sl.l_alonelamp al
    JOIN sl.r_rturoad rd ON rd.rturoad_id = al.rtu_road_id
    JOIN sl.r_road_switch rs ON rs.road_switch_id = rd.road_switch_id
    JOIN target_cabs tc ON tc.control_cabinet_id = rs.control_cabinet_id
    LEFT JOIN sl.l_coplog lc ON lc.alone_lamp_id = al.alone_lamp_id
    LEFT JOIN sl.l_hitch_alarm la ON la.alone_lamp_id = al.alone_lamp_id AND la.alarm_state = 1
    GROUP BY al.rtu_road_id
)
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
       COALESCE(ll.downstream_lamps, 0) AS downstream_lamps,
       COALESCE(ll.loop_rated_w, 0) AS loop_rated_w,
       COALESCE(ll.unlit_lamps, 0) AS unlit_lamps,
       COALESCE(ll.alarm_lamps, 0) AS alarm_lamps,
       COALESCE(ll.power_or_dark_alarm_lamps, 0) AS power_or_dark_alarm_lamps,
       COALESCE(ll.hw_fault_lamps, 0) AS hw_fault_lamps,
       CASE
           WHEN tc.rtu_state = 'disabled' THEN 'RTU_DISABLED'
           WHEN tc.rtu_state = 'offline' THEN 'RTU_OFFLINE'
           WHEN COALESCE(rl.is_enabled, 1) = 0 AND COALESCE(ll.downstream_lamps, 0) > 0 THEN 'RELAY_DISABLED_UNLIT'
           WHEN COALESCE(ll.downstream_lamps, 0) >= 4
                AND (COALESCE(ll.unlit_lamps, 0)::numeric / GREATEST(ll.downstream_lamps, 1) >= 0.5
                     OR COALESCE(ll.power_or_dark_alarm_lamps, 0) >= 5)
                AND COALESCE(ra.rtu_alarm_cnt, 0) > 0 THEN 'BRANCH_OR_LOOP_OUTAGE'
           WHEN COALESCE(ll.downstream_lamps, 0) >= 4
                AND COALESCE(ll.unlit_lamps, 0)::numeric / GREATEST(ll.downstream_lamps, 1) >= 0.6 THEN 'SUSPECTED_LOOP_OUTAGE'
           WHEN COALESCE(ll.alarm_lamps, 0) > 0 OR COALESCE(ll.unlit_lamps, 0) > 0 THEN 'ISOLATED_LAMP_FAULTS'
           ELSE 'NORMAL'
       END AS diagnosis_verdict
FROM target_cabs tc
LEFT JOIN rtu_alarms ra ON ra.rtu_id = tc.rtu_id
LEFT JOIN sl.r_rturelay rl ON rl.rtu_id = tc.rtu_id
LEFT JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id AND rs.control_cabinet_id = tc.control_cabinet_id
LEFT JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
LEFT JOIN sl.r_coplog rc ON rc.rtu_id = tc.rtu_id AND rc.rtu_road_id = rd.rturoad_id
LEFT JOIN loop_lamps ll ON ll.rtu_road_id = rd.rturoad_id
ORDER BY tc.rtu_code, rl.rturelay_number, rd.rturoad_number
LIMIT 300;
"""


# ======================================================================
# Tab 3: Safe Control & Night Strategy Simulator (Q3.1, Q3.2, Q3.3)
# ======================================================================


def build_q3_1_target_effects_sql(*, target_type: str, target: str) -> str:
    t = target.strip()
    if target_type == "pole":
        q_t = sql_quote(t)
        pat_t = sql_ilike_contains(t)
        where_clause = f"WHERE (lp.lamp_post_code = {q_t} OR lp.lamp_post_code ILIKE {pat_t})"
    else:
        q_t = sql_quote(t)
        pat_t = sql_ilike_contains(t)
        where_clause = f"WHERE (s.street_name = {q_t} OR s.street_name ILIKE {pat_t})"
    return f"""
SELECT s.street_id,
       s.street_name,
       al.lamp_effect_id,
       COALESCE(eff.lamp_effect_name, '未分类') AS lamp_effect_name,
       COUNT(DISTINCT lp.lamp_post_id) AS pole_count,
       COUNT(DISTINCT al.alone_lamp_control_id) AS controller_count,
       COUNT(al.alone_lamp_id) AS lamp_count,
       COALESCE(SUM(al.lamp_power), 0)::float8 AS total_rated_w,
       ROUND(COALESCE(SUM(al.lamp_power), 0) / 1000.0, 2)::float8 AS total_rated_kw,
       ROUND(AVG(al.lamp_power), 1)::float8 AS avg_lamp_w,
       COUNT(al.alone_lamp_id) FILTER (WHERE COALESCE(lc.is_switch_on, 0) > 0) AS last_lit_lamps,
       ROUND(COALESCE(SUM(lc.active_power), 0) / 1000.0, 2)::float8 AS last_measured_kw
FROM sl.l_lamppost lp
JOIN sl.b_street s ON s.street_id = lp.street_id
JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.l_coplog lc ON lc.alone_lamp_id = al.alone_lamp_id
{where_clause}
GROUP BY s.street_id, s.street_name, al.lamp_effect_id, eff.lamp_effect_name
ORDER BY lamp_count DESC;
"""


def build_q3_2_relays_blast_sql(*, street_name: str) -> str:
    q_street = sql_quote(street_name.strip())
    return f"""
SELECT r.rtu_id,
       r.rtu_code,
       r.rtu_name,
       c.control_cabinet_id,
       c.control_cabinet_code,
       c.control_cabinet_name,
       rl.rturelay_id,
       rl.rturelay_number,
       COALESCE(rl.rturelay_name, '支路' || COALESCE(rl.rturelay_number::text, '')) AS rturelay_name,
       COALESCE(rl.is_enabled, 1) AS is_enabled,
       COALESCE(rl.external_power_flag, 0) AS external_power_flag,
       COUNT(DISTINCT lp.lamp_post_id) FILTER (WHERE s.street_name = {q_street}) AS target_street_poles,
       COUNT(al.alone_lamp_id) FILTER (WHERE s.street_name = {q_street}) AS target_street_lamps,
       COUNT(DISTINCT lp.lamp_post_id) FILTER (WHERE s.street_name <> {q_street}) AS cross_street_poles,
       STRING_AGG(DISTINCT CASE WHEN s.street_name <> {q_street} THEN s.street_name END, '、') AS cross_street_names,
       COALESCE(SUM(al.lamp_power) FILTER (WHERE s.street_name = {q_street}), 0)::float8 AS target_rated_w
FROM sl.r_rturelay rl
JOIN sl.r_rtu r ON r.rtu_id = rl.rtu_id
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.r_road_switch rs ON rs.rturelay_id = rl.rturelay_id
LEFT JOIN sl.r_rturoad rd ON rd.road_switch_id = rs.road_switch_id
LEFT JOIN sl.l_alonelamp al ON al.rtu_road_id = rd.rturoad_id
LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = al.lamp_post_id
LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
WHERE EXISTS (
    SELECT 1
    FROM sl.l_lamppost lp2
    JOIN sl.b_street s2 ON s2.street_id = lp2.street_id
    WHERE lp2.transformer_id = c.control_cabinet_id
      AND s2.street_name = {q_street}
)
GROUP BY r.rtu_id, r.rtu_code, r.rtu_name, c.control_cabinet_id, c.control_cabinet_code, c.control_cabinet_name,
         rl.rturelay_id, rl.rturelay_number, rl.rturelay_name, rl.is_enabled, rl.external_power_flag
ORDER BY r.rtu_code, rl.rturelay_number
LIMIT 200;
"""


def build_q3_3_street_plans_sql(*, street_name: str | None = None) -> str:
    if street_name and street_name.strip():
        q_st = sql_quote(street_name.strip())
        pat_st = sql_ilike_contains(street_name.strip())
        street_cte = f"""
WITH target_street AS (
    SELECT street_id, street_name
    FROM sl.b_street
    WHERE street_name = {q_st} OR street_name ILIKE {pat_st}
    LIMIT 5
)
"""
        join_filter = "FROM target_street ts JOIN sl.control_unit_filter f ON ts.street_id = ANY(string_to_array(f.street_filter, ','))"
        sel_street = "ts.street_name"
    else:
        street_cte = ""
        join_filter = "FROM sl.control_unit_filter f"
        sel_street = "''::text AS street_name"

    return f"""
{street_cte}
SELECT {sel_street},
       p.onoff_plan_id,
       p.onoff_plan_name,
       p.is_enable,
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
       COALESCE(u.change_light, 0) AS dimming_pct,
       CASE
           WHEN u.on_off_model IN (1, 3) AND COALESCE(u.change_light, 0) = 0 THEN '关灯'
           WHEN u.on_off_model = 1 THEN '关灯/节能关断'
           WHEN u.power_model = 0 OR COALESCE(u.change_light, 100) = 100 THEN '全亮 100%'
           ELSE '调光 ' || COALESCE(u.change_light, 0)::text || '%'
       END AS action_label,
       f.lamp_effect_filter,
       (
           SELECT STRING_AGG(e.lamp_effect_name, '、' ORDER BY e.lamp_effect_name)
           FROM sl.b_alonelamp_effect e
           WHERE e.lamp_effect_id = ANY(string_to_array(f.lamp_effect_filter, ','))
       ) AS target_effects
{join_filter}
JOIN sl.l_control_unit u ON u.filter_id = f.filter_id
JOIN sl.l_onoff_time t ON t.onoff_time_id = u.onoff_time_id
JOIN sl.l_onoff_plan p ON p.onoff_plan_id = t.onoff_plan_id
WHERE COALESCE(p.is_enable, 1) = 1
ORDER BY p.onoff_plan_name, t.index, u.index NULLS LAST
LIMIT 200;
"""


# ======================================================================
# Tab 4: AI Alarm Noise-Reduction Funnel & Root-Cause Clusters (Q4.1–Q4.3)
# ======================================================================

Q4_1_ALARM_FUNNEL = """
WITH disabled_rtus AS (
    SELECT r.rtu_id, r.control_cabinet_id
    FROM sl.r_rtu r
    WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
),
rtu_active_cab AS (
    SELECT a.rtu_id,
           COUNT(*) AS rtu_alarm_cnt
    FROM sl.r_hitch_alarm a
    WHERE a.conduct_statue = 1
      AND a.rtu_id NOT IN (SELECT rtu_id FROM disabled_rtus)
    GROUP BY a.rtu_id
),
lamp_rep_enriched AS (
    SELECT lr.lamp_hitch_alarm_id,
           lr.hitch_dic_id,
           COALESCE(lr.rtu_id, r_by_pole.rtu_id) AS resolved_rtu_id,
           lr.occur_date,
           CASE
               WHEN COALESCE(lr.rtu_id, r_by_pole.rtu_id) IN (SELECT rtu_id FROM disabled_rtus)
                   THEN 'STAGE2_DISABLED_CABINET_NOISE'
               WHEN lr.hitch_dic_id IN ('htch028', 'htch045')
                    AND lr.occur_date >= NOW() - INTERVAL '72 hours'
                   THEN 'STAGE2_DAYTIME_CUT_TRANSIENT_OFFLINE'
               WHEN lr.hitch_dic_id IN ('htch028', 'htch045')
                   THEN 'STAGE2_CHRONIC_COMM_OFFLINE'
               ELSE 'STAGE3_CANDIDATE_FAULT'
           END AS stage2_bucket
    FROM sl.l_hitch_alarm_report lr
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
    LEFT JOIN sl.r_rtu r_by_pole ON r_by_pole.control_cabinet_id = lp.transformer_id
    WHERE lr.is_conduct = 0
),
cab_fault_counts AS (
    SELECT resolved_rtu_id,
           COUNT(*) FILTER (WHERE hitch_dic_id IN ('htch074', 'htch007', 'htch075')) AS cab_power_dark_cnt
    FROM lamp_rep_enriched
    WHERE stage2_bucket = 'STAGE3_CANDIDATE_FAULT' AND resolved_rtu_id IS NOT NULL
    GROUP BY resolved_rtu_id
),
stage3_classified AS (
    SELECT e.*,
           CASE
               WHEN e.stage2_bucket <> 'STAGE3_CANDIDATE_FAULT' THEN e.stage2_bucket
               WHEN e.resolved_rtu_id IN (SELECT rtu_id FROM rtu_active_cab)
                    OR COALESCE(cfc.cab_power_dark_cnt, 0) >= 5
                   THEN 'STAGE3_CABINET_COOCCURRENCE_LAMP'
               ELSE 'STAGE3_ISOLATED_LAMP_FAULT'
           END AS final_bucket
    FROM lamp_rep_enriched e
    LEFT JOIN cab_fault_counts cfc ON cfc.resolved_rtu_id = e.resolved_rtu_id
)
SELECT
    (SELECT COUNT(*) FROM sl.r_hitch_alarm) AS rtu_raw_total,
    (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 0) AS rtu_self_recovered,
    (SELECT COUNT(*) FROM sl.r_hitch_alarm WHERE conduct_statue = 1) AS rtu_active_alarms,
    (SELECT COUNT(*) FROM sl.l_hitch_alarm WHERE alarm_state = 0) AS lamp_live_self_recovered,
    COUNT(*) AS lamp_report_raw_total,
    (SELECT COUNT(*) FROM sl.r_hitch_alarm) + COUNT(*) + (SELECT COUNT(*) FROM sl.l_hitch_alarm WHERE alarm_state = 0) AS stage1_combined_raw_total,
    COUNT(*) FILTER (WHERE final_bucket = 'STAGE2_DISABLED_CABINET_NOISE') AS stage2_disabled_cabinet_noise,
    COUNT(*) FILTER (WHERE final_bucket = 'STAGE2_DAYTIME_CUT_TRANSIENT_OFFLINE') AS stage2_daytime_offline_filtered,
    COUNT(*) FILTER (WHERE final_bucket = 'STAGE2_CHRONIC_COMM_OFFLINE') AS stage2_chronic_offline_batch,
    COUNT(*) FILTER (WHERE final_bucket = 'STAGE3_CABINET_COOCCURRENCE_LAMP') AS stage3_lamps_absorbed_into_cabinet_clusters,
    (
        SELECT COUNT(DISTINCT u.rtu_id)
        FROM (
            SELECT rtu_id FROM rtu_active_cab
            UNION
            SELECT resolved_rtu_id AS rtu_id FROM stage3_classified
            WHERE final_bucket = 'STAGE3_CABINET_COOCCURRENCE_LAMP' AND resolved_rtu_id IS NOT NULL
        ) u
    ) AS stage3_cabinet_root_cause_clusters,
    COUNT(*) FILTER (WHERE final_bucket = 'STAGE3_ISOLATED_LAMP_FAULT') AS stage3_isolated_single_lamp_faults
FROM stage3_classified;
"""

Q4_2_CABINET_CLUSTERS = """
WITH disabled_rtus AS (
    SELECT r.rtu_id FROM sl.r_rtu r WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
),
rtu_al AS (
    SELECT a.rtu_id,
           COUNT(*) AS rtu_alarm_cnt,
           MAX(a.alarmlevel) AS max_level,
           MIN(a.occur_date) AS first_rtu_occur,
           MAX(a.last_date) AS last_rtu_seen,
           STRING_AGG(DISTINCT d.hitch_name, '、') AS rtu_alarm_types
    FROM sl.r_hitch_alarm a
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = a.hitch_dic_id
    WHERE a.conduct_statue = 1 AND a.rtu_id NOT IN (SELECT rtu_id FROM disabled_rtus)
    GROUP BY a.rtu_id
),
lamp_faults AS (
    SELECT COALESCE(lr.rtu_id, r_by_pole.rtu_id) AS rtu_id,
           COALESCE(lr.street_name, s.street_name, '') AS street_name,
           lr.lamp_post_code,
           lr.hitch_dic_id,
           COALESCE(d.hitch_name, lr.hitch_name) AS hitch_name,
           lr.occur_date,
           lr.last_date
    FROM sl.l_hitch_alarm_report lr
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = lr.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
    LEFT JOIN sl.r_rtu r_by_pole ON r_by_pole.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lr.street_id, lp.street_id)
    WHERE lr.is_conduct = 0
      AND lr.hitch_dic_id NOT IN ('htch028', 'htch045')
      AND COALESCE(lr.rtu_id, r_by_pole.rtu_id, '') NOT IN (SELECT rtu_id FROM disabled_rtus)
),
lamp_by_rtu AS (
    SELECT rtu_id,
           COUNT(*) AS downstream_fault_cnt,
           COUNT(*) FILTER (WHERE hitch_dic_id IN ('htch074', 'htch007', 'htch075')) AS power_dark_cnt,
           COUNT(DISTINCT lamp_post_code) AS affected_poles,
           STRING_AGG(DISTINCT hitch_name, '、') AS lamp_fault_types,
           MIN(occur_date) AS first_lamp_occur,
           MAX(last_date) AS last_lamp_seen,
           (ARRAY_AGG(lamp_post_code ORDER BY lamp_post_code))[1:5] AS sample_poles
    FROM lamp_faults
    WHERE rtu_id IS NOT NULL
    GROUP BY rtu_id
)
SELECT c.control_cabinet_id,
       c.control_cabinet_code,
       c.control_cabinet_name,
       r.rtu_id,
       r.rtu_code,
       r.rtu_name,
       COALESCE(s.street_name, '') AS street_name,
       CASE
           WHEN p.cop_date IS NULL OR p.cop_date < NOW() - INTERVAL '2 hours' THEN 'CRITICAL_RTU_OFFLINE'
           WHEN ra.rtu_alarm_types LIKE '%漏电%' THEN 'CRITICAL_LEAKAGE'
           WHEN ra.rtu_alarm_types LIKE '%回路断路%' AND COALESCE(lbr.downstream_fault_cnt, 0) > 0 THEN 'HIGH_LOOP_OPEN_OUTAGE'
           WHEN COALESCE(ra.rtu_alarm_cnt, 0) > 0 AND COALESCE(lbr.downstream_fault_cnt, 0) > 0 THEN 'HIGH_CABINET_CORRELATED'
           WHEN COALESCE(lbr.power_dark_cnt, 0) >= 5 THEN 'MEDIUM_SUSPECTED_BRANCH_POWER_LOSS'
           ELSE 'MEDIUM_RTU_ELECTRICAL_ALARM'
       END AS cluster_severity,
       COALESCE(ra.rtu_alarm_cnt, 0) AS rtu_alarm_count,
       COALESCE(ra.rtu_alarm_types, '') AS rtu_alarm_types,
       COALESCE(lbr.downstream_fault_cnt, 0) AS correlated_lamp_alarms,
       COALESCE(lbr.affected_poles, 0) AS affected_poles,
       COALESCE(lbr.lamp_fault_types, '') AS correlated_lamp_fault_types,
       COALESCE(ARRAY_TO_STRING(lbr.sample_poles, ', '), '') AS sample_poles,
       LEAST(ra.first_rtu_occur, lbr.first_lamp_occur)::text AS first_occur_time,
       GREATEST(ra.last_rtu_seen, lbr.last_lamp_seen)::text AS latest_seen_time
FROM sl.r_rtu r
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.b_street s ON s.street_id = c.street_id
LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
LEFT JOIN rtu_al ra ON ra.rtu_id = r.rtu_id
LEFT JOIN lamp_by_rtu lbr ON lbr.rtu_id = r.rtu_id
WHERE COALESCE(ra.rtu_alarm_cnt, 0) > 0 OR COALESCE(lbr.power_dark_cnt, 0) >= 5
ORDER BY (COALESCE(ra.rtu_alarm_cnt, 0) * 10 + COALESCE(lbr.downstream_fault_cnt, 0)) DESC, r.rtu_code
LIMIT 200;
"""

Q4_3_ISOLATED_AND_RECOVERED_ALARMS = """
WITH disabled_rtus AS (
    SELECT r.rtu_id FROM sl.r_rtu r WHERE r.rtu_name LIKE '停用%' OR COALESCE(r.usage_type, 0) <> 0
),
rtu_active_cab AS (
    SELECT DISTINCT rtu_id FROM sl.r_hitch_alarm WHERE conduct_statue = 1
),
lamp_rep AS (
    SELECT lr.lamp_hitch_alarm_id AS alarm_id,
           'ACTIVE_ISOLATED_FAULT' AS item_category,
           lr.hitch_dic_id,
           COALESCE(d.hitch_name, lr.hitch_name, '单灯故障') AS hitch_name,
           COALESCE(lr.street_name, s.street_name, '') AS street_name,
           COALESCE(lr.lamp_post_code, '') AS lamp_post_code,
           COALESCE(lr.lamp_effect, '') AS lamp_effect_name,
           COALESCE(lr.rtu_id, r_by_pole.rtu_id) AS resolved_rtu_id,
           COALESCE(lr.rtu_name, r_by_pole.rtu_name, '') AS rtu_name,
           lr.occur_date,
           lr.last_date
    FROM sl.l_hitch_alarm_report lr
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = lr.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
    LEFT JOIN sl.r_rtu r_by_pole ON r_by_pole.control_cabinet_id = lp.transformer_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lr.street_id, lp.street_id)
    WHERE lr.is_conduct = 0
      AND lr.hitch_dic_id NOT IN ('htch028', 'htch045')
      AND COALESCE(lr.rtu_id, r_by_pole.rtu_id, '') NOT IN (SELECT rtu_id FROM disabled_rtus)
),
cab_power_cnt AS (
    SELECT resolved_rtu_id,
           COUNT(*) FILTER (WHERE hitch_dic_id IN ('htch074', 'htch007', 'htch075')) AS power_dark_cnt
    FROM lamp_rep
    WHERE resolved_rtu_id IS NOT NULL
    GROUP BY resolved_rtu_id
),
isolated AS (
    SELECT lr.alarm_id, lr.item_category, lr.hitch_dic_id, lr.hitch_name,
           lr.street_name, lr.lamp_post_code, lr.lamp_effect_name, lr.rtu_name,
           lr.occur_date::text AS occur_time, lr.last_date::text AS last_seen_time
    FROM lamp_rep lr
    LEFT JOIN cab_power_cnt cpc ON cpc.resolved_rtu_id = lr.resolved_rtu_id
    WHERE COALESCE(lr.resolved_rtu_id, '') NOT IN (SELECT rtu_id FROM rtu_active_cab)
      AND COALESCE(cpc.power_dark_cnt, 0) < 5
),
self_recovered_lamp AS (
    SELECT la.hitch_alarm_id AS alarm_id,
           'SELF_RECOVERED' AS item_category,
           la.hitch_dic_id,
           COALESCE(d.hitch_name, '已自愈单灯告警') AS hitch_name,
           COALESCE(s.street_name, '') AS street_name,
           COALESCE(lp.lamp_post_code, '') AS lamp_post_code,
           COALESCE(eff.lamp_effect_name, '') AS lamp_effect_name,
           COALESCE(r.rtu_name, '') AS rtu_name,
           la.alarm_add_date::text AS occur_time,
           COALESCE(la.conduct_date, la.last_date)::text AS last_seen_time
    FROM sl.l_hitch_alarm la
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = la.hitch_dic_id
    LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_id = la.lamp_post_id
    LEFT JOIN sl.b_street s ON s.street_id = COALESCE(la.street_id, lp.street_id)
    LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = la.lamp_effect_id
    LEFT JOIN sl.r_rtu r ON r.control_cabinet_id = lp.transformer_id
    WHERE la.alarm_state = 0
),
self_recovered_rtu AS (
    SELECT ra.hitch_alarm_id AS alarm_id,
           'SELF_RECOVERED' AS item_category,
           ra.hitch_dic_id,
           COALESCE(d.hitch_name, '已自愈终端告警') AS hitch_name,
           COALESCE(s.street_name, '') AS street_name,
           COALESCE(r.rtu_code, '') AS lamp_post_code,
           'RTU终端'::text AS lamp_effect_name,
           COALESCE(r.rtu_name, '') AS rtu_name,
           ra.occur_date::text AS occur_time,
           COALESCE(ra.conduct_date, ra.last_date)::text AS last_seen_time
    FROM sl.r_hitch_alarm ra
    LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = ra.hitch_dic_id
    LEFT JOIN sl.r_rtu r ON r.rtu_id = ra.rtu_id
    LEFT JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
    LEFT JOIN sl.b_street s ON s.street_id = c.street_id
    WHERE ra.conduct_statue = 0
)
SELECT * FROM isolated
UNION ALL
SELECT * FROM self_recovered_lamp
UNION ALL
SELECT * FROM self_recovered_rtu
ORDER BY item_category ASC, last_seen_time DESC NULLS LAST
LIMIT 350;
"""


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
       COALESCE(o.lamp_count, 0) AS lamp_count,
       COALESCE(o.open_count, 0) AS open_count,
       COALESCE(o.abnormal_close_count, 0) AS abnormal_close_count,
       ROUND(COALESCE(o.latest_open_rate, 0) * 100.0, 2)::float8 AS latest_open_pct,
       ROUND(COALESCE(o.prev_7d_open_rate, 0) * 100.0, 2)::float8 AS prev_7d_open_pct,
       ROUND((COALESCE(o.latest_open_rate, 0) - COALESCE(o.prev_7d_open_rate, o.latest_open_rate, 0)) * 100.0, 2)::float8 AS open_delta_pct,
       ROUND(COALESCE(l.latest_online_rate, 0) * 100.0, 2)::float8 AS latest_online_pct,
       ROUND(COALESCE(l.prev_7d_online_rate, 0) * 100.0, 2)::float8 AS prev_7d_online_pct,
       ROUND((COALESCE(l.latest_online_rate, 0) - COALESCE(l.prev_7d_online_rate, l.latest_online_rate, 0)) * 100.0, 2)::float8 AS online_delta_pct
FROM open_7d o
JOIN sl.b_street s ON s.street_id = o.street_id
LEFT JOIN st_poles sp ON sp.street_id = s.street_id
LEFT JOIN online_7d l ON l.street_id = o.street_id
WHERE COALESCE(o.lamp_count, 0) > COALESCE(o.non_calc_count, 0)
ORDER BY o.abnormal_close_count DESC, open_delta_pct ASC
LIMIT 100;
"""

Q5_2_DEDUP_ENERGY_ANOMALIES = """
WITH latest_d AS MATERIALIZED (
    SELECT (TO_DATE(MAX(read_date_time), 'YYYY-MM-DD') - 1) AS target_dt
    FROM sl.r_energy_report
    WHERE report_type = 'D' AND LENGTH(read_date_time) = 10
),
dedup_daily AS (
    SELECT e.rtu_id,
           e.read_date_time AS dt_str,
           MAX(COALESCE(e.all_electric_energy, 0)) AS daily_kwh
    FROM sl.r_energy_report e
    WHERE e.report_type = 'D'
      AND LENGTH(e.read_date_time) = 10
      AND e.read_date_time >= (SELECT TO_CHAR(target_dt - 7, 'YYYY-MM-DD') FROM latest_d)
      AND e.read_date_time <= (SELECT TO_CHAR(target_dt, 'YYYY-MM-DD') FROM latest_d)
    GROUP BY e.rtu_id, e.read_date_time
),
rtu_cmp AS (
    SELECT d.rtu_id,
           (SELECT TO_CHAR(target_dt, 'YYYY-MM-DD') FROM latest_d) AS target_date,
           COALESCE(MAX(d.daily_kwh) FILTER (WHERE d.dt_str = (SELECT TO_CHAR(target_dt, 'YYYY-MM-DD') FROM latest_d)), 0) AS target_kwh,
           ROUND(COALESCE(AVG(d.daily_kwh) FILTER (WHERE d.dt_str < (SELECT TO_CHAR(target_dt, 'YYYY-MM-DD') FROM latest_d)), 0), 2) AS prior_7d_avg_kwh,
           COUNT(*) FILTER (WHERE d.dt_str < (SELECT TO_CHAR(target_dt, 'YYYY-MM-DD') FROM latest_d) AND d.daily_kwh > 0) AS nonzero_prior_days
    FROM dedup_daily d
    GROUP BY d.rtu_id
)
SELECT c.control_cabinet_code,
       c.control_cabinet_name,
       r.rtu_id,
       r.rtu_code,
       r.rtu_name,
       COALESCE(s.street_name, '') AS street_name,
       rc.target_date,
       rc.target_kwh::float8 AS yesterday_kwh,
       rc.prior_7d_avg_kwh::float8 AS prior_7d_avg_kwh,
       ROUND((rc.target_kwh - rc.prior_7d_avg_kwh), 2)::float8 AS delta_kwh,
       CASE
           WHEN rc.prior_7d_avg_kwh > 0 THEN ROUND(((rc.target_kwh - rc.prior_7d_avg_kwh) / rc.prior_7d_avg_kwh) * 100.0, 1)::float8
           ELSE 0.0
       END AS delta_pct,
       CASE
           WHEN rc.prior_7d_avg_kwh >= 5 AND rc.target_kwh <= rc.prior_7d_avg_kwh * 0.5 THEN 'DROP_GT_50PCT'
           WHEN rc.prior_7d_avg_kwh >= 5 AND rc.target_kwh >= rc.prior_7d_avg_kwh * 1.5 THEN 'SPIKE_GT_50PCT'
           WHEN rc.prior_7d_avg_kwh < 1 AND rc.target_kwh < 1 THEN 'ZERO_METER_READING'
           ELSE 'NORMAL'
       END AS energy_anomaly_type
FROM rtu_cmp rc
JOIN sl.r_rtu r ON r.rtu_id = rc.rtu_id
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.b_street s ON s.street_id = c.street_id
ORDER BY
    CASE
        WHEN rc.prior_7d_avg_kwh >= 5 AND (rc.target_kwh <= rc.prior_7d_avg_kwh * 0.5 OR rc.target_kwh >= rc.prior_7d_avg_kwh * 1.5) THEN 0
        ELSE 1
    END,
    ABS(rc.target_kwh - rc.prior_7d_avg_kwh) DESC
LIMIT 150;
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
    """Deduplicated period kWh per control cabinet (safe string date compare + MAX dedup)."""
    span = max(1, min(int(days), 30))
    filters: list[str] = []
    if cabinet_code and cabinet_code.strip():
        pat = sql_ilike_contains(cabinet_code.strip())
        filters.append(
            f"(c.control_cabinet_code ILIKE {pat} OR r.rtu_code ILIKE {pat} OR c.control_cabinet_name ILIKE {pat})"
        )
    if road and road.strip():
        pat_r = sql_ilike_contains(road.strip())
        filters.append(f"(s.street_name ILIKE {pat_r} OR r.rtu_name ILIKE {pat_r})")
    where_extra = f"WHERE {' AND '.join(filters)}" if filters else ""
    return f"""
WITH latest_d AS MATERIALIZED (
    SELECT (TO_DATE(MAX(read_date_time), 'YYYY-MM-DD') - 1) AS end_dt
    FROM sl.r_energy_report
    WHERE report_type = 'D' AND LENGTH(read_date_time) = 10
),
dedup_daily AS (
    SELECT e.rtu_id,
           e.read_date_time AS dt_str,
           MAX(COALESCE(e.all_electric_energy, 0)) AS daily_kwh
    FROM sl.r_energy_report e
    WHERE e.report_type = 'D'
      AND LENGTH(e.read_date_time) = 10
      AND e.read_date_time >= (SELECT TO_CHAR(end_dt - {span - 1}, 'YYYY-MM-DD') FROM latest_d)
      AND e.read_date_time <= (SELECT TO_CHAR(end_dt, 'YYYY-MM-DD') FROM latest_d)
    GROUP BY e.rtu_id, e.read_date_time
),
summed AS (
    SELECT rtu_id,
           ROUND(SUM(daily_kwh), 2)::float8 AS period_kwh,
           COUNT(*) AS days_reported
    FROM dedup_daily
    GROUP BY rtu_id
)
SELECT c.control_cabinet_code,
       c.control_cabinet_name,
       r.rtu_code,
       r.rtu_name,
       COALESCE(NULLIF(s.street_name, ''), c.control_cabinet_name, r.rtu_name, '未标注') AS street_name,
       COALESCE(sm.period_kwh, 0.0)::float8 AS period_kwh,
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
    """Deduplicated daily kWh rows with data status classification."""
    span = max(1, min(int(days), 30))
    extra = ""
    if cabinet_code and cabinet_code.strip():
        pat = sql_ilike_contains(cabinet_code.strip())
        extra = f"WHERE (c.control_cabinet_code ILIKE {pat} OR r.rtu_code ILIKE {pat} OR c.control_cabinet_name ILIKE {pat})"
    return f"""
WITH latest_d AS MATERIALIZED (
    SELECT (TO_DATE(MAX(read_date_time), 'YYYY-MM-DD') - 1) AS end_dt
    FROM sl.r_energy_report
    WHERE report_type = 'D' AND LENGTH(read_date_time) = 10
),
dedup_daily AS (
    SELECT e.rtu_id,
           e.read_date_time AS dt_str,
           MAX(COALESCE(e.all_electric_energy, 0)) AS daily_kwh
    FROM sl.r_energy_report e
    WHERE e.report_type = 'D'
      AND LENGTH(e.read_date_time) = 10
      AND e.read_date_time >= (SELECT TO_CHAR(end_dt - {span + 6}, 'YYYY-MM-DD') FROM latest_d)
      AND e.read_date_time <= (SELECT TO_CHAR(end_dt, 'YYYY-MM-DD') FROM latest_d)
    GROUP BY e.rtu_id, e.read_date_time
),
rtu_avg AS (
    SELECT rtu_id,
           AVG(daily_kwh) FILTER (WHERE daily_kwh > 0) AS avg_nonzero_kwh
    FROM dedup_daily
    GROUP BY rtu_id
)
SELECT d.dt_str AS report_date,
       r.rtu_code,
       c.control_cabinet_code,
       c.control_cabinet_name,
       ROUND(d.daily_kwh, 2)::float8 AS daily_kwh,
       ROUND(COALESCE(a.avg_nonzero_kwh, 0), 2)::float8 AS avg_kwh
FROM dedup_daily d
JOIN sl.r_rtu r ON r.rtu_id = d.rtu_id
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN rtu_avg a ON a.rtu_id = d.rtu_id
{extra}
{"AND" if extra else "WHERE"} d.dt_str >= (SELECT TO_CHAR(end_dt - {span - 1}, 'YYYY-MM-DD') FROM latest_d)
ORDER BY d.dt_str DESC, r.rtu_code ASC
LIMIT 200;
"""


def build_raw_alarms_sql(
    *,
    source: str | None = None,
    road: str | None = None,
    device: str | None = None,
    alarm_type: str | None = None,
    limit: int = 200,
) -> str:
    """Unified RTU + single-lamp raw alarms query for ``alarm_summary`` & ``alarm_list``."""
    src = (source or "").strip().lower()
    include_rtu = src not in {"lamp", "单灯"}
    include_lamp = src not in {"rtu", "控制箱"}

    conds: list[str] = []
    if road and road.strip():
        pat_r = sql_ilike_contains(road.strip())
        conds.append(f"(u.road_name ILIKE {pat_r} OR u.device_name ILIKE {pat_r})")
    if device and device.strip():
        pat_d = sql_ilike_contains(device.strip())
        conds.append(f"(u.device_code ILIKE {pat_d} OR u.device_name ILIKE {pat_d})")
    if alarm_type and alarm_type.strip():
        q_t = sql_quote(alarm_type.strip())
        pat_t = sql_ilike_contains(alarm_type.strip())
        conds.append(f"(u.alarm_type ILIKE {pat_t} OR u.hitch_dic_id = {q_t})")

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
                   COALESCE(s.street_name, r.rtu_name, '') AS road_name,
                   COALESCE(ra.occur_date, ra.last_date)::text AS occur_time,
                   CASE WHEN ra.conduct_statue = 0 THEN 1 ELSE 0 END AS db_disposed_or_recovered,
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
            SELECT lr.lamp_hitch_alarm_id AS alarm_id,
                   'lamp'::text AS source,
                   COALESCE(lr.hitch_dic_id, '') AS hitch_dic_id,
                   COALESCE(d.hitch_name, lr.hitch_name, '单灯报警') AS alarm_type,
                   COALESCE(lr.lamp_post_code, lr.alone_lamp_control_code, '') AS device_code,
                   COALESCE(lr.rtu_name, '') AS device_name,
                   COALESCE(lr.street_name, s.street_name, '') AS road_name,
                   COALESCE(lr.occur_date, lr.last_date)::text AS occur_time,
                   CASE WHEN COALESCE(lr.is_conduct, 0) >= 1 THEN 1 ELSE 0 END AS db_disposed_or_recovered,
                   COALESCE(NULLIF(lr.hitch_intro, ''), d.hitch_name, lr.hitch_name, '单灯运行告警') AS alarm_info
            FROM sl.l_hitch_alarm_report lr
            LEFT JOIN sl.b_hitch_dic d ON d.hitch_dic_id = lr.hitch_dic_id
            LEFT JOIN sl.l_lamppost lp ON lp.lamp_post_code = lr.lamp_post_code
            LEFT JOIN sl.b_street s ON s.street_id = COALESCE(lr.street_id, lp.street_id)
            """
        )

    union_sql = "\nUNION ALL\n".join(parts)
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ""
    cap = max(1, min(int(limit), SQL_MAX_ROWS_CEILING))
    return f"""
SELECT * FROM (
    {union_sql}
) u
{where_sql}
ORDER BY u.db_disposed_or_recovered ASC, u.occur_time DESC NULLS LAST
LIMIT {cap};
"""


def build_resolve_lamps_sql(
    *,
    scope: str,
    street: str | None = None,
    pole_codes: list[str] | None = None,
    lamp_effect: str | None = None,
) -> str:
    """Resolve real Hezhou lamps for ``propose_operation`` and ``act_canvas_control``."""
    conds: list[str] = []
    if scope == "pole" and pole_codes:
        exact = ", ".join(sql_quote(c.strip()) for c in pole_codes if c.strip())
        if len(pole_codes) == 1:
            pat = sql_ilike_contains(pole_codes[0].strip())
            conds.append(f"(lp.lamp_post_code IN ({exact}) OR lp.lamp_post_code ILIKE {pat})")
        else:
            conds.append(f"lp.lamp_post_code IN ({exact})")
    elif street and street.strip():
        q_st = sql_quote(street.strip())
        pat_st = sql_ilike_contains(street.strip())
        conds.append(f"(s.street_name = {q_st} OR s.street_name ILIKE {pat_st})")

    if lamp_effect and lamp_effect.strip():
        q_eff = sql_quote(lamp_effect.strip())
        pat_eff = sql_ilike_contains(lamp_effect.strip())
        conds.append(f"(eff.lamp_effect_name = {q_eff} OR eff.lamp_effect_name ILIKE {pat_eff})")

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else "WHERE FALSE"
    return f"""
SELECT al.alone_lamp_id AS lamp_id,
       lp.lamp_post_id AS post_id,
       lp.lamp_post_code AS post_code,
       COALESCE(lp.lamp_post_number, 0) AS post_number,
       COALESCE(s.street_id, '') AS street_id,
       COALESCE(s.street_name, '') AS street_name,
       COALESCE(al.lamp_effect_id, '') AS effect_id,
       COALESCE(eff.lamp_effect_name, '主道灯') AS effect_name,
       COALESCE(al.lamp_power, 0)::float8 AS rated_w,
       COALESCE(lc.is_online, 0) AS is_online,
       COALESCE(lc.is_switch_on, 0) AS is_switch_on,
       COALESCE(lc.dimming_value, al.dimming_value, 100) AS dimming_value,
       CASE WHEN COALESCE(ctrl.power_curb, '0') = '1' THEN 1 ELSE 0 END AS power_curb
FROM sl.l_lamppost lp
LEFT JOIN sl.b_street s ON s.street_id = lp.street_id
JOIN sl.l_alonelamp al ON al.lamp_post_id = lp.lamp_post_id
LEFT JOIN sl.b_alonelamp_effect eff ON eff.lamp_effect_id = al.lamp_effect_id
LEFT JOIN sl.l_alonelamp_control ctrl ON ctrl.alone_lamp_control_id = al.alone_lamp_control_id
LEFT JOIN sl.l_coplog lc ON lc.alone_lamp_id = al.alone_lamp_id
{where_sql}
ORDER BY lp.lamp_post_number NULLS LAST, lp.lamp_post_code, al.alone_lamp_number NULLS LAST
LIMIT 500;
"""


def build_resolve_rtu_relays_sql(*, query: str) -> str:
    q = sql_quote(query.strip())
    pat = sql_ilike_contains(query.strip())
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
       rl.rturelay_id,
       rl.rturelay_number,
       COALESCE(rl.rturelay_name, '支路' || COALESCE(rl.rturelay_number::text, '')) AS rturelay_name,
       COALESCE(rl.is_enabled, 1) AS is_enabled,
       COALESCE(rl.external_power_flag, 0) AS external_power_flag
FROM sl.r_rtu r
JOIN sl.r_control_cabinet c ON c.control_cabinet_id = r.control_cabinet_id
LEFT JOIN sl.r_coplog_phase p ON p.rtu_id = r.rtu_id
LEFT JOIN sl.r_rturelay rl ON rl.rtu_id = r.rtu_id
WHERE r.rtu_code = {q}
   OR c.control_cabinet_code = {q}
   OR r.rtu_name ILIKE {pat}
   OR c.control_cabinet_name ILIKE {pat}
ORDER BY r.rtu_code, rl.rturelay_number
LIMIT 50;
"""

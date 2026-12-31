"""Night patrol evidence for reversible lamp nameplate references."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from nanobot.smartlight.electrical import reading
from nanobot.smartlight.hezhou_sql import build_dedup_active_lamp_alarms_ctes_sql, sql_quote

Row = dict[str, Any]
STANDARDS = (30, 40, 50, 60, 80, 90, 100, 120, 150, 180, 200, 240, 270, 300, 360, 450, 660)


def power_sql(start: datetime, end: datetime) -> str:
    """Keep literal bounds for monthly partition pruning. Limit the result to mismatched arms."""
    # Sample both the evening high-output band and the latest patrols, including after midnight.
    early = min(end, start + timedelta(hours=2))
    recent = max(start, end-timedelta(minutes=90))
    return f"""
WITH {build_dedup_active_lamp_alarms_ctes_sql()},
heads AS MATERIALIZED (
    SELECT a.alone_lamp_id, a.lamp_power AS catalog_w, p.lamp_post_code AS pole_code, e.lamp_effect_name AS effect,
           a.alone_lamp_number AS arm_no, s.street_name AS road
    FROM sl.l_alonelamp a JOIN sl.l_lamppost p USING(lamp_post_id)
    JOIN sl.b_street s USING(street_id)
    JOIN sl.b_alonelamp_effect e USING(lamp_effect_id)
    JOIN sl.r_rtu r ON r.control_cabinet_id=p.transformer_id
    WHERE a.lamp_power>0 AND COALESCE(r.usage_type,0)=0 AND r.rtu_name NOT LIKE '停用%'
      AND NOT EXISTS (SELECT 1 FROM merged_active_lamp_alarms m WHERE m.lamp_post_code=p.lamp_post_code
        AND (m.hitch_dic_id IN ('htch047','htch049','htch050','htch042','htch075')
             OR m.hitch_name LIKE '%漏电%'))
      AND NOT EXISTS (SELECT 1 FROM sl.r_hitch_alarm x WHERE x.rtu_id=r.rtu_id
                      AND x.conduct_statue=0 AND x.hitch_dic_id IN ('htch047','htch049','htch050'))
), samples AS MATERIALIZED (
    SELECT h.alone_lamp_id, h.cop_date, h.voltage, h.active_power, h.power_factor, h.dimming_value, h.is_switch_on,
           ROW_NUMBER() OVER (PARTITION BY h.alone_lamp_id ORDER BY h.cop_date DESC) AS n
    FROM sl.l_his_coplog h
    WHERE (h.cop_date BETWEEN TIMESTAMP '{start}' AND TIMESTAMP '{early}'
        OR h.cop_date BETWEEN TIMESTAMP '{recent}' AND TIMESTAMP '{end}')
      -- Keep sl.l_alonelamp (indexed table) here rather than the materialized heads CTE so PostgreSQL uses the partition index.
      AND h.alone_lamp_id IN (SELECT alone_lamp_id FROM sl.l_alonelamp)
      AND (h.dimming_value >= 50 OR h.voltage NOT BETWEEN 195 AND 255 OR h.active_power < 5
           OR h.dimming_value IS NULL OR h.dimming_value < 0 OR h.is_switch_on = 0)
), evidence AS (
    SELECT a.*, json_agg(json_build_array(h.cop_date,h.voltage,h.active_power,h.power_factor,h.dimming_value,
                                          h.is_switch_on) ORDER BY h.cop_date DESC) AS samples
    FROM heads a JOIN samples h USING(alone_lamp_id)
    WHERE h.n<=3
    GROUP BY a.alone_lamp_id,a.catalog_w,a.pole_code,a.effect,a.arm_no,a.road
    HAVING count(DISTINCT h.cop_date)=3 AND bool_and(h.voltage BETWEEN 195 AND 255 AND h.power_factor BETWEEN 0.85 AND 1
       AND h.is_switch_on>0 AND h.active_power>=5 AND h.dimming_value BETWEEN 50 AND 100)
       AND abs(avg(h.active_power*100.0/NULLIF(h.dimming_value,0))/a.catalog_w-1)>=0.38
)
SELECT json_agg(evidence ORDER BY pole_code,arm_no) AS items FROM evidence
"""


def recommend(row: Row) -> Row | None:
    samples = row["samples"]
    catalog = reading(row["catalog_w"])
    if not catalog or catalog <= 0 or len(samples) != 3 or not row.get("pole_code") or not row.get("effect"):
        return None
    values: list[float] = []
    stamps: list[datetime] = []
    for stamp, volts, watts, factor, dim, switch in samples:
        v, w, pf, pct = reading(volts), reading(watts), reading(factor), reading(dim)
        if (not v or not 195 <= v <= 255 or not w or w < 5 or not pf or not 0.85 <= pf <= 1
                or not pct or not 50 <= pct <= 100 or (reading(switch) or 0) <= 0):
            return None
        values.append(w * 100 / pct)
        stamps.append(datetime.fromisoformat(stamp))
    if len(set(stamps)) != 3 or not timedelta(minutes=10) <= max(stamps)-min(stamps) <= timedelta(minutes=50):
        return None
    full = median(values)
    target, alternate = sorted(STANDARDS, key=lambda w: abs(w-full))[:2]
    if (abs(alternate-full) - abs(target-full) < 1 or max(values) > min(values)*1.1 or abs(full-catalog) < catalog*0.4 or abs(target-catalog) < catalog*0.4
            or abs(target-full) > target*0.08):
        return None
    _, v, w, pf, dim, _ = samples[0]
    basis = (f"{max(stamps):%Y-%m-%d %H:%M} 调光 {dim}%，{v}V / {w}W，功率因数 {pf}。"
             f"连续 3 次折算满功率中位 {full:.1f}W，建议参考 {target}W。")
    return {**{k: v for k, v in row.items() if k != "samples"}, "calibrated_w": target, "basis": basis}


def power_expr(alias: str, settings: dict[str, Row]) -> str:
    if not settings:
        return f"{alias}.lamp_power"
    # The original wattage must still match. Never alter equipment or substitute a default wattage.
    values = {key: [r["catalog_w"], r["calibrated_w"]] for key, r in settings.items()}
    ref = f"({sql_quote(json.dumps(values, separators=(',', ':')))}::jsonb -> {alias}.alone_lamp_id::text)"
    return (f"CASE WHEN ({ref} ->> 0)::numeric = {alias}.lamp_power THEN ({ref} ->> 1)::numeric "
            f"ELSE {alias}.lamp_power END")

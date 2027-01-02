"""Bounded, read-only Hezhou queries for the strategy workbench."""

from datetime import datetime, timedelta

from .hezhou_sql import sql_quote


def assets_sql(now: datetime, watts: str) -> str:
    start = now - timedelta(hours=48)
    today = now.date()
    return f"""
WITH specials AS (
 SELECT lamp_post_id,lamp_effect_id,bool_or(is_breakdown=1) broken,bool_or(on_off_model=3) off_only
 FROM sl.l_alone_lamp_special GROUP BY 1,2
), cands AS MATERIALIZED (
 SELECT ARRAY_AGG(a.alone_lamp_id) AS ids
 FROM sl.l_alonelamp a
 JOIN sl.l_alonelamp_control ct ON ct.alone_lamp_control_id=a.alone_lamp_control_id
 LEFT JOIN sl.l_coplog lc USING(alone_lamp_id)
 WHERE NOT (lc.cop_date BETWEEN TIMESTAMP '{start}' AND TIMESTAMP '{now}'
            AND (lc.is_online=1 OR lc.voltage>0 OR lc.active_power>0))
), his_48h AS MATERIALIZED (
 SELECT DISTINCT h.alone_lamp_id
 FROM cands c, sl.l_his_coplog h
 WHERE c.ids IS NOT NULL
   AND h.cop_date BETWEEN TIMESTAMP '{start}' AND TIMESTAMP '{now}'
   AND h.alone_lamp_id = ANY(c.ids)
   AND (h.voltage > 0 OR h.active_power > 0)
), assets AS (
 SELECT a.alone_lamp_id AS id, lp.lamp_post_code pole,lp.lamp_post_number::text AS number,
 s.street_name road,ss.street_side_name side,e.lamp_effect_name effect,
 COALESCE({watts},0)::float8 watts,lp.transformer_id cabinet,a.rtu_road_id line,
 COALESCE(NULLIF(ct.address_code,''),ct.product_number) controller,
 (ct.alone_lamp_control_id IS NOT NULL AND (
  (lc.cop_date BETWEEN TIMESTAMP '{start}' AND TIMESTAMP '{now}'
   AND (lc.is_online=1 OR lc.voltage>0 OR lc.active_power>0))
  OR h48.alone_lamp_id IS NOT NULL
 )) IS TRUE AS online,
 (lc.is_online=1 AND lc.cop_date BETWEEN TIMESTAMP '{now-timedelta(hours=1)}' AND TIMESTAMP '{now}') IS TRUE AS live,
 CASE WHEN sp.broken THEN '故障' WHEN sp.off_only THEN '指定关灯'
 WHEN sp.lamp_post_id IS NOT NULL OR lp.is_at_crossing=1 THEN '保护' ELSE '' END special
 FROM sl.l_alonelamp a JOIN sl.l_lamppost lp USING(lamp_post_id)
 JOIN sl.b_street s USING(street_id)
 LEFT JOIN sl.b_street_side ss USING(street_side_id)
 LEFT JOIN sl.b_alonelamp_effect e USING(lamp_effect_id)
 LEFT JOIN specials sp USING(lamp_post_id,lamp_effect_id)
 LEFT JOIN sl.l_coplog lc USING(alone_lamp_id)
 LEFT JOIN sl.l_alonelamp_control ct ON ct.alone_lamp_control_id=a.alone_lamp_control_id
 LEFT JOIN his_48h h48 USING(alone_lamp_id)
 ORDER BY road,side,lp.lamp_post_number,pole,effect
), lines AS (
 SELECT rd.rturoad_id AS id, r.rtu_code rtu,b.control_cabinet_code AS box_code,sw.control_cabinet_id cabinet, b.control_cabinet_name box,
 rl.rturelay_number::text branch, rd.rtu_rating_isp::float8 amps,
 concat(rl.rturelay_number,'-',rd.power_type,'-',rd.rturoad_number) addr,
 (rl.external_power_flag=0 AND rl.is_enabled=1 AND r.rtu_name NOT LIKE '停用%'
 AND COALESCE(r.usage_type,0)=0) IS NOT TRUE locked
 FROM sl.r_rturoad rd JOIN sl.r_road_switch sw USING(road_switch_id)
 JOIN sl.r_control_cabinet b USING(control_cabinet_id) JOIN sl.r_rtu r USING(control_cabinet_id)
 LEFT JOIN sl.r_rturelay rl ON rl.rturelay_id=sw.rturelay_id AND rl.rtu_id=r.rtu_id
), sun AS (
 SELECT sunrise_set_date::text AS day,sunrise_time sunrise,sunset_time sunset FROM sl.b_sunrise_set
 WHERE sunrise_set_date IN ('{today}','{today.year}-06-21','{today.year}-12-22','{today-timedelta(days=1)}')
)
SELECT (SELECT json_agg(assets) FROM assets) arms, (SELECT json_agg(lines) FROM lines) circuits,
 (SELECT json_agg(sun) FROM sun) solar,
 (SELECT json_agg(json_build_object('id',onoff_plan_id,'protect',is_exists_special,
 'stagger',is_face_onoff,'cycle',cycle_count)) FROM sl.l_onoff_plan WHERE is_enable=1) flags
"""


def patrol_sql(ids: list[str], start: datetime, end: datetime) -> str:
    return f"""
WITH samples AS (
 SELECT DISTINCT ON (alone_lamp_id) alone_lamp_id id, cop_date::text stamp,
 NULLIF(active_power,-1) watts, NULLIF(dimming_value,-1) pct, is_switch_on switched
 FROM sl.l_his_coplog WHERE cop_date>=TIMESTAMP '{start}' AND cop_date<=TIMESTAMP '{end}'
 AND alone_lamp_id IN ({','.join(sql_quote(i) for i in ids)})
 ORDER BY alone_lamp_id,(COALESCE(active_power,-1)>=0 OR COALESCE(dimming_value,-1)>=0) DESC,cop_date DESC
), cmds AS (
 SELECT DISTINCT ON (imei) imei,send_time::text sent,receive_time::text received
 FROM sl.l_onoff_plan_cmd_state ORDER BY imei,send_time DESC NULLS LAST
)
SELECT (SELECT json_agg(samples) FROM samples) samples,(SELECT json_agg(cmds) FROM cmds) cmds
"""

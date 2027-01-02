"""Evidence gates for the local alarm review queue. No field control or upstream writes."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, time, timedelta
from statistics import median
from typing import Any

from nanobot.smartlight.alarm_evidence import alarm_stamp as _stamp
from nanobot.smartlight.alarm_evidence import (
    cabinet_description,
    circuit_location,
    clock_distance,
    duration,
    lamp_extras,
    night_lighting_label,
    parse_clock,
)
from nanobot.smartlight.electrical import (
    parse_undercurrent_params,
    reading,
    resolve_undercurrent_band,
    undercurrent_param_bands,
    undercurrent_threshold,
)
from nanobot.smartlight.errors import SmartLightError

RULES = (
    "under05", "rating", "timing", "lit_stale", "overcurrent_mismatch", "empty_circuit", "contactor_timing",
    "early_shutoff", "sunrise_daylit", "orphan_ledger",
)
OFFLINE_RULE = "chronic_offline_ledger"
Row = dict[str, Any]


NOISE_GROUPS: dict[str, tuple[str, ...]] = {
    "dimming": ("under05", "rating"),
    "ledger": ("empty_circuit", "overcurrent_mismatch"),
    "switch_window": ("contactor_timing", "timing"),
    "lit_stale": ("lit_stale",),
    "early_shutoff": ("early_shutoff",),
    "sunrise_daylit": ("sunrise_daylit",),
    "orphan_ledger": ("orphan_ledger",),
}
_KEEP_GROUP = {
    "欠流报警": "dimming", "回路欠电流": "dimming", "相欠电流": "dimming",
    "过流报警": "ledger", "回路过电流": "ledger", "回路断路": "ledger",
    "进缆无电故障": "switch_window", "灯源异常亮灯": "sunrise_daylit",
    "灯源异常灭灯": "lit_stale", "灯源故障": "lit_stale", "超欠压故障": "lit_stale",
    "不在线": "lit_stale", "不在线（连续）": "lit_stale",
}


def _watts(row: Row) -> float | None:
    watts = reading(row.get("rated_w"))
    return watts if watts and watts > 0 else None


def _rank_watts(rows: list[Row]) -> list[tuple[float, int]]:
    counts = Counter(w for row in rows if (w := _watts(row)) is not None)
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))


def _wattage_buckets(ranked: list[tuple[float, int]], total: int) -> list[Row]:
    buckets: list[Row] = [{"label": f"{w:g}W", "watts": w, "count": count} for w, count in ranked[:4]]
    rest = ranked[4:]
    if rest:
        low, high = min(rest)[0], max(rest)[0]
        buckets.append({
            "label": f"{low:g}~{high:g}W" if high != low else f"{low:g}W",
            "watts": None, "is_range": True, "count": sum(n for _, n in rest),
        })
    missing = total - sum(n for _, n in ranked)
    if missing:
        buckets.append({"label": "瓦数待核", "watts": None, "count": missing})
    return buckets


def _threshold_candidates(threshold: float) -> list[float]:
    # Snap alternative settings to a 1/2/5 engineering scale relative to this city's lower limit.
    unit = 10 ** math.floor(math.log10(threshold / 8))
    step = min((unit * n for n in (1, 2, 5, 10)), key=lambda v: abs(v - threshold / 8))
    values = [threshold, float(f"{threshold * 0.8:.2g}")]
    for ratio in (0.625, 0.5, 0.4):
        target = threshold * ratio
        rounded = float(f"{round(target / step) * step:.6g}")
        values.append(rounded if 0 < rounded < values[-1] else float(f"{target:.2g}"))
    return values


def _effective_current(row: Row, limit: float | None) -> float | None:
    amps, watts = reading(row.get("measured_a")), _watts(row)
    if amps is None:
        return None
    if limit is not None and amps <= limit:
        return amps
    return min(amps, watts * 0.5 / 220) if watts else None


def _pct_clears(row: Row, reserve: float | None, limit: float | None) -> bool:
    watts = _watts(row)
    amps = _effective_current(row, limit)
    return (watts is not None and reserve is not None and amps is not None
            and amps > round(watts / 220 * reserve / 100, 2))


def _floor_mode(ranked: list[tuple[float, int]], threshold: float | None) -> Row:
    items: list[Row] = []
    for watts, count in ranked:
        if threshold and watts * 0.5 / 220 <= threshold:
            floor = min(100, (math.floor(threshold * 220 * 20 / watts + 1e-9) + 1) * 5)
            amps = watts * floor / 100 / 220
            items.append({"watts": watts, "count": count, "min_dimming_pct": floor,
                          "current_a": round(amps, 4), "above_threshold": amps > threshold})
            if len(items) == 4:
                break
    return {"items": items, "covered_count": sum(r["count"] for r in items),
            "clearable_count": sum(r["count"] for r in items if r["above_threshold"])}


def _threshold_simulation(
    rows: list[Row], threshold: float, ranked: list[tuple[float, int]], saved: float | None = None,
) -> Row:
    direct: list[float] = []
    estimates: list[float] = []
    missing = 0
    for row in rows:
        amps = reading(row.get("measured_a"))
        if amps is not None and amps <= threshold:
            direct.append(amps)
        elif (estimate := _effective_current(row, threshold)) is not None:
            estimates.append(estimate)
        else:
            missing += 1
    basis = f"{len(direct)} 条实测电流偏低，直接比对，{len(estimates)} 条末次电流已回升，按额定瓦数、220V 和 50% 调光估算。"
    if missing:
        basis += f"{missing} 条数据不全，按现行下限估算。"
    levels = [("current", "现行设置"), ("conservative", "小幅放宽"), ("recommended", "推荐试算"),
              ("caution", "谨慎下调"), ("risk", "漏报风险高")]
    candidates: list[Row] = []
    options = _threshold_candidates(threshold)
    if saved and 0 < saved < threshold and saved not in options:
        index = sum(c > saved for c in options)
        options.insert(index, saved)
        levels.insert(index, ("risk" if index >= 4 else "caution", "已保存设置"))
    for cand, (level, label) in zip(options, levels, strict=True):
        cleared = sum(amp > cand for amp in direct)
        estimated = cleared + (sum(amp > cand for amp in estimates) + missing if cand < threshold else 0)
        note = "保持原下限，按原告警数量核对。" if level == "current" else "下限越低，越可能漏报部分灯头损坏。"
        if ranked:
            watts = ranked[0][0]
            ref = watts * 0.5 / 220
            comparison = "仍在欠流范围" if ref <= cand else "高于欠流下限"
            note += f"{watts:g}W 半亮约 {ref:.3g}A，{comparison}。"
        candidates.append({
            "threshold_a": cand, "estimated_cleared": estimated, "estimated_remain": len(rows) - estimated,
            "direct_cleared": cleared, "direct_remain": len(direct) - cleared,
            "safety_level": level, "safety_label": label, "safety_note": note,
        })
    return {
        "direct_low_count": len(direct), "candidates": candidates, "basis_note": basis,
        "default_candidate_a": next(c["threshold_a"] for c in candidates if c["safety_level"] == "recommended"),
    }


def _dimming_cycle(source: Row) -> Row | None:
    """History explains the live count but never contributes records to it."""
    stamp = _stamp(source.get("snapshot_at"))
    if not stamp:
        return None
    rise = parse_clock(source.get("today_sunrise")) or time(7, 15)
    setting = parse_clock(source.get("today_sunset")) or time(17, 53)
    dim = time(22)
    cleared = int(source.get("dimming_evening_cleared_arms") or 0)
    if rise <= stamp.time() < setting:
        phase = "daytime"
    elif setting <= stamp.time() < dim:
        phase = "evening_full"
    else:
        phase = "midnight_dimming"

    cycle: Row = {"phase": phase, "sunrise": f"{rise:%H:%M}", "sunset": f"{setting:%H:%M}",
                  "dimming_start": f"{dim:%H:%M}", "evening_cleared_arms": cleared}
    for key in ("active_plans", "expired_plans"):
        if source.get(key) is not None:
            cycle[key] = int(source[key])

    if cycle.get("active_plans") == 0:
        expired = cycle.get("expired_plans", 0)
        notice = "当前全城无在运行调光方案"
        if expired:
            notice += f"（原有 {expired} 套均已到期）"
        if phase == "evening_full" and cleared > 0:
            notice += (f"；今晚满亮后原系统已自动消除 {cleared:,} 盏灯的欠流误报，"
                       "剩余条目多为小功率灯满亮触达欠流下限。")
        else:
            notice += "，未批量执行半夜调光" if expired else "，未执行半夜调光"
            notice += "，因此本类条数较少；剩余条目多为小功率灯具 100% 满亮时已触达欠流下限。"
        if expired:
            notice += "方案续期恢复调光后误报会明显上升，建议提前校准下限。"
    elif phase == "daytime":
        notice = (f"这些是昨夜半夜调光留下的误报，今晚约 {setting:%H:%M} 开灯满亮后原系统会自动消警，"
                  f"{dim:%H:%M} 调光后会再次上报。")
    elif phase == "evening_full":
        if cleared > 0:
            notice = (f"今晚开灯满亮（约 {setting:%H:%M}）后，原系统已自动消除 {cleared:,} 盏灯的欠流误报，"
                      f"不计入当前待办；{dim:%H:%M} 调光后会再次上报。")
        else:
            notice = f"当前处于开灯满亮时段，部分半夜调光欠流会在满亮后自动消警，{dim:%H:%M} 调光后会再次上报。"
    else:
        notice = "当前处于半夜调光时段，小瓦数灯具欠流误报正在持续上报。"
    cycle["notice"] = notice
    return cycle


def _band_simulation(
    rows: list[Row], band: Row, ranked: list[tuple[float, int]], saved: float | None = None,
) -> Row:
    threshold = band.get("threshold_a")
    pct = band.get("reserve_pct")
    examples: list[Row] = []
    pct_cleared = sum(_pct_clears(row, pct, threshold) for row in rows)
    for watts, count in ranked[:4]:
        half = watts * 0.5 / 220
        if pct is not None:
            limit = round(watts / 220 * pct / 100, 2)
            examples.append({"watts": watts, "count": count, "pct_limit_a": limit,
                             "dim50_a": round(half, 2), "safe_at_dim50": round(half, 2) > limit})
    return {
        "threshold_simulation": _threshold_simulation(rows, threshold, ranked, saved) if rows and threshold else None,
        "pct_mode": {"configured": pct is not None, "reserve_pct": pct, "examples": examples,
                     "estimated_cleared": pct_cleared, "estimated_remain": len(rows) - pct_cleared},
        "dim_floor_mode": _floor_mode(ranked, threshold),
    }


def build_dimming_analysis(
    records: list[Row], undercurrent_params: Any, unrated_boxes: int | None = None, unrated_disabled: int | None = None,
    *, config: Row | None = None, cycle_context: Row | None = None,
) -> Row:
    """A single immutable snapshot supplies the distribution, estimates and cabinet comparison."""
    bands = undercurrent_param_bands(undercurrent_params)
    lamps = [r for r in records if r["rule_key"] == "under05"]
    cabinets = [{k: r.get(k) for k in ("event_id", "title", "rtu_code", "road", "original_setting",
                                        "recommendation", "evidence", "periodic")}
                for r in records if r["rule_key"] == "rating"]
    grouped: dict[str, list[Row]] = {}
    for row in lamps:
        key = row.get("band_key") or resolve_undercurrent_band(
            row.get("lamp_type_name"), row.get("rated_w"), undercurrent_params,
        )
        grouped.setdefault(key if key in bands else "unmapped", []).append(row)
    if "unmapped" in grouped:
        bands["unmapped"] = {"band_key": "unmapped", "label": "待核档位", "family": "unmapped",
                             "threshold_a": None, "reserve_pct": None}
    primary = max(bands, key=lambda k: len(grouped.get(k, []))) if lamps else None
    band_simulations: dict[str, Row] = {}
    for key, band in bands.items():
        rows = grouped.get(key, [])
        ranked = _rank_watts(rows)
        if rows and band["threshold_a"]:
            saved = config.get("threshold_a") if config and config.get("band_key") == key else None
            band_simulations[key] = _band_simulation(rows, band, ranked, saved)
        band.update(hit_count=len(rows), share_pct=round(len(rows) * 100 / len(lamps), 1) if lamps else 0,
                    is_primary=key == primary, wattage_buckets=_wattage_buckets(ranked, len(rows)))

    filters: list[Row] = [{"key": f"{w:g}", "label": f"{w:g}W", "count": n} for w, n in _rank_watts(lamps)[:5]]
    other = len(lamps) - sum(item["count"] for item in filters)
    if other:
        filters.append({"key": "other", "label": "其他瓦数或待核", "count": other})

    main = grouped[primary] if primary else []
    ranked = _rank_watts(main)
    primary_simulation = band_simulations.get(primary) if primary else None
    if primary_simulation is None:
        primary_simulation = _band_simulation(main, bands[primary] if primary else {}, ranked)
    cycle = _dimming_cycle(cycle_context) if cycle_context else None
    return {
        **({"cycle_context": cycle} if cycle else {}),
        "single_lamp_count": len(lamps), "cabinet_rating_count": len(cabinets), "cabinet_items": cabinets,
        "unrated_boxes": unrated_boxes, "unrated_disabled": unrated_disabled,
        "unrated_active_boxes": max(0, unrated_boxes - unrated_disabled)
        if unrated_boxes is not None and unrated_disabled is not None else None,
        "bands": list(bands.values()), "primary_band_key": primary, "wattage_filters": filters,
        "primary_top2_wattages": [f"{w:g}W" for w, _ in ranked[:2]],
        "primary_top2_share_pct": round(sum(n for _, n in ranked[:2]) * 100 / len(main), 1) if main else None,
        "band_simulations": band_simulations, **primary_simulation,
    }


def _target_band(analysis: Row, key: str | None) -> Row:
    return next((band for band in analysis.get("bands", []) if band["band_key"] == key), Row())


def _target_floors(records: list[Row], band: Row) -> Row:
    rows = [r for r in records if r["rule_key"] == "under05" and r.get("band_key") == band.get("band_key")]
    return _floor_mode(_rank_watts(rows), band.get("threshold_a"))


def validate_dimming_config(config: Row, analysis: Row, records: list[Row]) -> Row:
    key = config.get("band_key") or analysis["primary_band_key"]
    band = _target_band(analysis, key)
    if not band.get("hit_count") or key == "unmapped":
        raise SmartLightError("当前档位没有可核实的误报记录，请刷新后重选。")
    mode = config.get("mode")
    # Pin the actual band so a different leading band tomorrow cannot inherit this setting.
    saved: Row = {"mode": mode, "band_key": key}
    if mode == "global":
        cand = reading(config.get("threshold_a"))
        if not band["threshold_a"] or not cand or not 0 < cand <= 50 or cand >= band["threshold_a"]:
            raise SmartLightError("请选择低于现行下限的阈值后再应用。")
        saved["threshold_a"] = cand
    elif mode == "pct":
        if band["reserve_pct"] is None:
            raise SmartLightError("所选档位未配置预留百分比，暂不能启用百分比模式。")
    elif mode == "dim_floor":
        if not _target_floors(records, band)["clearable_count"]:
            raise SmartLightError("当前没有可通过提高最低调光消除的灯具瓦数。")
    else:
        raise SmartLightError("请选择有效的单灯欠流处理方式。")
    return saved


BUFFER_PRESETS = (10, 15, 25)
DELAY_PRESETS = (10, 15, 20, 25)


def rule_changes(
    group: str, config: Row, restore: bool, current: dict[str, Row], records: list[Row],
) -> dict[str, Row | None]:
    """Validate the complete selection before modifying any of the underlying switches."""
    keys = NOISE_GROUPS.get(group, (group,))
    window = group == "switch_window" or group in NOISE_GROUPS["switch_window"]
    cfg = {k: v for k, v in config.items() if v is not None}
    if group == "sunrise_daylit" and set(cfg) == {"delay_min"} and cfg["delay_min"] in DELAY_PRESETS:
        return {group: None if restore else cfg}
    field = "box_codes" if window or group == "early_shutoff" else "event_ids"
    if not window and group not in {"ledger", "empty_circuit", "overcurrent_mismatch", "early_shutoff",
                                    "orphan_ledger", "lit_stale"}:
        raise SmartLightError("该项目不支持此设置。")
    if not cfg or set(cfg) - ({field, "buffer_min"} if window else {field}):
        raise SmartLightError("请选择当前项目支持的配置。")
    buffer = cfg.get("buffer_min")
    if window and buffer is not None and buffer not in BUFFER_PRESETS:
        raise SmartLightError("请选择有效的缓冲时间。")
    if field not in cfg:
        return {key: None if restore else {"buffer_min": buffer, "all_in_window": True} for key in keys}
    chosen = set(cfg[field])
    column = "rtu_code" if window or group == "early_shutoff" else "event_id"
    valid = {key: {r[column] for r in records if r["rule_key"] == key and r.get(column)} for key in keys}
    if not chosen or chosen.difference(*valid.values()):
        raise SmartLightError("所选告警或配电箱已不在此项可处理清单，请刷新后核实。")
    changes: dict[str, Row | None] = {}
    for key in keys:
        old = current.get(key)
        selected = chosen & valid[key]
        if not selected and (not window or old is None or buffer is None):
            continue
        if old is None and restore:
            continue
        all_selected = old is not None and (not old or old.get("all_in_window"))
        minutes = buffer or (old or {}).get("buffer_min", 25)
        if all_selected and not restore:
            if window:
                changes[key] = {"buffer_min": minutes, "all_in_window": True}
            continue
        ids = valid[key] if all_selected else set((old or {}).get(field, []))
        ids = ids - selected if restore else ids | selected
        changes[key] = ({field: sorted(ids), **({"buffer_min": minutes} if window else {})} if ids else None)
    return changes


def is_plan_record_resolved(
    record: Row, calibrated: set[str], calibration_configs: dict[str, Row], dimming_analysis: Row | None = None,
) -> bool:
    if record.get("circuit_resolved"):
        return True
    key = record["rule_key"]
    if key not in calibrated:
        return False
    cfg = calibration_configs.get(key)
    if not cfg:
        return True
    if key in NOISE_GROUPS["switch_window"]:
        diff = record.get("diff_min")
        return bool(diff is not None and diff <= cfg["buffer_min"]
                    and (cfg.get("all_in_window") or record["rtu_code"] in cfg.get("box_codes", [])))
    if key == "sunrise_daylit":
        delay = record.get("after_off_min")
        return delay is not None and delay <= cfg["delay_min"]
    if key == "early_shutoff":
        return record["rtu_code"] in cfg["box_codes"]
    if key != "under05":
        return record["event_id"] in cfg["event_ids"]
    analysis = dimming_analysis or {}
    target = cfg.get("band_key") or analysis.get("primary_band_key")
    if not target or record.get("band_key") != target:
        return False
    if cfg["mode"] == "global":
        limit, cand = reading(record.get("threshold_a")), reading(cfg.get("threshold_a"))
        if limit is None or cand is None or cand >= limit:
            return False
        eff = _effective_current(record, limit)
        return eff is None or eff > cand
    if cfg["mode"] == "pct":
        band = _target_band(analysis, target)
        return _pct_clears(record, band.get("reserve_pct"), reading(record.get("threshold_a", band.get("threshold_a"))))
    if cfg["mode"] == "dim_floor":
        watts = _watts(record)
        simulation = analysis.get("band_simulations", {}).get(target)
        if simulation is None:
            simulation = analysis if target == analysis.get("primary_band_key") else {}
        return any(item["above_threshold"] and item["watts"] == watts
                   for item in simulation.get("dim_floor_mode", {}).get("items", []))
    return False


def _amps(value: float) -> str:
    return (f"{value:.2f}" if round(value, 2) == value else str(value)) + "A"


def _dimming_status(analysis: Row, hits: list[Row], calibrated: set[str], cfg: Row) -> None:
    count = sum(r["resolved"] for r in hits if r["rule_key"] == "rating")
    analysis["applied_1b"] = {"applied": "rating" in calibrated, "resolved_count": count,
                              "remaining_count": analysis["cabinet_rating_count"] - count}
    analysis["applied_1a"] = None
    if "under05" not in calibrated:
        return
    mode = cfg.get("mode", "all")
    band = _target_band(analysis, cfg.get("band_key") or analysis["primary_band_key"]) if cfg else {}
    label = band.get("label")
    pct = band.get("reserve_pct")
    summary = "工作台已处理整项"
    if mode == "global":
        summary = f"方案一：{label} 电流下限调至 {_amps(cfg['threshold_a'])}"
    elif mode == "pct":
        summary = f"方案二：{label} 按额定电流的 " + (f"{pct:g}%" if pct is not None else "未配置")
    elif mode == "dim_floor":
        summary = f"方案三：{label} 提高小瓦数灯最低亮度"
    count = sum(r["resolved"] for r in hits if r["rule_key"] == "under05")
    analysis["applied_1a"] = {
        "mode": mode, "band_key": band.get("band_key"), "band_label": label,
        "threshold_a": cfg.get("threshold_a"), "reserve_pct": pct, "summary": summary,
        "resolved_count": count, "remaining_count": analysis["single_lamp_count"] - count,
    }


def _noise_boxes(hits: list[Row], early: bool, configs: dict[str, Row]) -> list[Row]:
    grouped: dict[str, list[Row]] = {}
    for row in hits:
        grouped.setdefault(row["rtu_code"], []).append(row)
    boxes: list[Row] = []
    for code, rows in grouped.items():
        first = rows[0]
        done = sum(r["resolved"] for r in rows)
        box: Row = {
            "rtu_code": code, "cabinet_name": first.get("cabinet_name") or "配电箱",
            "road": "、".join(dict.fromkeys(r["road"] for r in rows if r.get("road"))),
            "alarm_count": len(rows), "resolved_count": done, "applied": done == len(rows),
            "event_ids": [r["event_id"] for r in rows],
        }
        if early:
            batches = Counter((r["shutoff_time"], r["plan_ref"], r["early_min"]) for r in rows)
            box["batches"] = [{"shutoff_time": stamp, "plan_ref": ref, "early_min": minutes, "count": count}
                              for (stamp, ref, minutes), count in batches.items()]
            box.update(shutoff_time=first["shutoff_time"], plan_ref=first["plan_ref"], early_min=first["early_min"],
                       lamp_count=len(rows), action_note=first["recommendation"],
                       poles=[{"event_id": r["event_id"], "pole_code": r["device_code"],
                               "title": r["title"], "evidence": r["evidence"]} for r in rows])
        else:
            diffs = [r["diff_min"] for r in rows if r.get("diff_min") is not None]
            box.update(min_diff_min=min(diffs, default=None), max_diff_min=max(diffs, default=None),
                       window_label="、".join(dict.fromkeys(r["window_label"] for r in rows)),
                       evidence_summary=first["evidence"], recommendation=first["recommendation"],
                       applied=any(r["resolved"] or code in configs.get(r["rule_key"], {}).get("box_codes", [])
                                   for r in rows))
        boxes.append(box)
    return boxes


def _card_analysis(group: str, hits: list[Row], configs: dict[str, Row], settings: Row) -> Row:
    info: Row = {"kind": group, "total_count": len(hits), "done_count": sum(r["resolved"] for r in hits)}
    if group in {"ledger", "orphan_ledger"}:
        field, names = ("ledger_sub", ("2A", "2B", "2C")) if group == "ledger" else ("orphan_sub", ("7A", "7B"))
        for code in names:
            subset = [r for r in hits if r.get(field) == code]
            info[f"sub_{code.lower()}_count"] = len(subset)
            info[f"done_{code.lower()}"] = sum(r["resolved"] for r in subset)
        if group == "ledger":
            info["wiring_count"] = sum(r.get("ledger_kind") == "wiring" for r in hits)
    elif group == "lit_stale":
        counts = Counter(r.get("alarm_type") or r.get("alarm_name") for r in hits)
        info["alarm_types"] = [{"name": name, "count": count} for name, count in counts.most_common()]
    elif group in {"switch_window", "early_shutoff"}:
        info["boxes"] = _noise_boxes(hits, group == "early_shutoff", configs)
        if group == "switch_window":
            info["presets"] = list(BUFFER_PRESETS)
            info["selected_buffer_min"] = next((configs[k]["buffer_min"] for k in NOISE_GROUPS[group]
                                                 if configs.get(k, {}).get("buffer_min")), 25)
    elif group == "sunrise_daylit":
        info.update({k: settings.get(k) for k in ("grey_zone_min", "daylit_delay_min", "daylit_delay_enabled")})
        info["presets"] = list(DELAY_PRESETS)
        info["applied_delay_min"] = configs.get(group, {}).get("delay_min")
        counts_by_delay: list[Row] = []
        for delay in DELAY_PRESETS:
            count = sum(r["after_off_min"] <= delay for r in hits)
            counts_by_delay.append({"delay_min": delay, "can_count": count, "over_count": len(hits)-count})
        info["preset_counts"] = counts_by_delay
        info["default_delay_min"] = next((p["delay_min"] for p in counts_by_delay
                                          if hits and p["can_count"] * 5 >= len(hits) * 4), 25 if hits else 15)
    return info


def noise_groups(
    records: list[Row], clusters: list[Row], calibrated: set[str], *, undercurrent_params: Any = None,
    unrated_boxes: int | None = None, unrated_disabled: int | None = None,
    calibration_configs: dict[str, Row] | None = None, settings: Row | None = None,
    cycle_context: Row | None = None,
) -> list[Row]:
    """Annotate response records once so all counts reflect the same per-event decisions."""
    configs = calibration_configs or {}
    cfg = configs.get("under05", {})
    retained: dict[str, list[Row]] = {group: [] for group in NOISE_GROUPS}
    for c in clusters:
        if c["kind"] not in ("lamp", "cabinet") or c.get("disposed") or c.get("recovered"):
            continue
        name = c.get("alarm_name") or c["title"].rsplit(" / ", 1)[-1]
        group = c.get("noise_keep") or _KEEP_GROUP.get(name)
        if group:
            retained[group].append({
                **{k: c.get(k) or "" for k in ("event_id", "title", "device_code", "rtu_code", "road", "evidence")},
                **({"evidence_detail": c["evidence_detail"]} if c.get("evidence_detail") else {}),
                "pole_code": c["device_code"] if c["kind"] == "lamp" and c.get("has_pole") else "",
                "reason": c.get("noise_keep_reason") or retention_reason({**c, "hitch_name": name}, None),
            })
    groups: list[Row] = []
    for group, keys in NOISE_GROUPS.items():
        hits = [r for r in records if r["rule_key"] in keys]
        analysis = None
        if group == "dimming":
            analysis = build_dimming_analysis(
                hits, undercurrent_params, unrated_boxes, unrated_disabled, config=cfg, cycle_context=cycle_context,
            )
        for row in hits:
            row["resolved"] = is_plan_record_resolved(row, calibrated, configs, analysis)
        done = sum(r["resolved"] for r in hits)
        periodic = sum(bool(r["periodic"]) for r in hits)
        groups.append({
            "group_key": group, "rule_keys": list(keys), "can_count": len(hits),
            "pending_count": len(hits) - done, "applied_count": done, "applied": calibrated.issuperset(keys),
            "active_count": len(hits) - periodic, "periodic_count": periodic,
            "keep_count": len(retained[group]), "keep_items": retained[group],
        })
        if analysis is not None:
            _dimming_status(analysis, hits, calibrated, cfg)
            groups[-1]["dimming_analysis"] = analysis
            groups[-1]["applied"] = (done == len(hits) and done > 0) or (calibrated.issuperset(keys) and not cfg)
        else:
            groups[-1]["applied"] = done == len(hits) if hits else calibrated.issuperset(keys)
            groups[-1]["card_analysis"] = _card_analysis(group, hits, configs, settings or {})
    return groups


def _fix(row: Row, key: str, threshold: float | None, daylit_note: str) -> tuple[str, str]:
    """Keep observed settings separate from recommendations that need field confirmation."""
    if key == "under05":
        watts = reading(row.get("rated_w"))
        before = f"额定 {watts:g}W" if watts and watts > 0 else "额定功率待核"
        action = "按实际调光档位复核单灯欠流下限，保留灭灯报警"
        if threshold is not None:
            before += f"，欠流下限 {threshold:g}A"
            dim = reading(row.get("dimming_value"))
            if dim and 0 < dim < 100:
                action = f"调光 {dim:g}% 时参考下限 {threshold * dim / 100:.3g}A，按稳定亮灯电流复核后设置"
        return before, action
    if key == "early_shutoff":
        return _off_reference(row), "校准配电箱时钟，统一配电箱与单灯关灯计划，核实是否提前拉闸"
    if key == "sunrise_daylit":
        return daylit_note, "核对回传时差，开启异常亮灯报警延时或延长关灯前后免报时段"
    if key == "orphan_ledger":
        return "单控未关联有效灯杆", ("待补绑，切勿删除，请核对灯杆归属" if row["orphan_sub"] == "7B"
                              else "待注销，须现场确认已拆除，仍在用请补绑")
    if key == "contactor_timing":
        return "关灯前仍在亮灯，接近关灯时报告失电", "校准箱内接触器与单灯时钟，按关灯时差与断电前亮灯证据复核"
    if key == "lit_stale":
        return "旧告警尚未关闭", "仅在工作台关闭已恢复旧告警"
    if key == "overcurrent_mismatch" and row.get("reference_w"):
        return f"台账 {row['rated_w']}W", f"核对这个单控实际控制了几盏灯，参考总功率 {row['reference_w']:g}W"
    name, detail = cabinet_description(row)
    before = detail or name
    if key == "rating":
        if row.get("timed_rating") is False:
            before += "未配置分时电流基准"
        return before, "按各调光时段的稳定电流补齐或修正基准，核对回路对应关系"
    if key == "timing":
        return before, "对照当地日出、日落和开关灯计划，复核瞬时欠流并校准时钟"
    if key == "empty_circuit":
        if row.get("ledger_kind") == "wiring":
            return before, "核查互感器采样与回路接线，不关闭电流保护"
        if before and "告警时" not in before and "空载" not in before:
            before = f"{before.rstrip('。')}（空载电流报警开启）。"
        return before, "核对回路接线和挂灯归属，仅对连续两夜确认空载的备用回路将额定电流归零并关闭电流报警"
    return before, row.get("tune_note") or "按近 48 小时稳定带载电流复核额定值，核对线路容量后再调整"


def noise_fix_rows(
    records: list[Row], node: str | None, dimming_config: Row | None = None, undercurrent_params: Any = None,
    calibration_configs: dict[str, Row] | None = None,
) -> list[list[str]]:
    labels = {
        "dimming": "调光欠流", "ledger": "回路和灯具台账", "switch_window": "开关灯缓冲",
        "early_shutoff": "校时与计划同步", "sunrise_daylit": "异常亮灯延时与关灯前后免报时段", "orphan_ledger": "清理设备台账",
    }
    if node is not None and node not in labels:
        raise SmartLightError("请选择需要修改原系统配置的项目。")
    cfg = dimming_config or {}
    band = undercurrent_param_bands(undercurrent_params).get(cfg.get("band_key", ""), {})
    floors = _target_floors(records, band) if cfg.get("mode") == "dim_floor" else {}

    configs = calibration_configs or {}
    calibrated = set(configs)

    def recommendation(row: Row) -> str:
        key = row["rule_key"]
        if key not in NOISE_GROUPS["dimming"]:
            status = "已处理" if is_plan_record_resolved(row, calibrated, configs) else "待处理"
            selected = configs.get(key, {})
            if key in NOISE_GROUPS["switch_window"]:
                if row.get("diff_min") is not None:
                    status += f"，偏差 {row['diff_min']:g} 分钟"
                if selected:
                    status += f"，缓冲 ±{selected['buffer_min']} 分钟"
            elif key == "early_shutoff":
                status += f"，{row['shutoff_time']} 拉闸，提前 {row['early_min']:g} 分钟"
            elif key == "sunrise_daylit":
                status += f"，关灯后 {row['after_off_min']:g} 分钟"
                if selected:
                    status += f"，延时 {selected['delay_min']} 分钟"
            elif key == "orphan_ledger":
                status += f"，单控 {row['controller_code']}"
            return f"{status}。{row['recommendation']}"
        if not band or row["rule_key"] != "under05" or row.get("band_key") != band["band_key"]:
            return row["recommendation"]
        label = band["label"]
        if cfg["mode"] == "global":
            limit = band["threshold_a"]
            if limit and cfg["threshold_a"] < limit:
                return f"原系统单灯欠流下限：{label} 由 {_amps(limit)} 改为 {_amps(cfg['threshold_a'])}"
            return f"{label} 现行下限已变化，请复核工作台目标 {_amps(cfg['threshold_a'])}"
        if cfg["mode"] == "pct":
            pct = band["reserve_pct"]
            return f"{label} 启用百分比模式，按额定电流的 {pct:g}% 设置" if pct is not None else "请先核实预留百分比"
        for item in floors["items"]:
            if item["above_threshold"] and item["watts"] == _watts(row):
                return f"{label} 提高最低调光至 {item['min_dimming_pct']}%，保持欠流下限"
        return "提高最低调光未覆盖该瓦数，请另行核查"

    return [
        [label, r["road"], r["rtu_code"], r["device_code"] if r["has_pole"] else "",
         r["title"].rsplit(" / ", 1)[0], r["alarm_name"], "夜间反复出现" if r["periodic"] else "当前仍在报警",
         r["original_setting"], recommendation(r), r["evidence"]]
        for group, label in labels.items() if node is None or group == node
        for r in records if r["rule_key"] in NOISE_GROUPS[group]
    ]


def retention_reason(row: Row, now: datetime | None) -> str:
    """Explain the existing decision while the original readings are still available."""
    if row.get("noise_keep_reason"):
        return str(row["noise_keep_reason"])
    name = row.get("hitch_name")
    group = row.get("noise_keep") or _KEEP_GROUP.get(name)
    if not group:
        return ""
    v, w = reading(row.get("voltage")), reading(row.get("active_power"))
    amps, rated = reading(row.get("lamp_isp")), reading(row.get("rated_w"))
    at, first = _stamp(row.get("sample_at")), _stamp(row.get("occur_time"))
    if group == "orphan_ledger":
        age = f"已持续 {duration(now - first)}" if first and now and now >= first else "时长待核"
        return f"未绑灯杆的单控告警{age}，涉及{name}，先排查现场安全风险再核实台账。"
    if group in {"switch_window", "early_shutoff", "sunrise_daylit"}:
        night = night_lighting_label(row) if group == "sunrise_daylit" else None
        timing, delta = (night, None) if night else clock_distance(row, sunrise_only=group == "sunrise_daylit")
        if row.get("safety_block") or row.get("later_dark"):
            return f"{timing}，同杆或同箱存在安全告警或后续灭灯证据，不能按时序误报消除。"
        if group == "sunrise_daylit":
            if night:
                return f"{night}，不属于清晨回传延迟，请核对控灯计划与配电箱状态。"
            if delta is not None and not -10 <= delta <= 25:
                return f"{timing}，非清晨回传延迟，请核对亮灯计划和时钟。"
            if row.get("blocking_box_alarms"):
                return f"{timing}，同一配电箱同时存在箱体告警（{row['blocking_box_alarms']}），不能按回传延迟消除，请先排查箱体状态。"
            return f"{timing}，未能确认首次和末次告警均在同一清晨关灯窗口，请核查是否常亮。"
        if group == "early_shutoff":
            if v is not None and v > 100 and w == 0:
                return f"{timing}，末次同臂带电但 0W，未确认断电前正常亮灯。"
            last = _stamp(row.get("last_seen_time")) or first
            if last and not time(5) <= last.time() < time(7, 30):
                early_time = night_lighting_label(row) or timing
                return f"{early_time}，非清晨关灯集中拉闸窗口，排查同箱失电。"
            if now and last and now - last > timedelta(hours=48):
                return f"{timing}，连片失电已超过 48 小时，请核对同期供电记录。"
            if row.get("blocking_box_alarms"):
                return f"{timing}，同一配电箱同时存在箱体告警（{row['blocking_box_alarms']}），不能按提前拉闸误报消除，请先排查箱体供电。"
            if delta is not None and delta < 0:
                return f"{timing}，未满足清晨集中提前拉闸消除条件，请核查配电箱连片失电。"
            return f"{timing}，缺少早于计划关灯或日出的可靠证据，请核查连片失电。"
        if delta is not None and abs(delta) > max(BUFFER_PRESETS):
            return f"{timing}，超出开关灯前后 {max(BUFFER_PRESETS)} 分钟的缓冲时间。"
        if delta is None:
            return f"{timing}，缺少可核对的关灯时刻，无法判定是否在缓冲时间内。"
        if row.get("blocking_box_alarms"):
            return f"{timing}，同一配电箱同时存在箱体告警（{row['blocking_box_alarms']}），不能按瞬时误报消除，请先排查箱体供电。"
        if not row.get("cut_samples"):
            return f"{timing}，断电前无有效亮灯巡测证据，不能按瞬时误报消除。"
        return f"{timing}，关灯前同臂带载或后续复亮核验未通过，请核查供电。"
    if group == "lit_stale":
        if row.get("is_online") == 0 or not at or (v is None and w is None):
            return "单控离线，无法确认恢复。" if row.get("is_online") == 0 else "无有效巡测记录，无法确认恢复。"
        if not first or at <= first:
            return "告警后未见更新的有效亮灯巡测，无法确认已恢复。"
        if v is not None and v > 100 and w == 0:
            return f"末次带电（{v:g}V）但功率 0W，末次巡测仍未复亮。"
        if v is not None and v <= 10 and w == 0:
            return f"末次 {v:g}V/0W，存在失电迹象，不能关闭告警。"
        if name == "超欠压故障" and v is not None and not 195 <= v <= 255:
            return f"末次电压 {v:g}V，未恢复至 195V 至 255V。"
        if row.get("dark_arm"):
            return "同杆还有灯臂带电但功率为零，不能关闭整杆告警。"
        if row.get("origin_tbl") == "live":
            return "原系统仍列为当前告警，不能作为旧告警关闭。"
        return f"告警后未见符合夜间复亮条件的有效巡测，末次上报 {at:%m-%d %H:%M}。"
    if name == "过流报警":
        power = f"{w:g}W" if w is not None else "功率待核"
        current = f"{amps:g}A" if amps is not None else "电流待核"
        baseline = f"额定 {rated:g}W" if rated and rated > 0 else "额定功率待核"
        return f"实测 {power}（{current}）对比{baseline}，电流不够稳定或偏高，不能只改台账，需现场排查线路是否过载。"
    if name == "欠流报警":
        if not at or amps is None or w is None or v is None:
            return "缺少该灯臂的监测时间或完整读数，无法确认调光后是否正常亮灯。"
        if (first and at < first - timedelta(minutes=5)) or (now and at > now + _CLOCK_LEAD):
            return f"巡测 {at:%m-%d %H:%M:%S} 与告警核验窗口不符，请复核设备时钟。"
        return f"末次 {v:g}V / {amps:g}A / {w:g}W，未确认调光后正常亮灯，请核查灯臂与线路。"
    _, location = cabinet_description(row)
    reason = "未确认空载或稳定负载，请检查回路接线与台账。" if group == "ledger" else "未确认由调光引起，请核查负载与分时基准。"
    return (location or f"{name}，") + reason


_STALE = {
    "htch007": "灯源异常灭灯", "htch019": "灯源故障", "htch074": "进缆无电故障",
    "htch075": "超欠压故障", "htch028": "不在线", "htch045": "不在线（连续）",
}
_BLOCKED = {"htch052", "htch047", "htch049", "htch050"}
_UNDERCURRENT_CAB_BLOCK_WORDS = (
    "漏电", "触电", "接地", "停电", "断电", "无电", "失电", "欠压", "过压", "缺相", "短路", "跳闸",
)
_CLOCK_LEAD = timedelta(minutes=10)


def _off_times(row: Row) -> list[tuple[time, str]]:
    times: list[tuple[time, str]] = []
    for field, label in (("alarm_sunrise", "日出"), ("planned_off", "计划关灯")):
        raw = str(row.get(field) or "").strip()
        if not re.fullmatch(r"0?[5-9]:[0-5][0-9](:[0-5][0-9](\.[0-9]+)?)?", raw):
            continue
        clock = time.fromisoformat("0" + raw if raw[1] == ":" else raw)
        if clock <= time(9):
            times.append((clock, label))
    return times


def _off_reference(row: Row) -> str:
    return "，".join(f"{label} {clock:%H:%M}" for clock, label in _off_times(row)) or "计划关灯和日出时刻待核实"


def _supply_batches(rows: list[Row], now: datetime, archived: set[str]) -> dict[str, tuple[datetime, int]]:
    """Count distinct active events in one cabinet and calendar minute, before any rule claims them."""
    batches: dict[tuple[str, datetime], set[str]] = {}
    for row in rows:
        if row.get("hitch_dic_id") != "htch074" or row.get("hitch_name") != "进缆无电故障":
            continue
        aid = str(row["alarm_id"])
        code = str(row.get("rtu_code") or "").strip()
        first = _stamp(row.get("occur_time"))
        last = _stamp(row.get("last_seen_time") or row.get("occur_time"))
        if (not code or row.get("has_pole") is not True or not last or not first or first > last
                or last > now or row.get("disabled") or row.get("bucket") == "disabled"
                or aid in archived or f"LAMP-{aid}" in archived):
            continue
        batches.setdefault((code, last.replace(second=0, microsecond=0)), set()).add(aid)
    return {aid: (minute, len(ids)) for (_, minute), ids in batches.items() if len(ids) >= 5 for aid in ids}


def _sunrise_daylit(row: Row, first: datetime, now: datetime) -> tuple[str, str] | None:
    last = _stamp(row.get("last_seen_time"))
    times = _off_times(row)
    if (not times or not last or row.get("has_pole") is not True or row.get("safety_block")
            or row.get("hitch_name") != "灯源异常亮灯" or not now - timedelta(hours=48) <= first <= last <= now
            or first.date() != last.date() or last.hour >= 8):
        return None
    clock, label = max(times)
    base = datetime.combine(last.date(), clock)
    if not base - timedelta(minutes=10) <= first <= last <= base + timedelta(minutes=25):
        return None
    row.update(after_off_min=round(max(0, (last - base).total_seconds()) / 60, 1),
               alarm_time=f"{last:%H:%M:%S}", off_ref=f"{label} {clock:%H:%M}")
    minutes = abs((first - base).total_seconds()) / 60
    return "sunrise_daylit", (
        f"{first:%m-%d %H:%M:%S} 报警，{last:%H:%M:%S} 末次刷新，距{label} {clock:%H:%M} 仅 {minutes:.1f} 分钟。"
        "原系统的关灯前后免报时段与亮灯延时未覆盖本次报警，请核对关灯回传时差。"
    )


def maintenance_eligible(row: Row, now: datetime | None, blocked: set[str]) -> bool:
    """Silence alone is not proof of seven days offline: require the controller's own status and timestamp."""
    pole = row.get("lamp_post_code")
    last = _stamp(row.get("sample_at"))
    first = _stamp(row.get("occur_time"))
    return bool(now and first and last and pole and pole not in blocked and row.get("alone_lamp_id")
                and row.get("hitch_dic_id") in {"htch028", "htch045"} and row.get("is_online") == 0
                and row.get("dark_arm") is False and row.get("hitch_name") in {"不在线", "不在线（连续）"}
                and max(first, last) <= now - timedelta(days=7))


def _cut_reference(row: Row, now: datetime) -> tuple[datetime, datetime, str] | None:
    last = _stamp(row.get("last_seen_time"))
    if (not last or not row.get("alone_lamp_id") or row.get("hitch_dic_id") != "htch074"
            or not now - timedelta(hours=48) <= last <= now or not 4 <= last.hour < 9):
        return None
    refs: list[tuple[datetime, str]] = []
    for field, label in (("planned_off", "计划关灯"), ("alarm_sunrise", "日出")):
        raw = str(row.get(field) or "")
        if not re.fullmatch(r"[0-9]{1,2}:[0-5][0-9](:[0-5][0-9])?", raw):
            continue
        hour, minute, *seconds = map(int, raw.split(":"))
        if 4 <= hour < 9:
            ref = last.replace(hour=hour, minute=minute, second=seconds[0] if seconds else 0, microsecond=0)
            if abs(last - ref) <= timedelta(minutes=max(BUFFER_PRESETS)):
                refs.append((ref, label))
    if not refs:
        return None
    ref, label = min(refs, key=lambda pair: abs(last - pair[0]))
    return last, ref, label


def cut_window(row: Row, now: datetime) -> datetime | None:
    match = _cut_reference(row, now)
    return match[0] if match else None


def _cut_buffer(row: Row, now: datetime) -> tuple[str, str] | None:
    match = _cut_reference(row, now)
    if not match:
        return None
    last, ref, label = match
    first = _stamp(row.get("occur_time"))
    if (not first or first > last or row.get("hitch_name") != "进缆无电故障" or row.get("dark_arm") is not False
            or row.get("safety_block") or row.get("later_dark")):
        return None
    samples = [p for p in row.get("cut_samples", []) if (at := _stamp(p.get("cop_date")))
               and last - timedelta(minutes=25) <= at < last]
    if not samples:
        return None
    point = max(samples, key=lambda p: p["cop_date"])
    at = _stamp(point["cop_date"])
    v, w = reading(point.get("voltage")), reading(point.get("active_power"))
    if (not at or not v or not 180 <= v <= 255 or not w or w < 5 or (reading(point.get("is_switch_on")) or 0) <= 0
            or sum(p["cop_date"] == point["cop_date"] for p in samples) != 1):
        return None
    start = _stamp(row.get("night_start"))
    current = _stamp(row.get("sample_at"))
    if start and start > last and (not current or not start <= current <= now
                                  or not 180 <= (reading(row.get("voltage")) or 0) <= 255
                                  or (reading(row.get("active_power")) or 0) < 5
                                  or (reading(row.get("is_switch_on")) or 0) <= 0):
        return None
    diff = round(abs((last - ref).total_seconds()) / 60, 1)
    row.update(diff_min=diff, window_label="清晨关灯前提前断电" if last < ref else "清晨关灯过渡断电")
    return "contactor_timing", (f"{last:%m-%d %H:%M:%S} 刷新，距{label} {ref:%H:%M} 相差 {diff:g} 分钟。"
                                f"同臂关灯前 {at:%H:%M:%S} 仍亮，{v:g}V / {w:g}W。建议核对接触器与单灯时钟。")


def _lit_stale(row: Row, first: datetime) -> tuple[str, str] | None:
    kind = row.get("hitch_dic_id")
    if row.get("origin_tbl") != "report" or kind not in _STALE or _STALE[kind] != row.get("hitch_name"):
        return None
    at = _stamp(row.get("sample_at"))
    start, end = _stamp(row.get("night_start")), _stamp(row.get("night_end"))
    v, w = reading(row.get("voltage")), reading(row.get("active_power"))
    if (not at or not start or not end or not start <= at <= end or at <= first
            or not row.get("alone_lamp_id") or row.get("dark_arm") is not False
            or not v or not (195 if kind == "htch075" else 180) <= v <= 255 or not w or w < 5
            or (reading(row.get("is_switch_on")) or 0) <= 0):
        return None
    if kind in {"htch028", "htch045"} and row.get("is_online") != 1:
        return None
    row.update(lit_sample_at=f"{at:%Y-%m-%d %H:%M:%S}", lit_v=v, lit_w=w)
    return "lit_stale", f"同臂 {at:%Y-%m-%d %H:%M:%S} 已亮灯，{v:g}V / {w:g}W。建议根据亮灯记录关闭旧告警。"


def _supply_hit(row: Row, first: datetime, now: datetime) -> tuple[str, str] | None:
    """Prioritize measured shutoff evidence. Never clear a night-time burst as a recovered lamp."""
    if row.get("safety_block") or row.get("later_dark"):
        return None
    if buffered := _cut_buffer(row, now):
        return buffered
    last = _stamp(row.get("last_seen_time")) or first
    if not row.get("batch_evidence"):
        return _lit_stale(row, max(first, last))
    if not now - timedelta(hours=48) <= last <= now or not time(5) <= last.time() < time(7, 30):
        return None
    minute = last.replace(second=0, microsecond=0)
    clocks = _off_times(row)
    if not clocks:
        return None
    ref = datetime.combine(last.date(), clocks[-1][0])  # Prefer the actual plan over sunrise.
    if ref <= minute:
        return None
    row.update(shutoff_time=f"{minute:%H:%M}", plan_ref=_off_reference(row),
               early_min=round((ref - minute).total_seconds() / 60, 1))
    return "early_shutoff", (row["batch_evidence"] + f"较{clocks[-1][1]} {ref:%H:%M} 提前 {row['early_min']:g} 分钟。"
                             "请校准配电箱时钟，统一配电箱和单灯关灯计划。")


def _series(row: Row, first: datetime) -> tuple[list[Row], list[Row]]:
    start, end = _stamp(row.get("night_start")), _stamp(row.get("night_end"))
    if not start or not end:
        return [], []
    recent: dict[datetime, Row] = {}
    prior: list[Row] = []
    for p in row.get("samples", []):
        at = _stamp(p.get("cop_date"))
        if at and max(start, first) <= at <= end:
            if at in recent and recent[at] != p:
                return [], []
            recent[at] = p
        elif at and at < start:
            prior.append(p)
    times = sorted(recent)[-3:]
    if (len(times) < 3 or times[-1] - times[0] < timedelta(minutes=10)
            or end - times[-1] > timedelta(minutes=45)):
        return [], []
    return [recent[t] for t in times], prior


def _steady_lamp(row: Row, first: datetime) -> tuple[str, str] | None:
    # A different arm's zero-watt fault remains independently actionable.
    if row.get("hitch_dic_id") != "htch002" or row.get("hitch_name") != "过流报警":
        return None
    samples, _ = _series(row, first)
    rated = reading(row.get("rated_w"))
    if not samples or not rated or rated <= 0 or not row.get("alone_lamp_id"):
        return None
    if _stamp(row.get("sample_at")) != _stamp(samples[-1]["cop_date"]):
        return None
    watts: list[float] = []
    amps: list[float] = []
    for p in [*samples, row]:
        v = reading(p.get("voltage")) or 0
        a = reading(p.get("lamp_isp")) or 0
        w = reading(p.get("active_power")) or 0
        if (not 180 <= v <= 255 or a <= 0 or not 0.75 <= w / (v * a) <= 1.05
                or w < 1.5 * rated or (reading(p.get("is_switch_on")) or 0) <= 0):
            return None
        watts.append(w)
        amps.append(a)
    if max(watts) > min(watts) * 1.15 or max(amps) > min(amps) * 1.15:
        return None
    dim = reading(samples[-1].get("dimming"))
    if not dim or not 0 < dim <= 100 or any(s.get("dimming") != dim for s in samples):
        return None
    full = median(watts[:3]) * 100 / dim
    multiples = round(full / rated)
    if not 2 <= multiples <= 6 or abs(full / (multiples * rated) - 1) > 0.15:
        return None
    reference = multiples * rated
    row["reference_w"] = reference
    at = str(row["sample_at"])[:19].replace("T", " ")
    return "overcurrent_mismatch", (
        f"近 3 次负载稳定，调光 {dim:g}%，{at} 实测 {row['voltage']}V / {amps[-1]:g}A / {watts[-1]:g}W。"
        f"台账 {rated:g}W，折算接近 {multiples} 倍。推荐参考功率 {reference:g}W，请核对这个单控实际控制了几盏灯。"
    )


def _circuit_sample(sample: Row, address: str) -> tuple[float, float] | None:
    branch, phase, number = address.split("-")
    columns = [str(sample.get(k) or "").split(",") for k in (
        "road_ids", "road_realy_ids", "road_power_types", "road_isps", "road_rating_isps",
    )]
    if len({len(c) for c in columns}) != 1:
        return None
    hits = [(reading(i), reading(r)) for n, b, ph, i, r in zip(*columns, strict=True)
            if (n.strip(), b.strip(), ph.strip()) == (number, branch, phase)]
    if len(hits) != 1 or not 180 <= (reading(sample.get("u_" + phase.lower())) or 0) <= 255:
        return None
    amps, rated = hits[0]
    return (amps, rated) if amps is not None and amps >= 0 and rated is not None else None


def _circuit_rule(row: Row, first: datetime, loads: list[Row]) -> tuple[str, str] | None:
    kind = row.get("hitch_dic_id")
    if kind not in {"htch017", "htch068", "htch069"}:
        return None
    name = {"htch017": "回路断路", "htch068": "回路过电流", "htch069": "回路欠电流"}[kind]
    intro = str(row.get("hitch_intro") or "").replace("（", "(").replace("）", ")")
    if row.get("hitch_name") != name or not intro.startswith(name + "(") or not intro.endswith(")"):
        return None
    recent, prior = _series(row, first)
    notes: list[str] = []
    wiring = False
    adjustments: list[str] = []
    for part in re.split("[,，]", intro[len(name) + 1:-1]):
        match = re.fullmatch(r"\s*(\d+-[ABC]-\d+)\s*(?:\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?))?\s*", part)
        if not match:
            return None
        address = match[1]
        loc = circuit_location(address)
        targets = [r for r in loads if r["address"] == address]
        if len(targets) != 1 or targets[0].get("lost"):
            return None
        load = targets[0]
        heads, lit = load["heads"], load["lit"]
        if heads and kind != "htch068":
            if lit * 5 < 4 * heads or load.get("dark"):
                return None
            wiring = True
            notes.append(f"{loc}告警后 {lit}/{heads} 盏亮灯，请复核采样和回路对应关系")
            continue
        measurements = [_circuit_sample(s, address) for s in recent]
        if row.get("relay_patrol_fresh"):
            measurements.append(_circuit_sample(row, address))
        if not recent or None in measurements:
            return None
        amps = [x[0] for x in measurements if x]
        if kind == "htch068":
            if not match[2] or not 0 < float(match[3]) < float(match[2]) or load.get("dark"):
                return None
            rated = float(match[3])
            if (min(amps) < rated * 1.3 or max(amps) > min(amps) * 1.15
                    or any(x and abs(x[1] - rated) > 0.01 for x in measurements)):
                return None
            adjustments.append(f"{loc} 参考 {median(amps[:3]) * 1.12:.2f}A")
            notes.append(f"{loc}近 3 次稳定，末次 {amps[-1]:g}A，额定 {rated:g}A，请按近 48 小时监测记录调整额定电流")
        else:
            if load.get("declared_heads") or load.get("declared_poles") or any(amps):
                return None
            # Missing lamp bindings are common. Do not mask a line that was recently carrying load.
            previous = [_circuit_sample(p, address) for p in prior]
            if len(previous) < 2 or any(not p or p[0] != 0 for p in previous):
                return None
            notes.append(f"{loc}未接灯，近 3 次及前夜同期均为 0A")
    if adjustments:
        row["tune_note"] = "，".join(adjustments) + "（取近 3 次电流读数的中间值，再增加 12%），请先核实线路容量和调光时段"
    if wiring:
        # A mixed event must never offer to mute the entire circuit list.
        row["ledger_kind"] = "wiring"
    elif kind != "htch068":
        notes.append("建议核对备用回路并屏蔽空载告警")
    return ("overcurrent_mismatch" if kind == "htch068" else "empty_circuit"), "。".join(notes) + "。"


def _lamp(
    row: Row, start: datetime, now: datetime, params: dict[str, float], configured: float | None,
) -> tuple[str, str] | None:
    sample = _stamp(row.get("sample_at"))
    volts = reading(row.get("voltage"))
    watts = reading(row.get("active_power"))
    amps = reading(row.get("lamp_isp"))
    rated = reading(row.get("rated_w"))
    # Preserve the existing admission test. Only a verified band may supply a displayed limit.
    threshold = undercurrent_threshold(row.get("lamp_type_name"), rated, params)
    # Low nameplate power alone cannot prove that a lamp was on.
    if (not sample or not start - timedelta(minutes=5) <= sample <= now + _CLOCK_LEAD
            or not volts or not 180 <= volts <= 255
            or not amps or not (0 < amps <= threshold or 0 < amps < 0.5) or not watts or watts <= 5
            or (reading(row.get("is_switch_on")) or 0) <= 0):
        return None
    label = f"额定 {rated:g}W，" if rated and rated > 0 else ""
    age = "记录已超过36小时，请复核新巡测。" if now - sample > timedelta(hours=36) else ""
    state = "巡测正常带载，欠流档位或下限待核。"
    if configured is not None:
        comparison = "触发" if amps <= configured else "已回升高于"
        state = f"{comparison}现行欠流阈值 {configured:g}A 且正常带载。"
    extras = "".join(f"、{item}" for item in lamp_extras(row))
    return "under05", (
        f"{label}末次巡测 {sample:%Y-%m-%d %H:%M:%S}，{volts:g}V、{watts:g}W、{amps:g}A{extras}，{state}{age}"
    )


def _box(row: Row, start: datetime, loads: list[Row]) -> tuple[str, str] | None:
    name = row["hitch_name"]
    if name not in {"相欠电流", "回路欠电流"}:
        return None
    clock = start.time()
    sunset = None
    try:
        sunset = time.fromisoformat(str(row.get("sunset")))
        evening = abs(start - datetime.combine(start.date(), sunset)) <= timedelta(minutes=10)
    except ValueError:
        evening = False
    try:
        sunrise = time.fromisoformat(str(row.get("sunrise")))
    except ValueError:
        sunrise = None
    # Legacy snapshots without a sunrise column retain their prior partition only.
    morning = (abs(start - datetime.combine(start.date(), sunrise)) <= timedelta(minutes=max(BUFFER_PRESETS))
               if sunrise else "sunrise" not in row and time(6, 53) <= clock < time(7, 11))
    transition = morning or evening
    if not transition and (name != "回路欠电流" or (sunrise or time(6, 53)) <= clock < time(20)):
        return None

    # Reject the entire record if even one addressed circuit has contradictory evidence.
    intro = str(row.get("hitch_intro") or "").replace("（", "(").replace("）", ")")
    if not intro.startswith(name + "(") or not intro.endswith(")"):
        return None
    lit_majority = True
    for part in re.split("[,，]", intro[len(name) + 1:-1]):
        match = re.fullmatch(r"\s*(\d+-[ABC]-\d+|[ABC])\s*\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*", part)
        if not match or not 0 < float(match[2]) < float(match[3]):
            return None
        addr = match[1]
        if (len(addr) == 1) != (name == "相欠电流"):
            return None
        linked = [r for r in loads if r["address"] == addr or f"-{addr}-" in r["address"]]
        if any(r["lost"] or (r.get("dark") or 0) * 2 >= max(1, r["heads"]) for r in linked):
            return None
        if row.get("night_start") and not transition and any(r["heads"] and not r["lit"] for r in linked):
            return None
        if not linked or any(r["lit"] * 2 <= r["heads"] for r in linked):
            lit_majority = False
    _, detail = cabinet_description(row)
    if transition:
        window = "日落开灯过渡欠流" if evening else "清晨关灯过渡欠流"
        period = "日落开灯过渡时段" if evening else "清晨关灯过渡时段"
        ref = sunset if evening else sunrise
        row["window_label"] = window
        if ref:
            row["diff_min"] = round(abs((start - datetime.combine(start.date(), ref)).total_seconds()) / 60, 1)
            period += f"（参考 {ref:%H:%M}）"
        return "timing", f"{detail}发生在{period}，请核对单灯与箱体开关时序。"
    if row.get("timed_rating") is False or lit_majority:
        reason = "该箱未配分时段额定电流" if row.get("timed_rating") is False else "各告警回路均有过半灯具在告警后带电亮灯"
        return "rating", f"{detail}{reason}，请核对调光档位与告警基准。"
    return None


def separate_plan_alarms(
    rows: list[Row], *, cabinet: bool, periodic: bool, snapshot_at: Any, loads: dict[str, list[Row]],
    archived: set[str], outages: dict[str, list[Row]], matches: list[Row],
    cabinet_alarms: dict[str, list[Row]] | None = None,
    undercurrent_params: Any = None, daylit_note: str = "",
) -> list[Row]:
    """Partition before correlation so independent fault counts exclude threshold matches."""
    params = parse_undercurrent_params(undercurrent_params)
    now = _stamp(snapshot_at)
    remaining: list[Row] = []
    active_lamps = not cabinet and not periodic
    batches = _supply_batches(rows, now, archived) if active_lamps and now else {}
    for row in rows:
        aid = str(row["alarm_id"])
        start = _stamp(row.get("occur_date" if cabinet else "occur_time"))
        code = str(row.get("rtu_code") or "").strip()
        name = str(row.get("hitch_name") or "单灯故障")
        kind = row.get("hitch_dic_id")
        orphan = active_lamps and row.get("has_pole") is False
        if (not now or not start or start > now + _CLOCK_LEAD or row.get("disabled") or row.get("bucket") == "disabled"
                or aid in archived or (active_lamps and f"LAMP-{aid}" in archived)
                or (periodic and (f"REC-{aid}" in archived or now - start > timedelta(hours=36)))):
            remaining.append(row)
            continue
        if orphan and (kind in {"htch002", "htch047", "htch049", "htch050"} or row.get("safety_block")
                       or any(word in name for word in ("漏电", "触电", "接地", "过流", "过电流", "短路"))):
            row["noise_keep"] = "orphan_ledger"
            remaining.append(row)
            continue
        if (kind in _BLOCKED or "漏电" in name or ("异常亮灯" in name and kind != "htch006")
                or (not code and not orphan)):
            remaining.append(row)
            continue
        batch = batches.get(aid)
        if batch:
            minute, count = batch
            row["noise_keep"] = "early_shutoff"
            row["batch_evidence"] = f"同箱共 {count} 盏灯在 {minute:%m-%d %H:%M} 同步报进缆无电。{_off_reference(row)}。"
        # A later daytime outage cannot explain an earlier, already inactive night record.
        end = max(start, _stamp(row.get("last_seen_time") or row.get("last_date")) or start) if periodic else now
        others = [c for c in outages.get(code, []) if c["alarm_id"] != aid
                  and (_stamp(c.get("occur_date")) or start) <= end]
        threshold = None
        band = "unmapped"
        if kind == "htch006" and not (orphan and (row.get("orphan_controller") or row.get("lamp_post_code"))):
            if active_lamps and code and others:
                row["blocking_box_alarms"] = "、".join(sorted({str(c.get("hitch_name") or "箱体告警") for c in others}))
            hit = _sunrise_daylit(row, start, now) if active_lamps and not others and code else None
        elif orphan:
            controller = row.get("orphan_controller") or row.get("lamp_post_code") or "编号待核"
            sample = _stamp(row.get("sample_at"))
            volts, watts = reading(row.get("voltage")), reading(row.get("active_power"))
            recent = bool(sample and now - timedelta(days=7) <= sample <= now
                          and ((volts or 0) > 80 or (watts or 0) > 1))
            online = reading(row.get("is_online")) == 1
            bind = online or recent or name in {"欠流报警", "灯源异常亮灯", "超欠压故障"}
            row.update(controller_code=controller, orphan_sub="7B" if bind else "7A",
                       orphan_action_label="标为待补绑" if bind else "标为待注销")
            proof = "单控在线" if online else "近 7 天监测到有电" if recent else "有电压或电流告警" if bind else "未见近期在用证据"
            if sample:
                proof += f"，最近监测 {sample:%Y-%m-%d %H:%M}"
                if volts is not None:
                    proof += f"，{volts:g}V"
                if watts is not None:
                    proof += f"，{watts:g}W"
            age = f"已持续 {duration(now - start)}" if now >= start else "时间待核"
            hit = "orphan_ledger", f"单控编号 {controller}，未绑灯杆的单控告警{age}。{proof}，建议{row['orphan_action_label']}。"
        elif (not cabinet and name == "欠流报警" and kind in {None, "htch003"}
              and (not periodic or start.hour >= 17 or start.hour < 8)):
            # A circuit alarm alone cannot contradict a powered lamp. Check safety across the whole box.
            box_events = (cabinet_alarms if cabinet_alarms is not None else outages).get(code, [])
            risks = sorted({
                str(c.get("hitch_name") or "安全告警") for c in box_events
                if (not periodic or (_stamp(c.get("occur_date")) or start) <= end)
                and (c.get("hitch_dic_id") in _BLOCKED
                     or any(word in str(c.get("hitch_name")) for word in _UNDERCURRENT_CAB_BLOCK_WORDS))
            })
            if risks:
                row["noise_keep_reason"] = (
                    f"同一配电箱还有安全或供电告警（{'、'.join(risks)}），为防漏报不作误报处理，请先排查箱体风险。"
                )
                hit = None
            else:
                band = resolve_undercurrent_band(row.get("lamp_type_name"), row.get("rated_w"), params)
                threshold = params.get(f"htch003-{band}-current") if band != "unmapped" else None
                hit = _lamp(row, start, now, params, threshold)
        elif any(c["hitch_name"] != "回路断路" for c in others):
            if not cabinet:
                row["blocking_box_alarms"] = "、".join(sorted({str(c.get("hitch_name") or "箱体告警") for c in others}))
            hit = None
        elif cabinet:
            hit = _circuit_rule(row, start, loads.get(aid, []))
            if not hit and not others and row.get("hitch_dic_id") in {None, "htch069", "htch057"}:
                hit = _box(row, start, loads.get(aid, []))
            if row.get("configured_rule") and not row.get("unsafe_box") and not any(
                line.get("lost") or line.get("dark") for line in loads.get(aid, [])
            ):
                cname, cdetail = cabinet_description(row)
                hit = row["configured_rule"], f"{(cdetail or cname).rstrip('。')}，已按本地回路配置复核。"
                row["circuit_resolved"] = True
        elif active_lamps and kind == "htch074":
            if others:
                row["blocking_box_alarms"] = "、".join(sorted({str(c.get("hitch_name") or "箱体告警") for c in others}))
                hit = None
            else:
                hit = _supply_hit(row, start, now)
        elif active_lamps and kind in _STALE:
            hit = _lit_stale(row, start)
        elif not periodic and name == "过流报警":
            hit = _steady_lamp(row, start)
        else:
            hit = None
        if not hit:
            remaining.append(row)
            continue
        key, evidence = hit
        if key == "overcurrent_mismatch" and row.get("unsafe_box"):
            remaining.append(row)
            continue
        road = row.get("valid_street_name") or row.get("street_name") or ""
        pole = row.get("lamp_post_code") or ""
        device = (row.get("control_cabinet_name") or "配电箱") if cabinet else (
            f"{pole or '杆号待核'} {row.get('lamp_effect_name') or ''}".strip()
        )
        if orphan:
            device = pole or "未绑灯杆的单控"
        title = f"{device}（{code}） / {name}" if code else f"{device} / {name}"
        has_pole = bool(pole) and not orphan
        before, change = _fix(row, key, threshold, daylit_note)
        matches.append({
            "alarm_name": name, "original_setting": before, "recommendation": change,
            "event_id": f"PLAN-{aid}", "kind": "plan_false", "rule_key": key, "periodic": periodic,
            "title": title, "device_code": pole or code, "rtu_code": code,
            "has_pole": has_pole, "sample_poles": [pole] if has_pole else [], "road": road, "focus_road": road,
            "evidence": f"首次告警 {start:%Y-%m-%d %H:%M:%S}。{evidence}",
            "raw_count": 1, "disposed": False, "recovered": False,
            "circuit_resolved": bool(row.get("circuit_resolved")),
            "alone_lamp_id": row.get("alone_lamp_id"), "rated_w": row.get("rated_w"),
            **({"reference_w": row["reference_w"]} if row.get("reference_w") else {}),
        })
        record = matches[-1]
        if key in NOISE_GROUPS["ledger"]:
            if row.get("reference_w"):
                sub, model, action = "2A", "power", f"参考瓦数改为 {row['reference_w']:g}W"
            elif key == "overcurrent_mismatch":
                sub, model, action = "2C", "tune", "确认调整额定电流"
            elif row.get("ledger_kind") == "wiring":
                sub, model, action = "2C", "wiring", "标记已核查"
            else:
                sub, model, action = "2B", "empty", "额定电流改为 0A 并关闭空载报警"
            record.update(ledger_sub=sub, ledger_kind=model, action_label=action)
        elif key in NOISE_GROUPS["switch_window"] or key == "early_shutoff":
            record["cabinet_name"] = row.get("control_cabinet_name") or row.get("rtu_name")
            if key == "early_shutoff":
                record.update(shutoff_time=row["shutoff_time"], plan_ref=row["plan_ref"], early_min=row["early_min"])
            else:
                record.update(diff_min=row.get("diff_min"), window_label=row["window_label"])
        elif key == "lit_stale":
            record.update(alarm_first_at=f"{start:%Y-%m-%d %H:%M:%S}", alarm_type=name,
                          lit_sample_at=row["lit_sample_at"], lit_v=row["lit_v"], lit_w=row["lit_w"])
        elif key == "sunrise_daylit":
            record.update(after_off_min=row["after_off_min"], alarm_time=row["alarm_time"], off_ref=row["off_ref"])
        elif key == "orphan_ledger":
            record.update(controller_code=row["controller_code"], orphan_sub=row["orphan_sub"],
                          orphan_action_label=row["orphan_action_label"])
        if key == "under05":
            dim = reading(row.get("dimming_value"))
            matches[-1].update(
                lamp_type_name=row.get("lamp_type_name"), measured_a=reading(row.get("lamp_isp")),
                measured_w=reading(row.get("active_power")), measured_v=reading(row.get("voltage")),
                dimming_pct=dim if dim is not None and 0 <= dim <= 100 else None,
                band_key=band, threshold_a=threshold,
            )
    return remaining


def dispatch_report(data: Row, nature: str, page: int, limit: int) -> Row:
    labels = {"urgent": "紧急漏电与配电箱", "hardware": "灭灯与硬件故障", "communication": "通信离线待维保"}
    if (nature != "all" and nature not in labels) or page < 1 or not 1 <= limit <= 50:
        raise SmartLightError("请核对故障类别和页码，每页最多50条。")
    groups: dict[str, list[Row]] = {key: [] for key in labels}
    for item in data["clusters"]:
        if item["kind"] not in ("cabinet", "lamp") or item["disposed"] or item["recovered"]:
            continue
        key = item.get("nature") or ("urgent" if item["kind"] == "cabinet" else "hardware")
        groups[key].append(item)
    funnel = data["funnel"]
    total = sum(map(len, groups.values()))
    if total != funnel["active_clusters"] + funnel["isolated_faults"] or total != funnel.get("actionable_events", total):
        raise SmartLightError("派修清单与待办数量不一致，请刷新后核对。")
    items = [(labels[key], item) for key, rows in groups.items() if nature in ("all", key) for item in rows]
    offset = (page - 1) * limit
    selected = items[offset:offset + limit]
    return {
        "summary": (f"全城真故障待办 {total} 项，配电箱 {funnel['active_clusters']} 项，"
                    f"独立单灯 {funnel['isolated_faults']} 项。{labels.get(nature, '全部真故障')}共 {len(items)} 项，"
                    f"第 {page} 页列出 {len(selected)} 项。通信离线不等于灭灯。"),
        "分级统计": {labels[k]: len(v) for k, v in groups.items()},
        "已转通信维保专账": funnel.get("maintenance_count", 0),
        "还有下一页": offset + limit < len(items),
        "records": [
            {"类别": label, "故障": c["title"], "道路": c.get("road") or "待核",
             "箱号": c.get("rtu_code") or "待核", "设备": c.get("device_code") or "待核",
             "依据": c.get("evidence") or "待现场核实"} for label, c in selected
        ],
    }

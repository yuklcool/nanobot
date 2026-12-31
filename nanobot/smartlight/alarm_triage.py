"""Evidence gates for the local alarm review queue. No field control or upstream writes."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from statistics import median
from typing import Any

from nanobot.smartlight.alarm_evidence import cabinet_description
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
_BEIJING = timezone(timedelta(hours=8))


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
_KEEP_REASON = {
    "dimming": "实测不足以确认是调光引起的欠流，请核查灯具和回路供电。",
    "ledger": "未能确认是备用空回路或稳定带载，请核查线路、负载与台账。",
    "switch_window": "未通过开关灯时间和断电前亮灯核验，请检查供电。",
    "lit_stale": "没有足够证据确认已正常恢复，请核对电压、灯臂及通信状态。",
    "early_shutoff": "连片失电未通过清晨关灯核验，请尽快检查配电箱和线路供电。",
    "sunrise_daylit": "不能确认是清晨回传延迟，请核实白天是否仍亮灯。",
    "orphan_ledger": "虽未找到灯杆，但涉及用电安全，请先排查现场风险，再核实台账。",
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
    basis = f"{len(direct)} 条实测低流直接比对，{len(estimates)} 条末次电流已回升，按额定瓦数、220V 和 50% 调光估算。"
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


def build_dimming_analysis(
    records: list[Row], undercurrent_params: Any, unrated_boxes: int | None = None, unrated_disabled: int | None = None,
    *, config: Row | None = None,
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
    for key, band in bands.items():
        rows = grouped.get(key, [])
        band.update(hit_count=len(rows), share_pct=round(len(rows) * 100 / len(lamps), 1) if lamps else 0,
                    is_primary=key == primary, wattage_buckets=_wattage_buckets(_rank_watts(rows), len(rows)))

    filters: list[Row] = [{"key": f"{w:g}", "label": f"{w:g}W", "count": n} for w, n in _rank_watts(lamps)[:5]]
    other = len(lamps) - sum(item["count"] for item in filters)
    if other:
        filters.append({"key": "other", "label": "其他瓦数或待核", "count": other})

    main = grouped[primary] if primary else []
    ranked = _rank_watts(main)
    threshold = bands[primary]["threshold_a"] if primary else None
    saved = config.get("threshold_a") if config and config.get("band_key") == primary else None
    pct = bands[primary]["reserve_pct"] if primary else None
    examples: list[Row] = []
    pct_cleared = sum(_pct_clears(row, pct, threshold) for row in main)
    for watts, count in ranked[:4]:
        half = watts * 0.5 / 220
        if pct is not None:
            limit = round(watts / 220 * pct / 100, 2)
            examples.append({"watts": watts, "count": count, "pct_limit_a": limit,
                             "dim50_a": round(half, 2), "safe_at_dim50": round(half, 2) > limit})
    return {
        "single_lamp_count": len(lamps), "cabinet_rating_count": len(cabinets), "cabinet_items": cabinets,
        "unrated_boxes": unrated_boxes, "unrated_disabled": unrated_disabled,
        "unrated_active_boxes": max(0, unrated_boxes - unrated_disabled)
        if unrated_boxes is not None and unrated_disabled is not None else None,
        "bands": list(bands.values()), "primary_band_key": primary, "wattage_filters": filters,
        "primary_top2_wattages": [f"{w:g}W" for w, _ in ranked[:2]],
        "primary_top2_share_pct": round(sum(n for _, n in ranked[:2]) * 100 / len(main), 1) if main else None,
        "threshold_simulation": _threshold_simulation(main, threshold, ranked, saved) if main and threshold else None,
        "pct_mode": {"configured": pct is not None, "reserve_pct": pct, "examples": examples,
                     "estimated_cleared": pct_cleared, "estimated_remain": len(main) - pct_cleared},
        "dim_floor_mode": _floor_mode(ranked, threshold),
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
        raise SmartLightError("当前档位没有可核实的命中记录，请刷新后重选。")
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
            raise SmartLightError("当前城市主因档未配置预留百分比，暂不能启用百分比模式。")
    elif mode == "dim_floor":
        if not _target_floors(records, band)["clearable_count"]:
            raise SmartLightError("当前没有可通过提高最低调光消除的灯具瓦数。")
    else:
        raise SmartLightError("请选择有效的单灯欠流处理方式。")
    return saved


def is_plan_record_resolved(
    record: Row, calibrated: set[str], calibration_configs: dict[str, Row], dimming_analysis: Row | None = None,
) -> bool:
    if record.get("circuit_resolved"):
        return True
    key = record["rule_key"]
    if key not in calibrated:
        return False
    cfg = calibration_configs.get("under05")
    if key != "under05" or not cfg:
        return True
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
        return any(item["above_threshold"] and item["watts"] == watts
                   for item in analysis.get("dim_floor_mode", {}).get("items", []))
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
    summary = "工作台整项已核销"
    if mode == "global":
        summary = f"方式 A：{label} 改至 {_amps(cfg['threshold_a'])}"
    elif mode == "pct":
        summary = f"方式 B：{label} 百分比 " + (f"{pct:g}%" if pct is not None else "未配置")
    elif mode == "dim_floor":
        summary = f"方式 C：{label} 提高小瓦数最低调光"
    count = sum(r["resolved"] for r in hits if r["rule_key"] == "under05")
    analysis["applied_1a"] = {
        "mode": mode, "band_key": band.get("band_key"), "band_label": label,
        "threshold_a": cfg.get("threshold_a"), "reserve_pct": pct, "summary": summary,
        "resolved_count": count, "remaining_count": analysis["single_lamp_count"] - count,
    }


def noise_groups(
    records: list[Row], clusters: list[Row], calibrated: set[str], *, undercurrent_params: Any = None,
    unrated_boxes: int | None = None, unrated_disabled: int | None = None,
    calibration_configs: dict[str, Row] | None = None,
) -> list[Row]:
    """Annotate response records once so all counts reflect the same per-event decisions."""
    configs = calibration_configs or {}
    cfg = configs.get("under05", {})
    retained: dict[str, list[Row]] = {group: [] for group in NOISE_GROUPS}
    for c in clusters:
        if c["kind"] not in ("lamp", "cabinet") or c.get("disposed") or c.get("recovered"):
            continue
        group = c.get("noise_keep") or _KEEP_GROUP.get(c.get("alarm_name") or c["title"].rsplit(" / ", 1)[-1])
        if group:
            retained[group].append({
                **{k: c.get(k) or "" for k in ("event_id", "title", "device_code", "rtu_code", "road", "evidence")},
                "pole_code": c["device_code"] if c["kind"] == "lamp" and c.get("has_pole") else "",
                "reason": _KEEP_REASON[group],
            })
    groups: list[Row] = []
    for group, keys in NOISE_GROUPS.items():
        hits = [r for r in records if r["rule_key"] in keys]
        analysis = None
        target = None
        if group == "dimming":
            analysis = build_dimming_analysis(hits, undercurrent_params, unrated_boxes, unrated_disabled, config=cfg)
            target = analysis
            if cfg.get("mode") == "dim_floor" and cfg.get("band_key") and cfg["band_key"] != analysis["primary_band_key"]:
                floors = _target_floors(hits, _target_band(analysis, cfg["band_key"]))
                target = {**analysis, "dim_floor_mode": floors}
        for row in hits:
            row["resolved"] = is_plan_record_resolved(row, calibrated, configs, target)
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
        return daylit_note, "核对回传时差，开启异常亮灯报警延时或放宽关灯灰色地带"
    if key == "orphan_ledger":
        return "单控未关联有效灯杆", "现场核实后，已拆除的注销单控，仍在用的补绑灯杆"
    if key == "contactor_timing":
        return "关灯前仍在亮灯，接近关灯时报告失电", "校准箱内接触器与单灯时钟，关灯前后 25 分钟内结合亮灯证据复核"
    if key == "lit_stale":
        return "旧单未关闭", "仅在工作台核销已恢复的旧单"
    if key == "overcurrent_mismatch" and row.get("reference_w"):
        return f"台账 {row['rated_w']}W", f"核对共控灯头数，参考总功率 {row['reference_w']:g}W"
    name, detail = cabinet_description(row)
    before = detail or name
    if key == "rating":
        if row.get("timed_rating") is False:
            before += "未配置分时电流基准"
        return before, "按各调光时段的稳定电流补齐或修正基准，核对回路对应关系"
    if key == "timing":
        return before, "核对开关时间，清晨 06:53 至 07:10 或日落前后 10 分钟复核瞬时欠流"
    if key == "empty_circuit":
        return before, "核对回路接线和挂灯归属，仅对连续两夜确认空载的备用回路清零额定并关闭电流报警"
    return before, "按近 48 小时稳定带载电流复核额定值，核对线路容量后再调整"


def noise_fix_rows(
    records: list[Row], node: str | None, dimming_config: Row | None = None, undercurrent_params: Any = None,
) -> list[list[str]]:
    labels = {
        "dimming": "调光欠流", "ledger": "回路和灯具台账", "switch_window": "开关灯缓冲",
        "early_shutoff": "校时与计划同步", "sunrise_daylit": "异常亮灯延时与灰色地带", "orphan_ledger": "清理设备台账",
    }
    if node is not None and node not in labels:
        raise SmartLightError("请选择需要修改原系统配置的项目。")
    cfg = dimming_config or {}
    band = undercurrent_param_bands(undercurrent_params).get(cfg.get("band_key", ""), {})
    floors = _target_floors(records, band) if cfg.get("mode") == "dim_floor" else {}

    def recommendation(row: Row) -> str:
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
         r["title"].rsplit(" / ", 1)[0], r["alarm_name"], "周期复发" if r["periodic"] else "当前未解除",
         r["original_setting"], recommendation(r), r["evidence"]]
        for group, label in labels.items() if node is None or group == node
        for r in records if r["rule_key"] in NOISE_GROUPS[group]
    ]


def _stamp(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp.astimezone(_BEIJING).replace(tzinfo=None) if stamp.tzinfo else stamp


_STALE = {
    "htch007": "灯源异常灭灯", "htch019": "灯源故障", "htch074": "进缆无电故障",
    "htch075": "超欠压故障", "htch028": "不在线", "htch045": "不在线（连续）",
}
_BLOCKED = {"htch052", "htch047", "htch049", "htch050"}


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
    minutes = abs((first - base).total_seconds()) / 60
    return "sunrise_daylit", (
        f"{first:%m-%d %H:%M:%S} 报警，{last:%H:%M:%S} 末次刷新，距{label} {clock:%H:%M} 仅 {minutes:.1f} 分钟。"
        "原系统灰色地带与亮灯延时未覆盖本次报警，请核对关灯回传时差。"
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


def cut_window(row: Row, now: datetime) -> datetime | None:
    last = _stamp(row.get("last_seen_time"))
    if (not last or not row.get("alone_lamp_id") or row.get("hitch_dic_id") != "htch074"
            or not now - timedelta(hours=48) <= last <= now or not 4 <= last.hour < 9):
        return None
    for field in ("planned_off", "alarm_sunrise"):
        raw = str(row.get(field) or "")
        if not re.fullmatch(r"[0-9]{1,2}:[0-5][0-9](:[0-5][0-9])?", raw):
            continue
        hour, minute, *seconds = map(int, raw.split(":"))
        if 4 <= hour < 9 and abs(last-last.replace(hour=hour, minute=minute, second=seconds[0] if seconds else 0, microsecond=0)) <= timedelta(minutes=25):
            return last
    return None


def _cut_buffer(row: Row, now: datetime) -> tuple[str, str] | None:
    last = cut_window(row, now)
    first = _stamp(row.get("occur_time"))
    if (not last or not first or first > last or row.get("hitch_name") != "进缆无电故障" or row.get("dark_arm") is not False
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
    return "contactor_timing", (f"{last:%m-%d %H:%M:%S} 刷新，距关灯计划或日出不超过 25 分钟。"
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
    return "lit_stale", f"同臂 {at:%Y-%m-%d %H:%M:%S} 已亮灯，{v:g}V / {w:g}W。建议按亮灯证据核销旧告警。"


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
    return "early_shutoff", row["batch_evidence"] + "请校准配电箱时钟，统一配电箱和单灯关灯计划。"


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
        f"台账 {rated:g}W，折算接近 {multiples} 倍。推荐参考功率 {reference:g}W，请核对共控灯头数。"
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
    for part in re.split("[,，]", intro[len(name) + 1:-1]):
        match = re.fullmatch(r"\s*(\d+-[ABC]-\d+)\s*(?:\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?))?\s*", part)
        if not match:
            return None
        address = match[1]
        targets = [r for r in loads if r["address"] == address]
        if len(targets) != 1 or targets[0].get("lost"):
            return None
        load = targets[0]
        heads, lit = load["heads"], load["lit"]
        if heads and kind != "htch068":
            if lit * 5 < 4 * heads or load.get("dark"):
                return None
            notes.append(f"{address} 告警后 {lit}/{heads} 盏亮灯，请复核采样和回路对应关系")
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
            notes.append(f"{address} 近 3 次稳定，末次 {amps[-1]:g}A，额定 {rated:g}A，请按近 48 小时巡测整定")
        else:
            if load.get("declared_heads") or load.get("declared_poles") or any(amps):
                return None
            # Missing lamp bindings are common. Do not mask a line that was recently carrying load.
            previous = [_circuit_sample(p, address) for p in prior]
            if len(previous) < 2 or any(not p or p[0] != 0 for p in previous):
                return None
            notes.append(f"{address} 未挂灯，近 3 次及前夜同期均为 0A，建议核对备用回路并屏蔽空载告警")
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
    if (not sample or not start <= sample <= now or not volts or not 180 <= volts <= 255
            or not amps or not (0 < amps <= threshold or 0 < amps < 0.5) or not watts or watts <= 5
            or (reading(row.get("is_switch_on")) or 0) <= 0):
        return None
    label = f"额定 {rated:g}W，" if rated and rated > 0 else ""
    age = "记录已超过36小时，请复核新巡测。" if now - sample > timedelta(hours=36) else ""
    state = "巡测正常带载，欠流档位或下限待核。"
    if configured is not None:
        comparison = "触发" if amps <= configured else "已回升高于"
        state = f"{comparison}现行欠流阈值 {configured:g}A 且正常带载。"
    return "under05", (
        f"{label}末次巡测 {sample:%Y-%m-%d %H:%M:%S}，{volts:g}V、{watts:g}W、{amps:g}A，{state}{age}"
    )


def _box(row: Row, start: datetime, loads: list[Row]) -> tuple[str, str] | None:
    name = row["hitch_name"]
    if name not in {"相欠电流", "回路欠电流"}:
        return None
    clock = start.time()
    try:
        sunset = time.fromisoformat(str(row.get("sunset")))
        evening = abs(start - datetime.combine(start.date(), sunset)) <= timedelta(minutes=10)
    except ValueError:
        evening = False
    transition = time(6, 53) <= clock < time(7, 11) or evening
    if not transition and (name != "回路欠电流" or time(6, 53) <= clock < time(20)):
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
        window = "日落前后10分钟" if evening else "清晨关灯窗口"
        return "timing", f"{detail}发生在{window}，请核对单灯与箱体开关时序。"
    if row.get("timed_rating") is False or lit_majority:
        reason = "该箱未配分时段额定电流" if row.get("timed_rating") is False else "各告警回路均有过半灯具在告警后带电亮灯"
        return "rating", f"{detail}{reason}，请核对调光档位与告警基准。"
    return None


def separate_plan_alarms(
    rows: list[Row], *, cabinet: bool, periodic: bool, snapshot_at: Any, loads: dict[str, list[Row]],
    archived: set[str], outages: dict[str, list[Row]], matches: list[Row],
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
        if (not now or not start or start > now or row.get("disabled") or row.get("bucket") == "disabled"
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
        if kind == "htch006":
            hit = _sunrise_daylit(row, start, now) if active_lamps and not others and code else None
        elif orphan:
            controller = row.get("orphan_controller")
            label = f"单控编号 {controller}。" if controller else ""
            hit = "orphan_ledger", f"{label}台账未查到对应灯杆，可能已拆除未注销或漏绑灯杆，请核实后注销或补绑。"
        elif any(c["hitch_name"] != "回路断路" for c in others):
            hit = None
        elif cabinet:
            hit = _circuit_rule(row, start, loads.get(aid, []))
            if not hit and not others and row.get("hitch_dic_id") in {None, "htch069", "htch057"}:
                hit = _box(row, start, loads.get(aid, []))
            if row.get("configured_rule") and not row.get("unsafe_box") and not any(
                line.get("lost") or line.get("dark") for line in loads.get(aid, [])
            ):
                hit = row["configured_rule"], f"{row['hitch_intro']}，已按本地回路配置复核。"
                row["circuit_resolved"] = True
        elif active_lamps and kind == "htch074":
            hit = _supply_hit(row, start, now) if not others else None
        elif active_lamps and kind in _STALE:
            hit = _lit_stale(row, start)
        elif not periodic and name == "过流报警":
            hit = _steady_lamp(row, start)
        elif (not others and name == "欠流报警" and row.get("hitch_dic_id") in {None, "htch003"}
              and (not periodic or start.hour >= 17 or start.hour < 8)):
            band = resolve_undercurrent_band(row.get("lamp_type_name"), row.get("rated_w"), params)
            threshold = params.get(f"htch003-{band}-current") if band != "unmapped" else None
            hit = _lamp(row, start, now, params, threshold)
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
            device = pole or "无台账单控"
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

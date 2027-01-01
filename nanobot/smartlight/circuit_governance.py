"""Evidence-based, reversible circuit references. No field settings are written."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from nanobot.smartlight.coord_governance import pole_number
from nanobot.smartlight.electrical import reading
from nanobot.smartlight.errors import SmartLightError, SmartLightUnavailableError

if TYPE_CHECKING:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger

Row = dict[str, Any]


class CircuitFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    rtu_code: str | None = Field(default=None, min_length=1, max_length=80)
    road: str | None = Field(default=None, min_length=1, max_length=160)


class CircuitAction(CircuitFilter):
    action: Literal["mute_empty", "tune_rating", "bind_suggested", "bind_manual", "restore_config", "restore_bindings"]
    scope: Literal["all", "cabinet", "circuit", "pole"]
    rturoad_id: str | None = Field(default=None, min_length=1, max_length=100)
    pole_codes: list[str] = Field(default_factory=list, max_length=1000)


def _measured(box: Row) -> dict[str, float]:
    columns = [str(box.get(k) or "").split(",") for k in ("road_realy_ids", "road_power_types", "road_ids", "road_isps")]
    result: dict[str, float] = {}
    if len({len(c) for c in columns}) == 1:
        for relay, phase, number, value in zip(*columns, strict=True):
            current = reading(value)
            if current is not None and current >= 0:
                key = f"{relay.strip()}-{phase.strip()}-{number.strip()}"
                result[key] = max(result.get(key, 0), current)
    return result


def _recommend(c: Row, box: Row, powers: list[float], dimmed: bool) -> None:
    peak, rated = c["peak_a"], c["rated_a"]
    if box.get("disabled") or c.get("disabled") or c.get("protected") or box.get("leakage"):
        c["basis"] = "停用、外接电保护、支路关联不全或箱内有漏电告警，需人工核对"
        return
    if not box.get("fresh"):
        c["basis"] = "终端巡测未更新，请先核对通信"
        return
    if not powers and peak is not None and peak <= 0.35:
        if (c.get("n") or 0) >= 3 and c.get("healthy") and c["current_a"] is not None and c["current_a"] >= 0:
            c["basis"] = f"未接灯，近 48 小时电流最高 {peak:g}A，建议将额定电流归零并屏蔽空载电流告警"
            if rated or c["warn_enabled"]:
                c.update(mode="mute_empty", recommended_a=0.0)
        return
    if rated == 0 and powers and peak is None and min(powers) > 0:
        c.update(mode="tune_rating", recommended_a=round(sum(powers) / 220 * 1.12, 2),
                 basis=f"暂无监测数据，按灯具总功率 {sum(powers):g}W ÷ 220V 加 12% 估算，请现场复核")
        return
    if not c.get("healthy") or (c.get("n") or 0) < 3 or not c.get("lo") or c["hi"] > c["lo"] * 1.15:
        return
    full = c["full_a"]
    if (full <= 0.35 and not (powers and rated == 0)) or rated is None or (rated > 0 and abs(full - rated) <= 0.35 * rated):
        return
    if box.get("timed") and rated:
        c["basis"] = "已有分时段基准，请核对各档位"
        return
    if not 195 <= (reading(box.get("u_" + c["phase"].lower())) or 0) <= 255:
        c["basis"] = "当前相电压异常或无数据，暂不调整额定电流"
        return
    basis = f"近 48 小时 19:00 至 22:00 的稳定电流中位数为 {full:.2f}A，建议在此基础上增加 12%"
    if (c.get("dn") or 0) >= 3 and c.get("dlo") and c["dhi"] <= c["dlo"] * 1.15:
        if 0.35 < c["dim_a"] < full * (1 if dimmed else 0.9):
            c["dimmed_a"] = round(c["dim_a"] * 1.12, 2)
            basis += f"。01:00 至 04:00 实测电流中位数为 {c['dim_a']:.2f}A"
    c.update(mode="tune_rating", recommended_a=round(full * 1.12, 2), basis=basis)


def _binding(code: str, road: str, known: dict[str, set[str]], streets: dict[str, str]) -> tuple[str, str]:
    if known[code]:
        if len(known[code]) == 1:
            return next(iter(known[code])), "同杆其他灯臂已绑定同一回路"
        return "", "同杆灯臂分属不同回路，请指定"
    number = pole_number(code)
    if road and number:
        prefix, n = number
        anchors = sorted((num[1], p) for p, ids in known.items() if ids and streets[p] == road
                         and (num := pole_number(p)) and num[0] == prefix)
        for step in (2, 1):
            before = [(i, p) for i, p in anchors if i < n and (n - i) % step == 0]
            after = [(i, p) for i, p in anchors if i > n and (i - n) % step == 0]
            if not before or not after:
                continue
            i, left = before[-1]
            j, right = after[0]
            if step == 1 and j - i != 2:
                continue
            ids = {line for k, p in anchors if i <= k <= j and (n - k) % step == 0 for line in known[p]}
            if len(ids) == 1:
                return next(iter(ids)), f"同箱同路，{left} 和 {right} 均接此回路"
            return "", "前后杆回路不一致，请指定"
    return "", "缺少可靠的同杆或同路参照，请指定"


def assemble(boxes: list[Row], configs: dict[str, Row], bindings: dict[str, Row]) -> list[Row]:
    """Never allow local guesses to seed new guesses, including on subsequent visits."""
    result: list[Row] = []
    declared = {h[3] for b in boxes for h in cast(list[list[Any]], b.get("heads") or []) if h[3]}
    for box in boxes:
        rtu = box["rtu_code"]
        lines: dict[str, Row] = {r["rturoad_id"]: dict(r) for r in cast(list[Row], box.get("lines") or [])}
        poles: dict[str, set[str]] = defaultdict(set)
        powers: dict[str, list[float]] = defaultdict(list)
        known: dict[str, set[str]] = defaultdict(set)
        streets: dict[str, str] = {}
        dimmed: set[str] = set()
        pending: list[Row] = []
        for aid, code, road, native, watts, plan, *arm in cast(list[list[Any]], box.get("heads") or []):
            streets[code] = road
            target = native
            if native:
                known[code].add(native)
            else:
                local = bindings.get(aid, {})
                if local and (local["rtu_code"] != rtu or local["pole_code"] != code
                              or local["rturoad_id"] not in lines or lines[local["rturoad_id"]]["addr"] != local["circuit_addr"]):
                    local = {}
                target = local.get("rturoad_id")
                pending.append(dict(alone_lamp_id=aid, pole_code=code, road=road, rtu_code=rtu,
                                    arm_no=arm[0] if arm else None, lamp_code=arm[1] if arm else None,
                                    rturoad_id=target, basis=local.get("basis", "")))
            if target in lines:
                poles[target].add(code)
                powers[target].append(float(watts or 0))
                if plan:
                    dimmed.add(target)
        measured = _measured(box)
        for key, c in lines.items():
            current = measured.get(c["addr"], reading(c.get("current_a")))
            vals = [a for a in (reading(c.get("peak_a")), reading(c.get("current_a")), current) if a is not None and a >= 0]
            peak = max(vals, default=None)
            c.update(current_a=current, peak_a=peak, rtu_code=rtu, pole_count=len(poles[key]), lamp_count=len(powers[key]),
                     mode=None, recommended_a=None, dimmed_a=None, basis="未确认负载稳定，暂不调整额定电流")
            c["loaded_missing"] = bool(not powers[key] and peak is not None and peak > 0.35)
            c["target"] = bool(peak is not None and peak > 0.35 and not c.get("disabled") and not c.get("protected")
                               and not box.get("disabled") and not box.get("leakage") and box.get("fresh"))
            if key in declared and not powers[key]:
                c["basis"] = "灯具与回路分属不同配电箱，请核对原系统台账"
                c["target"] = False
            else:
                _recommend(c, box, powers[key], key in dimmed or bool(box.get("dimmed")))
            saved = configs.get(key)
            if saved and saved["rtu_code"] == rtu and saved["circuit_addr"] == c["addr"]:
                c["saved"] = saved["mode"]
                if c["mode"] == saved["mode"] and abs(c["recommended_a"] - saved["rated_a"]) <= saved["rated_a"] * 0.15:
                    c.update(applied=True, recommended_a=saved["rated_a"], dimmed_a=saved["dimmed_rated_a"], basis=saved["basis"])
                else:
                    c["basis"] = "负载或巡测条件已变，本地设置暂停，请复核"
                if saved["mode"] == "mute_empty":
                    c["target"] = False
        for row in pending:
            if row["rturoad_id"]:
                continue
            dest, basis = _binding(row["pole_code"], row["road"], known, streets)
            if dest and (dest not in lines or not lines[dest]["target"]):
                dest, basis = "", "参照回路未确认有负载或受保护，请核对"
            row.update(suggested_id=dest, basis=basis)
        result.append(dict(rtu_code=rtu, name=box.get("name"), road=box.get("road"), roads=sorted(set(streets.values()) - {None}),
                           circuits=list(lines.values()), lamps=pending))
    return result


def report(boxes: list[Row], query: CircuitFilter) -> Row:
    selected: list[Row] = []
    for box in boxes:
        if query.rtu_code and box["rtu_code"] != query.rtu_code:
            continue
        if query.road and query.road not in (box["roads"] or [box["road"]]):
            continue
        lamps = [h for h in box["lamps"] if not query.road or h["road"] == query.road]
        public = ("rturoad_id", "addr", "rated_a", "warn_enabled", "current_a", "peak_a", "pole_count", "lamp_count",
                  "mode", "recommended_a", "dimmed_a", "basis", "loaded_missing", "target", "saved", "applied")
        selected.append({**box, "lamps": lamps, "circuits": [{k: c.get(k) for k in public} for c in box["circuits"]]})
    lines = [c for b in selected for c in b["circuits"]]
    lamps = [h for b in selected for h in b["lamps"]]
    todo = [h for h in lamps if not h["rturoad_id"]]
    automatic = sum(bool(h["suggested_id"]) for h in todo)
    counts = dict(circuits=len(lines), original=len(lamps), unbound=len(todo), automatic=automatic,
                  manual=len(todo)-automatic, loaded_missing=sum(c["loaded_missing"] for c in lines),
                  mute_empty=sum(c["mode"] == "mute_empty" and not c.get("saved") for c in lines),
                  tune_rating=sum(c["mode"] == "tune_rating" and not c.get("saved") for c in lines))
    return {"summary": counts, "boxes": selected}


class CircuitGovernance:
    _ledger: SmartLightOpsLedger
    _circuit_lock: asyncio.Lock | None = None

    async def _circuit_rows(self, *, refresh: bool = False) -> list[Row]:
        raise SmartLightUnavailableError("当前数据源不提供回路巡测和灯具绑定台账。")

    async def _circuit_state(self, *, refresh: bool = False) -> list[Row]:
        rows = await self._circuit_rows(refresh=refresh)
        _, local = self._ledger.plan_records()
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        marked = {road for road, plan in local.items() if plan["sync_dimming_rating"] and plan["end_date"] >= today}
        if marked:
            # Preserve the independent 48-hour evidence gates. A local plan never fabricates a measured current.
            rows = [dict(b, heads=[[*h[:5], h[5] or h[2] in marked, *h[6:]]
                                  for h in cast(list[list[Any]], b.get("heads") or [])]) for b in rows]
        from .strategy_engine import active_ratings

        boxes = assemble(rows, *self._ledger.circuit_records())
        ratings = active_ratings(self._ledger.lighting_plans(), today)
        for box in boxes:
            for line in box["circuits"]:
                setting = ratings.get((box["rtu_code"], line["addr"]))
                if setting and setting["line"] == line["rturoad_id"] and not line.get("protected"):
                    line["strategy_ratings"] = setting["amps"]
                    line["basis"] += "。工作台分时基准 " + " / ".join(
                        f"{p['time']} {a:g}A" for p, a in zip(setting["curve"], setting["amps"], strict=True))
        return boxes

    async def get_canvas_circuits_preview(self, *, rtu_code: str | None = None, road: str | None = None) -> Row:
        return report(await self._circuit_state(), CircuitFilter(rtu_code=rtu_code, road=road))

    def _circuits_changed(self) -> None:
        """Invalidate dependent views after the atomic ledger write."""

    async def act_canvas_circuits(self, req: CircuitAction) -> Row:
        if self._circuit_lock is None:
            self._circuit_lock = asyncio.Lock()
        async with self._circuit_lock:
            boxes = await self._circuit_state(refresh=True)
            settings = req.action in {"tune_rating", "mute_empty", "restore_config"}
            manual = req.action == "bind_manual"
            codes = set(req.pole_codes)
            if ((req.scope == "all") != (req.rtu_code is None)
                    or (req.scope == "circuit") != (settings and bool(req.rturoad_id))
                    or (req.scope == "pole") != bool(codes) or (settings and codes)
                    or (manual and (not req.rturoad_id or not req.rtu_code))
                    or (not settings and not manual and req.rturoad_id)
                    or (req.road and (settings or not req.rtu_code)) or any(not code for code in codes)):
                raise SmartLightError("请核对配电箱、灯杆和回路范围。")
            configs: list[Row] = []
            bindings: list[Row] = []
            remove_configs: list[str] = []
            remove_bindings: list[str] = []
            affected: set[str] = set()
            for box in boxes:
                if req.rtu_code and box["rtu_code"] != req.rtu_code:
                    continue
                lines = {c["rturoad_id"]: c for c in box["circuits"]}
                if settings:
                    for key, c in lines.items():
                        if req.rturoad_id and key != req.rturoad_id:
                            continue
                        if req.action == "restore_config" and c.get("saved"):
                            remove_configs.append(key)
                        elif not c.get("saved") and c["mode"] == req.action:
                            configs.append(dict(c, warn_enabled=False if req.action == "mute_empty" else bool(c["warn_enabled"])))
                    continue
                for h in box["lamps"]:
                    if (codes and h["pole_code"] not in codes) or (req.road and h["road"] != req.road):
                        continue
                    if req.action == "restore_bindings":
                        if h["rturoad_id"]:
                            remove_bindings.append(h["alone_lamp_id"])
                            affected.add(h["pole_code"])
                    elif not h["rturoad_id"]:
                        target = req.rturoad_id if manual else h["suggested_id"]
                        if target not in lines or not lines[target]["target"]:
                            if manual:
                                raise SmartLightError("请选本箱有用电记录且未受保护的回路。")
                            continue
                        bindings.append(dict(h, rturoad_id=target, addr=lines[target]["addr"],
                                             basis="人工指定本箱有负载的回路" if manual else h["basis"]))
                        affected.add(h["pole_code"])
            if (codes and codes != affected) or not (configs or bindings or remove_configs or remove_bindings):
                raise SmartLightError("未找到符合条件的项目，请刷新后重新核对。")
            changed = self._ledger.save_circuit_records(configs=configs, bindings=bindings, remove_configs=remove_configs,
                                                        remove_bindings=remove_bindings)
            self._circuits_changed()
            return {"changed": changed}


def configured_alarms(boxes: list[Row], alarms: list[Row]) -> dict[str, str]:
    """Only resolve complete circuit records, never leaks, outages or a mixed-address partial hit."""
    index = {(b["rtu_code"], c["addr"]): c for b in boxes for c in b["circuits"] if c.get("applied")}
    resolved: dict[str, str] = {}
    for alarm in alarms:
        name = alarm.get("hitch_name")
        if name not in ("回路欠电流", "回路断路", "回路过电流"):
            continue
        text = str(alarm.get("hitch_intro") or "").replace("（", "(").replace("）", ")")
        if not text.startswith(name + "(") or not text.endswith(")"):
            continue
        rule = ""
        for part in re.split("[,，]", text[len(name)+1:-1]):
            match = re.fullmatch(r"\s*(\d+-[ABC]-\d+)\s*(?:\|\s*(\d+(?:\.\d+)?)\s*/\s*\d+(?:\.\d+)?)?\s*", part)
            if not match or not (c := index.get((alarm["rtu_code"], match[1]))):
                break
            if c["mode"] == "mute_empty":
                if name == "回路过电流" or float(match[2] or 0) > 0.35:
                    break
                rule = "empty_circuit"
            else:
                if name == "回路断路" or not match[2] or not c.get("full_a"):
                    break
                values = [c["full_a"]]
                if c.get("dimmed_a"):
                    values.append(c["dimmed_a"] / 1.12)
                if not all(any(v > 0.35 and abs(sample - v) <= v * 0.15 for v in values)
                           for sample in (float(match[2]), c.get("current_a") or 0)):
                    break
                rule = "overcurrent_mismatch" if name == "回路过电流" else "rating"
        else:
            resolved[str(alarm["alarm_id"])] = rule
    return resolved

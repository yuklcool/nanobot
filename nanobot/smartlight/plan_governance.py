"""Reversible workbench schedules. No device commands or upstream plan updates."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from nanobot.smartlight.errors import SmartLightError, SmartLightUnavailableError
from nanobot.smartlight.plans import night_minute, plans_overview

if TYPE_CHECKING:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger

Row = dict[str, Any]
END = "2027-12-31"
CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


def _renew_target(as_of: str) -> str:
    today = date.fromisoformat(as_of[:10])
    return f"{today.year + (today.month == 12)}-12-31"


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    time: str = Field(pattern=CLOCK)
    brightness: int = Field(ge=0, le=100)


class PlanAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    action: Literal["renew", "resolve_conflict", "configure_road_plan", "update_plan_steps", "restore"]
    scope: Literal["all_expiring", "all_expired", "all_online_gaps", "all", "renewals"] | None = None
    plan_id: str | None = Field(default=None, min_length=1, max_length=180)
    road: str | None = Field(default=None, min_length=1, max_length=160)
    template_key: Literal["three_stage", "half_night", "custom"] = "three_stage"
    steps: list[PlanStep] = Field(default_factory=list, max_length=100)
    sync_dimming_rating: bool = True


def _scope(step: Row) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(sorted(step.get(k) or [])) for k in ("streets", "sides", "numbers", "effects"))


def _resolve(steps: list[Row]) -> tuple[list[Row], str]:
    chosen: dict[tuple[Any, ...], Row] = {}
    changes: list[str] = []
    for s in steps:
        key = (s["clock"], *_scope(s))
        old = chosen.get(key)
        if old and old["on_off_model"] != s["on_off_model"]:
            normal, other = (old, s) if old["on_off_model"] == 0 else (s, old)
            if normal["on_off_model"] != 0 or other["on_off_model"] not in (1, 2) or not normal["power_model"]:
                return steps, ""
            chosen[key] = normal
            changes.append(f"{s['clock']} 保留{normal['action_label']}，移除{other['action_label']}")
        elif old and old["dimming_pct"] != s["dimming_pct"]:
            return steps, ""
        else:
            chosen[key] = s
    return list(chosen.values()), "；".join(changes)


def _set_level(s: Row, value: int) -> None:
    model = s["on_off_model"] if value and s["on_off_model"] in (1, 2) else (0 if value else 3)
    s.update(on_off_model=model, power_model=2, dimming_pct=value, action_label=f"调光 {value}%" if value else "关灯")


def apply_steps(steps: list[Row], saved: Row) -> list[Row]:
    """Match native actions by control unit so editing a time never widens its lamp scope."""
    changes: dict[str, Row] = json.loads(saved.get("custom_steps_json") or "{}")
    result: list[Row] = []
    for s in steps:
        edit = changes.get(s["unit"])
        if edit:
            if edit.get("skip"):
                continue
            if edit.get("time"):
                s.update(clock=edit["time"], strat_time_type=0, start_adjust_min=0)
            _set_level(s, edit["brightness"])
        result.append(s)
    return result


def road_steps(record: Row, sunset: str, sunrise: str) -> list[Row]:
    items: list[Row] = json.loads(record["steps_json"])
    steps: list[Row] = []
    for item in items:
        time = item["time"]
        kind = {"sunset": 1, "sunrise": 2}.get(time, 0)
        step: Row = dict(clock={1: sunset, 2: sunrise}.get(kind, time), strat_time_type=kind,
                         start_adjust_min=0, on_off_model=0, sides=[], numbers=[], effects=[])
        _set_level(step, item["brightness"])
        steps.append(step)
    return steps


def _template(req: PlanAction, data: Row) -> str:
    values: list[Row]
    if req.template_key == "custom" or req.steps or (req.action == "update_plan_steps" and req.template_key != "half_night"):
        values = [s.model_dump() for s in req.steps]
    elif req.template_key == "half_night":
        values = [dict(time="23:00", brightness=50)]
    else:
        values = [dict(time="22:00", brightness=70), dict(time="00:00", brightness=50)]
    minutes = [night_minute(data["sunset"]), *(night_minute(s["time"]) for s in values), night_minute(data["sunrise"])]
    if not values or minutes != sorted(set(minutes)):
        raise SmartLightError("请按日落至次日日出的顺序填写不同的调光时间。")
    return json.dumps([dict(time="sunset", brightness=100), *values, dict(time="sunrise", brightness=0)])


def _overview(data: Row, overrides: dict[str, Row], roads: dict[str, Row]) -> Row:
    today = date.fromisoformat(data["as_of"][:10])
    plans: list[Row] = []
    steps: list[Row] = []
    groups: dict[str, list[Row]] = {}
    previews: dict[str, str] = {}
    for i, row in enumerate(data.get("steps") or []):
        groups.setdefault(row["plan_id"], []).append({**row, "unit": row.get("unit") or str(i)})
    originals: list[Row] = data.get("plans") or []
    expired = data["expired"]
    expired_list: list[Row] = data.get("expired_list") or []
    expired_plans: list[Row] = [
        dict(p, roads=p.get("roads") or [], recent=p["days_expired"] <= 30)
        for p in expired_list
        if (overrides.get(p["plan_id"], {}).get("renewed_end_date") or "") < today.isoformat()
    ]
    for original in originals:
        key = original["plan_id"]
        item = dict(original)
        saved = overrides.get(key, {})
        if (saved.get("renewed_end_date") or "") >= today.isoformat():
            if original.get("end_date") and original["end_date"] < today.isoformat():
                expired = max(0, expired - 1)
            item.update(original_end=original.get("end_date"), end_date=saved["renewed_end_date"], renewed=True)
        if item.get("end_date"):
            left = (date.fromisoformat(item["end_date"]) - today).days
            if left < 0:
                continue
            item.update(days_left=left, expiring=left <= 7)
        item.update(modified=bool(saved), resolution=saved.get("conflict_resolved"))
        native = apply_steps(groups.get(key, []), saved)
        _, previews[key] = _resolve(native)
        steps.extend(native)
        plans.append(item)
    native_roads = {str(street) for s in steps if s.get("streets") for street in s["streets"]}
    streets = {g["road"]: g["street_id"] for g in data["inventory"]}
    for name, road in roads.items():
        if name not in streets or streets[name] in native_roads or road["end_date"] < today.isoformat():
            continue
        key = "road:" + name
        left = (date.fromisoformat(road["end_date"]) - today).days
        plans.append(dict(plan_id=key, name=road["plan_name"], local_road=name, modified=True,
                          sync_dimming_rating=bool(road["sync_dimming_rating"]), end_date=road["end_date"],
                          days_left=left, expiring=left <= 7))
        steps.extend(dict(s, plan_id=key, streets=[streets[name]])
                     for s in road_steps(road, data["sunset"], data["sunrise"]))
    result = plans_overview(dict(data, plans=plans, steps=steps, expired=expired))
    result["expired_plans"] = expired_plans
    for p in result["plans"]:
        if p["conflicts"]:
            p["resolution_preview"] = previews.get(p["plan_id"])
    new_count = sum(bool(p.get("local_road")) for p in plans)
    expiring = sum(bool(p.get("expiring")) for p in plans)
    result["plan_checks"] = dict(active=len(plans), expiring=expiring, expired=expired,
                                 renewed=sum(bool(p.get("renewed")) for p in plans),
                                 expired_renewable=len(expired_plans), recent_expired=sum(p["recent"] for p in expired_plans),
                                 renew_target=_renew_target(data["as_of"]),
                                 native_expiring=sum(bool(p.get("expiring")) for p in originals),
                                 governance_domain="plans", conflicts=sum(bool(p.get("conflicts")) for p in result["plans"]),
                                 gaps=len(result["gaps"]), configured=new_count, native_gaps=len(result["gaps"])+new_count,
                                 eligible=sum(g["eligible"] for g in result["gaps"]), overrides=len(overrides)+len(roads))
    return result


class PlanGovernance:
    _ledger: SmartLightOpsLedger
    _plan_lock: asyncio.Lock | None = None

    async def _plan_data(self, renewed: list[str]) -> Row:
        raise SmartLightUnavailableError("当前数据源未提供完整的节能方案与灯具范围。")

    async def _current_plan_data(self, overrides: dict[str, Row]) -> Row:
        renewed = [k for k, v in overrides.items() if v["renewed_end_date"]]
        data = await self._plan_data(renewed)
        # The database date is authoritative. An earlier workbench renewal can itself expire.
        valid = [k for k in renewed if overrides[k]["renewed_end_date"] >= data["as_of"][:10]]
        return data if valid == renewed else await self._plan_data(valid)

    async def get_canvas_plans_overview(self) -> Row:
        overrides, roads = self._ledger.plan_records()
        data = await self._current_plan_data(overrides)
        return _overview(data, overrides, roads)

    async def act_canvas_plans(self, req: PlanAction) -> Row:
        if self._plan_lock is None:
            self._plan_lock = asyncio.Lock()
        async with self._plan_lock:
            if sum(bool(x) for x in (req.plan_id, req.road, req.scope)) != 1:
                raise SmartLightError("请指定一套方案、一条道路或批量范围。")
            if req.action == "restore":
                if req.scope not in (None, "renewals", "all"):
                    raise SmartLightError("请选择要恢复的范围。")
                self._ledger.restore_plans(plan_id=req.plan_id, road=req.road, renewals_only=req.scope == "renewals")
                return await self.get_canvas_plans_overview()
            overrides, roads = self._ledger.plan_records()
            data = await self._current_plan_data(overrides)
            current = _overview(data, overrides, roads)
            renew_expired = req.action == "renew" and (
                req.scope == "all_expired" or any(p["plan_id"] == req.plan_id for p in current["expired_plans"])
            )
            updates: dict[str, Row] = {}
            additions: dict[str, Row] = {}
            if req.action == "configure_road_plan" or (req.action == "update_plan_steps" and req.road):
                updating = req.action == "update_plan_steps"
                names = [g["road"] for g in current["gaps"] if g["eligible"] and
                         (req.scope == "all_online_gaps" or req.road == g["road"])]
                if updating:
                    names = [req.road] if req.road and req.road in roads else []
                if not names or data["as_of"][:10] > END:
                    raise SmartLightError("没有可配单灯调光的未配方案路段，请核对控制器在线情况和方案有效期。")
                for name in names:
                    additions[name] = dict(road_name=name, plan_name=name + "分时节能", end_date=END,
                                           template_key="custom" if req.steps else req.template_key, steps_json=_template(req, data),
                                           sync_dimming_rating=req.sync_dimming_rating)
            else:
                for plan in current["expired_plans"] if renew_expired else current["plans"]:
                    key = plan["plan_id"]
                    if plan.get("local_road") or (key != req.plan_id and req.scope not in ("all_expiring", "all_expired")):
                        continue
                    record = dict(overrides.get(key) or dict(plan_id=key, plan_name=plan["name"], renewed_end_date=None,
                                                              conflict_resolved=None, custom_steps_json=None))
                    if req.action == "renew":
                        target_end = current["plan_checks"]["renew_target"]
                        if not (renew_expired or plan.get("expiring")) or plan["end_date"] >= target_end:
                            continue
                        record["renewed_end_date"] = target_end
                    elif not req.plan_id:
                        raise SmartLightError("请指定需要修改的方案。")
                    else:
                        raw = [{**s, "unit": s.get("unit") or str(i)} for i, s in enumerate(data["steps"]) if s["plan_id"] == key]
                        active = apply_steps(raw, record)
                        edits: dict[str, Row] = json.loads(record.get("custom_steps_json") or "{}")
                        if req.action == "resolve_conflict":
                            keep, note = _resolve(active)
                            if not note or not plan["conflicts"]:
                                raise SmartLightError("未找到可安全合并的冲突指令，请核对灯具范围。")
                            record["conflict_resolved"] = note
                            for s in active:
                                if s not in keep:
                                    edits[s["unit"]] = {"skip": True}
                        else:
                            if not active or len(req.steps) != len(active):
                                raise SmartLightError("方案动作已变化，请刷新后逐条编辑。")
                            for s, edit in zip(sorted(active, key=lambda s: night_minute(s["clock"])), req.steps, strict=True):
                                if edit.time != s["clock"] and not night_minute(data["sunset"]) <= night_minute(edit.time) <= night_minute(data["sunrise"]):
                                    raise SmartLightError("调光时间应在日落和次日日出之间。")
                                if edit.time == s["clock"] and edit.brightness == (0 if s["on_off_model"] == 3 else s["dimming_pct"]):
                                    continue
                                edits[s["unit"]] = {"time": edit.time if edit.time != s["clock"] or not s["strat_time_type"] else None,
                                                    "brightness": edit.brightness}
                        record["custom_steps_json"] = json.dumps(edits)
                    updates[key] = record
            if not updates and not additions:
                raise SmartLightError("没有符合条件的方案，请重新核对。")
            if renew_expired:
                self._ledger.save_plans(list(updates.values()), [])
                return await self.get_canvas_plans_overview()
            result = _overview(data, {**overrides, **updates}, {**roads, **additions})
            if req.action in {"resolve_conflict", "update_plan_steps"} and any(
                p["conflicts"] for p in result["plans"] if p["plan_id"] in updates
            ):
                raise SmartLightError("同一盏灯在同一时间仍有冲突指令，请调整时间。")
            self._ledger.save_plans(list(updates.values()), list(additions.values()))
            return result

import base64
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from nanobot.smartlight.alarm_triage import RULES
from nanobot.smartlight.diagnosis_client import DIMENSIONS, health_summary
from nanobot.smartlight.errors import SmartLightConflictError, SmartLightError
from nanobot.smartlight.governance_center import GovernanceCenter
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.plan_governance import PlanAction
from nanobot.smartlight.plans import schedule_baseline
from nanobot.webui.smartlight_routes import CANVAS_ACTIONS, _dispatch_validated

Row = dict[str, Any]


class Service(GovernanceCenter):
    def __init__(self, folder: Path) -> None:
        self._ledger = SmartLightOpsLedger(folder)
        self.date = "2026-12-30"
        self.offline = False

    async def _plan_data(self, renewed: list[str]) -> Row:
        groups = [dict(street_id=name, road=name, effect="主道灯", effect_id="main", online=not self.offline and i < 2,
                       controllers=[name], lamps=1, watts=1000, rated=True, poles=[i], side="a", number=None)
                  for i, name in enumerate(["景观大道", "江北路", "离线路"])]
        groups.append(dict(groups[1], online=False, controllers=["other"], poles=[4]))
        active = self.date <= "2026-12-31"
        plans = [dict(plan_id="native", name="景观节能", end_date="2026-12-31", expiring=active)] if active or renewed else []
        steps = [dict(plan_id="native", unit=str(i), streets=["景观大道"], effects=["main"], sides=["a"], numbers=[],
                      clock="23:58", strat_time_type=0, start_adjust_min=0, on_off_model=i, power_model=2,
                      dimming_pct=50, action_label="隔一亮一 50%" if i else "调光 50%") for i in range(2)]
        return dict(as_of=self.date+" 02:00", sunrise="06:00", sunset="18:00", plans=plans, inventory=groups,
                    steps=steps, disabled=0, expired=int(not active), sides={"a": "北侧"})

    async def act(self, **payload: Any) -> Row:
        return await _dispatch_validated(self, "smartlight.canvas.plans_act", payload)


@pytest.mark.asyncio
async def test_renew_resolution_reopen_rollback_and_new_year(tmp_path: Path) -> None:
    svc = Service(tmp_path)
    assert "smartlight.canvas.plans_act" in CANVAS_ACTIONS
    initial = await svc.get_canvas_plans_overview()
    assert initial["plan_checks"]["expiring"] == 1
    assert initial["plans"][0]["conflicts"] and initial["plans"][0]["monthly_kwh"] is None
    assert "23:58" in initial["plans"][0]["resolution_preview"]
    await svc.act(action="renew", scope="all_expiring")
    resolved = await svc.act(action="resolve_conflict", plan_id="native")
    plan = resolved["plans"][0]
    assert not plan["conflicts"] and plan["monthly_kwh"] == 90.5 and len(plan["steps"]) == 1
    assert plan["end_date"] == "2027-12-31" and resolved["plan_checks"]["expiring"] == 0
    svc = Service(tmp_path)
    edited = await svc.act(action="update_plan_steps", plan_id="native", steps=[dict(time="00:00", brightness=60)])
    assert edited["plans"][0]["monthly_kwh"] == 72
    assert edited["plans"][0]["steps"][0]["sides"] == ["北侧"]
    restored = await svc.act(action="restore", scope="renewals")
    assert restored["plans"][0]["monthly_kwh"] == 72 and restored["plan_checks"]["expiring"] == 1
    await svc.act(action="renew", plan_id="native")
    svc.date = "2027-01-01"
    reopened = await svc.get_canvas_plans_overview()
    assert reopened["plans"][0]["days_left"] == 364 and reopened["expired"] == 0
    assert not (await svc.act(action="restore", plan_id="native"))["plans"]


@pytest.mark.asyncio
async def test_templates_exclude_offline_and_reject_invalid_scopes(tmp_path: Path) -> None:
    svc = Service(tmp_path)
    city = await svc.get_canvas_plans_overview()
    first, second = city["gaps"]
    assert first["monthly_kwh"] == 108 and first["online"] == 1 and first["controllers"] == 2
    assert second["monthly_kwh"] is None and not second["eligible"]
    for payload in [{"road": "离线路"}, {"road": "景观大道"}, {"scope": "all"},
                    {"road": "江北路", "scope": "all_online_gaps"},
                    {"road": "江北路", "steps": [dict(time="00:00", brightness=40), dict(time="23:30", brightness=70)]}]:
        with pytest.raises(SmartLightError):
            await svc.act(action="configure_road_plan", **payload)
    with pytest.raises(ValidationError):
        PlanAction.model_validate(dict(action="configure_road_plan", road="江北路", steps=[dict(time="24:60", brightness=103)]))
    batch = await svc.act(action="configure_road_plan", scope="all_online_gaps")
    assert batch["plan_checks"]["configured"] == 1 and batch["plan_checks"]["gaps"] == 1
    assert batch["plans"][-1]["monthly_kwh"] == 108 and batch["plans"][-1]["sync_dimming_rating"]
    custom = await svc.act(action="update_plan_steps", road="江北路", steps=[dict(time="01:00", brightness=70)])
    assert custom["plans"][-1]["monthly_kwh"] == 45
    await svc.act(action="restore", road="江北路")
    half = await svc.act(action="configure_road_plan", road="江北路", template_key="half_night", sync_dimming_rating=False)
    assert half["plans"][-1]["monthly_kwh"] == 105 and not half["plans"][-1]["sync_dimming_rating"]
    svc.offline = True
    assert (await svc.get_canvas_plans_overview())["plans"][-1]["monthly_kwh"] is None
    assert (await svc.act(action="restore", scope="all"))["plan_checks"]["overrides"] == 0


def test_selected_window_integrates_preexisting_dimming() -> None:
    steps = [dict(clock=t, dimming_pct=pct, power_model=2, on_off_model=0, matched_lamps=[[1, "主道灯", 1000]])
             for t, pct in (("22:00", 70), ("00:00", 50), ("05:00", 100))]
    assert schedule_baseline(steps, "01:00", True, False, "23:00") == pytest.approx((0.4, 0))
    assert schedule_baseline(steps, "03:00", True, False, "00:00") == pytest.approx((0.5, 0))


class Center(Service):
    _supports_alarm_rules = True
    fail = False

    async def _power_candidates(self, *, refresh: bool = False) -> list[Row]:
        return [dict(alone_lamp_id=k, pole_code="东路001", effect=effect, catalog_w=120, calibrated_w=360,
                     basis="三次实测折算为 359W") for k, effect in (("a", "主道灯"), ("b", "辅道灯"))]

    async def _governance_checks(self) -> tuple[Row, Row]:
        rules = [dict(rule_key=k, active=0, periodic=0, circuit_resolved=0, calibrated=k in self._ledger.alarm_calibrations())
                 for k in RULES]
        return dict(funnel={}, plan_rules=rules, clusters=[]), {"score": 75}

    async def _coordinate_rows(self) -> list[Row]:
        return [dict(road="东路", pole_code=f"东路{i:03}", lng=x, lat=24.5, cabinet_code="01")
                for i, x in [(1, 111.50111), (3, None), (5, 111.50191)]]

    async def _circuit_rows(self, *, refresh: bool = False) -> list[Row]:
        if self.fail:
            raise SmartLightError("缺巡测")
        lines = [dict(rturoad_id=k, addr="1-A-"+k, rated_a=r, phase="A", warn_enabled=True,
                      current_a=a, peak_a=a, n=4, healthy=True, full_a=a, lo=a, hi=a)
                 for k, a, r in [("1", 10, 2), ("2", 0, 2), ("3", None, 0), ("4", 1, 1)]]
        return [dict(rtu_code="01", name="一号箱", lines=lines, fresh=True, u_a=224, heads=[
            ["a", "东路001", "东路", "1", 95, True], ["b", "东路001", "东路", "", 95, True],
            ["c", "东路003", "东路", "3", 80, False], ["d", "西路001", "西路", "", 80, False],
        ])]

    async def run(self, **data: Any) -> Row:
        return await _dispatch_validated(self, "smartlight.canvas.governance_act", data)

    async def export_canvas_xlsx(self, *, kind: str) -> Row:
        assert kind == "config_governance"
        return await self.export_governance()


@pytest.mark.asyncio
async def test_center_round_trip_per_domain_and_seven_sheets(tmp_path: Path) -> None:
    svc = Center(tmp_path)
    initial = await _dispatch_validated(svc, "smartlight.canvas.governance_overview", {})
    assert [d["automatic"] for d in initial["domains"]] == [len(RULES), 1, 2, 1, 3, 2]
    assert all(d["original"] == d["manual"] + d["automatic"] + d["applied"] for d in initial["domains"])
    await svc.run(action="apply_all_recommended", domain="coords")
    assert (await svc.get_canvas_governance_overview())["totals"]["applied"] == 1
    await svc.act_canvas_coords(action="set_point", pole_code="东路003", lng=111.512345, lat=24.49123)
    await svc.run(action="apply_all_recommended")
    assert not (await svc.run(action="apply_all_recommended"))["changed"]
    svc = Center(tmp_path)
    done = await svc.get_canvas_governance_overview()
    assert done["totals"]["applied"] == len(RULES) + 9 and done["totals"]["automatic"] == 0 and done["recent"]
    assert svc._ledger.pole_coordinates()["东路003"]["source"] == "map_picked"
    configs, bindings = svc._ledger.circuit_records()
    assert set(configs) == {"1", "2"} and set(bindings) == {"b"}
    report = await _dispatch_validated(svc, "smartlight.canvas.export_xlsx", {"kind": "config_governance"})
    with ZipFile(BytesIO(base64.b64decode(report["base64"]))) as wb:
        assert len([f for f in wb.namelist() if f.startswith("xl/worksheets/sheet")]) == 7
        assert b"359W" in wb.read("xl/worksheets/sheet7.xml")
        assert b"111.512345" in wb.read("xl/worksheets/sheet3.xml")
        assert b"11.2" in wb.read("xl/worksheets/sheet4.xml")
        assert b"2027-12-31" in wb.read("xl/worksheets/sheet6.xml")
        assert all(b"plan_false" not in wb.read(f) for f in wb.namelist())
    await svc.run(action="restore_all", domain="power", alone_lamp_id="a")
    assert set(svc._ledger.lamp_power_configs()) == {"b"}
    with pytest.raises(SmartLightConflictError):
        await svc.run(action="apply_all_recommended", domain="power", alone_lamp_id="unknown")
    with pytest.raises(ValidationError):
        await svc.run(action="restore_all", alone_lamp_id="a")
    await svc.run(action="restore_all", domain="bindings")
    assert svc._ledger.circuit_records() == (configs, {})
    await svc.run(action="restore_all")
    assert await svc.get_canvas_governance_overview() == initial


@pytest.mark.asyncio
async def test_center_rejects_bad_requests_and_partial_or_concurrent_write(tmp_path: Path) -> None:
    svc = Center(tmp_path)
    before = svc._ledger.config_snapshot()
    with pytest.raises(ValidationError):
        await svc.run(action="restore_all", domain="invalid")
    with pytest.raises(ValidationError):
        await svc.run(action="apply_all_recommended", road="东路")
    svc.fail = True
    with pytest.raises(SmartLightError, match="缺巡测"):
        await svc.run(action="apply_all_recommended")
    assert svc._ledger.config_snapshot() == before
    await svc.run(action="apply_all_recommended", domain="alarms")
    with pytest.raises(SmartLightConflictError):
        svc._ledger.commit_configs(before, before)
    assert svc._ledger.alarm_calibrations() == set(RULES)


def test_verified_closures_reduce_only_corresponding_health_deductions() -> None:
    cards: list[Row] = [dict(category=k, severity="high", count=20) for k in DIMENSIONS]
    original = health_summary(cards)["score"]
    cards[0].update(original_count=20, count=15)
    result = health_summary(cards)
    assert result["original_score"] == original and result["score"] > original
    assert [c["deduction"] for c in cards] == [9, 12, 12, 12]
    assert result["score"] == round(sum(d["score"] for d in result["dimensions"]) / 4, 1)

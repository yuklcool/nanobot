from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nanobot.smartlight.errors import SmartLightError
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.plan_governance import PlanAction, PlanGovernance
from nanobot.smartlight.plans import schedule_baseline
from nanobot.webui.smartlight_routes import CANVAS_ACTIONS, _dispatch_validated

Row = dict[str, Any]


class Service(PlanGovernance):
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

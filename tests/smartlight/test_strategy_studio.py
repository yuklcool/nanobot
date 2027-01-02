from datetime import datetime

import pytest

from nanobot.smartlight.errors import SmartLightError
from nanobot.smartlight.events import canvas_focus_from_tool_call
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.strategy_engine import (
    Draft,
    Node,
    Unit,
    active_ratings,
    aligned_underload,
    evaluate,
    parse_intent,
)
from nanobot.smartlight.strategy_sql import patrol_sql
from nanobot.webui.smartlight_routes import CANVAS_ACTIONS

SUN = {"sunset": "18:00", "sunrise": "06:00"}


def arm(rank=1, side="东侧", **changes):
    item = dict(rank=rank, pole=f"街{side}{rank}", watts=100, special="", side=side, effect="主道灯",
                road="街", branch="箱1", addr="1-A-2", amps=10, line="回路", rtu="箱", online=True, locked=False)
    return {**item, **changes}


def spec(text="日落全亮，00:00调光50%，日出关灯", **options):
    return Draft.model_validate(dict(roads=["街"], name="夜间", start="2026-01-01", end="2027-12-31",
                                     nodes=parse_intent(text, ["主道灯", "景观灯", "景观灯-1"]), **options))


def test_noon_clock_parsing_and_energy():
    draft = spec("日落提前10分钟全亮，22:30东侧主道灯70%，西侧景观灯-1隔二亮一60%，日出后5分钟关灯")
    assert draft.nodes[1].units == [
        Unit(side="东侧", effect="主道灯", pct=70), Unit(side="西侧", effect="景观灯-1", mode="third", pct=60),
    ]
    no_comma = parse_intent("日落提前10分钟全亮，22:00主道灯70%辅道灯关灯，日出关灯", ["主道灯", "辅道灯"])
    assert no_comma[1].units == [
        Unit(effect="主道灯", pct=70),
        Unit(effect="辅道灯", mode="off", pct=100),
    ]
    assert draft.nodes[0].offset == -10 and draft.nodes[-1].offset == 5
    v = evaluate(spec(), [arm()], SUN)
    assert not v["errors"] and v["energy"] == .9 and v["saving"] == .3
    assert v["month"] == 7.02 and v["year"] == 85.41 and v["minimum"] == 50
    assert (v["close"], v["open"]) == ("17:58", "06:02")
    assert v["ratings"][0]["amps"] == [10, 5, 0]
    assert evaluate(spec(), [arm()], {"sunset": "19:00", "sunrise": "05:00"})["saving"] == .25
    with pytest.raises(SmartLightError):
        spec("日落调光120%")
    with pytest.raises(SmartLightError, match="相对日出或日落的提前和推迟时间不能超过 3 小时"):
        spec("日落提前181分钟全亮，日出关灯")
    errors = evaluate(spec("日落全亮，02:00调光50%，23:00调光70%，日出关灯"), [arm()], SUN)["errors"]
    assert any(e.startswith("请按傍晚到次日清晨的顺序排列") for e in errors)


def test_stagger_protection_and_no_fabricated_load():
    group = [arm(), arm(2), arm(1, "西侧"), arm(2, "西侧"), arm(4, special="保护"),
             arm(5, special="故障"), arm(6, online=False)]
    v = evaluate(spec("日落全亮，23:00隔一亮一奇亮偶灭60%，日出关灯"), group, SUN)
    assert [a["values"][1] for a in v["arms"]] == [60, 0, 0, 60, 100, None, None]
    assert v["skipped"] == 2 and not v["ratings"] and v["rated"] == .5
    assert not v["errors"] and v["curve"][-1]["kw"] == 0
    assert evaluate(spec(), [arm(online=False)], SUN)["errors"]
    draft = spec()
    draft.nodes[1].units.append(Unit(pct=80))
    assert any("同一盏灯在同一时间有两条冲突指令" in e for e in evaluate(draft, group, SUN)["errors"])


def test_external_shared_and_pole_cannot_disconnect_branch():
    draft = spec("日落合闸，00:00分闸", channel="relay")
    for group in ([arm(locked=True)], [arm(), arm(2, road="共路")], [arm(branch="", locked=True)]):
        v = evaluate(draft, group, SUN)
        assert not v["targets"] and not v["ratings"] and v["errors"]
    assert not evaluate(spec(pole="街东侧1"), [arm()], SUN)["targets"]
    v = evaluate(draft, [arm(special="故障", online=False)], SUN)
    assert v["targets"] == ["箱1"] and not v["errors"] and v["saving"] == 0
    draft.nodes.insert(1, Node(kind="fixed", clock="23:00", units=[Unit(pct=60)]))
    assert evaluate(draft, [arm()], SUN)["errors"]


def test_binding_receipt_and_priority_are_reversible(tmp_path):
    ledger = SmartLightOpsLedger(tmp_path)
    before = ledger.revision()
    normal = spec()
    temp = spec("日落全亮，00:00调光70%，日出关灯", holiday=True)
    temp.end = temp.start
    for key, draft in (("temporary", temp), ("routine", normal)):
        v = evaluate(draft, [arm()], SUN)
        ledger.save_lighting(key, dict(spec=draft.model_dump(mode="json"), curve=v["curve"], ratings=v["ratings"]))
    assert ledger.revision() != before
    saved = SmartLightOpsLedger(tmp_path).lighting_plans()
    row = dict(hitch_name="回路欠电流", hitch_intro="回路欠电流(1-A-2|5/10)", rtu_code="箱",
               occur_date="2026-01-01 01:18:15")
    assert not aligned_underload(row, active_ratings(saved, "2026-01-01"))
    ratings = active_ratings(saved, "2026-01-02")
    assert aligned_underload(row, ratings)
    assert not aligned_underload(dict(row, unsafe_box=True), ratings)
    assert not aligned_underload(dict(row, hitch_name="漏电"), ratings)
    assert not aligned_underload(dict(row, hitch_intro="回路欠电流(1-A-2|0/10)"), ratings)
    ledger.save_lighting("temporary", None)
    assert aligned_underload(row, active_ratings(ledger.lighting_plans(), "2026-01-01"))
    ledger.save_lighting("routine", None)
    assert not ledger.lighting_plans()


def test_focus_and_history_pruning():
    assert "smartlight.canvas.strategy" in CANVAS_ACTIONS
    focus = canvas_focus_from_tool_call("smartlight_schedule", {"road": "江北路", "view": "strategy_studio"}, "{}")
    assert focus and focus[0] == "control" and focus[1]["category"] == "strategy_studio"
    sql = patrol_sql(["a'1"], datetime(2026, 12, 31, 18), datetime(2027, 1, 1, 7))
    assert "alone_lamp_id IN ('a''1')" in sql and sql.count("TIMESTAMP '") == 2
    assert "NOW()" not in sql and "is_online" not in sql


def test_january_draft_uses_current_year_end():
    from nanobot.smartlight.strategy_engine import StrategyRequest
    from nanobot.smartlight.strategy_service import _draft

    data = {
        "arms": [arm()],
        "streets": {"s1": "街"},
        "names": {},
        "steps": [],
        "effects": {"e1": "主道灯"},
        "sides": {"d1": "东侧"},
        "flags": [],
    }
    jan = _draft(StrategyRequest(action="draft", roads=["街"]), data, "2027-01-02", {})
    assert jan["spec"]["start"] == "2027-01-02"
    assert jan["spec"]["end"] == "2027-12-31"
    dec = _draft(StrategyRequest(action="draft", roads=["街"]), data, "2026-12-30", {})
    assert dec["spec"]["end"] == "2027-12-31"


@pytest.mark.asyncio
async def test_verify_strips_fractional_seconds_and_detects_on_off_mismatch_without_dimming():
    from nanobot.smartlight.strategy_service import _verify

    class FakeSql:
        async def query_one(self, _query: str, request_id: str = ""):
            return {
                "samples": [
                    # Target is 0% (OFF), controller omits dimming_value (pct=None), but burning 39.85W -> 有差异
                    {"id": "a1", "stamp": "2027-01-03 00:20:07.838", "watts": 39.85, "pct": None, "switched": 1},
                    # Target is 70% (ON), controller omits dimming_value, watts=0 -> 有差异
                    {"id": "a2", "stamp": "2027-01-03 00:20:07.88", "watts": 0.0, "pct": None, "switched": 1},
                    # Skipped arm -> skipped=True, state=待核实
                    {"id": "a3", "stamp": "2027-01-03 00:20:07.912", "watts": 90.89, "pct": None, "switched": 1},
                ],
                "cmds": [{"imei": "c1", "sent": "2027-01-02 22:00:01.412", "received": "2027-01-02 22:00:03.05"}],
            }

    draft = Draft.model_validate(
        dict(
            roads=["街"],
            name="核验",
            start="2027-01-01",
            end="2027-12-31",
            nodes=parse_intent("日落全亮，22:00主道灯70%辅道灯关灯，日出关灯", ["主道灯", "辅道灯"]),
        )
    )
    preview = {
        "arms": [
            {"id": "a1", "pole": "杆1", "side": "东侧", "effect": "辅道灯", "controller": "c1", "values": [100, 0, 0]},
            {"id": "a2", "pole": "杆2", "side": "东侧", "effect": "主道灯", "controller": "c2", "values": [100, 70, 0]},
            {"id": "a3", "pole": "杆3", "side": "东侧", "effect": "主道灯", "controller": "c3", "values": [None, None, None]},
        ]
    }
    solar = {"yesterday": {"sunset": "17:58", "sunrise": "07:18"}, "today": {"sunset": "17:59", "sunrise": "07:18"}}
    rows = await _verify(FakeSql(), draft, preview, solar, datetime(2027, 1, 3, 2, 15))
    assert rows[0]["stamp"] == "2027-01-03 00:20:07"
    assert rows[0]["sent"] == "2027-01-02 22:00:01"
    assert rows[0]["received"] == "2027-01-02 22:00:03"
    assert rows[0]["state"] == "有差异" and rows[0]["skipped"] is False
    assert rows[1]["stamp"] == "2027-01-03 00:20:07"
    assert rows[1]["state"] == "有差异"
    assert rows[2]["state"] == "待核实" and rows[2]["skipped"] is True


def test_wave37_assets_sql_recovers_48h_his_coplog_and_draft_reports_mismatched_sides():
    from nanobot.smartlight.hezhou_sql import build_plans_overview_sql
    from nanobot.smartlight.strategy_engine import StrategyRequest
    from nanobot.smartlight.strategy_service import _draft
    from nanobot.smartlight.strategy_sql import assets_sql

    sql = assets_sql(datetime(2027, 1, 3, 3, 35), "a.lamp_power")
    assert "his_48h AS MATERIALIZED" in sql
    assert "h48.alone_lamp_id IS NOT NULL" in sql
    assert "h.alone_lamp_id = ANY(c.ids)" in sql

    plans_sql = build_plans_overview_sql()
    assert "LEFT JOIN lamp_readings lc USING (alone_lamp_id)" in plans_sql

    ns_arms = [
        arm(1, "北侧", road="康寿路", effect="主道灯"),
        arm(1, "南侧", road="康寿路", effect="辅道灯"),
    ]
    data = {
        "arms": ns_arms,
        "streets": {"s1": "康寿路"},
        "names": {},
        "steps": [],
        "effects": {"e1": "主道灯", "e2": "辅道灯"},
        "sides": {"d1": "北侧", "d2": "南侧"},
        "flags": [],
    }
    res = _draft(
        StrategyRequest(
            action="draft",
            intent="康寿路日落全亮，22:00东侧主道灯70%，日出关灯",
        ),
        data,
        "2027-01-03",
        {},
    )
    assert any("所选道路仅有北侧、南侧灯具，未找到东侧" in n for n in res["notes"])
    ev = evaluate(Draft.model_validate(res["spec"]), ns_arms, SUN)
    assert any("该范围无东侧，仅有北侧、南侧" in e for e in ev["errors"])

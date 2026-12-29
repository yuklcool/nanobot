from pathlib import Path
from typing import Any

import pytest

from nanobot.smartlight.circuit_governance import CircuitGovernance, assemble, configured_alarms
from nanobot.smartlight.errors import SmartLightError
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.webui.smartlight_routes import _dispatch_validated

Row = dict[str, Any]


def line(key: str, peak: float | None, **fields: Any) -> Row:
    data: Row = dict(rturoad_id=key, addr=f"1-A-{key}", phase="A", rated_a=1.93, warn_enabled=True,
                     current_a=peak, peak_a=peak, healthy=True, n=5, full_a=peak, lo=peak, hi=peak)
    data.update(fields)
    return data


def cabinet() -> Row:
    return dict(rtu_code="0774", name="测试箱", u_a=229, fresh=True, lines=[
        line("1", 10, dn=5, dlo=7, dhi=7, dim_a=7),
        line("2", 0.35), line("3", 0.36, current_a=0), line("4", None),
        line("5", 0, protected=True), line("6", 0, n=1), line("7", None, rated_a=0),
        line("8", 13.5, rated_a=10), line("9", 15, lo=8),
    ], heads=[
        ["a", "东路001", "东路", "1", 90, True], ["b", "东路001", "东路", "", 90, False],
        ["c", "东路003", "东路", None, 90, False], ["d", "东路005", "东路", "1", 90, False],
        ["e", "东路三G003", "东路", "", 90, False], ["f", "西路001", "西路", "7", 110, False],
    ])


class Service(CircuitGovernance):
    def __init__(self, path: Path) -> None:
        self._ledger = SmartLightOpsLedger(path)
        self.box = cabinet()

    async def _circuit_rows(self, *, refresh: bool = False) -> list[Row]:
        return [self.box]

    async def act(self, action: str, scope: str = "all", **fields: Any) -> Row:
        return await _dispatch_validated(self, "smartlight.canvas.circuits_act", dict(action=action, scope=scope, **fields))


def test_peak_bounds_supply_and_conflicting_anchors() -> None:
    box = cabinet()
    rows = assemble([box], {}, {})[0]
    lines = rows["circuits"]
    assert [r["mode"] for r in lines] == ["tune_rating", "mute_empty", "tune_rating", None, None, None, "tune_rating", None, None]
    assert lines[0]["recommended_a"] == 11.2 and lines[0]["dimmed_a"] == 7.84
    assert lines[2]["loaded_missing"] and lines[6]["recommended_a"] == 0.56
    assert [h["suggested_id"] for h in rows["lamps"]] == ["1", "1", ""]
    box["heads"].append(["g", "东路005", "东路", "8", 80, False])
    assert not assemble([box], {}, {})[0]["lamps"][1]["suggested_id"]
    box["u_a"] = 100
    assert not assemble([box], {}, {})[0]["circuits"][0]["mode"]
    for flag in (dict(leakage=True), dict(disabled=True), dict(fresh=False)):
        assert not any(c["mode"] for c in assemble([cabinet() | flag], {}, {})[0]["circuits"])


@pytest.mark.asyncio
async def test_circuit_rpc_persistence_manual_scope_and_restore(tmp_path: Path) -> None:
    svc = Service(tmp_path)
    preview = await _dispatch_validated(svc, "smartlight.canvas.circuits_preview", {"road": "东路"})
    assert preview["summary"]["automatic"] == 2
    assert await svc.act("bind_suggested", "pole", rtu_code="0774", pole_codes=["东路003"]) == {"changed": 1}
    assert await svc.act("bind_suggested") == {"changed": 1}
    for key in ("2", "foreign"):
        with pytest.raises(SmartLightError):
            await svc.act("bind_manual", "cabinet", rtu_code="0774", rturoad_id=key)
    assert await svc.act("bind_manual", "cabinet", rtu_code="0774", road="东路", rturoad_id="3") == {"changed": 1}
    assert await svc.act("mute_empty") == {"changed": 1}
    assert await svc.act("tune_rating", "circuit", rtu_code="0774", rturoad_id="1") == {"changed": 1}
    svc = Service(tmp_path)
    data = await svc.get_canvas_circuits_preview()
    lines = data["boxes"][0]["circuits"]
    assert data["summary"]["unbound"] == 0
    assert lines[0]["pole_count"] == 3 and lines[0]["lamp_count"] == 4 and lines[0]["applied"]
    assert lines[1]["applied"] and lines[2]["lamp_count"] == 1
    svc.box["lines"][1]["current_a"] = 2
    changed = await svc.get_canvas_circuits_preview()
    assert not changed["boxes"][0]["circuits"][1]["applied"]
    assert await svc.act("restore_config") == {"changed": 2}
    assert await svc.act("restore_bindings", "cabinet", rtu_code="0774") == {"changed": 3}
    assert (await svc.get_canvas_circuits_preview())["summary"]["unbound"] == 3


def test_only_matching_steady_alarm_is_resolved() -> None:
    boxes = assemble([cabinet()], {}, {})
    for c in boxes[0]["circuits"][:2]:
        c["applied"] = True
    alarms = [dict(alarm_id=i, rtu_code="0774", hitch_name=name, hitch_intro=f"{name}({addr})")
              for i, (name, addr) in enumerate([
                  ("回路过电流", "1-A-1|10.1/1.93"), ("回路欠电流", "1-A-2|0/1.93"),
                  ("支路漏电", "1-A-1"), ("回路过电流", "1-A-1|30/1.93"),
                  ("回路断路", "1-A-1"), ("回路断路", "1-A-2,1-A-3"),
              ])]
    assert configured_alarms(boxes, alarms) == {"0": "overcurrent_mismatch", "1": "empty_circuit"}

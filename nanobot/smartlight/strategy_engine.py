"""Local-only lighting studio. Minutes run from noon to noon, including midnight."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .errors import SmartLightError
from .plans import night_minute

Row = dict[str, Any]


class Unit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    side: str = ""
    effect: str = ""
    branch: str = ""
    mode: Literal["all", "odd", "even", "third", "off"] = "all"
    pct: int = Field(default=100, ge=0, le=100)
    roads: list[str] = []
    numbers: list[str] = []


class Node(BaseModel):
    kind: Literal["sunset", "fixed", "sunrise"]
    clock: str = Field(default="00:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    offset: int = Field(default=0, ge=-180, le=180)
    units: list[Unit] = Field(min_length=1, max_length=120)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    roads: list[str] = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=80)
    start: date
    end: date
    channel: Literal["lamp", "relay"] = "lamp"
    holiday: bool = False
    protect: bool = True
    stagger: bool = True
    cycle: Literal[1, 3, 7] = 3
    sync_relay: bool = True
    sync_rating: bool = True
    nodes: list[Node] = Field(min_length=1, max_length=32)
    pole: str = ""
    cabinet: str = ""


class StrategyRequest(BaseModel):
    action: Literal["catalog", "draft", "preview", "save", "restore", "verify", "resend", "simulate"]
    spec: Draft | None = None
    roads: list[str] = []
    intent: str = Field(default="", max_length=2000)
    plan_id: str = ""
    season: Literal["today", "winter", "summer"] = "today"
    confirmed: bool = False
    pole: str = ""
    cabinet: str = ""
    recovery: Literal["next", "hour", "sunrise"] = "next"


def clock(m: int) -> str:
    h, n = divmod((m + 720) % 1440, 60)
    return f"{h:02}:{n:02}"


def minute(node: Node, sun: Row) -> int:
    if node.kind == "fixed":
        return night_minute(node.clock)
    return night_minute(sun[node.kind]) + node.offset


_TIME = re.compile(r"(日落|日出)(?:\s*(提前|推迟|延后|前|后)\s*(\d+)\s*分(?:钟)?)?|"
                   r"(?<!\d)([01]?\d|2[0-3])(?:[:：]([0-5]\d)|点(半|\d{1,2}分?)?)")
_MODE = {"偶亮": "even", "奇灭": "even", "隔二亮一": "third", "隔两亮一": "third",
         "隔一亮一": "odd", "奇亮": "odd", "偶灭": "odd", "关灯": "off", "全灭": "off", "分闸": "off"}


def parse_units(text: str, effects: list[str]) -> list[Unit]:
    units: list[Unit] = []
    side = ""
    text = re.sub(r"([东西南北中])路侧", r"\1侧", text)
    effect_roots = [
        *(re.escape(e.rstrip("灯")) + "灯?" for e in sorted(effects, key=len, reverse=True) if e.rstrip("灯")),
        r"主道灯?",
        r"辅道灯?",
        r"人行道?灯?",
        r"景观灯?(?:-\d+)?",
    ]
    text = re.sub(
        rf"([%％]|全亮|开灯|关灯|全灭|合闸|分闸|奇灭|偶灭|奇亮|偶亮|亮一)\s*(?=(?:{'|'.join(effect_roots)}))",
        r"\1，",
        text,
    )
    for part in re.split(r"[,，、和及；;]|(?=[东西南北中]侧)", text):
        if match := re.search("[东西南北中]侧", part):
            side = match[0]
        effect = next((e for e in sorted(effects, key=len, reverse=True) if e.rstrip("灯") in part), "")
        level = re.search(r"(\d+)\s*[%％]", part)
        mode = next((value for key, value in _MODE.items() if key in part), "all")
        if "关灯" in part and "隔" not in part:
            mode = "off"
        if not (effect or level or mode != "all" or re.search("全亮|开灯|合闸", part)):
            continue
        if level and int(level[1]) > 100:
            raise SmartLightError("调光比例请填入零到百分之百。")
        units.append(Unit.model_validate(dict(side=side, effect=effect, mode=mode,
                                              pct=int(level[1]) if level else 100)))
    return units or [Unit()]


def parse_intent(text: str, effects: list[str]) -> list[Node]:
    times = list(_TIME.finditer(text))
    nodes: list[Node] = []
    for i, match in enumerate(times):
        part = text[match.end():times[i+1].start() if i+1 < len(times) else None]
        if match[1]:
            offset = int(match[3] or 0) * (-1 if match[2] in ("前", "提前") else 1)
            if abs(offset) > 180:
                raise SmartLightError("相对日出或日落的提前和推迟时间不能超过 3 小时。")
            units = parse_units(part, effects)
            if match[1] == "日出" and not re.search("亮|调光|%|％|开灯", part):
                units = [Unit(mode="off")]
            nodes.append(Node(kind="sunset" if match[1] == "日落" else "sunrise", offset=offset, units=units))
        else:
            m = int(match[5] or ("30" if match[6] == "半" else (match[6] or "0").rstrip("分")))
            if m >= 60:
                raise SmartLightError("请检查钟点的分钟数。")
            nodes.append(Node(kind="fixed", clock=f"{int(match[4]):02}:{m:02}", units=parse_units(part, effects)))
    if not times:
        if text.strip() and not re.search("百分|亮|关灯|调光|%|％|分闸|合闸|开启", text):
            raise SmartLightError("请补充开关灯时间或亮度。")
        nodes.append(Node(kind="fixed", clock="23:00", units=parse_units(text or "调光70%", effects)))
    if nodes[0].kind == "fixed":
        nodes.insert(0, Node(kind="sunset", units=[Unit()]))
    if nodes[-1].kind != "sunrise" and any(u.mode != "off" for u in nodes[-1].units):
        nodes.append(Node(kind="sunrise", units=[Unit(mode="off")]))
    return nodes


def applies(unit: Unit, arm: Row) -> bool:
    return (not unit.roads or arm["road"] in unit.roads) and (
        not unit.numbers or arm["number"] in unit.numbers) and all(
            not value or arm[key] == value for key, value in (
                ("side", unit.side), ("effect", unit.effect), ("branch", unit.branch)))


def level(unit: Unit, arm: Row, stagger: bool) -> int:
    index = arm["rank"] + int(stagger and arm["side"] in ("西侧", "北侧", "下行"))
    if unit.mode == "off" or (unit.mode == "third" and index % 3 != 1):
        return 0
    if unit.mode in ("odd", "even") and index % 2 != int(unit.mode == "odd"):
        return 0
    return unit.pct


def select(spec: Draft, arms: list[Row]) -> list[Row]:
    return [a for a in arms if a["road"] in spec.roads and (not spec.pole or a["pole"] == spec.pole)
            and (not spec.cabinet or spec.cabinet in (a["rtu"], a["box"], a["cabinet"], a.get("box_code")))]


def evaluate(spec: Draft, arms: list[Row], sun: Row) -> Row:
    selected = select(spec, arms)
    if not selected:
        raise SmartLightError("所选范围没有灯具，请重新选择道路。")
    errors: list[str] = []
    if spec.end < spec.start:
        errors.append("结束日期早于开始日期")
    missing = set(spec.roads) - {a["road"] for a in selected}
    if missing:
        errors.append("未找到灯具：" + "、".join(sorted(missing)))
    relay = spec.channel == "relay"
    silent = set(spec.roads) - {a["road"] for a in selected if a["online"]}
    if silent and not relay:
        errors.append("近期没有单灯控制器回复的道路：" + "、".join(sorted(silent)))
    shared = {a["branch"] for a in arms if a["road"] not in spec.roads}
    blocked = {a["branch"] for a in selected if a["locked"] or a["branch"] in shared}
    if spec.pole:
        blocked.update(a["branch"] for a in selected)
    branches = sorted({a["branch"] for a in selected if a["branch"]} - blocked)
    targets = sorted({a["branch"] for a in selected if a["branch"] in branches and
                      any(applies(u, a) for node in spec.nodes for u in node.units)})
    if relay and not targets:
        errors.append("没有可独立控制的安全支路，请核对供电归属")
    times = [minute(n, sun) for n in spec.nodes]
    if times != sorted(set(times)):
        errors.append("请按傍晚到次日清晨的顺序排列，并合并同一时间的动作")
    duration = [max(0, end-start) for start, end in zip(times, [*times[1:], 1440], strict=True)]
    loads = [0.0] * len(times)
    rated = 0.0
    outputs: list[Row] = []
    circuits: dict[str, list[Row]] = defaultdict(list)
    skipped = 0
    matched: set[tuple[int, int]] = set()
    for arm in selected:
        disabled = arm["special"] in ("故障", "指定关灯")
        usable = not disabled and (arm["branch"] in targets if relay else arm["online"])
        values: list[int | None] = []
        value = 0
        for i, node in enumerate(spec.nodes):
            hits: set[int] = set()
            for j, u in enumerate(node.units):
                if not applies(u, arm):
                    continue
                matched.add((i, j))
                hits.add(level(u, arm, spec.stagger))
            if len(hits) > 1:
                errors.append(f"{clock(times[i])} 同一盏灯在同一时间有两条冲突指令")
            if hits:
                value = max(hits)
            if spec.protect and arm["special"] == "保护" and i < len(times)-1:
                value = 100
            values.append(value if usable else None)
            if usable:
                loads[i] += arm["watts"] * value / 100
        if usable:
            rated += arm["watts"]
        else:
            skipped += 1
        out = {**arm, "values": values}
        outputs.append(out)
        if arm["line"]:
            circuits[arm["line"]].append(out)
    avail_sides = sorted({a["side"] for a in selected if a.get("side")})
    avail_effects = sorted({a["effect"] for a in selected if a.get("effect")})
    for i, node in enumerate(spec.nodes):
        for j, u in enumerate(node.units):
            if (i, j) not in matched:
                if u.side and u.side not in avail_sides:
                    detail = f"（该范围无{u.side}，仅有{'、'.join(avail_sides) or '无路侧标记'}）"
                elif u.effect and u.effect not in avail_effects:
                    detail = f"（该范围无{u.effect}，仅有{'、'.join(avail_effects) or '无用途标记'}）"
                else:
                    detail = ""
                errors.append(f"第 {i+1} 段的第 {j+1} 条规则未匹配到灯具{detail}")
            if relay and (u.side or u.effect or u.numbers or u.pct != 100 or u.mode not in ("all", "off")):
                errors.append("接触器只能整路合闸或分闸")
    if not relay and (not rated or any(a["watts"] <= 0 and a["values"][0] is not None for a in outputs)):
        errors.append("缺少可用灯具或额定功率，无法完整测算")
    if relay:
        if any(u.branch and u.branch not in branches for n in spec.nodes for u in n.units):
            errors.append("所选支路已不可控，请重新选择")
        for branch in targets:
            if spec.protect and any(a["branch"] == branch and a["special"] == "保护" for a in selected):
                errors.append("支路含路口保护灯，请保留整夜供电")
            actions = [u.mode for n in spec.nodes for u in n.units if not u.branch or u.branch == branch]
            if actions[0] != "all":
                errors.append(f"{branch}缺少合闸动作")
            if actions[-1] != "off":
                errors.append(f"{branch}缺少分闸动作")
    if relay and any(u.roads for n in spec.nodes for u in n.units):
        errors.append("接触器请按整条支路设置，不可单独限制道路")
    if not relay and any(u.branch for n in spec.nodes for u in n.units):
        errors.append("单灯方案不能指定接触器支路")
    if len(times) < 2 or (not relay and (loads[-1] or not loads[0])):
        errors.append("首段需亮灯，末段需全部关灯")
    consumed = sum(w*d for w, d in zip(loads, duration, strict=True)) / 60000
    saving = rated * max(0, times[-1]-times[0]) / 60000 - consumed
    curve = [dict(time=clock(t), minute=t, kw=round(w/1000, 4)) for t, w in zip(times, loads, strict=True)]
    ratings: list[Row] = []
    counts = Counter(a["line"] for a in arms)
    for key, group in circuits.items():
        a = group[0]
        total = sum(g["watts"] for g in group)
        if (len({g["road"] for g in group}) != 1 or not total or (a["amps"] or 0) <= 0 or a["branch"] not in targets or len(group) != counts[key]
                or any(None in g["values"] or g["watts"] <= 0 for g in group)):
            continue
        amps = [round(a["amps"] * sum(g["watts"]*g["values"][i] for g in group)/total/100, 2)
                for i in range(len(times))]
        ratings.append(dict(line=key, road=a["road"], rtu=a["rtu"], addr=a["addr"], amps=amps))
    if not relay:
        # Do not switch a shared contactor when only some lamps on the branch are addressed.
        partial = {a["branch"] for a in selected if not any(
            applies(u, a) for n in spec.nodes for u in n.units)}
        targets = [b for b in targets if b not in partial]
    return dict(arms=outputs, branches=branches, targets=targets, blocked=len(blocked-{""}), skipped=skipped, ratings=ratings,
                errors=list(dict.fromkeys(errors)), silent=sorted(silent), curve=curve,
                close=clock(times[0]-2), open=clock(times[-1]+2), rated=round(rated/1000, 3),
                energy=round(consumed, 3), saving=round(saving, 3), month=round(saving*30*.78, 2),
                year=round(saving*365*.78, 2), minimum=round(min(loads[:-1] or [0])*100/rated, 1) if rated else 0)


def daily_curve(item: Row, day: str) -> list[Row]:
    """Re-evaluate astronomical boundaries without changing the saved load weights."""
    curve: list[Row] = item["curve"]
    if not item.get("calendar"):
        return curve
    sun = item["calendar"].get(day)
    if not sun:
        return []
    ticks = [minute(Node.model_validate(node), sun) for node in item["spec"]["nodes"]]
    if ticks != sorted(set(ticks)):
        return []
    return [dict(point, minute=t, time=clock(t)) for point, t in zip(curve, ticks, strict=True)]


def active_ratings(saved: dict[str, Row], day: str) -> dict[tuple[str, str], Row]:
    """Temporary overrides take priority, then newest first. Restore reveals the previous plan."""
    result: dict[tuple[str, str], Row] = {}
    covered: set[str] = set()
    for item in sorted(saved.values(), key=lambda x: not x["spec"]["holiday"]):
        spec = item["spec"]
        if not spec["start"] <= day <= spec["end"]:
            continue
        curve = daily_curve(item, day)
        if not curve:
            covered.update(spec["roads"])
            continue
        for line in item["ratings"]:
            if line["road"] not in covered:
                result.setdefault((line["rtu"], line["addr"]), dict(line, curve=curve))
        covered.update(spec["roads"])
    return result


def aligned_underload(box: Row, ratings: dict[tuple[str, str], Row]) -> bool:
    """Only annotate an already classified, measured undercurrent. Never hide supply faults."""
    if box.get("unsafe_box") or box.get("hitch_name") != "回路欠电流":
        return False
    stamp = str(box.get("occur_date") or "")
    if not re.fullmatch(r"\d\d:\d\d", stamp[11:16]):
        return False
    tick = night_minute(stamp[11:16])
    intro = str(box.get("hitch_intro") or "").replace("（", "(").replace("）", ")")
    for part in re.split("[,，]", intro.removeprefix("回路欠电流(").removesuffix(")")):
        m = re.fullmatch(r"\s*(\d+-[ABC]-\d+)\s*\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*", part)
        if not m or not (line := ratings.get((box["rtu_code"], m[1]))):
            return False
        i = max((i for i, point in enumerate(line["curve"]) if point["minute"] <= tick), default=-1)
        if i < 0 or not 0 < line["amps"][i] < float(m[3]) or not line["amps"][i]*.85 <= float(m[2]) <= line["amps"][i]*1.15:
            return False
    return True

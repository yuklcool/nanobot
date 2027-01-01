"""Local GCJ-02 overlays. Only original catalogue positions may serve as anchors."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from nanobot.smartlight.errors import SmartLightError

if TYPE_CHECKING:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger

Row = dict[str, Any]


def valid_point(lng: Any, lat: Any) -> bool:
    return (isinstance(lng, (int, float)) and isinstance(lat, (int, float))
            and 110.5 <= lng <= 112.5 and 23.5 <= lat <= 25.5)


def pole_number(code: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"(.*?)([0-9]+)(?:[（(][^()（）]*[）)])?", code)
    return (match[1], int(match[2])) if match else None


def _suggest(pole: Row, anchors: list[tuple[str, int, Row]]) -> tuple[float, float, str] | None:
    number = pole_number(pole["pole_code"])
    if not number or not pole["road"]:
        return None
    prefix, n = number
    family = [(i, p) for key, i, p in anchors if key == prefix]
    if not family:
        # Separate high-mast numbering often starts again at 001 alongside ordinary poles.
        if not pole.get("cabinet_code") or any(i == n for _, i, _ in anchors):
            return None
        family = [(i, p) for _, i, p in anchors if p.get("cabinet_code") == pole["cabinet_code"]]
    counts = Counter(i for i, _ in family)
    if n in counts:
        return None
    ordered = sorted((i, p) for i, p in family if counts[i] == 1)
    side = [(i, p) for i, p in ordered if (n - i) % 2 == 0]
    for extrapolate in (False, True):
        for group, step in ((side, 2), (ordered, 1)):
            for same_box in (True, False):
                seq = [(i, p) for i, p in group if not same_box or p.get("cabinet_code") == pole.get("cabinet_code")]
                if len(seq) < 2:
                    continue
                if extrapolate:
                    if (same_box and len(seq) != len(group)) or not (n < ordered[0][0] or n > ordered[-1][0]):
                        continue
                    (i, a), (j, b) = seq[:2] if n < seq[0][0] else seq[-2:]
                    if j - i != step or min(abs(n - i), abs(n - j)) > 2 * step:
                        continue
                else:
                    if not seq[0][0] < n < seq[-1][0]:
                        continue
                    (i, a) = next(x for x in reversed(seq) if x[0] < n)
                    (j, b) = next(x for x in seq if x[0] > n)
                dx, dy = b["lng"] - a["lng"], b["lat"] - a["lat"]
                distance = 111195 * math.hypot(dx * math.cos(math.radians((a["lat"] + b["lat"]) / 2)), dy)
                if not 0 < distance <= 600 or (extrapolate and distance > 120):
                    continue
                ratio = (n - i) / (j - i)
                lng, lat = round(a["lng"] + ratio * dx, 6), round(a["lat"] + ratio * dy, 6)
                if valid_point(lng, lat):
                    method = ("按同侧" if step == 2 else "按同路") + ("前两杆间距顺延估算" if extrapolate else "相邻灯杆位置估算")
                    return lng, lat, f"{method}，依据 {a['pole_code']}、{b['pole_code']}，相距约 {distance:.0f} 米"
    return None


def preview(rows: list[Row], saved: dict[str, Row], road: str | None = None) -> Row:
    groups: dict[str, list[Row]] = defaultdict(list)
    codes = Counter(r["pole_code"] for r in rows)
    for row in rows:
        groups[row["road"]].append(row)
    items: list[Row] = []
    roads: list[Row] = []
    for name, poles in groups.items():
        missing = [p for p in poles if not valid_point(p.get("lng"), p.get("lat"))]
        if not missing:
            continue
        anchors = [(*num, p) for p in poles if valid_point(p.get("lng"), p.get("lat"))
                   and (num := pole_number(p["pole_code"])) and codes[p["pole_code"]] == 1]
        filled = suggested = 0
        for p in sorted(missing, key=lambda x: x["pole_code"]):
            code = p["pole_code"]
            if not code or codes[code] != 1:
                raise SmartLightError("存在空白或重复杆号，请先核实台账。")
            entry = saved.get(code, {})
            lng, lat, basis = _suggest(p, anchors) or (None, None, "缺少可靠的同路参照杆，需地图选点确认")
            x, y = p.get("cabinet_lng"), p.get("cabinet_lat")
            if not valid_point(x, y):
                x, y = p.get("rtu_lng"), p.get("rtu_lat")
            if not valid_point(x, y):
                x = y = None
            filled += bool(entry)
            suggested += not entry and lng is not None
            if not road or road == name:
                items.append(dict(pole_code=code, road=name, cabinet_code=p.get("cabinet_code"),
                                  cabinet_lng=x, cabinet_lat=y, current_source=entry.get("source"),
                                  lng=entry.get("lng"), lat=entry.get("lat"), basis=entry.get("basis", basis),
                                  suggested_lng=lng, suggested_lat=lat))
        remaining = len(missing) - filled
        roads.append(dict(road=name, original=len(missing), filled=filled, remaining=remaining,
                          suggested=suggested, manual=remaining - suggested))
    roads.sort(key=lambda r: (-r["original"], r["road"]))
    summary = {k: sum(r[k] for r in roads) for k in ("original", "filled", "remaining", "suggested", "manual")}
    return dict(summary=summary, roads=roads, items=items)


def overlay(poles: list[Row], items: list[Row]) -> None:
    index = {r["pole_code"]: r for r in items}
    for pole in poles:
        if valid_point(pole.get("lng"), pole.get("lat")):
            pole.update(coord_source="catalog", coord_basis="原台账")
            continue
        pole.update(lng=0, lat=0)
        item = index.get(pole["pole_code"])
        if not item:
            continue
        pole.update(coord_basis=item["basis"], cabinet_lng=item["cabinet_lng"], cabinet_lat=item["cabinet_lat"])
        if item["current_source"]:
            pole.update(lng=item["lng"], lat=item["lat"], coord_source=item["current_source"])
        elif item["suggested_lng"] is not None:
            pole.update(suggested_coord={"lng": item["suggested_lng"], "lat": item["suggested_lat"]})


class CoordinateGovernance:
    _ledger: SmartLightOpsLedger

    async def _coordinate_rows(self) -> list[Row]:
        raise NotImplementedError

    async def get_canvas_coords_preview(self, *, road: str | None = None) -> Row:
        return preview(await self._coordinate_rows(), self._ledger.pole_coordinates(), road)

    async def act_canvas_coords(
        self, *, action: str, scope: str = "pole", pole_code: str | None = None, road: str | None = None,
        lng: float | None = None, lat: float | None = None,
    ) -> Row:
        if (scope not in {"pole", "road", "all"} or (scope == "pole") != bool(pole_code)
                or (scope == "road") != bool(road) or action not in {"set_point", "apply_suggested", "restore"}):
            raise SmartLightError("请核对补录操作及范围。")
        if action == "set_point":
            if scope != "pole" or not valid_point(lng, lat):
                raise SmartLightError("请在城区地图范围内为单根灯杆点选位置。")
        elif lng is not None or lat is not None:
            raise SmartLightError("仅地图选点操作接受经纬度。")
        rows = await self._coordinate_rows()
        candidates = preview(rows, self._ledger.pole_coordinates(), road)["items"]
        updates: list[tuple[str, float, float, str, str]] = []
        targets = [r for r in candidates if not pole_code or r["pole_code"] == pole_code]
        if not targets and scope != "all":
            raise SmartLightError("未找到对应的缺坐标灯杆，请刷新台账。")
        for r in targets:
            code = r["pole_code"]
            if action == "set_point" and lng is not None and lat is not None:
                updates.append((code, round(lng, 6), round(lat, 6), "map_picked", "值班员在地图上点选"))
            elif action == "apply_suggested" and not r["current_source"] and r["suggested_lng"] is not None:
                updates.append((code, r["suggested_lng"], r["suggested_lat"], "interpolated", r["basis"]))
        if action == "apply_suggested" and not updates:
            raise SmartLightError("没有可采用的推算坐标，请刷新或在地图上选点。")
        deletes = [r["pole_code"] for r in targets] if action == "restore" else []
        changed = self._ledger.save_pole_coordinates(updates, deletes)
        self._coordinates_changed()
        return dict(preview(rows, self._ledger.pole_coordinates()), changed=changed)

    def _coordinates_changed(self) -> None:
        """Invalidate coordinate-bearing snapshots in services which cache them."""

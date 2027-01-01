"""Deterministic, realistic, stateful in-process SmartLight demo digital twin."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import JsonValue

from nanobot.smartlight.alarm_evidence import raw_alarm_breakdown
from nanobot.smartlight.diagnosis_client import FAST_DIAGNOSIS_NODES, health_summary
from nanobot.smartlight.directory import cabinet_matrix, search_results
from nanobot.smartlight.electrical import arm_readings, phase_readings
from nanobot.smartlight.errors import (
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
)
from nanobot.smartlight.governance_center import GovernanceCenter
from nanobot.smartlight.models import MAX_RECORDS, SmartLightReadResult, make_record
from nanobot.smartlight.operations import (
    OperationKind,
    OperationProposal,
    OperationResult,
    OperationTarget,
    SourceMode,
    clip,
    compute_revision,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.plans import night_minute
from nanobot.smartlight.pole_patrol import assemble_patrol, cluster_alarms
from nanobot.smartlight.shift_handover import export_shift_handover
from nanobot.smartlight.trends import cabinet_history, city_trends
from nanobot.smartlight.work_orders import LocalMaintenance
from nanobot.smartlight.xlsx_export import encode_xlsx_export_payload

# Lighting window for local-time daytime vs nighttime semantics.
_SUNRISE_HM = (6, 30)
_SUNSET_HM = (18, 15)


@dataclass
class _Road:
    road_id: str
    name: str
    district: str
    work_area: str
    cabinet_codes: tuple[str, ...]
    schedule_name: str
    on_time: str
    off_time: str
    control_mode: str


@dataclass
class _Relay:
    number: int
    name: str
    work_model: str
    external_power_flag: bool = False
    is_on: bool = False
    manual_override: bool = False
    fault: str | None = None
    rated_current_a: float = 20.0
    leak_current_ma: float = 4.0


@dataclass
class _Cabinet:
    cabinet_code: str
    cabinet_name: str
    rtu_code: str
    district: str
    road_names: tuple[str, ...]
    online: bool
    voltage_a: float
    relays: list[_Relay]
    last_report_offset_min: int
    base_daily_kwh: float
    last_report_override: str | None = None


@dataclass
class _Lamp:
    lamp_id: str
    pole_code: str
    pole_number: int
    road_id: str
    road_name: str
    district: str
    cabinet_code: str
    rtu_code: str
    relay_number: int
    effect: str  # 主道灯 | 辅道灯
    rated_power_w: float
    power_curb: int  # 0=switched by RTU relay, 1=24h energized
    comm_online: bool = True
    hardware_fault: str | None = None
    power_ratio: float = 1.0  # <1 simulates power deviation
    manual_override: bool = False
    manual_switch_on: bool = False
    manual_dimming: int = 0
    schedule_dimming: int = 100
    last_report_offset_min: int = 5
    last_report_override: str | None = None


@dataclass
class _Alarm:
    alarm_id: str
    hitch_dic_id: str
    alarm_type: str
    source: Literal["rtu", "lamp"]
    device_code: str
    road_name: str
    district: str
    hours_ago: int
    disposed: bool
    message: str
    remark: str = ""
    disposed_at: str | None = None


def _is_daytime(now: datetime) -> bool:
    hm = (now.hour, now.minute)
    return _SUNRISE_HM <= hm < _SUNSET_HM


def _normalize_effect(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if v in {"", "全部", "所有", "all", "ALL"}:
        return None
    mapping = {
        "主道": "主道灯",
        "主路灯": "主道灯",
        "快车道": "主道灯",
        "主道灯": "主道灯",
        "辅道": "辅道灯",
        "人行道灯": "辅道灯",
        "慢车道": "辅道灯",
        "辅道灯": "辅道灯",
    }
    return mapping.get(v, v)


class DemoSmartLightService(LocalMaintenance, GovernanceCenter):
    """Stateful deterministic SmartLight digital twin for offline / demo usage."""

    source_mode: SourceMode = "demo"

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock: Callable[[], datetime] = clock or datetime.now
        self._lock = asyncio.Lock()
        self._ledger = SmartLightOpsLedger(data_dir)
        self._roads: list[_Road] = []
        self._cabinets: dict[str, _Cabinet] = {}
        self._rtu_to_cabinet: dict[str, _Cabinet] = {}
        self._lamps: list[_Lamp] = []
        self._alarms: list[_Alarm] = []
        self._seed()

    def _now(self) -> datetime:
        return self._clock()

    def _fmt_time(self, dt: datetime) -> str:
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    def _seed(self) -> None:
        self._roads = [
            _Road(
                road_id="ST-RM-CZ",
                name="人民路",
                district="城中区",
                work_area="城中一班",
                cabinet_codes=("CAB-01", "CAB-02"),
                schedule_name="人民路(城中区)夜间节能方案",
                on_time="18:15",
                off_time="06:30",
                control_mode="经纬度自动+下半夜辅道降功率",
            ),
            _Road(
                road_id="ST-RM-CD",
                name="人民路",
                district="城东新区",
                work_area="城东班组",
                cabinet_codes=("CAB-05",),
                schedule_name="人民路(城东新区)常规方案",
                on_time="18:15",
                off_time="06:30",
                control_mode="经纬度自动全亮",
            ),
            _Road(
                road_id="ST-JF-CZ",
                name="解放路",
                district="城中区",
                work_area="城中一班",
                cabinet_codes=("CAB-02", "CAB-03"),
                schedule_name="解放路主干道照明方案",
                on_time="18:15",
                off_time="06:30",
                control_mode="经纬度自动+23:00调光80%",
            ),
            _Road(
                road_id="ST-YB-CD",
                name="迎宾大道",
                district="城东新区",
                work_area="城东班组",
                cabinet_codes=("CAB-04",),
                schedule_name="迎宾大道智慧灯杆示范方案",
                on_time="18:10",
                off_time="06:35",
                control_mode="光控+经纬度联动(含24h常电支路)",
            ),
            _Road(
                road_id="ST-BH-GX",
                name="滨河路",
                district="高新区",
                work_area="高新运维班",
                cabinet_codes=("CAB-05",),
                schedule_name="滨河路景观节能方案",
                on_time="18:15",
                off_time="06:30",
                control_mode="经纬度自动+半夜隔一亮一",
            ),
            _Road(
                road_id="ST-GY-GX",
                name="工业园大道",
                district="高新区",
                work_area="高新运维班",
                cabinet_codes=("CAB-06",),
                schedule_name="工业园大道全夜照明方案",
                on_time="18:15",
                off_time="06:30",
                control_mode="经纬度定时控制",
            ),
        ]

        daytime = _is_daytime(self._now())
        normal_on = not daytime

        cabinets = [
            _Cabinet(
                cabinet_code="CAB-01",
                cabinet_name="人民路西段控制箱",
                rtu_code="RTU-370101",
                district="城中区",
                road_names=("人民路",),
                online=True,
                voltage_a=224.2,
                relays=[
                    _Relay(1, "支路1(主干全夜)", "全夜灯", False, normal_on, False, None, 22.0, 3.2),
                    _Relay(2, "支路2(辅道半夜)", "半夜灯", False, normal_on, False, None, 16.0, 2.8),
                    _Relay(3, "支路3(景观装饰)", "景观灯", False, False, False, None, 12.0, 1.5),
                ],
                last_report_offset_min=4,
                base_daily_kwh=86.4,
            ),
            _Cabinet(
                cabinet_code="CAB-02",
                cabinet_name="中心广场控制箱",
                rtu_code="RTU-370102",
                district="城中区",
                road_names=("人民路", "解放路"),
                online=True,
                voltage_a=221.8,
                relays=[
                    _Relay(1, "支路1(人民路东段)", "全夜灯", False, normal_on, False, None, 24.0, 38.0),
                    _Relay(2, "支路2(解放路西段)", "全夜灯", False, normal_on, False, None, 20.0, 5.1),
                    _Relay(3, "支路3(广场半夜灯)", "半夜灯", False, normal_on, False, None, 14.0, 3.4),
                ],
                last_report_offset_min=6,
                base_daily_kwh=98.2,
            ),
            _Cabinet(
                cabinet_code="CAB-03",
                cabinet_name="解放路东段控制箱",
                rtu_code="RTU-370103",
                district="城中区",
                road_names=("解放路",),
                online=True,
                voltage_a=223.5,
                relays=[
                    _Relay(1, "支路1(解放路中段)", "全夜灯", False, normal_on, False, None, 22.0, 4.0),
                    _Relay(
                        2,
                        "支路2(解放路东段)",
                        "全夜灯",
                        False,
                        False,  # Faulted open even at night!
                        False,
                        "交流接触器失效",
                        24.0,
                        2.1,
                    ),
                    _Relay(3, "支路3(路口全夜)", "全夜灯", False, normal_on, False, None, 16.0, 3.0),
                ],
                last_report_offset_min=3,
                base_daily_kwh=91.5,
            ),
            _Cabinet(
                cabinet_code="CAB-04",
                cabinet_name="迎宾大道智慧箱",
                rtu_code="RTU-370104",
                district="城东新区",
                road_names=("迎宾大道",),
                online=True,
                voltage_a=225.0,
                relays=[
                    _Relay(1, "支路1(主道全夜)", "全夜灯", False, normal_on, False, None, 26.0, 3.1),
                    _Relay(2, "支路2(辅道节能)", "半夜灯", False, normal_on, False, None, 18.0, 2.4),
                    _Relay(3, "支路3(绿化景观)", "景观灯", False, normal_on, False, None, 12.0, 1.9),
                    _Relay(
                        4,
                        "支路4(24h智慧杆外接电)",
                        "24h外接电",
                        True,  # Protected 24h external-power relay!
                        True,
                        False,
                        None,
                        15.0,
                        2.2,
                    ),
                ],
                last_report_offset_min=2,
                base_daily_kwh=112.6,
            ),
            _Cabinet(
                cabinet_code="CAB-05",
                cabinet_name="城东滨河控制箱",
                rtu_code="RTU-370105",
                district="城东新区",
                road_names=("人民路", "滨河路"),
                online=True,
                voltage_a=220.4,
                relays=[
                    _Relay(1, "支路1(城东人民路)", "全夜灯", False, normal_on, False, None, 20.0, 4.6),
                    _Relay(2, "支路2(滨河路沿线)", "全夜灯", False, normal_on, False, None, 18.0, 3.7),
                ],
                last_report_offset_min=7,
                base_daily_kwh=76.8,
            ),
            _Cabinet(
                cabinet_code="CAB-06",
                cabinet_name="工业园一号箱",
                rtu_code="RTU-370106",
                district="高新区",
                road_names=("工业园大道",),
                online=False,  # Offline RTU
                voltage_a=0.0,
                relays=[
                    _Relay(1, "支路1(园区主路)", "全夜灯", False, normal_on, False, None, 20.0, 0.0),
                    _Relay(2, "支路2(园区支路)", "半夜灯", False, normal_on, False, None, 14.0, 0.0),
                ],
                last_report_offset_min=165,
                base_daily_kwh=64.5,
            ),
        ]
        self._cabinets = {c.cabinet_code: c for c in cabinets}
        self._rtu_to_cabinet = {c.rtu_code: c for c in cabinets}

        # Seed 120 deterministic poles (224 luminaires total).
        lamps: list[_Lamp] = []

        def _add_pole(
            road: _Road,
            pole_num: int,
            code_prefix: str,
            cab_code: str,
            relay_num: int,
            *,
            dual_arm: bool = True,
            main_w: float = 150.0,
            aux_w: float = 60.0,
            power_curb: int = 0,
        ) -> None:
            cab = self._cabinets[cab_code]
            pole_code = f"{code_prefix}{pole_num:03d}"
            arms: list[tuple[str, float, int]] = [("主道灯", main_w, 100)]
            if dual_arm:
                arms.append(("辅道灯", aux_w, 80))
            for idx, (effect, watts, sched_dim) in enumerate(arms, start=1):
                lamps.append(
                    _Lamp(
                        lamp_id=f"{road.road_id}-P{pole_num:03d}-L{idx}",
                        pole_code=pole_code,
                        pole_number=pole_num,
                        road_id=road.road_id,
                        road_name=road.name,
                        district=road.district,
                        cabinet_code=cab.cabinet_code,
                        rtu_code=cab.rtu_code,
                        relay_number=relay_num,
                        effect=effect,
                        rated_power_w=watts,
                        power_curb=power_curb,
                        schedule_dimming=sched_dim,
                        last_report_offset_min=3 + (pole_num % 9),
                    )
                )

        roads_by_id = {r.road_id: r for r in self._roads}

        # 1. 人民路 (城中区): 24 poles (1..14 on CAB-01 relay 1, 15..24 on CAB-02 relay 1)
        r_rm_cz = roads_by_id["ST-RM-CZ"]
        for i in range(1, 25):
            cab = "CAB-01" if i <= 14 else "CAB-02"
            _add_pole(r_rm_cz, i, "人民路", cab, 1, dual_arm=True, main_w=150.0, aux_w=60.0)

        # 2. 人民路 (城东新区): 18 poles on CAB-05 relay 1
        r_rm_cd = roads_by_id["ST-RM-CD"]
        for i in range(1, 19):
            _add_pole(r_rm_cd, i, "城东人民路", "CAB-05", 1, dual_arm=True, main_w=150.0, aux_w=60.0)

        # 3. 解放路 (城中区): 24 poles (1..8 on CAB-02 relay 2, 9..16 on CAB-03 relay 1, 17..24 on CAB-03 relay 2 [faulted!])
        r_jf = roads_by_id["ST-JF-CZ"]
        for i in range(1, 25):
            if i <= 8:
                cab, rel = "CAB-02", 2
            elif i <= 16:
                cab, rel = "CAB-03", 1
            else:
                cab, rel = "CAB-03", 2
            _add_pole(r_jf, i, "解放路", cab, rel, dual_arm=True, main_w=150.0, aux_w=60.0)

        # 4. 迎宾大道 (城东新区): 24 poles (1..18 on CAB-04 relay 1, 19..24 on CAB-04 relay 4 [24h smart poles, power_curb=1])
        r_yb = roads_by_id["ST-YB-CD"]
        for i in range(1, 25):
            if i <= 18:
                _add_pole(r_yb, i, "迎宾大道", "CAB-04", 1, dual_arm=True, main_w=180.0, aux_w=80.0, power_curb=0)
            else:
                _add_pole(r_yb, i, "迎宾大道", "CAB-04", 4, dual_arm=True, main_w=180.0, aux_w=80.0, power_curb=1)

        # 5. 滨河路 (高新区): 16 single-arm poles on CAB-05 relay 2
        r_bh = roads_by_id["ST-BH-GX"]
        for i in range(1, 17):
            _add_pole(r_bh, i, "滨河路", "CAB-05", 2, dual_arm=False, main_w=120.0)

        # 6. 工业园大道 (高新区): 14 dual-arm poles on CAB-06 relay 1
        r_gy = roads_by_id["ST-GY-GX"]
        for i in range(1, 15):
            _add_pole(r_gy, i, "工业园大道", "CAB-06", 1, dual_arm=True, main_w=150.0, aux_w=60.0)

        # Inject specific realistic faults aligned with alarms.
        for lamp in lamps:
            if lamp.pole_code == "人民路008":
                lamp.comm_online = False
                lamp.last_report_offset_min = 4320  # 3 days ago
            elif lamp.pole_code == "解放路005" and lamp.effect == "主道灯":
                lamp.hardware_fault = "灯源故障"
            elif lamp.pole_code == "解放路011" and lamp.effect == "辅道灯":
                lamp.hardware_fault = "灯源故障"
            elif lamp.pole_code in {"工业园大道004", "工业园大道009"}:
                lamp.comm_online = False
                lamp.last_report_offset_min = 3100
            elif lamp.pole_code == "迎宾大道012" and lamp.effect == "主道灯":
                lamp.power_ratio = 0.4  # 72W instead of 180W -> power deviation
            elif lamp.pole_code == "滨河路006" and lamp.effect == "主道灯":
                lamp.hardware_fault = "灯源闪灯"

        self._lamps = lamps

        # Seed realistic RTU & single-lamp alarms using real htch* names.
        self._alarms = [
            _Alarm(
                "ALM-R001", "htch012", "交流接触器失效", "rtu", "RTU-370103", "解放路", "城中区",
                3, False, "支路2交流接触器合闸反馈失效，下游8杆异常灭灯",
            ),
            _Alarm(
                "ALM-R002", "htch007", "异常灭灯", "rtu", "RTU-370103", "解放路", "城中区",
                3, False, "夜间开灯时段支路2电流0A（额定24.0A）",
            ),
            _Alarm(
                "ALM-R003", "htch046", "支路漏电警告", "rtu", "RTU-370102", "人民路", "城中区",
                5, False, "支路1漏电电流38mA，接近预警阈值",
            ),
            _Alarm(
                "ALM-R004", "htch016", "通信失败", "rtu", "RTU-370106", "工业园大道", "高新区",
                2, False, "终端超过2小时未上报巡测数据",
            ),
            _Alarm(
                "ALM-R005", "htch014", "配电箱门开", "rtu", "RTU-370105", "滨河路", "高新区",
                6, False, "配电箱门磁传感器触发开启告警",
            ),
            _Alarm(
                "ALM-R006", "htch010", "相过电压", "rtu", "RTU-370101", "人民路", "城中区",
                26, True, "A相电压短暂升至248.5V，已恢复正常", "已现场复核稳压正常",
            ),
            _Alarm(
                "ALM-L001", "htch019", "灯源故障", "lamp", "解放路005", "解放路", "城中区",
                4, False, "主道灯开灯后实测功率0W，疑似光源或驱动损坏",
            ),
            _Alarm(
                "ALM-L002", "htch019", "灯源故障", "lamp", "解放路011", "解放路", "城中区",
                4, False, "辅道灯开灯状态下电流0A，灯具未点亮",
            ),
            _Alarm(
                "ALM-L003", "htch028", "单灯不在线", "lamp", "人民路008", "人民路", "城中区",
                72, False, "单灯控制器连续3天无巡测上报",
            ),
            _Alarm(
                "ALM-L004", "htch028", "单灯不在线", "lamp", "工业园大道004", "工业园大道", "高新区",
                50, False, "控制器离线，末次信号强度偏弱",
            ),
            _Alarm(
                "ALM-L005", "htch028", "单灯不在线", "lamp", "工业园大道009", "工业园大道", "高新区",
                52, False, "控制器离线超过48小时",
            ),
            _Alarm(
                "ALM-L006", "htch027", "进线无电", "lamp", "解放路018", "解放路", "城中区",
                3, False, "夜间支路2断开导致单灯进线电压0V",
            ),
            _Alarm(
                "ALM-L007", "htch027", "进线无电", "lamp", "解放路019", "解放路", "城中区",
                3, False, "夜间支路2断开导致单灯进线电压0V",
            ),
            _Alarm(
                "ALM-L008", "htch003", "单灯欠流/功率偏小", "lamp", "迎宾大道012", "迎宾大道", "城东新区",
                8, False, "主道灯100%调光实测功率72W，低于额定180W",
            ),
            _Alarm(
                "ALM-L009", "htch023", "灯源闪灯", "lamp", "滨河路006", "滨河路", "高新区",
                7, False, "夜间连续上报3次频闪事件",
            ),
            _Alarm(
                "ALM-L010", "htch035", "灯源漏电", "lamp", "城东人民路003", "人民路", "城东新区",
                11, False, "单灯漏电电流22mA，建议排查灯杆绝缘",
            ),
            _Alarm(
                "ALM-L011", "htch025", "熔断器故障", "lamp", "人民路014", "人民路", "城中区",
                30, True, "已更换灯杆检修门熔断器并复亮", "抢修队已更换复亮",
            ),
            _Alarm(
                "ALM-L012", "htch042", "单灯欠压", "lamp", "滨河路011", "滨河路", "高新区",
                40, True, "末端电压一度降至188V，已恢复至219V", "供电波动已恢复",
            ),
        ]

    # ------------------------------------------------------------------
    # Live derived telemetry helpers (respect daytime vs nighttime & state)
    # ------------------------------------------------------------------

    def _relay_effective_on(self, cab: _Cabinet, relay: _Relay, now: datetime) -> bool:
        if relay.external_power_flag:
            return relay.is_on
        if relay.manual_override:
            return relay.is_on
        if relay.fault:
            return False
        return not _is_daytime(now)

    def _lamp_runtime_state(self, lamp: _Lamp, now: datetime) -> tuple[str, bool, bool, int, float]:
        """Return (online_label, is_online, is_lit, dimming_pct, power_w)."""
        cab = self._cabinets[lamp.cabinet_code]
        relay = next(r for r in cab.relays if r.number == lamp.relay_number)
        relay_on = self._relay_effective_on(cab, relay, now)
        daytime = _is_daytime(now)

        if not lamp.comm_online:
            return ("离线", False, False, 0, 0.0)

        # Unpowered downstream of an open switched relay.
        if lamp.power_curb == 0 and not relay_on:
            label = "离线(白天断电)" if daytime else "离线(支路断电)"
            return (label, False, False, 0, 0.0)

        # Lamp is powered and communicating.
        if lamp.manual_override:
            switch_on = lamp.manual_switch_on and lamp.manual_dimming > 0
            dimming = lamp.manual_dimming if switch_on else 0
        else:
            if daytime:
                # 24h energized pole during daytime stays online, lamp off unless manually turned on.
                switch_on = False
                dimming = 0
            else:
                switch_on = True
                dimming = lamp.schedule_dimming

        if lamp.hardware_fault == "灯源故障":
            return ("在线", True, False, dimming, 0.0)

        if switch_on and dimming > 0:
            power = round(lamp.rated_power_w * (dimming / 100.0) * lamp.power_ratio, 1)
            return ("在线", True, True, dimming, power)
        return ("在线", True, False, 0, 0.0)

    def _daily_energy_rows_for_cabinet(self, cab: _Cabinet, days: int, today: date) -> list[tuple[date, float | None, str]]:
        """Generate deterministic daily kWh series ending yesterday."""
        rows: list[tuple[date, float | None, str]] = []
        base = cab.base_daily_kwh
        for offset in range(days, 0, -1):
            d = today - timedelta(days=offset)
            # Deterministic small variation based on day-of-year and cabinet index
            cab_idx = int(cab.cabinet_code.split("-")[1])
            wave = ((d.toordinal() + cab_idx * 7) % 11 - 5) * 0.9
            val: float | None = round(max(10.0, base + wave), 2)
            status = "正常"
            if cab.cabinet_code == "CAB-05" and offset in (3, 4):
                val = None
                status = "缺失"
            elif cab.cabinet_code == "CAB-06" and offset in (1, 2):
                val = None
                status = "抄表失败"
            elif cab.cabinet_code == "CAB-03" and offset in (1, 2):
                val = round(base * 0.46, 2)
                status = "骤降异常"
            elif cab.cabinet_code == "CAB-02" and offset == 5:
                val = round(base * 1.38, 2)
                status = "偏高异常"
            rows.append((d, val, status))
        return rows

    def _road_lighting_metrics(self, road: _Road, now: datetime) -> tuple[float, float]:
        """Compute (lighting_rate_pct, online_rate_pct) reflecting current twin state."""
        road_lamps = [lp for lp in self._lamps if lp.road_id == road.road_id]
        if not road_lamps:
            return (0.0, 0.0)
        # For daytime queries, lighting/online KPI reflects nighttime operating window
        # (plus any manual overrides applied by operators).
        eval_time = now if not _is_daytime(now) else now.replace(hour=21, minute=0, second=0)
        online_cnt = 0
        lit_cnt = 0
        for lp in road_lamps:
            _, is_online, is_lit, _, _ = self._lamp_runtime_state(lp, eval_time)
            if is_online:
                online_cnt += 1
            if is_lit:
                lit_cnt += 1
        total = len(road_lamps)
        return (round(lit_cnt * 100.0 / total, 2), round(online_cnt * 100.0 / total, 2))

    # ------------------------------------------------------------------
    # Read APIs (11 tools)
    # ------------------------------------------------------------------

    async def overview(self) -> SmartLightReadResult:
        now = self._now()
        daytime = _is_daytime(now)
        total_poles = len({lp.pole_code for lp in self._lamps})
        total_lamps = len(self._lamps)
        eval_time = now if not daytime else now.replace(hour=21, minute=0, second=0)
        online_lamps = 0
        lit_lamps = 0
        for lp in self._lamps:
            _, is_onl, is_lit, _, _ = self._lamp_runtime_state(lp, eval_time)
            if is_onl:
                online_lamps += 1
            if is_lit:
                lit_lamps += 1

        total_rtus = len(self._cabinets)
        online_rtus = sum(1 for c in self._cabinets.values() if c.online)
        undisposed_alarms = sum(1 for a in self._alarms if not a.disposed)
        rtu_undisposed = sum(1 for a in self._alarms if not a.disposed and a.source == "rtu")
        lamp_undisposed = sum(1 for a in self._alarms if not a.disposed and a.source == "lamp")

        today = now.date()
        yesterday_kwh = 0.0
        for cab in self._cabinets.values():
            y_rows = self._daily_energy_rows_for_cabinet(cab, 1, today)
            if y_rows and y_rows[0][1] is not None:
                yesterday_kwh += y_rows[0][1]
        yesterday_kwh = round(yesterday_kwh, 2)

        lighting_rate = round(lit_lamps * 100.0 / total_lamps, 2) if total_lamps else 0.0
        online_rate = round(online_lamps * 100.0 / total_lamps, 2) if total_lamps else 0.0
        rtu_online_rate = round(online_rtus * 100.0 / total_rtus, 2) if total_rtus else 0.0
        period_note = "当前为白天时段，常规回路断电，以下亮灯率/在线率按夜间亮灯窗口评估" if daytime else "当前为夜间亮灯时段，实时巡测统计"

        raw_rows = [
            {"指标": "纳管灯杆总数", "数值": total_poles, "单位": "杆", "说明": f"覆盖{len(self._roads)}条道路（含2条同名人民路），共{total_lamps}盏灯具"},
            {"指标": "单灯亮灯率", "数值": lighting_rate, "单位": "%", "说明": f"亮灯{lit_lamps}/{total_lamps}盏（{period_note}）"},
            {"指标": "单灯在线率", "数值": online_rate, "单位": "%", "说明": f"在线{online_lamps}/{total_lamps}盏"},
            {"指标": "RTU在线率", "数值": rtu_online_rate, "单位": "%", "说明": f"在线{online_rtus}/{total_rtus}台（工业园一号箱RTU-370106离线）"},
            {"指标": "未处置报警总数", "数值": undisposed_alarms, "单位": "条", "说明": f"RTU报警{rtu_undisposed}条、单灯报警{lamp_undisposed}条"},
            {"指标": "昨日全区用电量", "数值": yesterday_kwh, "单位": "kWh", "说明": "6台控制箱合计（含1台抄表失败未计入）"},
        ]
        records = [make_record("smartlight_overview", r) for r in raw_rows]
        summary = (
            f"演示环境全区共{total_poles}杆/{total_lamps}盏单灯、{total_rtus}台RTU；"
            f"单灯亮灯率{lighting_rate}%，在线率{online_rate}%，未处置报警{undisposed_alarms}条，"
            f"昨日用电量{yesterday_kwh}kWh。{period_note}。"
        )
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def alarm_summary(
        self,
        *,
        source: str | None = None,
        road: str | None = None,
        only_undisposed: bool = False,
    ) -> SmartLightReadResult:
        items = self._filter_alarms(source=source, road=road, status="未处置" if only_undisposed else None)
        grouped: dict[str, list[int]] = {}
        for a in items:
            bucket = grouped.setdefault(a.alarm_type, [0, 0])
            bucket[0] += 1
            if not a.disposed:
                bucket[1] += 1
        ordered = sorted(grouped.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
        truncated = len(ordered) > MAX_RECORDS
        records = [
            make_record(
                "smartlight_alarm_summary",
                {"报警类型": atype, "报警条数": counts[0], "未处置条数": counts[1]},
            )
            for atype, counts in ordered[:MAX_RECORDS]
        ]
        total_cnt = sum(c[0] for c in grouped.values())
        undisp_cnt = sum(c[1] for c in grouped.values())
        summary = f"共统计{len(grouped)}类报警，总计{total_cnt}条，其中未处置{undisp_cnt}条。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    def _filter_alarms(
        self,
        *,
        source: str | None = None,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
    ) -> list[_Alarm]:
        res: list[_Alarm] = []
        src = (source or "").strip().lower()
        for a in self._alarms:
            if src in {"rtu", "控制箱"} and a.source != "rtu":
                continue
            if src in {"lamp", "单灯"} and a.source != "lamp":
                continue
            if alarm_type and alarm_type.strip() not in a.alarm_type and alarm_type.strip() != a.hitch_dic_id:
                continue
            if road and road.strip() not in a.road_name and road.strip() not in f"{a.district}{a.road_name}":
                continue
            if device and device.strip().lower() not in a.device_code.lower():
                continue
            cur_status = "已处置" if a.disposed else "未处置"
            if status and status.strip() in {"未处置", "已处置"} and cur_status != status.strip():
                continue
            res.append(a)
        return res

    async def alarm_list(
        self,
        *,
        source: str | None = None,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> SmartLightReadResult:
        now = self._now()
        cap = max(1, min(limit, MAX_RECORDS))
        items = self._filter_alarms(source=source, alarm_type=alarm_type, road=road, device=device, status=status)
        items.sort(key=lambda a: (a.disposed, a.hours_ago, a.alarm_id))
        truncated = len(items) > cap
        records = [
            make_record(
                "smartlight_alarm_list",
                {
                    "报警编号": a.alarm_id,
                    "报警类型": a.alarm_type,
                    "设备编号": a.device_code,
                    "道路": a.road_name,
                    "报警时间": self._fmt_time(now - timedelta(hours=a.hours_ago)),
                    "报警状态": "已处置" if a.disposed else "未处置",
                    "报警信息": a.message if not a.remark else f"{a.message}（备注：{a.remark}）",
                },
            )
            for a in items[:cap]
        ]
        summary = f"查询到{len(items)}条报警记录，展示前{len(records)}条。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def lighting_rate(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        days: int = 1,
    ) -> SmartLightReadResult:
        now = self._now()
        matched_roads = [
            r for r in self._roads
            if (not road or road.strip() in r.name)
            and (not district or district.strip() in r.district)
        ]
        # Slight deterministic adjustment if looking at multi-day average (days > 1)
        records: list[dict[str, Any]] = []
        for idx, r in enumerate(matched_roads[:MAX_RECORDS]):
            l_rate, o_rate = self._road_lighting_metrics(r, now)
            if days > 1:
                delta = round(((idx % 3) - 1) * 0.4, 2)
                l_rate = round(max(0.0, min(100.0, l_rate + delta)), 2)
                o_rate = round(max(0.0, min(100.0, o_rate + delta / 2)), 2)
            records.append(
                make_record(
                    "smartlight_lighting_rate",
                    {
                        "道路": r.name,
                        "区域": r.district,
                        "单灯亮灯率(%)": l_rate,
                        "单灯在线率(%)": o_rate,
                    },
                )
            )
        truncated = len(matched_roads) > MAX_RECORDS
        low_roads = [rec["道路"] for rec in records if float(rec["单灯亮灯率(%)"]) < 95.0]
        note = f"其中亮灯率偏低道路：{', '.join(low_roads)}。" if low_roads else "各道路亮灯率均在95%以上。"
        dup_note = "注意：存在城中区与城东新区两条同名「人民路」。" if any(r.name == "人民路" for r in matched_roads) and not district else ""
        summary = f"共统计{len(records)}条道路（近{max(1, days)}天）。{note}{dup_note}"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def energy(
        self,
        *,
        cabinet_code: str | None = None,
        road: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        days = max(1, min(days, 30))
        today = self._now().date()
        matched = [
            c for c in self._cabinets.values()
            if (not cabinet_code or cabinet_code.strip().lower() in c.cabinet_code.lower() or cabinet_code.strip().lower() in c.rtu_code.lower())
            and (not road or any(road.strip() in rn for rn in c.road_names))
        ]
        matched.sort(key=lambda c: c.cabinet_code)
        records: list[dict[str, Any]] = []
        total_kwh = 0.0
        missing_cabs: list[str] = []
        for cab in matched[:MAX_RECORDS]:
            series = self._daily_energy_rows_for_cabinet(cab, days, today)
            cab_sum = round(sum(v for _, v, _ in series if v is not None), 2)
            if any(v is None for _, v, _ in series):
                missing_cabs.append(cab.cabinet_code)
            total_kwh += cab_sum
            records.append(
                make_record(
                    "smartlight_energy",
                    {
                        "控制箱编号": cab.cabinet_code,
                        "道路": "/".join(cab.road_names),
                        "期间用电量(kWh)": cab_sum,
                    },
                )
            )
        truncated = len(matched) > MAX_RECORDS
        miss_note = f"（{', '.join(missing_cabs)}存在数据缺失日，可查看分日用电核实）" if missing_cabs else ""
        summary = f"近{days}天共统计{len(records)}台控制箱，期间合计用电量{round(total_kwh, 2)}kWh{miss_note}。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def daily_energy(
        self,
        *,
        cabinet_code: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        days = max(1, min(days, 30))
        today = self._now().date()
        if cabinet_code:
            cabs = [
                c for c in self._cabinets.values()
                if cabinet_code.strip().lower() in c.cabinet_code.lower()
                or cabinet_code.strip().lower() in c.rtu_code.lower()
                or cabinet_code.strip() in c.cabinet_name
            ]
        else:
            cabs = sorted(self._cabinets.values(), key=lambda c: c.cabinet_code)

        all_rows: list[dict[str, Any]] = []
        anomaly_cnt = 0
        missing_cnt = 0
        for cab in cabs:
            for d, val, status in self._daily_energy_rows_for_cabinet(cab, days, today):
                if status in {"缺失", "抄表失败"}:
                    missing_cnt += 1
                elif status != "正常":
                    anomaly_cnt += 1
                all_rows.append(
                    make_record(
                        "smartlight_daily_energy",
                        {
                            "日期": d.isoformat(),
                            "控制箱编号": cab.cabinet_code,
                            "日用电量(kWh)": val,
                            "数据状态": status,
                        },
                    )
                )
        all_rows.sort(key=lambda r: (str(r["日期"]), str(r["控制箱编号"])), reverse=True)
        truncated = len(all_rows) > MAX_RECORDS
        records = all_rows[:MAX_RECORDS]
        summary = (
            f"近{days}天分日用电共{len(all_rows)}条记录，展示{len(records)}条；"
            f"其中数据缺失/抄表失败{missing_cnt}天，波动异常{anomaly_cnt}天。"
        )
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def query_poles(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        pole_code: str | None = None,
        cabinet_code: str | None = None,
        lamp_effect: str | None = None,
        only_abnormal: bool = False,
        limit: int = 20,
    ) -> SmartLightReadResult:
        now = self._now()
        daytime = _is_daytime(now)
        eff_filter = _normalize_effect(lamp_effect)
        cap = max(1, min(limit, MAX_RECORDS))
        exact_pole_match = False
        if pole_code and pole_code.strip():
            p_query = pole_code.strip().lower()
            exact_pole_match = any(lp.pole_code.lower() == p_query for lp in self._lamps)
        matched: list[tuple[_Lamp, str, bool, bool, int, float]] = []
        for lp in self._lamps:
            if road and road.strip() not in lp.road_name:
                continue
            if district and district.strip() not in lp.district:
                continue
            if pole_code and pole_code.strip():
                p_query = pole_code.strip().lower()
                if exact_pole_match:
                    if lp.pole_code.lower() != p_query:
                        continue
                elif p_query not in lp.pole_code.lower():
                    continue
            if cabinet_code and cabinet_code.strip().lower() not in lp.cabinet_code.lower():
                continue
            if eff_filter and lp.effect != eff_filter:
                continue
            online_label, is_online, is_lit, dimming, power_w = self._lamp_runtime_state(lp, now)
            if only_abnormal:
                if daytime and lp.power_curb == 0 and lp.comm_online and not lp.hardware_fault:
                    # Daytime unpowered is normal, unless parent relay has a fault!
                    cab = self._cabinets[lp.cabinet_code]
                    rel = next(r for r in cab.relays if r.number == lp.relay_number)
                    if not rel.fault:
                        continue
                elif is_online and (is_lit or daytime) and not lp.hardware_fault and lp.power_ratio >= 0.7:
                    continue
            matched.append((lp, online_label, is_online, is_lit, dimming, power_w))

        truncated = len(matched) > cap
        records: list[dict[str, Any]] = []
        for lp, online_label, _, is_lit, dimming, power_w in matched[:cap]:
            report_time = lp.last_report_override or self._fmt_time(now - timedelta(minutes=lp.last_report_offset_min))
            switch_label = "开" if is_lit else "关"
            if lp.manual_override:
                switch_label = f"{switch_label}(手动)"
            records.append(
                make_record(
                    "smartlight_query_poles",
                    {
                        "灯杆编号": lp.pole_code,
                        "道路": f"{lp.road_name}({lp.district})" if lp.road_name == "人民路" else lp.road_name,
                        "灯具": lp.effect,
                        "在线状态": online_label,
                        "开关状态": switch_label,
                        "调光值(%)": dimming,
                        "功率(W)": power_w,
                        "末次上报时间": report_time,
                    },
                )
            )
        day_note = "当前为白天时段，常规回路单灯处于正常断电状态（24h智慧杆除外）。" if daytime else ""
        summary = f"共匹配{len(matched)}盏灯具，展示前{len(records)}条。{day_note}"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def rtu_status(
        self,
        *,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        road: str | None = None,
        only_abnormal: bool = False,
    ) -> SmartLightReadResult:
        now = self._now()
        cabs = sorted(self._cabinets.values(), key=lambda c: c.rtu_code)
        records: list[dict[str, Any]] = []
        for cab in cabs:
            if rtu_code and rtu_code.strip().lower() not in cab.rtu_code.lower():
                continue
            if cabinet_code and cabinet_code.strip().lower() not in cab.cabinet_code.lower() and cabinet_code.strip() not in cab.cabinet_name:
                continue
            if road and not any(road.strip() in rn for rn in cab.road_names):
                continue
            active_alarms = [a.alarm_type for a in self._alarms if a.source == "rtu" and a.device_code == cab.rtu_code and not a.disposed]
            if only_abnormal and cab.online and not active_alarms and not any(r.fault for r in cab.relays):
                continue

            relay_parts: list[str] = []
            total_current = 0.0
            for rel in cab.relays:
                eff_on = self._relay_effective_on(cab, rel, now)
                if rel.external_power_flag:
                    st = "常电开" if eff_on else "常电关"
                elif rel.fault:
                    st = f"故障({rel.fault})"
                else:
                    st = "合" if eff_on else "分"
                relay_parts.append(f"支路{rel.number}:{st}")
                if cab.online and eff_on and not rel.fault:
                    total_current += rel.rated_current_a * 0.78

            report_time = cab.last_report_override or self._fmt_time(now - timedelta(minutes=cab.last_report_offset_min))
            records.append(
                make_record(
                    "smartlight_rtu_status",
                    {
                        "RTU编号": cab.rtu_code,
                        "控制箱": f"{cab.cabinet_code} {cab.cabinet_name}",
                        "在线状态": "在线" if cab.online else "离线",
                        "支路状态": " / ".join(relay_parts),
                        "A相电压(V)": cab.voltage_a if cab.online else 0.0,
                        "总电流(A)": round(total_current, 1) if cab.online else 0.0,
                        "当前报警": "、".join(active_alarms) if active_alarms else "无",
                        "末次上报时间": report_time,
                    },
                )
            )
        truncated = len(records) > MAX_RECORDS
        summary = f"共查询{len(records)}台控制箱/RTU运行状态。"
        return SmartLightReadResult(records=records[:MAX_RECORDS], summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def diagnose_dark_area(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        cabinet_code: str | None = None,
    ) -> SmartLightReadResult:
        now = self._now()
        daytime = _is_daytime(now)
        if not road and not cabinet_code:
            # Default to diagnosing the road with the lowest lighting rate (解放路).
            road = "解放路"

        target_lamps = [
            lp for lp in self._lamps
            if (not road or road.strip() in lp.road_name)
            and (not district or district.strip() in lp.district)
            and (not cabinet_code or cabinet_code.strip().lower() in lp.cabinet_code.lower())
        ]
        if not target_lamps:
            raise SmartLightError("未找到该区域或道路的照明设施，请检查道路名称或控制箱编号。")

        cab_codes = sorted({lp.cabinet_code for lp in target_lamps})
        cabs = [self._cabinets[c] for c in cab_codes]

        offline_rtus = [c for c in cabs if not c.online]
        faulted_relays = [(c, r) for c in cabs for r in c.relays if r.fault]

        # Evaluate nighttime state to distinguish real faults from daytime power-off.
        eval_time = now if not daytime else now.replace(hour=21, minute=0, second=0)
        unpowered_by_relay = 0
        lamp_fault_cnt = 0
        comm_offline_cnt = 0
        for lp in target_lamps:
            label, _, is_lit, _, _ = self._lamp_runtime_state(lp, eval_time)
            if not lp.comm_online:
                comm_offline_cnt += 1
            elif label == "离线(支路断电)":
                unpowered_by_relay += 1
            elif not is_lit or lp.hardware_fault:
                lamp_fault_cnt += 1

        scope_name = road or cabinet_code or "目标区域"
        rows: list[dict[str, Any]] = []

        if daytime:
            rows.append(
                {
                    "诊断项": "时段供电排查",
                    "结论": "当前为白天非亮灯时段，常规回路自动断电属正常现象（以下按夜间亮灯状态评估潜在隐患）",
                    "涉及数量": sum(1 for lp in target_lamps if lp.power_curb == 0),
                    "建议": "如需白天现场检修，请先对上游控制箱支路临时合闸或等待18:15夜间开灯窗口",
                }
            )

        if offline_rtus:
            rtu_list = "、".join(f"{c.cabinet_code}/{c.rtu_code}" for c in offline_rtus)
            rows.append(
                {
                    "诊断项": "上游控制箱/RTU通信",
                    "结论": f"控制箱终端离线（{rtu_list}），无法确认箱内实时供电状态",
                    "涉及数量": len(offline_rtus),
                    "建议": "优先排查控制箱4G通信模块、SIM卡及箱内供电电源",
                }
            )
        else:
            rows.append(
                {
                    "诊断项": "上游控制箱/RTU通信",
                    "结论": f"涉及{len(cabs)}台控制箱（{', '.join(cab_codes)}）通信均在线，A相电压正常",
                    "涉及数量": len(cabs),
                    "建议": "排除市电停电及RTU失联问题",
                }
            )

        if faulted_relays:
            desc = "；".join(f"{c.cabinet_code} 支路{r.number}({r.fault})" for c, r in faulted_relays)
            rows.append(
                {
                    "诊断项": "控制箱支路与接触器",
                    "结论": f"存在支路异常断开：{desc}，导致整段下游灯杆进线无电（主因）",
                    "涉及数量": unpowered_by_relay,
                    "建议": "优先现场检修接触器/支路空气开关；必要时可先预览并执行支路远程合闸测试",
                }
            )
        else:
            rows.append(
                {
                    "诊断项": "控制箱支路与接触器",
                    "结论": "所有照明支路合闸正常，无接触器故障或跳闸记录",
                    "涉及数量": 0,
                    "建议": "黑灯问题非控制箱整段断电引起，应聚焦单灯个体故障",
                }
            )

        rows.append(
            {
                "诊断项": "单灯控制器离线排查",
                "结论": f"{comm_offline_cnt}盏单灯长期通信离线" if comm_offline_cnt else "在线单灯通信正常",
                "涉及数量": comm_offline_cnt,
                "建议": "核查离线灯杆控制器供电熔断器及通信信号" if comm_offline_cnt else "无需处置",
            }
        )
        rows.append(
            {
                "诊断项": "单灯光源/驱动故障排查",
                "结论": f"{lamp_fault_cnt}盏单灯在线但未正常点亮或存在频闪" if lamp_fault_cnt else "未发现单灯光源故障",
                "涉及数量": lamp_fault_cnt,
                "建议": "安排高空作业车更换故障灯头/驱动电源" if lamp_fault_cnt else "无需处置",
            }
        )

        records = [make_record("smartlight_diagnose_dark_area", r) for r in rows]
        root_cause = (
            "主因为控制箱支路接触器故障引起成片断电，叠加少量单灯个体故障"
            if faulted_relays
            else ("上游控制箱离线需优先排查" if offline_rtus else "零星单灯个体故障或离线")
        )
        summary = f"「{scope_name}」黑灯根因诊断完成：{root_cause}（共排查{len(target_lamps)}盏灯具）。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def data_health(self, *, severity: str | None = None) -> SmartLightReadResult:
        findings = [
            {
                "体检项": "控制箱日电量缺失/骤降检查",
                "异常数量": 6,
                "严重程度": "高",
                "说明": "CAB-05缺失2天、CAB-06抄表失败2天、CAB-03电量骤降2天",
            },
            {
                "体检项": "关灯状态残留电流(调光0%仍有电流)",
                "异常数量": 1,
                "严重程度": "高",
                "说明": "人民路019辅道灯关灯指令下仍检出0.18A残留电流，疑似继电器粘连",
            },
            {
                "体检项": "单灯长期无巡测上报(超30天)",
                "异常数量": 2,
                "严重程度": "高",
                "说明": "工业园大道004、工业园大道009连续离线且超过巡测阈值",
            },
            {
                "体检项": "满功率偏差超50%灯具",
                "异常数量": 2,
                "严重程度": "中",
                "说明": "迎宾大道012主道灯额定180W实测72W，疑似光源衰变或台账功率错误",
            },
            {
                "体检项": "灯杆台账完整性检查",
                "异常数量": 3,
                "严重程度": "中",
                "说明": "3条设施台账缺失路侧标识或已装控制器未关联灯头记录",
            },
            {
                "体检项": "回路额定电流参数缺失",
                "异常数量": 2,
                "严重程度": "中",
                "说明": "CAB-05、CAB-06各1条在运回路未配置额定电流，影响过欠流告警",
            },
            {
                "体检项": "短路跳闸保护参数未配置",
                "异常数量": 2,
                "严重程度": "中",
                "说明": "2条出线回路缺少短路跳闸电流倍率配置",
            },
            {
                "体检项": "控制箱拓扑编号重复检查",
                "异常数量": 1,
                "严重程度": "中",
                "说明": "存在城中区与城东新区同名道路「人民路」，建议业务视图带区域展示",
            },
            {
                "体检项": "控制器内部时钟偏差(超5分钟)",
                "异常数量": 3,
                "严重程度": "低",
                "说明": "3台单灯控制器本地时钟漂移6至12分钟，可能影响定时策略同步",
            },
        ]
        sev = (severity or "").strip()
        if sev in {"高", "中", "低"}:
            findings = [f for f in findings if f["严重程度"] == sev]
        records = [make_record("smartlight_data_health", f) for f in findings]
        high_cnt = sum(1 for f in findings if f["严重程度"] == "高")
        total_issues = sum(int(f["异常数量"]) for f in findings)
        summary = f"数据与设备健康体检完成，共{len(records)}项检查，发现{total_issues}处异常（高风险项{high_cnt}个）。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def schedule(self, *, road: str | None = None) -> SmartLightReadResult:
        now = self._now()
        daytime = _is_daytime(now)
        rows: list[dict[str, Any]] = []
        for r in self._roads:
            if road and road.strip() not in r.name:
                continue
            override_cnt = sum(1 for lp in self._lamps if lp.road_id == r.road_id and lp.manual_override)
            if override_cnt > 0:
                status = f"含{override_cnt}盏临时手动控制"
            else:
                status = "白天待机(按计划18:15开灯)" if daytime else "夜间计划执行中"
            rows.append(
                {
                    "对象": f"{r.name}({r.district})",
                    "今日开灯": r.on_time,
                    "今日关灯": r.off_time,
                    "控制方式": r.control_mode,
                    "状态": status,
                }
            )
        if not road:
            rows.append(
                {
                    "对象": "CAB-04 支路4(24h智慧杆外接电)",
                    "今日开灯": "00:00",
                    "今日关灯": "24:00",
                    "控制方式": "24小时常供电保护支路",
                    "状态": "常电运行中",
                }
            )
        records = [make_record("smartlight_schedule", row) for row in rows[:MAX_RECORDS]]
        summary = f"共查询{len(records)}条今日开关灯计划与节能策略。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=len(rows) > MAX_RECORDS)

    # ------------------------------------------------------------------
    # Controlled write operations (propose -> human confirm -> execute)
    # ------------------------------------------------------------------

    def _resolve_lamp_targets(
        self,
        params: dict[str, Any],
    ) -> tuple[list[_Lamp], dict[str, JsonValue], str]:
        raw_poles = params.get("pole_codes") or params.get("pole_code")
        pole_codes: list[str] = []
        if isinstance(raw_poles, str) and raw_poles.strip():
            pole_codes = [p.strip() for p in raw_poles.replace("，", ",").split(",") if p.strip()]
        elif isinstance(raw_poles, list):
            pole_codes = [str(p).strip() for p in cast(list[Any], raw_poles) if str(p).strip()]

        street = str(params.get("street") or params.get("road") or "").strip()
        district = str(params.get("district") or "").strip() or None
        effect = _normalize_effect(str(params.get("lamp_effect") or "").strip() or None)
        switch_on_mode = str(params.get("switch_on_mode") or "all").strip().lower()
        if switch_on_mode not in {"all", "half_odd", "half_even"}:
            raise SmartLightError("请选择全部灯杆、单号杆或双号杆。")

        scope = str(params.get("scope") or ("pole" if pole_codes else "street")).strip().lower()
        if scope not in {"pole", "street"}:
            raise SmartLightError("控灯范围仅支持灯杆或道路。")

        if scope == "pole":
            if not pole_codes:
                raise SmartLightError("按灯杆控灯时必须提供至少一个灯杆编号。")
            code_set = {c.lower() for c in pole_codes}
            targets = [lp for lp in self._lamps if lp.pole_code.lower() in code_set]
            if effect:
                targets = [lp for lp in targets if lp.effect == effect]
            if not targets:
                raise SmartLightError(f"未找到匹配的灯杆或灯具：{', '.join(pole_codes)}。")
            scope_label = f"{'、'.join(sorted({lp.pole_code for lp in targets})[:3])}"
            if len({lp.pole_code for lp in targets}) > 3:
                scope_label += f"等{len({lp.pole_code for lp in targets})}杆"
        else:
            if not street:
                raise SmartLightError("按道路控灯时必须提供道路名称。")
            matched_roads = [
                r for r in self._roads
                if (street == r.name or street in r.name)
                and (not district or district in r.district)
            ]
            if not matched_roads:
                raise SmartLightError(f"未找到道路「{street}」，请先查询道路列表确认名称。")
            # Disambiguate duplicate road names across districts!
            if len(matched_roads) > 1 and not district:
                districts = "、".join(r.district for r in matched_roads)
                raise SmartLightError(
                    f"存在多条同名道路「{matched_roads[0].name}」（分属：{districts}），请指定区域后再发起控灯预览。"
                )
            road_ids = {r.road_id for r in matched_roads}
            targets = [lp for lp in self._lamps if lp.road_id in road_ids]
            if switch_on_mode == "half_odd":
                targets = [lp for lp in targets if lp.pole_number % 2 == 1]
            elif switch_on_mode == "half_even":
                targets = [lp for lp in targets if lp.pole_number % 2 == 0]
            if effect:
                targets = [lp for lp in targets if lp.effect == effect]
            if not targets:
                raise SmartLightError(f"道路「{street}」下未找到符合条件的灯具。")
            r0 = matched_roads[0]
            scope_label = f"{r0.district}{r0.name}" if sum(1 for r in self._roads if r.name == r0.name) > 1 else r0.name

        if params.get("canvas_aux") is not None:
            targets = [lp for lp in targets if lp.effect in {"主道灯", "辅道灯"}]
        targets.sort(key=lambda lp: (lp.pole_code, lp.effect, lp.lamp_id))
        norm: dict[str, JsonValue] = {
            "scope": scope,
            "street": street or None,
            "district": district,
            "pole_codes": cast(JsonValue, sorted(set(pole_codes))),
            "lamp_effect": effect,
            "switch_on_mode": switch_on_mode,
        }
        return targets, norm, scope_label

    def _lamp_revision_payload(self, lamps: list[_Lamp], now: datetime) -> list[list[Any]]:
        payload: list[list[Any]] = []
        for lp in lamps:
            cab = self._cabinets[lp.cabinet_code]
            rel = next(r for r in cab.relays if r.number == lp.relay_number)
            _, is_online, is_lit, dim, _ = self._lamp_runtime_state(lp, now)
            payload.append([
                lp.lamp_id,
                is_online,
                is_lit,
                dim,
                lp.manual_override,
                self._relay_effective_on(cab, rel, now),
            ])
        return payload

    def _resolve_rtu_targets(
        self,
        params: dict[str, Any],
    ) -> tuple[_Cabinet, list[_Relay], list[_Relay], dict[str, JsonValue]]:
        rtu_code = str(params.get("rtu_code") or "").strip()
        cabinet_code = str(params.get("cabinet_code") or "").strip()
        action = str(params.get("action") or "").strip().lower()
        if action not in {"on", "off"}:
            raise SmartLightError("支路操作请选择合闸或分闸。")

        cab: _Cabinet | None = None
        if rtu_code:
            cab = self._rtu_to_cabinet.get(rtu_code) or next(
                (c for c in self._cabinets.values() if c.rtu_code.lower() == rtu_code.lower()), None
            )
        if cab is None and cabinet_code:
            cab = self._cabinets.get(cabinet_code) or next(
                (c for c in self._cabinets.values() if cabinet_code.lower() in (c.cabinet_code.lower(), c.cabinet_name.lower())),
                None,
            )
        if cab is None:
            raise SmartLightError("未找到目标控制箱或RTU，请核对控制箱或终端编号。")

        exclude_ext = bool(params.get("exclude_ext_power", True))
        raw_relays = params.get("relays")
        req_nums: list[int] | None = None
        if raw_relays is not None:
            if not isinstance(raw_relays, list) or not raw_relays:
                raise SmartLightError("请至少选择一条支路。")
            try:
                req_nums = sorted({int(x) for x in cast(list[Any], raw_relays)})
            except (TypeError, ValueError) as exc:
                raise SmartLightError("支路编号必须为整数。") from exc

        candidates = [r for r in cab.relays if req_nums is None or r.number in req_nums]
        if not candidates:
            raise SmartLightError(f"{cab.cabinet_code} 中不存在指定的支路编号。")

        excluded_ext: list[_Relay] = []
        switchable: list[_Relay] = []
        for rel in candidates:
            if rel.external_power_flag and exclude_ext:
                excluded_ext.append(rel)
            else:
                switchable.append(rel)

        if not switchable:
            raise SmartLightError("所选支路均为24小时外接电保护支路，默认禁止远程切换以保障外接负荷安全。")

        norm: dict[str, JsonValue] = {
            "rtu_code": cab.rtu_code,
            "cabinet_code": cab.cabinet_code,
            "action": action,
            "relays": cast(JsonValue, [r.number for r in switchable]),
            "exclude_ext_power": exclude_ext,
        }
        return cab, switchable, excluded_ext, norm

    def _resolve_alarm_targets(
        self,
        params: dict[str, Any],
    ) -> tuple[list[_Alarm], int, dict[str, JsonValue]]:
        raw_ids = params.get("alarm_ids")
        if isinstance(raw_ids, str):
            alarm_ids = [s.strip() for s in raw_ids.replace("，", ",").split(",") if s.strip()]
        elif isinstance(raw_ids, list):
            alarm_ids = [str(s).strip() for s in cast(list[Any], raw_ids) if str(s).strip()]
        else:
            alarm_ids = []
        if not alarm_ids:
            raise SmartLightError("请至少提供一条待处置的报警编号。")

        remark = clip(str(params.get("remark") or "运维确认已处置").strip(), 200)
        by_id = {a.alarm_id.upper(): a for a in self._alarms}
        pending: list[_Alarm] = []
        already_disposed = 0
        missing: list[str] = []
        seen: set[str] = set()
        for aid in alarm_ids:
            key = aid.upper()
            if key in seen:
                continue
            seen.add(key)
            alarm = by_id.get(key)
            if alarm is None:
                missing.append(aid)
            elif alarm.disposed:
                already_disposed += 1
            else:
                pending.append(alarm)

        if missing:
            raise SmartLightError(f"未找到以下报警编号：{', '.join(missing[:5])}。")
        if not pending:
            raise SmartLightError("所选报警均已处于已处置状态，无需重复操作。")

        pending.sort(key=lambda a: a.alarm_id)
        norm: dict[str, JsonValue] = {
            "alarm_ids": cast(JsonValue, [a.alarm_id for a in pending]),
            "remark": remark,
        }
        return pending, already_disposed, norm

    async def propose_operation(
        self,
        kind: OperationKind,
        params: dict[str, Any],
    ) -> OperationProposal:
        """Resolve targets and compute blast radius without mutating state."""
        now = self._now()
        daytime = _is_daytime(now)
        warnings: list[str] = []

        if kind == "lamp.control":
            action = str(params.get("action") or "").strip().lower()
            raw_dim = params.get("dimming")
            if action not in {"on", "off", "dim"}:
                if raw_dim is not None:
                    action = "off" if int(raw_dim) == 0 else "dim"
                else:
                    raise SmartLightError("单灯操作请选择开灯、关灯或调光。")
            if action == "off":
                dimming = 0
            elif action == "on":
                dimming = 100 if raw_dim is None else int(raw_dim)
            else:
                if raw_dim is None:
                    raise SmartLightError("调光操作必须指定 1-100 的亮度值。")
                dimming = int(raw_dim)
            if dimming < 0 or dimming > 100:
                raise SmartLightError("调光值必须在 0 到 100 之间。")
            if action == "dim" and dimming == 0:
                action = "off"

            lamps, norm, scope_label = self._resolve_lamp_targets(params)
            aux = params.get("canvas_aux")
            if aux is not None:
                if not isinstance(aux, int) or not 0 <= aux <= 100:
                    raise SmartLightError("辅道调光值应在 0 到 100 之间。")
                norm["canvas_aux"] = aux
            norm["action"] = action
            norm["dimming"] = dimming

            daytime_unpowered = 0
            offline_cnt = 0
            targets: list[OperationTarget] = []
            action_text = "关灯(0%)" if dimming == 0 else ("全亮(100%)" if dimming == 100 else f"调光至{dimming}%")
            if aux is not None:
                action_text = f"主道{dimming}%、辅道{aux}%"
            for lp in lamps:
                online_label, is_online, is_lit, cur_dim, _ = self._lamp_runtime_state(lp, now)
                if online_label == "离线(白天断电)":
                    daytime_unpowered += 1
                elif not is_online:
                    offline_cnt += 1
                if len(targets) < 20:
                    cur_desc = f"{online_label}/{'开' if is_lit else '关'} {cur_dim}%"
                    next_desc = "跳过(当前未上电/离线)" if not is_online else f"手动{action_text}"
                    targets.append(
                        OperationTarget(
                            label=clip(f"{lp.pole_code} ({lp.effect})", 80),
                            detail=clip(f"{cur_desc} -> {next_desc}", 120),
                        )
                    )

            if daytime_unpowered > 0:
                warnings.append(
                    clip(f"当前为白天常规断电时段，{daytime_unpowered}盏单灯未上电，远程控灯指令无法立即生效", 120)
                )
            if offline_cnt > 0:
                warnings.append(clip(f"其中{offline_cnt}盏单灯当前离线或支路断电，执行时将自动跳过", 120))
            eff = norm.get("lamp_effect")
            if isinstance(eff, str) and eff:
                sibling_poles = sum(1 for p in {lp.pole_code for lp in lamps} if sum(1 for x in self._lamps if x.pole_code == p) > 1)
                if sibling_poles > 0:
                    warnings.append(clip(f"仅控制指定灯具（{eff}），同杆其他灯具保持原状态不变", 120))

            if ((dimming == 0 or aux == 0) and not daytime) or len(lamps) >= 30:
                risk: Literal["low", "medium", "high"] = "high"
            elif norm["scope"] == "street" or len(lamps) >= 5 or dimming == 0:
                risk = "medium"
            else:
                risk = "low"

            eff_part = f" {eff}" if eff else ""
            title = clip(f"{scope_label}{eff_part} {action_text}", 80)
            reachable = len(lamps) - daytime_unpowered - offline_cnt
            pole_cnt = len({lp.pole_code for lp in lamps})
            summary = clip(
                f"拟对{scope_label}{eff_part}共{pole_cnt}杆/{len(lamps)}盏灯具执行{action_text}"
                f"（当前可达{reachable}盏，离线/断电{daytime_unpowered + offline_cnt}盏）。请核对范围后确认。",
                300,
            )
            revision = compute_revision(self._lamp_revision_payload(lamps, now))
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=title,
                summary=summary,
                params=norm,
                targets=targets,
                target_count=len(lamps),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=revision,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        if kind == "lamp.cancel_override":
            lamps, norm, scope_label = self._resolve_lamp_targets(params)
            daytime_unpowered = 0
            offline_cnt = 0
            override_cnt = 0
            targets = []
            for lp in lamps:
                online_label, is_online, is_lit, cur_dim, _ = self._lamp_runtime_state(lp, now)
                if online_label == "离线(白天断电)":
                    daytime_unpowered += 1
                elif not is_online:
                    offline_cnt += 1
                if lp.manual_override:
                    override_cnt += 1
                if len(targets) < 20:
                    mode_str = "手动控制" if lp.manual_override else "自动计划"
                    cur_desc = f"{online_label}/{mode_str} {cur_dim}%"
                    next_desc = "跳过(离线/未上电)" if not is_online else f"恢复自动计划({lp.schedule_dimming}%)"
                    targets.append(
                        OperationTarget(
                            label=clip(f"{lp.pole_code} ({lp.effect})", 80),
                            detail=clip(f"{cur_desc} -> {next_desc}", 120),
                        )
                    )
            if daytime_unpowered > 0:
                warnings.append(clip(f"当前为白天断电时段，{daytime_unpowered}盏单灯未上电，恢复指令无法立即生效", 120))
            if offline_cnt > 0:
                warnings.append(clip(f"其中{offline_cnt}盏单灯当前离线，执行时将跳过", 120))
            if override_cnt == 0:
                warnings.append("目标灯具当前均未处于手动临时控制状态，执行将按自动计划同步")
            eff = norm.get("lamp_effect")
            if isinstance(eff, str) and eff:
                warnings.append(clip(f"仅对指定灯具（{eff}）解除临时控制，同杆其他灯具不受影响", 120))

            risk = "medium" if len(lamps) > 10 else "low"
            eff_part = f" {eff}" if eff else ""
            title = clip(f"{scope_label}{eff_part} 解除临时控制", 80)
            summary = clip(
                f"拟对{scope_label}{eff_part}共{len(lamps)}盏灯具解除手动控制并恢复原节能计划"
                f"（当前处于手动控制{override_cnt}盏）。",
                300,
            )
            revision = compute_revision(self._lamp_revision_payload(lamps, now))
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=title,
                summary=summary,
                params=norm,
                targets=targets,
                target_count=len(lamps),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=revision,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        if kind == "rtu.switch":
            cab, switchable, excluded_ext, norm = self._resolve_rtu_targets(params)
            action = str(norm["action"])
            action_cn = "合闸开灯" if action == "on" else "分闸关灯"
            targets = []
            for rel in switchable[:20]:
                eff_on = self._relay_effective_on(cab, rel, now)
                cur = f"故障({rel.fault})" if rel.fault else ("闭合(通电)" if eff_on else "断开(断电)")
                nxt = "闭合(通电)" if action == "on" else "断开(断电)"
                targets.append(
                    OperationTarget(
                        label=clip(f"{cab.cabinet_code} {rel.name}", 80),
                        detail=clip(f"{cur} -> {nxt}", 120),
                    )
                )
            if excluded_ext:
                ext_names = "、".join(f"支路{r.number}" for r in excluded_ext)
                warnings.append(clip(f"已自动排除24小时外接电支路（{ext_names}），防止误断常电负荷", 120))
            if not cab.online:
                warnings.append(clip(f"目标终端{cab.rtu_code}当前离线，支路控制指令可能无法送达", 120))
            if action == "off" and not daytime:
                warnings.append("当前为夜间亮灯时段，分闸将导致该支路下游整段道路熄灯，请谨慎确认")

            downstream_poles = len({
                lp.pole_code
                for lp in self._lamps
                if lp.cabinet_code == cab.cabinet_code and lp.relay_number in {r.number for r in switchable}
            })
            risk = "high" if (action == "off" and not daytime) or (action == "off" and len(switchable) >= 2) else "medium"
            title = clip(f"{cab.cabinet_code} 支路{action_cn}", 80)
            summary = clip(
                f"拟对{cab.cabinet_code}（{cab.cabinet_name} / {cab.rtu_code}）共{len(switchable)}条支路执行{action_cn}，"
                f"预计影响下游约{downstream_poles}根灯杆。",
                300,
            )
            rev_payload = [
                cab.rtu_code,
                cab.online,
                [[r.number, self._relay_effective_on(cab, r, now), r.fault] for r in switchable],
            ]
            revision = compute_revision(rev_payload)
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=title,
                summary=summary,
                params=norm,
                targets=targets,
                target_count=len(switchable),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=revision,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        if kind == "alarm.dispose":
            pending, already_disposed, norm = self._resolve_alarm_targets(params)
            targets = [
                OperationTarget(
                    label=clip(f"{a.alarm_id} {a.alarm_type} ({a.device_code})", 80),
                    detail=clip(f"未处置 -> 已处置({norm['remark']})", 120),
                )
                for a in pending[:20]
            ]
            if already_disposed > 0:
                warnings.append(clip(f"已自动跳过{already_disposed}条已处置报警", 120))
            rtu_cnt = sum(1 for a in pending if a.source == "rtu")
            lamp_cnt = len(pending) - rtu_cnt
            risk = "medium" if len(pending) > 5 else "low"
            title = clip(f"批量处置{len(pending)}条报警", 80)
            summary = clip(
                f"拟将{len(pending)}条未处置报警（RTU报警{rtu_cnt}条、单灯报警{lamp_cnt}条）标记为已处置，"
                f"备注：{norm['remark']}。",
                300,
            )
            rev_payload = [[a.alarm_id, a.disposed, a.source] for a in pending]
            revision = compute_revision(rev_payload)
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=title,
                summary=summary,
                params=norm,
                targets=targets,
                target_count=len(pending),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=revision,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        raise SmartLightError("暂不支持此类照明操作。")

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult:
        """Re-resolve targets from proposal.params, verify revision, and apply to the twin."""
        async with self._lock:
            now = self._now()
            ts = time.time()
            if proposal.source_mode != self.source_mode:
                return OperationResult(
                    status="conflict",
                    message="数据源模式已变化，已中止执行，请重新预览。",
                    receipt_code=None,
                    executed_at=ts,
                    affected=0,
                )

            receipt_code = f"DEMO-{proposal.operation_id[:8].upper()}"

            if proposal.kind == "lamp.control":
                try:
                    lamps, _, _ = self._resolve_lamp_targets(dict(proposal.params))
                except SmartLightError as exc:
                    return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
                cur_rev = compute_revision(self._lamp_revision_payload(lamps, now))
                if cur_rev != proposal.expected_revision:
                    return OperationResult(
                        status="conflict",
                        message="目标灯具状态在确认前已发生变化，已中止执行，请重新预览。",
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                dimming = int(proposal.params.get("dimming", 0))  # type: ignore[arg-type]
                affected = 0
                skipped = 0
                now_str = self._fmt_time(now)
                for lp in lamps:
                    _, is_online, _, _, _ = self._lamp_runtime_state(lp, now)
                    if not is_online:
                        skipped += 1
                        continue
                    lp.manual_override = True
                    aux = proposal.params.get("canvas_aux")
                    level = aux if lp.effect == "辅道灯" and isinstance(aux, int) else dimming
                    lp.manual_switch_on = level > 0
                    lp.manual_dimming = level
                    lp.last_report_override = now_str
                    affected += 1
                if affected == 0:
                    return OperationResult(
                        status="failed",
                        message=clip(f"目标{skipped}盏单灯均处于离线或白天断电状态，未能下发控灯指令。", 300),
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                skip_note = f"（跳过离线/断电{skipped}盏）" if skipped else ""
                return OperationResult(
                    status="applied",
                    message=clip(f"已成功对{affected}盏单灯执行控制{skip_note}。", 300),
                    receipt_code=receipt_code,
                    executed_at=ts,
                    affected=affected,
                )

            if proposal.kind == "lamp.cancel_override":
                try:
                    lamps, _, _ = self._resolve_lamp_targets(dict(proposal.params))
                except SmartLightError as exc:
                    return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
                cur_rev = compute_revision(self._lamp_revision_payload(lamps, now))
                if cur_rev != proposal.expected_revision:
                    return OperationResult(
                        status="conflict",
                        message="目标灯具状态在确认前已发生变化，已中止执行，请重新预览。",
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                affected = 0
                skipped = 0
                now_str = self._fmt_time(now)
                for lp in lamps:
                    _, is_online, _, _, _ = self._lamp_runtime_state(lp, now)
                    if not is_online:
                        skipped += 1
                        continue
                    lp.manual_override = False
                    lp.last_report_override = now_str
                    affected += 1
                if affected == 0:
                    return OperationResult(
                        status="failed",
                        message=clip(f"目标{skipped}盏单灯均未上电或离线，未能解除临时控制。", 300),
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                skip_note = f"（跳过离线/断电{skipped}盏）" if skipped else ""
                return OperationResult(
                    status="applied",
                    message=clip(f"已为{affected}盏单灯解除临时手动控制并恢复原节能计划{skip_note}。", 300),
                    receipt_code=receipt_code,
                    executed_at=ts,
                    affected=affected,
                )

            if proposal.kind == "rtu.switch":
                try:
                    cab, switchable, _, norm = self._resolve_rtu_targets(dict(proposal.params))
                except SmartLightError as exc:
                    return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
                rev_payload = [
                    cab.rtu_code,
                    cab.online,
                    [[r.number, self._relay_effective_on(cab, r, now), r.fault] for r in switchable],
                ]
                if compute_revision(rev_payload) != proposal.expected_revision:
                    return OperationResult(
                        status="conflict",
                        message="目标控制箱支路状态在确认前已发生变化，已中止执行，请重新预览。",
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                if not cab.online:
                    return OperationResult(
                        status="failed",
                        message=clip(f"终端{cab.rtu_code}当前离线，支路切换指令无法送达。", 300),
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                action = str(norm["action"])
                target_on = action == "on"
                now_str = self._fmt_time(now)
                for rel in switchable:
                    rel.manual_override = True
                    rel.is_on = target_on
                    if target_on and rel.fault:
                        rel.fault = None
                cab.last_report_override = now_str
                action_cn = "合闸开灯" if target_on else "分闸关灯"
                return OperationResult(
                    status="applied",
                    message=clip(f"已对{cab.cabinet_code}共{len(switchable)}条支路执行{action_cn}。", 300),
                    receipt_code=receipt_code,
                    executed_at=ts,
                    affected=len(switchable),
                )

            if proposal.kind == "alarm.dispose":
                try:
                    pending, _, norm = self._resolve_alarm_targets(dict(proposal.params))
                except SmartLightError as exc:
                    return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
                rev_payload = [[a.alarm_id, a.disposed, a.source] for a in pending]
                if compute_revision(rev_payload) != proposal.expected_revision:
                    return OperationResult(
                        status="conflict",
                        message="部分报警处置状态在确认前已变化，已中止执行，请重新预览。",
                        receipt_code=None,
                        executed_at=ts,
                        affected=0,
                    )
                now_str = self._fmt_time(now)
                remark = str(norm["remark"])
                for alarm in pending:
                    alarm.disposed = True
                    alarm.remark = remark
                    alarm.disposed_at = now_str
                return OperationResult(
                    status="applied",
                    message=clip(f"已将{len(pending)}条报警标记为已处置（备注：{remark}）。", 300),
                    receipt_code=receipt_code,
                    executed_at=ts,
                    affected=len(pending),
                )

            return OperationResult(
                status="failed",
                message="暂不支持此类照明操作。",
                receipt_code=None,
                executed_at=ts,
                affected=0,
            )

    # ------------------------------------------------------------------
    # Canvas WS RPCs (`mode="demo"` digital twin implementation)
    # ------------------------------------------------------------------

    async def get_canvas_briefing(self) -> dict[str, Any]:
        now = self._now()
        daytime = _is_daytime(now)
        ov = await self.overview()
        by_m = {str(r["指标"]): r["数值"] for r in ov.records}
        total_poles = len({lp.pole_code for lp in self._lamps})
        total_lamps = len(self._lamps)
        rated_kw = round(sum(lp.rated_power_w for lp in self._lamps) / 1000.0, 2)
        online_rtus = sum(1 for c in self._cabinets.values() if c.online)
        raw_alarms = len(self._alarms)
        undisp = sum(1 for a in self._alarms if not a.disposed)
        return {
            "source_mode": self.source_mode,
            "live_control": False,
            "health_summary": (await self.get_canvas_audit())["health_summary"],
            "clock": {
                "date": now.date().isoformat(),
                "sunrise": "06:30",
                "sunset": "18:15",
                "is_daytime_cut": daytime,
            },
            "scale": {
                "roads": len(self._roads),
                "cabinets": len(self._cabinets),
                "rtus_total": len(self._cabinets),
                "rtus_online": online_rtus,
                "rtus_offline": len(self._cabinets) - online_rtus,
                "rtus_disabled": 0,
                "poles": total_poles,
                "lamps": total_lamps,
                "rated_kw": rated_kw,
                "active_plans": len((await self.get_canvas_plans_overview())["plans"]),
                "expiring_plans": 0,
            },
            "kpis": {
                "open_rate_pct": float(by_m.get("单灯亮灯率") or 0.0),
                "online_rate_pct": float(by_m.get("单灯在线率") or 0.0),
                "report_date": (now.date() - timedelta(days=1)).isoformat(),
                "raw_alarms": raw_alarms,
                "root_cause_clusters": 2,
                "isolated_faults": max(0, undisp - 4),
                "noise_reduction_pct": 77.8,
                "saving_potential_kwh_month": 1680,
            },
            "insights": [
                {
                    "id": "demo-insight-1",
                    "level": "critical",
                    "badge": "支路根因",
                    "title": "解放路东段控制箱（CAB-03）支路2接触器故障",
                    "detail": "下游8根灯杆成片失电，派单修复接触器即可整段复亮。",
                    "target_tab": "topology",
                    "focus": {"road": "解放路", "cabinet_code": "CAB-03"},
                    "ask_prompt": "帮我排查解放路为什么部分路段不亮",
                },
                {
                    "id": "demo-insight-2",
                    "level": "saving",
                    "badge": "节能建议",
                    "title": "迎宾大道下半夜辅道调光50%可进一步节电",
                    "detail": "保持主道全亮、辅道调光50%，同时自动保护支路4常电设备。",
                    "target_tab": "control",
                    "focus": {"road": "迎宾大道"},
                    "ask_prompt": "帮我预览迎宾大道辅道调光至50%的控灯方案",
                },
                {
                    "id": "demo-insight-3",
                    "level": "subhealth",
                    "badge": "亚健康",
                    "title": "迎宾大道012主道灯满亮功率衰减至40%",
                    "detail": "额定180W实测72W，建议预防性检修驱动电源。",
                    "target_tab": "audit",
                    "focus": {"pole_code": "迎宾大道012"},
                    "ask_prompt": "帮我运行照明设备亚健康体检",
                },
            ],
        }

    async def get_canvas_topology(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        search: str | None = None,
        scope_mode: Literal["road", "cabinet"] | None = None,
    ) -> dict[str, Any]:
        now = self._now()
        sel_cab = (cabinet_code or "").strip()
        cabinet_scope = bool(sel_cab and (scope_mode == "cabinet" or not road))
        sel_road = "" if cabinet_scope else (road or "").strip() or "解放路"

        def _cab_node(idx: int, c: _Cabinet) -> dict[str, Any]:
            rtu_alarms = sum(1 for a in self._alarms if not a.disposed and a.device_code == c.rtu_code)
            cab_poles = {lp.pole_code for lp in self._lamps if lp.cabinet_code == c.cabinet_code}
            fault_poles = {
                lp.pole_code
                for lp in self._lamps
                if lp.cabinet_code == c.cabinet_code
                and (
                    lp.hardware_fault is not None
                    or not lp.comm_online
                    or any(r.number == lp.relay_number and bool(r.fault) for r in c.relays)
                )
            }
            if not c.online:
                st = "offline"
            elif rtu_alarms > 0:
                st = "alarm"
            elif fault_poles:
                st = "downstream_warn"
            else:
                st = "online"
            relays: list[dict[str, Any]] = []
            for relay in c.relays:
                lamps = [a for a in self._lamps if a.cabinet_code == c.cabinet_code and a.relay_number == relay.number]
                codes = sorted({a.pole_code for a in lamps})
                load = sum(self._lamp_runtime_state(a, now)[4] for a in lamps)
                current = round(load / c.voltage_a / 0.95, 2) if c.online and c.voltage_a else None
                number = str(relay.number)
                relays.append({
                    "relay_no": number, "name": relay.name, "enabled": True,
                    "state": ("合闸" if self._relay_effective_on(c, relay, now) else "分闸") if c.online else "未知",
                    "protected_24h": relay.external_power_flag, "current_a": current,
                    "leak_ma": relay.leak_current_ma if c.online else None, "alarm": bool(relay.fault),
                    "circuits": [{"circuit_no": number, "relay_no": number, "name": relay.name,
                                  "phase": "ABC"[(relay.number - 1) % 3], "current_a": current,
                                  "rated_a": relay.rated_current_a, "alarm": bool(relay.fault),
                                  "pole_codes": codes, "pole_count": len(codes)}],
                })
            node: dict[str, Any] = {
                "cabinet_id": c.cabinet_code,
                "cabinet_code": c.cabinet_code,
                "rtu_id": c.rtu_code,
                "rtu_code": c.rtu_code,
                "name": c.cabinet_name,
                "road": c.road_names[0] if c.road_names else "",
                "lng": round(111.54 + idx * 0.004, 6),
                "lat": round(24.41 + (idx % 3) * 0.003, 6),
                "status": st,
                "u_a": c.voltage_a,
                "u_b": c.voltage_a,
                "u_c": c.voltage_a,
                "i_a": 12.4 if c.online else 0.0,
                "i_b": 11.8 if c.online else 0.0,
                "i_c": 10.9 if c.online else 0.0,
                "alarm_count": rtu_alarms,
                "cop_date": self._fmt_time(now - timedelta(minutes=c.last_report_offset_min)),
                "downstream_poles": len(cab_poles),
                "downstream_faults": len(fault_poles),
            }
            sample = {**node, "online_state": st, **{f"{p}_power_factor": 0.95 if c.online else None for p in "abc"}}
            node["wiring"] = {**phase_readings(sample, set()), "relays": relays}
            return node

        cabs_out = [
            _cab_node(idx, c)
            for idx, c in enumerate(self._cabinets.values())
            if (sel_road and any(sel_road in rn for rn in c.road_names))
            or (sel_cab and sel_cab in {c.cabinet_code, c.rtu_code})
            or (not sel_road and not sel_cab)
        ] or [
            _cab_node(idx, c)
            for idx, c in enumerate(list(self._cabinets.values())[:2])
        ]

        by_pole: dict[str, list[_Lamp]] = {}
        for lp in self._lamps:
            if search and search not in lp.pole_code and search not in lp.road_name:
                continue
            if not search and sel_road and sel_road not in lp.road_name:
                continue
            if not search and not sel_road and sel_cab and sel_cab not in {lp.cabinet_code, self._cabinets[lp.cabinet_code].rtu_code}:
                continue
            by_pole.setdefault(lp.pole_code, []).append(lp)

        poles_out: list[dict[str, Any]] = []
        for idx, (pcode, arms_l) in enumerate(list(by_pole.items())[:200]):
            arms_json: list[dict[str, Any]] = []
            any_lit = False
            tot_w = 0.0
            for arm in arms_l:
                _, powered, is_lit, dim, pw = self._lamp_runtime_state(arm, now)
                voltage = self._cabinets[arm.cabinet_code].voltage_a if powered else 0
                last = arm.last_report_override or self._fmt_time(now - timedelta(minutes=arm.last_report_offset_min))
                any_lit = any_lit or is_lit
                tot_w += pw
                arms_json.append(
                    {
                        "effect": arm.effect,
                        **arm_readings(
                            rated=arm.rated_power_w, power=pw, voltage=voltage,
                            current=round(pw / voltage / 0.95, 3) if voltage else 0, factor=0.95 if is_lit else None,
                            last_at=last if powered or arm.last_report_override else None, alarms=arm.hardware_fault or "",
                        ),
                        "rated_w": arm.rated_power_w,
                        "active_w": pw,
                        "switch_on": is_lit,
                        "dimming": dim,
                    }
                )
            poles_out.append(
                {
                    "pole_id": pcode,
                    "pole_code": pcode,
                    "road": arms_l[0].road_name,
                    "cabinet_code": arms_l[0].cabinet_code,
                    "lng": round(111.541 + idx * 0.0008, 6),
                    "lat": round(24.411 + (idx % 2) * 0.0005, 6),
                    "coord_source": "catalog",
                    "coord_basis": "演示台账",
                    "status": "lit" if any_lit else ("daytime_off" if _is_daytime(now) else "unlit"),
                    "voltage": 222.0 if any_lit else 0.0,
                    "current_a": round(tot_w / 220.0, 2) if any_lit else 0.0,
                    "power_w": round(tot_w, 1),
                    "arms": arms_json,
                }
            )

        focused = next(
            (c for c in cabs_out if sel_cab and sel_cab in {c["cabinet_code"], c["rtu_code"]}),
            None,
        )
        has_fault = (
            focused["status"] in {"offline", "alarm"}
            if focused is not None
            else (sel_road == "解放路" or any(c["status"] in {"offline", "alarm"} for c in cabs_out))
        )
        has_warn = focused["status"] == "downstream_warn" if focused is not None else False
        verdict_level = "cabinet_root_cause" if has_fault else ("isolated_lamp" if has_warn else "healthy")
        verdict_title = (
            "支路接触器故障导致下游灭灯"
            if has_fault
            else ("箱体正常·下游存在孤立单灯故障" if has_warn else "供电链路正常")
        )

        layers = [
            "1. 道路走廊",
            "2. 配电控制箱",
            "3. 智能终端 RTU",
            "4. 接触器支路",
            "5. 路灯开关组",
            "6. 供电回路",
            "7. 照明灯杆",
            "8. 单灯控制器",
            "9. 双臂灯具光源",
        ]
        effective_road = sel_road or (focused["road"] if focused else "解放路")
        return {
            "streets": [
                {
                    "street_id": r.road_id,
                    "street_name": f"{r.name}({r.district})" if r.name == "人民路" else r.name,
                    "pole_count": len({lp.pole_code for lp in self._lamps if lp.road_id == r.road_id}),
                    "lamp_count": sum(1 for lp in self._lamps if lp.road_id == r.road_id),
                    "open_rate_pct": self._road_lighting_metrics(r, now)[0],
                }
                for r in self._roads
            ],
            "selected": {"road": effective_road, "origin_road": road or "", "cabinet_code": sel_cab,
                         "scope_mode": "cabinet" if cabinet_scope else "road", "search": search or ""},
            "cabinets": cabs_out,
            "poles": poles_out,
            "causal_chain": {
                "verdict_level": verdict_level,
                "verdict_title": verdict_title,
                "verdict_detail": "9层供电拓扑因果分析结果。",
                "scope": "cabinet" if focused is not None else "road",
                "focus_cabinet_code": str(focused["rtu_code"] if focused else (cabs_out[0]["rtu_code"] if cabs_out else "")),
                "nodes": [
                    {
                        "layer": ly,
                        "title": ly,
                        "subtitle": "已核查",
                        "status": "fault" if (has_fault and "支路" in ly) else ("warn" if (has_warn and "灯" in ly) else "ok"),
                    }
                    for ly in layers
                ],
            },
        }

    def _canvas_lamps(self, kind: str, target: str) -> list[_Lamp]:
        if kind == "cabinet":
            return [lp for lp in self._lamps if target in (lp.cabinet_code, lp.rtu_code)]
        if kind == "pole":
            return [lp for lp in self._lamps if lp.pole_code == target]
        return [lp for lp in self._lamps if lp.road_id == target or lp.road_name == target]

    async def get_canvas_control_sim(
        self,
        *,
        target_type: Literal["street", "cabinet", "pole"] = "street",
        target: str | None = None,
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        dim_start: str = "22:30",
        dim_end: str | None = None,
    ) -> dict[str, Any]:
        sel = (target or "").strip()
        if not sel:
            if target_type == "pole":
                raise SmartLightError("请选择具体灯杆编号。")
            sel = next(iter(self._cabinets.values())).rtu_code if target_type == "cabinet" else "迎宾大道"
        matched = self._canvas_lamps(target_type, sel)
        other = [lp for lp in matched if lp.effect not in {"主道灯", "辅道灯"}]
        poles_cnt = len({lp.pole_code for lp in matched})
        main_l = [lp for lp in matched if lp.effect == "主道灯"]
        aux_l = [lp for lp in matched if lp.effect == "辅道灯"]
        main_kw = sum(lp.rated_power_w for lp in main_l) / 1000.0
        aux_kw = sum(lp.rated_power_w for lp in aux_l) / 1000.0
        eff_m = main_dimming if main_enabled else 100
        eff_a = aux_dimming if aux_enabled else 100
        eligible = bool((main_enabled and main_l) or (aux_enabled and aux_l))
        hours = (night_minute(dim_end or "06:30") - night_minute(dim_start)) / 60
        if hours <= 0:
            raise SmartLightError("调光时段无效。")
        saved_night = (main_kw * (100 - eff_m) / 100.0 + aux_kw * (100 - eff_a) / 100.0) * hours
        return {
            "targets": [
                {
                    "target_type": "street",
                    "value": r.road_id if sum(rd.name == r.name for rd in self._roads) > 1 else r.name,
                    "label": f"{r.name}（{r.district}）",
                    "poles": len({lp.pole_code for lp in self._lamps if lp.road_id == r.road_id}),
                    "lamps": sum(1 for lp in self._lamps if lp.road_id == r.road_id),
                }
                for r in self._roads
            ],
            "cabinets": [
                {"target_type": "cabinet", "value": c.rtu_code, "label": c.cabinet_code + " " + c.cabinet_name}
                for c in self._cabinets.values()
            ],
            "selected_target": {
                "target_type": target_type,
                "target": sel,
                "poles": poles_cnt,
                "main_lamps": len(main_l),
                "main_kw": main_kw,
                "aux_lamps": len(aux_l),
                "aux_kw": aux_kw,
                "other_lamps": len(other),
                "other_kw": sum(lp.rated_power_w for lp in other) / 1000,
            },
            "relays": [
                {
                    "rtu_code": c.rtu_code,
                    "cabinet_code": c.cabinet_code,
                    "cabinet_name": c.cabinet_name,
                    "relay_no": rel.number,
                    "name": rel.name,
                    "state": ("合闸" if rel.is_on else "分闸") if c.online else "状态待回传",
                    "protected_24h": rel.external_power_flag,
                    "target_lamps": sum(lp.cabinet_code == c.cabinet_code and lp.relay_number == rel.number for lp in matched),
                }
                for c in self._cabinets.values()
                for rel in c.relays
                if any(lp.cabinet_code == c.cabinet_code for lp in matched)
            ],
            "existing_plans": [
                {"plan_name": r.schedule_name, "steps_summary": r.control_mode} for r in self._roads
                if any(lp.road_id == r.road_id for lp in matched)
                and ("节能" in r.schedule_name or "调光" in r.control_mode)
            ],
            "simulation": {
                "sunrise": "06:30",
                "sunset": "18:15",
                "is_daytime_cut": _is_daytime(self._now()),
                "nightly_saved_kwh": round(saved_night, 2) if eligible else None,
                "monthly_saved_kwh": round(saved_night * 30.0, 1) if eligible else None,
                "monthly_saved_cny": round(round(saved_night * 30.0, 1) * 0.78, 1) if eligible else None,
                "curve": [
                    {"time": "18:15", "main_pct": 100, "aux_pct": 100},
                    {"time": dim_start, "main_pct": eff_m, "aux_pct": eff_a},
                    *([{"time": dim_end, "main_pct": 100, "aux_pct": 100}] if dim_end else []),
                    {"time": "06:30", "main_pct": 0, "aux_pct": 0},
                ],
            },
            "recent_operations": self._ledger.recent_operations(rehearsal=True, origin="demo.canvas"),
            "live_control": False,
        }

    async def act_canvas_control(
        self,
        *,
        step: Literal["prepare", "confirm", "revert"],
        target_type: Literal["street", "cabinet", "pole"] = "street",
        target: str = "",
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        clean_t = target.strip()
        if step == "prepare":
            matched = self._canvas_lamps(target_type, clean_t)
            main_enabled = main_enabled and any(lp.effect == "主道灯" for lp in matched)
            aux_enabled = aux_enabled and any(lp.effect == "辅道灯" for lp in matched)
            if not main_enabled and not aux_enabled:
                raise SmartLightError("目标没有所选灯臂，请重新选择。")
            eff = "主道灯" if (main_enabled and not aux_enabled) else ("辅道灯" if (aux_enabled and not main_enabled) else None)
            dim = main_dimming if main_enabled else aux_dimming
            prop = await self.propose_operation(
                "lamp.control",
                {
                    "scope": "pole",
                    "pole_codes": sorted({lp.pole_code for lp in matched}),
                    "canvas_aux": aux_dimming if main_enabled and aux_enabled else None,
                    "lamp_effect": eff,
                    "action": "dim" if dim > 0 else "off",
                    "dimming": dim,
                },
            )
            self._ledger.save_prepared_operation(
                prop, target_type=target_type, target=clean_t, rehearsal=True, extra_params={"origin": "demo.canvas"},
            )
            return {"stage": "prepared", "proposal": prop.model_dump(mode="json"), "rehearsal": True}
        if step == "confirm":
            if not operation_id:
                raise SmartLightError("确认执行需要原操作单编号。")
            stored = self._ledger.get_operation(operation_id)
            if stored is None:
                raise SmartLightNotFoundError("未找到待确认操作单。")
            if stored.status != "prepared":
                raise SmartLightConflictError("该操作单已执行，请重新预览。")
            res = OperationResult(
                status="applied",
                message=clip(f"模拟记录已生成（未开启现场控灯权限，未操作现场设备）：已记录模拟控灯「{stored.proposal.title}」。", 300),
                receipt_code=f"DEMO-{operation_id[:8].upper()}",
                executed_at=time.time(),
                affected=stored.proposal.target_count,
            )
            self._ledger.finalize_operation(operation_id, status="applied", result=res, rehearsal=True)
            return {
                "stage": "applied",
                "proposal": stored.proposal.model_dump(mode="json"),
                "result": res.model_dump(mode="json"),
                "rehearsal": True,
            }
        self._ledger.mark_reverted(operation_id=operation_id, target_type=target_type, target=clean_t)
        return {"stage": "reverted", "rehearsal": True, "message": f"已为「{clean_t}」解除临时控制并恢复原方案。"}

    async def get_canvas_alarms(
        self,
        *,
        filter: Literal["all", "cabinet", "lamp", "recovered"] = "all",
    ) -> dict[str, Any]:
        disposed_map = self._ledger.get_disposed_map()
        clusters: list[dict[str, Any]] = []
        for a in self._alarms:
            kind_val: Literal["cabinet", "lamp", "recovered"] = (
                "recovered" if a.disposed else ("cabinet" if a.source == "rtu" else "lamp")
            )
            eid = f"{'CAB' if a.source == 'rtu' else 'LAMP'}-{a.alarm_id}"
            is_disp = a.disposed or eid in disposed_map
            clusters.append(
                {
                    "event_id": eid,
                    "kind": kind_val,
                    "severity": "recovered" if a.disposed else ("critical" if a.source == "rtu" else "medium"),
                    "title": f"{a.device_code} · {a.alarm_type}",
                    "road": a.road_name,
                    "device_code": a.device_code,
                    "raw_count": 3 if a.source == "rtu" else 1,
                    "evidence": a.message,
                    "sample_poles": [a.device_code],
                    "recovered": a.disposed,
                    "disposed": is_disp,
                    "disposed_at": a.disposed_at or disposed_map.get(eid),
                }
            )
        vis = [c for c in clusters if filter == "all" or c["kind"] == filter]
        return {
            "funnel": {
                "raw_total": len(self._alarms),
                "raw_breakdown": raw_alarm_breakdown(
                    (a.alarm_type for a in self._alarms if a.source == "lamp"),
                    (a.alarm_type for a in self._alarms if a.source == "rtu"),
                ),
                "daytime_or_transient_filtered": 2,
                "chronic_comm_offline": 3,
                "self_recovered": sum(1 for c in clusters if c["recovered"]),
                "clustered_lamp_alarms": 4,
                "active_clusters": sum(1 for c in clusters if c["kind"] == "cabinet" and not c["disposed"]),
                "isolated_faults": sum(1 for c in clusters if c["kind"] == "lamp" and not c["disposed"]),
            },
            "clusters": vis,
        }

    async def dispose_canvas_alarms(
        self,
        *,
        event_ids: list[str] | None = None,
        recovered_only: bool = False,
        local_pole: str | None = None,
    ) -> dict[str, Any]:
        cur = await self.get_canvas_alarms(filter="all")
        id_set = set(event_ids or [])
        if local_pole and (recovered_only or not id_set <= {a["event_id"] for a in cluster_alarms(cur, local_pole)}):
            raise SmartLightNotFoundError("请核对该杆告警。")
        items: list[tuple[str, int]] = []
        for c in cast(list[dict[str, Any]], cur["clusters"]):
            if c["disposed"]:
                continue
            if (recovered_only and c["recovered"]) or (id_set and c["event_id"] in id_set):
                items.append((str(c["event_id"]), int(c["raw_count"])))
        cnt, raw = self._ledger.mark_alarms_disposed(
            items,
            rehearsal=True,
            disposed_at=self._fmt_time(self._now()),
        )
        return {"disposed_count": cnt, "raw_archived": raw, "alarms": await self.get_canvas_alarms(filter="all")}

    async def _demo_directory(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        boxes: list[dict[str, Any]] = []
        poles: list[dict[str, Any]] = []
        for cab in self._cabinets.values():
            topo = await self.get_canvas_topology(cabinet_code=cab.cabinet_code, scope_mode="cabinet")
            node = topo["cabinets"][0]
            boxes.append({
                "gcj_lng": node["lng"], "gcj_lat": node["lat"],
                **node, "roads": list({p["road"] for p in topo["poles"]}), "registered_road": node["road"],
                "online_state": node["status"], "total_current_a": round(sum(node[k] for k in ("i_a", "i_b", "i_c")), 2),
            })
            for pole in topo["poles"]:
                faults = "、".join(a["alarm_names"] for a in pole["arms"] if a["alarm_names"])
                poles.append({
                    "pole_code": pole["pole_code"], "road": pole["road"], "cabinet_code": cab.cabinet_code,
                    "lng": pole["lng"], "lat": pole["lat"], "coord_source": "catalog",
                    "rtu_code": cab.rtu_code, "alarms": faults,
                    "status": "lit_alarm" if faults and pole["status"] == "lit" else pole["status"],
                })
        return boxes, poles

    async def _circuit_rows(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for cab in self._cabinets.values():
            circuits: list[dict[str, Any]] = []
            for relay in cab.relays:
                phase = "ABC"[(relay.number - 1) % 3]
                circuits.append(dict(rturoad_id=f"{cab.rtu_code}/{relay.number}", phase=phase,
                                     addr=f"{relay.number}-{phase}-{relay.number}", rated_a=relay.rated_current_a,
                                     warn_enabled=True, protected=relay.external_power_flag))
            heads = [[lamp.lamp_id, lamp.pole_code, lamp.road_name, f"{cab.rtu_code}/{lamp.relay_number}",
                      lamp.rated_power_w, False] for lamp in self._lamps if lamp.cabinet_code == cab.cabinet_code]
            rows.append(dict(rtu_code=cab.rtu_code, name=cab.cabinet_name, lines=circuits, heads=heads))
        return rows

    async def _coordinate_rows(self) -> list[dict[str, Any]]:
        return (await self._demo_directory())[1]

    async def _plan_data(self, renewed: list[str]) -> dict[str, Any]:
        groups = [{"street_id": a.road_id, "road": a.road_name, "side": "", "effect": a.effect,
                   "online": a.comm_online, "controllers": [a.pole_code], "effect_id": a.effect, "poles": [a.pole_code], "lamps": 1, "rated": True, "watts": a.rated_power_w}
                  for a in self._lamps]
        plans: list[dict[str, Any]] = []
        steps: list[dict[str, Any]] = []
        for road in self._roads:
            if "节能" not in road.schedule_name and "调光" not in road.control_mode:
                continue
            plans.append({"plan_id": road.road_id, "name": road.schedule_name, "end_date": None, "expiring": False})
            mid = 80 if "调光80%" in road.control_mode else 50
            for clock, kind, pct in [(road.on_time, 1, 100), ("23:00", 0, mid), (road.off_time, 2, 0)]:
                steps.append({
                    "plan_id": road.road_id, "streets": [road.road_id], "sides": None, "numbers": None,
                    "effects": ["辅道灯"] if kind == 0 and "辅道" in road.control_mode else [],
                    "clock": clock, "strat_time_type": kind, "start_adjust_min": 0,
                    "on_off_model": 3 if kind == 2 else 1 if not kind and "隔一" in road.control_mode else 0,
                    "power_model": 2, "dimming_pct": pct, "action_label": f"调光 {pct}%",
                })
        return {"as_of": self._now().strftime("%Y-%m-%d %H:%M"), "sides": {},
            "inventory": groups, "plans": plans, "steps": steps,
            "sunset": "18:15", "sunrise": "06:30", "disabled": 0, "expired": 0,
        }

    async def get_canvas_cabinet_matrix(self) -> dict[str, Any]:
        boxes, _ = await self._demo_directory()
        return cabinet_matrix(boxes)

    async def get_canvas_global_search(self, *, query: str, limit: int = 8) -> dict[str, Any]:
        boxes, poles = await self._demo_directory()
        term = query.casefold()
        streets: list[dict[str, Any]] = []
        for road in self._roads:
            if term not in road.name.casefold():
                continue
            owned = {a.pole_code for a in self._lamps if a.road_id == road.road_id}
            faults = sum(p["pole_code"] in owned and p["status"] in {"unlit", "lit_alarm"} for p in poles)
            streets.append({"road": road.name, "pole_count": len(owned), "fault_poles": faults,
                            "open_rate_pct": self._road_lighting_metrics(road, self._now())[0]})
        return search_results(
            query, limit, streets,
            [b for b in boxes if any(term in v.casefold() for v in (b["name"], b["cabinet_code"], b["rtu_code"], *b["roads"]))],
            [p for p in poles if term in p["pole_code"].casefold()], (await self.get_canvas_alarms())["clusters"],
        )

    async def get_canvas_pole_patrol(self, *, pole_code: str, hours: int = 24) -> dict[str, Any]:
        topology = await self.get_canvas_topology(search=pole_code)
        pole = next((p for p in topology["poles"] if p["pole_code"] == pole_code), None)
        if not pole:
            raise SmartLightNotFoundError("未找到该灯杆。")
        cabinet = self._cabinets[pole["cabinet_code"]]
        pole.update(cabinet_name=cabinet.cabinet_name, rtu_code=cabinet.rtu_code)
        end = self._now().replace(tzinfo=None, microsecond=0)
        start = end - timedelta(hours=hours)
        arms: list[dict[str, Any]] = []
        samples: list[dict[str, Any]] = []
        for lamp in self._lamps:
            if lamp.pole_code != pole_code:
                continue
            arms.append({"alone_lamp_id": lamp.lamp_id, "lamp_effect_name": lamp.effect, "rated_w": lamp.rated_power_w})
            for i in range(hours * 4):
                stamp = start + timedelta(minutes=15 * (i + 1))
                _, powered, lit, dim, watts = self._lamp_runtime_state(lamp, stamp)
                voltage = cabinet.voltage_a if powered else 0
                samples.append({
                    "alone_lamp_id": lamp.lamp_id, "cop_date": str(stamp), "voltage_v": voltage,
                    "current_a": round(watts / voltage / 0.95, 3) if voltage else 0, "power_factor": 0.95 if lit else None,
                    "active_w": watts, "switch_on": lit, "dimming": dim,
                })
        alarms = cluster_alarms(await self.get_canvas_alarms(filter="lamp"), pole_code)
        data = assemble_patrol(pole, arms, [{**a, "archivable": True} for a in alarms], samples, start, end)
        data["verdict_text"] = "模拟巡测。" + data["verdict_text"]
        return data

    async def get_canvas_pole_last_lit(self, *, pole_code: str, lookback_days: int = 30) -> dict[str, Any]:
        code = pole_code.strip()
        lamps = [lamp for lamp in self._lamps if lamp.pole_code == code]
        if not lamps:
            raise SmartLightNotFoundError("未找到该灯杆。")
        end = self._now().replace(tzinfo=None, microsecond=0)
        stamp = (end - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
        arms_out: list[dict[str, Any]] = []
        for lamp in lamps:
            lit = lamp.status != "fault" and lamp.current_a >= 0.05
            arms_out.append({
                "alone_lamp_id": lamp.lamp_id,
                "effect": lamp.effect,
                "status": "lit" if lit else "energized_no_load",
                "last_lit_at": stamp if lit else "",
                "last_lit_v": round(lamp.voltage_v, 1) if lit else None,
                "last_lit_a": round(lamp.current_a, 2) if lit else None,
                "last_lit_w": round(lamp.active_power_w, 1) if lit else None,
                "last_lit_pf": 0.96 if lit else None,
                "last_lit_dimming": lamp.dimming_pct if lit else None,
                "last_energized_at": stamp,
                "max_voltage_v": round(lamp.voltage_v, 1) if lamp.voltage_v > 0 else None,
                "max_current_a": round(lamp.current_a, 2),
                "sample_count": 24,
                "valid_sample_count": 24,
                "legacy_elecparam": None,
            })
        return {
            "pole_code": code,
            "lookback_days": lookback_days,
            "scanned_days": lookback_days,
            "partial": False,
            "arms": arms_out,
        }

    async def get_canvas_trends(self, *, cabinet_code: str | None = None) -> dict[str, Any]:
        end = self._now().replace(minute=0, second=0, microsecond=0)
        targets = [c for c in self._cabinets.values() if not cabinet_code or cabinet_code in {c.cabinet_code, c.rtu_code}]
        if not targets:
            raise SmartLightNotFoundError("未找到该配电箱。")
        daily = [self._daily_energy_rows_for_cabinet(c, 14, end.date()) for c in targets]
        days: list[dict[str, Any]] = []
        for i, records in enumerate(zip(*daily, strict=True)):
            values = [v for _, v, _ in records if v is not None]
            days.append({
                "day": records[0][0].isoformat(), "kwh": round(sum(values), 2) if values else None,
                "missing": len(records) - len(values), "open_pct": 97 + i % 5 * 0.5, "online_pct": 94 + i % 4,
            })
        if not cabinet_code:
            return city_trends(days)
        cab = targets[0]
        days[0].update(name=cab.cabinet_name, rtu_code=cab.rtu_code)
        patrol: list[dict[str, Any]] = []
        for i in range(48):
            stamp = end - timedelta(hours=i + 1)
            current = 0 if _is_daytime(stamp) else 8 + i % 4
            patrol.append({"hour": stamp.strftime("%Y-%m-%d %H:00"), "a": current, "b": current * 0.75,
                           "c": current * 0.5, "total": current * 2.25, "leak_ma": 0.1 * (i % 6)})
        return cabinet_history(days, patrol, end)

    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]:
        now = self._now()
        rate_ranking: list[dict[str, Any]] = []
        for r in self._roads:
            lr, orate = self._road_lighting_metrics(r, now)
            rate_ranking.append(
                {
                    "road": f"{r.name}({r.district})" if r.name == "人民路" else r.name,
                    "poles": len({lp.pole_code for lp in self._lamps if lp.road_id == r.road_id}),
                    "open_rate_pct": lr,
                    "online_rate_pct": orate,
                    "unlit_count": 0 if lr >= 99 else 4,
                    "status": "ok" if lr >= 95 else "warn",
                }
            )
        samples: dict[str, list[dict[str, Any]]] = {
            "power_deviation": [{"灯杆编号": "迎宾大道012", "所属道路": "迎宾大道", "灯源用途": "主道灯",
                                 "额定功率(W)": 180.0, "实测功率(W)": 72.0}],
            "rtu_energy": [{"RTU编号": "RTU-370103", "所属道路": "解放路", "最新日电量(kWh)": 42.1, "变化率(%)": -54.0}],
        }
        health_cards: list[dict[str, Any]] = []
        detail = None
        for spec in FAST_DIAGNOSIS_NODES:
            sample = samples.get(spec.node, [])
            health_cards.append({"node": spec.node, "title": spec.title, "severity": spec.severity,
                                 "summary": spec.advice, "category": spec.category, "advice": spec.advice,
                                 "count": len(sample)})
            if spec.node == health_node:
                detail = {"node": spec.node, "title": spec.title, "columns": list(sample[0]) if sample else [],
                          "rows": sample, "total_count": len(sample)}
        return {
            "chart_mode": chart_mode,
            "rate_ranking": rate_ranking,
            "energy_anomalies": [
                {
                    "rtu_code": "RTU-370103",
                    "name": "解放路东段控制箱",
                    "road": "解放路",
                    "prev_avg_kwh": 91.5,
                    "latest_kwh": 42.1,
                    "delta_pct": -54.0,
                    "flag": "drop",
                }
            ],
            "health_cards": health_cards,
            "plan_checks": (await self.get_canvas_plans_overview())["plan_checks"],
            "health_summary": health_summary(health_cards),
            "health_detail": detail,
        }

    async def _governance_checks(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return await self.get_canvas_alarms(), (await self.get_canvas_audit())["health_summary"]

    async def export_canvas_xlsx(
        self,
        *,
        kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit", "shift_handover", "config_governance"] = "repair_sheet",
        node: str | None = None,
    ) -> dict[str, Any]:
        if kind == "config_governance":
            return await self.export_governance()
        al = await self.get_canvas_alarms(filter="all")
        clusters = cast(list[dict[str, Any]], al["clusters"])
        cols = ["事件编号", "道路", "设备编号", "故障标题", "关联告警数"]
        rows = [
            {
                "事件编号": c["event_id"],
                "道路": c["road"],
                "设备编号": c["device_code"],
                "故障标题": c["title"],
                "关联告警数": c["raw_count"],
            }
            for c in clusters
            if kind != "shift_handover" or (not c["disposed"] and not c["recovered"])
        ]
        if kind == "shift_handover":
            audit = await self.get_canvas_audit(chart_mode="energy")
            return export_shift_handover(
                day=self._now().date().isoformat(), briefing=await self.get_canvas_briefing(),
                repair_columns=cols, repairs=rows, readings=audit["energy_anomalies"], ledger=self._ledger,
                city="演示",
            )
        return encode_xlsx_export_payload(
            filename=f"照明抢修单_{self._now().date().isoformat()}.xlsx",
            sheet_title="照明抢修单",
            columns=cols,
            rows=rows,
        )

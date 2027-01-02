# pyright: reportIncompatibleMethodOverride=false

"""Auto-discovered SmartLight domain tools for municipal lighting O&M."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from nanobot.agent.tools.base import Tool, ToolResult, tool_parameters
from nanobot.agent.tools.context import RequestContext, ToolContext
from nanobot.agent.tools.schema import (
    ArraySchema,
    BooleanSchema,
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.config.paths import resolve_data_dir
from nanobot.runtime_context import (
    RuntimeContextBlock,
    RuntimeContextProvider,
    wrap_runtime_context_lines,
)
from nanobot.smartlight.alarm_triage import dispatch_report
from nanobot.smartlight.errors import SmartLightError
from nanobot.smartlight.hezhou_service import HezhouSmartLightService
from nanobot.smartlight.operations import OPERATION_KINDS, OperationKind, build_preview_records
from nanobot.smartlight.pole_patrol import patrol_report
from nanobot.smartlight.service import SmartLightService, get_smartlight_service
from nanobot.smartlight.work_orders import CreateNote, CreateOrder, WorkQuery

_WS_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _json_dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _resolve_smartlight_data_dir(ctx: ToolContext) -> Path | None:
    """Resolve the unified ``SmartLightOpsLedger`` directory shared by WebUI routes and Agent tools."""
    if ctx.sessions is not None:
        return ctx.sessions.sessions_dir
    if ctx.workspace:
        try:
            marker = Path(ctx.workspace).expanduser() / ".nanobot" / "workspace-id"
            if marker.is_file() and not marker.is_symlink():
                ws_id = marker.read_text(encoding="utf-8").strip()
                if _WS_ID_RE.fullmatch(ws_id):
                    candidate = resolve_data_dir() / "sessions" / ws_id
                    if candidate.is_dir():
                        return candidate
        except OSError:
            pass
    return None


class _SmartLightTool(Tool):
    """Shared base for SmartLight tools (not directly discoverable)."""

    _plugin_discoverable = False
    _scopes = {"core", "subagent"}
    config_key = "smartlight"

    def __init__(self, service: SmartLightService, config: SmartLightToolsConfig) -> None:
        self._service = service
        self._config = config

    @classmethod
    def config_cls(cls) -> type[SmartLightToolsConfig]:
        return SmartLightToolsConfig

    @classmethod
    def enabled(cls, ctx: ToolContext) -> bool:
        return bool(ctx.config.smartlight.enabled)

    @classmethod
    def create(cls, ctx: ToolContext) -> Tool:
        cfg = ctx.config.smartlight
        data_dir = _resolve_smartlight_data_dir(ctx)
        service = get_smartlight_service(cfg, data_dir=data_dir)
        if service is None:
            raise RuntimeError("SmartLight tools are disabled")
        return cls(service=service, config=cfg)


@tool_parameters(tool_parameters_schema(
    required=["pole_code"],
    pole_code=StringSchema("完整灯杆编号，含道路和编号前导零，例如城西路（八达路段）006。"),
    hours=IntegerSchema(description="近24或48小时，默认24小时。", enum=[24, 48], nullable=True),
))
class SmartLightPolePatrolTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_pole_patrol"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "核验某根灯杆为什么报警、是否亮灯、调光变化和巡测曲线。按灯臂对照首次告警和末次刷新电参，缺测不猜。只读。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, pole_code: str, hours: int | None = None) -> str:
        try:
            period = 24 if hours is None else hours
            if not pole_code.strip() or period not in (24, 48):
                raise SmartLightError("请提供完整灯杆编号和24或48小时的巡测时段。")
            data = await self._service.get_canvas_pole_patrol(pole_code=pole_code.strip(), hours=period)
            return _json_dumps(patrol_report(data))
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(tool_parameters_schema())
class SmartLightGovernanceOverviewTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_governance_overview"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询有哪些噪声告警和缺失配置可一键处理，列出告警规则、坐标、回路、补绑、控灯方案、灯臂瓦数六项治理进度。只读，不执行配置。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self) -> str:
        try:
            service = self._service
            if isinstance(service, HezhouSmartLightService):
                data = await service.snapshots.read("governance_overview", {}, service.get_canvas_governance_overview)
            else:
                data = await service.get_canvas_governance_overview()
            totals = data["totals"]
            return _json_dumps({
                "summary": (f"全城可一键配置 {totals['automatic']} 项，已生效 {totals['applied']} 项，"
                            f"需人工确认 {totals['manual']} 项。待核销噪声 {data['pending_noise']} 条，"
                            f"真故障待办 {data['actionable_faults']} 项。配置按动作计数，告警按规则计。"),
                "records": [
                    {"治理项目": d["title"], "原始问题": d["original"], "可一键配置": d["automatic"],
                     "已生效": d["applied"], "需人工": d["manual"], "说明": d["note"]}
                    for d in data["domains"]
                ],
                "告警规则": data.get("noise_rules", []),
            })
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(tool_parameters_schema(
    nature=StringSchema("全部真故障、紧急漏电与配电箱、灭灯硬件、通信离线维保。",
                        enum=["all", "urgent", "hardware", "communication"], nullable=True),
    page=IntegerSchema(description="页码，从1开始。", minimum=1, nullable=True),
    limit=IntegerSchema(description="每页条数，默认20，最多50。", minimum=1, maximum=50, nullable=True),
))
class SmartLightDispatchFaultsTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_dispatch_faults"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询真正需要派人修的告警，返回派修单同口径的真故障总数、分级统计及分页清单。优先列紧急漏电与配电箱，"
        "再列灭灯硬件和通信离线。不含已归档、非当前、配置噪声及已转专账项。只读。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, nature: str | None = None, page: int | None = None, limit: int | None = None) -> str:
        try:
            service = self._service
            if isinstance(service, HezhouSmartLightService):
                data = await service.get_canvas_alarms(filter="all", snapshot_id=service.current_alarm_snapshot_id())
            else:
                data = await service.get_canvas_alarms(filter="all")
            return _json_dumps(dispatch_report(data, nature or "all", 1 if page is None else page,
                                               20 if limit is None else limit))
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(tool_parameters_schema())
class SmartLightOverviewTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_overview"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询智慧照明全区运行总览核心指标，包括纳管灯杆总数、单灯亮灯率、单灯在线率、"
        "终端在线率、原始未处置报警总数及最近日结用电量。派修待办请用真故障工具。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    def runtime_context_provider(self) -> RuntimeContextProvider | None:
        return self._provide_runtime_context

    async def _provide_runtime_context(self, _request: RequestContext) -> RuntimeContextBlock:
        mode_desc = (
            "演示环境（数据变更仅作用于内置模拟沙箱）"
            if self._service.source_mode == "demo"
            else (
                "真实系统（已开启受控执行开关）"
                if self._config.allow_live_control
                else "真实系统（当前仅开放查询与操作预览，真实写入已锁定）"
            )
        )
        content = wrap_runtime_context_lines(
            [
                "角色定位：你是「小羲·照明 AI 助手」，面向城市路灯与市政照明一线运维人员提供专业问答与辅助决策。",
                f"当前数据源：{mode_desc}。",
                "白天断电规则：白天非亮灯时段，常规路灯控制箱支路处于正常断开状态，下游单灯控制器离线、电压为0、功率为0属正常现象（24小时常电外接支路除外）；排查故障、在线率和亮灯率时须结合夜间亮灯窗口判断，切勿把白天正常断电误判为故障。",
                "表达规范：向用户回复时仅使用清晰易懂的中文照明业务术语，严禁暴露数据库表名、字段名、SQL语句、内部接口路径、工具名称或内部代码标识。",
                "用户问单杆为何报警、单灯巡测或调光变化时，使用 smartlight_pole_patrol，保留完整杆号。"
                "询问噪声或缺失配置用 smartlight_governance_overview。询问派修、真故障或紧急漏电用 smartlight_dispatch_faults，"
                "不要把原始未处置条数当派修数。分页结果要说明本页范围。以上查询均不执行配置或归档。",
                "工单和交接备忘使用 smartlight_work_orders。只在用户明确要求时写入本地台账，不能据此宣称现场已派人、已消警或已复亮。",
                "安全控灯红线：任何单灯开关/调光、解除临时控制、RTU支路合分闸或报警批量处置，都必须先调用 smartlight_propose_operation 生成预览与确认卡片，由运维人员在界面点击「确认执行」后才会真正执行；在用户点击确认前，严禁声称操作已生效。遇到跨区同名道路（例如多个区域的「人民路」）时，必须先向用户确认所属区域。",
            ]
        )
        return RuntimeContextBlock(source="smartlight", content=content)

    async def execute(self) -> str:
        try:
            res = await self._service.overview()
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        source=StringSchema(
            "报警来源过滤：all（全部）、rtu（控制箱/RTU）或 lamp（单灯）。",
            enum=["all", "rtu", "lamp"],
            nullable=True,
        ),
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        only_undisposed=BooleanSchema(
            description="是否仅统计未处置报警，默认 false。",
            default=False,
            nullable=True,
        ),
    )
)
class SmartLightAlarmSummaryTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_alarm_summary"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "按报警类型汇总统计RTU与单灯的报警条数和未处置条数，支持按来源、道路或未处置状态筛选。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        source: str | None = None,
        road: str | None = None,
        only_undisposed: bool | None = False,
    ) -> str:
        try:
            res = await self._service.alarm_summary(
                source=None if source in (None, "all") else source,
                road=road,
                only_undisposed=bool(only_undisposed),
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        source=StringSchema(
            "报警来源过滤：all（全部）、rtu（控制箱/RTU）或 lamp（单灯）。",
            enum=["all", "rtu", "lamp"],
            nullable=True,
        ),
        alarm_type=StringSchema("按报警类型名称或故障码过滤（如 交流接触器失效、灯源故障、单灯不在线）。", nullable=True),
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        device=StringSchema("按设备编号/RTU编号/灯杆编号过滤（可选）。", nullable=True),
        status=StringSchema("报警处置状态过滤：未处置 或 已处置。", enum=["未处置", "已处置"], nullable=True),
        limit=IntegerSchema(description="返回条数上限（1-50，默认20）。", minimum=1, maximum=50, nullable=True),
    )
)
class SmartLightAlarmListTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_alarm_list"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询RTU与单灯报警明细列表，包含报警编号、报警类型、设备编号、道路、报警时间、处置状态和报警信息。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        source: str | None = None,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int | None = 20,
    ) -> str:
        try:
            res = await self._service.alarm_list(
                source=None if source in (None, "all") else source,
                alarm_type=alarm_type,
                road=road,
                device=device,
                status=status,
                limit=20 if limit is None else limit,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        district=StringSchema("按行政区域过滤（可选，用于区分同名道路）。", nullable=True),
        days=IntegerSchema(description="统计天数（1-30，默认1）。", minimum=1, maximum=30, nullable=True),
    )
)
class SmartLightLightingRateTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_lighting_rate"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询各道路的单灯亮灯率(%)和单灯在线率(%)，可用于定位亮灯率偏低的异常道路。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        road: str | None = None,
        district: str | None = None,
        days: int | None = 1,
    ) -> str:
        try:
            res = await self._service.lighting_rate(
                road=road,
                district=district,
                days=1 if days is None else days,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        cabinet_code=StringSchema("按控制箱编号或RTU编号过滤（可选）。", nullable=True),
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        days=IntegerSchema(description="统计近N天用电量（1-30，默认7）。", minimum=1, maximum=30, nullable=True),
    )
)
class SmartLightEnergyTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_energy"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询各控制箱在指定天数内的期间用电量(kWh)及所辖道路汇总。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        cabinet_code: str | None = None,
        road: str | None = None,
        days: int | None = 7,
    ) -> str:
        try:
            res = await self._service.energy(
                cabinet_code=cabinet_code,
                road=road,
                days=7 if days is None else days,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        cabinet_code=StringSchema("控制箱编号或RTU编号（可选，不填则返回全区控制箱分日用电）。", nullable=True),
        days=IntegerSchema(description="查询近N天分日用电（1-30，默认7）。", minimum=1, maximum=30, nullable=True),
    )
)
class SmartLightDailyEnergyTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_daily_energy"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询控制箱分日用电量(kWh)明细与数据状态，可区分正常计量、缺失、抄表失败及电量骤降/偏高异常。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        cabinet_code: str | None = None,
        days: int | None = 7,
    ) -> str:
        try:
            res = await self._service.daily_energy(
                cabinet_code=cabinet_code,
                days=7 if days is None else days,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        district=StringSchema("按行政区域过滤（可选，用于区分同名道路）。", nullable=True),
        pole_code=StringSchema("按灯杆编号模糊或精确查询（可选）。", nullable=True),
        cabinet_code=StringSchema("按所属控制箱编号过滤（可选）。", nullable=True),
        lamp_effect=StringSchema("按灯具用途过滤，例如 主道灯、辅道灯。", nullable=True),
        only_abnormal=BooleanSchema(
            description="是否仅返回离线、未亮或功率异常灯具，默认 false。",
            default=False,
            nullable=True,
        ),
        limit=IntegerSchema(description="返回条数上限（1-50，默认20）。", minimum=1, maximum=50, nullable=True),
    )
)
class SmartLightQueryPolesTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_query_poles"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询灯杆及单灯实时运行状态（主道灯/辅道灯、在线状态、开关状态、调光值、末次巡测功率、末次上报时间）。"
        "白天常规回路断电时单灯离线属正常现象。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        road: str | None = None,
        district: str | None = None,
        pole_code: str | None = None,
        cabinet_code: str | None = None,
        lamp_effect: str | None = None,
        only_abnormal: bool | None = False,
        limit: int | None = 20,
    ) -> str:
        try:
            res = await self._service.query_poles(
                road=road,
                district=district,
                pole_code=pole_code,
                cabinet_code=cabinet_code,
                lamp_effect=lamp_effect,
                only_abnormal=bool(only_abnormal),
                limit=20 if limit is None else limit,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        rtu_code=StringSchema("按RTU编号过滤（可选）。", nullable=True),
        cabinet_code=StringSchema("按控制箱编号或名称过滤（可选）。", nullable=True),
        road=StringSchema("按所辖道路过滤（可选）。", nullable=True),
        only_abnormal=BooleanSchema(
            description="是否仅返回离线、支路故障或存在未处置报警的控制箱/RTU，默认 false。",
            default=False,
            nullable=True,
        ),
    )
)
class SmartLightRtuStatusTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_rtu_status"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询控制箱与RTU实时运行状态，包括在线状态、支路启用数量（含24h常电支路，不代表合闸）、A相电压、总电流和当前报警。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        road: str | None = None,
        only_abnormal: bool | None = False,
    ) -> str:
        try:
            res = await self._service.rtu_status(
                rtu_code=rtu_code,
                cabinet_code=cabinet_code,
                road=road,
                only_abnormal=bool(only_abnormal),
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        road=StringSchema("待排查的道路名称（可选，默认排查异常最突出的道路）。", nullable=True),
        district=StringSchema("所属区域（可选，用于区分同名道路）。", nullable=True),
        cabinet_code=StringSchema("待排查的控制箱编号（可选）。", nullable=True),
    )
)
class SmartLightDiagnoseDarkAreaTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_diagnose_dark_area"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "对黑灯道路或片区执行根因诊断，依次排查白天断电时段、上游控制箱/RTU通信、支路接触器故障、"
        "单灯控制器离线及光源驱动故障，输出结构化诊断结论与处置建议。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(
        self,
        road: str | None = None,
        district: str | None = None,
        cabinet_code: str | None = None,
    ) -> str:
        try:
            res = await self._service.diagnose_dark_area(
                road=road,
                district=district,
                cabinet_code=cabinet_code,
            )
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        severity=StringSchema("按严重程度过滤：高、中、低（可选）。", enum=["高", "中", "低"], nullable=True),
    )
)
class SmartLightDataHealthTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_data_health"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "运行照明资产台账、巡测上报、日电量异常、功率偏差、调光为零仍有电流及保护参数完整性健康体检。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, severity: str | None = None) -> str:
        try:
            res = await self._service.data_health(severity=severity)
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        road=StringSchema("按道路名称过滤（可选）。", nullable=True),
        view=StringSchema("全城临期用 expiring，空白道路用 gaps，按道路编排、逐杆预览用 strategy_studio。",
                          enum=["expiring", "gaps", "strategy_studio"], nullable=True),
    )
)
class SmartLightScheduleTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_schedule"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查询今日开关灯时间表、各道路节能调光方案、24小时外接电保护支路及当前执行状态，或查询全城临期方案与节能空白道路。只读查询。"
    )

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, road: str | None = None, view: str | None = None) -> str:
        try:
            if view == "strategy_studio":
                res = await self._service.schedule(road=road)
                return _json_dumps(res.to_payload())
            if view:
                if road or view not in {"expiring", "gaps"}:
                    return ToolResult.error("请选择全城临期、节能空白道路或单条道路中的一项。")
                city = await self._service.get_canvas_plans_overview()
                if view == "expiring":
                    expiring_rows = [
                        {"方案": p["name"], "状态": "即将到期", "截止日期": p["end_date"],
                         "覆盖道路": "、".join(p["roads"]),
                         "未匹配灯具的道路": "、".join(p.get("unmatched_roads") or [])}
                        for p in city["plans"] if p.get("expiring")
                    ]
                    expired_rows = [
                        {"方案": p["name"], "状态": "已过期，待续期", "截止日期": p.get("end_date") or "",
                         "覆盖道路": "、".join(p.get("roads") or []),
                         "未匹配灯具的道路": "、".join(p.get("unmatched_roads") or [])}
                        for p in (city.get("expired_plans") or [])
                    ]
                    rows = expiring_rows + expired_rows
                    if expired_rows:
                        summary = (
                            f"7 天内有 {len(expiring_rows)} 套在运行节能方案即将到期；"
                            f"另有 {len(expired_rows)} 套已过期节能方案待续期，仅供续期核查。"
                        )
                    else:
                        summary = f"7 天内有 {len(expiring_rows)} 套在运行节能方案到期，仅供续期核查。"
                else:
                    rows = [
                        {"道路": g["road"], "额定功率(kW)": g["kw"], "辅道灯数": g["aux_lamps"],
                         "月节电潜力(kWh)": g["monthly_kwh"], "已选道路但未匹配灯具": g["unmatched"]}
                        for g in city["gaps"]
                    ]
                    summary = f"共 {len(rows)} 条空白或未匹配道路。仅按在线灯具 22 点调至 70%、零点至日出 50% 估算。"
                return _json_dumps({"records": rows, "summary": summary,
                                    "source_mode": self._service.source_mode, "truncated": False})
            res = await self._service.schedule(road=road)
            return _json_dumps(res.to_payload())
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


@tool_parameters(
    tool_parameters_schema(
        required=["action"],
        action=StringSchema("list 查工单和备忘，create 建抢修单，add_note 写交接备忘", enum=["list", "create", "add_note"]),
        query=StringSchema("查单关键词，如工单号、道路、班组或设备", nullable=True),
        status=StringSchema("筛选工单状态", enum=["pending", "in_progress", "verified", "closed"], nullable=True),
        title=StringSchema("建单标题，简述故障", nullable=True),
        road=StringSchema("道路名称", nullable=True),
        cabinet_code=StringSchema("配电箱或终端号", nullable=True),
        pole_code=StringSchema("灯杆编号", nullable=True),
        event_id=StringSchema("仅填写已知的告警事件包编号", nullable=True),
        severity=StringSchema("紧急度", enum=["critical", "high", "medium", "low"], nullable=True),
        diagnosis=StringSchema("核查依据和初步判断", nullable=True),
        suggested_parts=StringSchema("建议备件", nullable=True),
        crew=StringSchema("班组名称", nullable=True),
        content=StringSchema("交接备忘正文", nullable=True),
        shift_type=StringSchema("班次", enum=["白班", "夜班", "交接提醒"], nullable=True),
        pinned=BooleanSchema(description="是否置顶备忘", nullable=True),
    )
)
class SmartLightWorkOrdersTool(_SmartLightTool):
    _plugin_discoverable = True
    _scopes = {"core"}
    name = "smartlight_work_orders"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "查抢修工单、值班备忘，或在用户明确要求时新建本地抢修单、记录交接备忘。"
        "仅写本地运维台账，不通知班组、不控灯、不消警。建议或草案只查询。"
    )

    @property
    def read_only(self) -> bool:
        return False

    async def execute(self, action: str, **kwargs: Any) -> str:
        params = {k: v for k, v in kwargs.items() if v is not None}
        try:
            if action == "list":
                for field in ("pole_code", "cabinet_code", "road"):
                    if field in params and "query" not in params:
                        params["query"] = params.pop(field)
                data = await self._service.get_canvas_work_orders(WorkQuery.model_validate(params))
                return _json_dumps({"summary": f"匹配 {len(data['orders'])} 张工单，展示前 20 张和近期 10 条备忘",
                                    "counts": data["counts"], "orders": data["orders"][:20], "notes": data["notes"][:10]})
            if action == "add_note":
                note = CreateNote.model_validate({**params, "action": "create"})
                result = await self._service.act_canvas_shift_note(note)
                return _json_dumps({"summary": "已记录本地交接备忘。", **result})
            if action != "create":
                return ToolResult.error("只支持查单、建单或记录备忘。")
            event = params.pop("event_id", None)
            kind = "alarm_cluster" if event else "pole" if params.get("pole_code") else "cabinet" if params.get("cabinet_code") else "manual"
            req = CreateOrder.model_validate({**params, "action": "create", "source_kind": kind, "source_ref": event or ""})
            result = await self._service.act_canvas_work_order(req)
            summary = "已有对应工单，未重复创建" if result["duplicate"] else "已建本地工单，待派单"
            return _json_dumps({"summary": f"{summary} {result['order']['order_id']}，未通知班组或操作设备。", **result})
        except ValidationError:
            return ToolResult.error("请核对工单标题、查询条件或备忘正文。")
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)
        except sqlite3.Error:
            return ToolResult.error("运维台账暂时不可用，请稍后查询核对。")


@tool_parameters(
    tool_parameters_schema(
        required=["kind"],
        kind=StringSchema(
            "操作类型：lamp.control（单灯开/关/调光）、lamp.cancel_override（解除临时控制恢复计划）、"
            "rtu.switch（控制箱RTU支路合分闸）、alarm.dispose（报警批量标记已处置）。",
            enum=list(OPERATION_KINDS),
        ),
        scope=StringSchema("控灯范围（仅 lamp.*）：pole（按灯杆）、cabinet（按控制箱）或 street（按道路）。", enum=["pole", "cabinet", "street"], nullable=True),
        street=StringSchema("道路名称（按道路控灯时填写）。", nullable=True),
        district=StringSchema("所属区域（同名道路如人民路时必须指定以消除歧义）。", nullable=True),
        pole_codes=ArraySchema(StringSchema("灯杆编号"), description="按灯杆控灯时的灯杆编号列表。", nullable=True),
        lamp_effect=StringSchema("指定灯具用途（如 主道灯、辅道灯；仅控制指定灯具，不影响同杆其他灯具）。", nullable=True),
        action=StringSchema("动作：lamp.control 支持 on/off/dim；rtu.switch 支持 on/off。", enum=["on", "off", "dim"], nullable=True),
        dimming=IntegerSchema(description="调光亮度百分比 0-100（lamp.control 时使用）。", minimum=0, maximum=100, nullable=True),
        switch_on_mode=StringSchema("道路亮灯模式：all（全亮）、half_odd（单号杆）、half_even（双号杆）。", enum=["all", "half_odd", "half_even"], nullable=True),
        rtu_code=StringSchema("RTU编号（rtu.switch 时填写）。", nullable=True),
        cabinet_code=StringSchema("控制箱编号（rtu.switch 时可替代 rtu_code）。", nullable=True),
        relays=ArraySchema(IntegerSchema(description="支路编号", minimum=1, maximum=16), description="指定切换的支路编号列表（留空则操作除24h外接电外的全部支路）。", nullable=True),
        exclude_ext_power=BooleanSchema(description="24小时外接电支路受强制保护，此参数不能解除保护。", default=True, nullable=True),
        alarm_ids=ArraySchema(StringSchema("报警编号"), description="待批量处置的报警编号列表（alarm.dispose 时填写）。", nullable=True),
        remark=StringSchema("报警处置备注说明（alarm.dispose 时可选）。", nullable=True),
    )
)
class SmartLightProposeOperationTool(_SmartLightTool):
    _plugin_discoverable = True
    name = "smartlight_propose_operation"  # pyright: ignore[reportAssignmentType]
    description = (  # pyright: ignore[reportAssignmentType]
        "为单灯控灯/调光、解除临时控制、RTU支路合分闸或报警批量处置生成安全预览与影响范围评估卡片。"
        "重要：本工具仅做预览，不会执行任何实际设备控制或数据写入！"
        "生成卡片后，必须提示用户在界面操作卡片中点击「确认执行」按钮，切勿声称操作已经执行。"
    )

    @property
    def read_only(self) -> bool:
        return False

    async def execute(
        self,
        kind: OperationKind,
        scope: str | None = None,
        street: str | None = None,
        district: str | None = None,
        pole_codes: list[str] | None = None,
        lamp_effect: str | None = None,
        action: str | None = None,
        dimming: int | None = None,
        switch_on_mode: str | None = None,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        relays: list[int] | None = None,
        exclude_ext_power: bool | None = True,
        alarm_ids: list[str] | None = None,
        remark: str | None = None,
    ) -> str:
        params: dict[str, Any] = {}
        for key, value in (
            ("scope", scope),
            ("street", street),
            ("district", district),
            ("pole_codes", pole_codes),
            ("lamp_effect", lamp_effect),
            ("action", action),
            ("dimming", dimming),
            ("switch_on_mode", switch_on_mode),
            ("rtu_code", rtu_code),
            ("cabinet_code", cabinet_code),
            ("relays", relays),
            ("exclude_ext_power", True if exclude_ext_power is None else exclude_ext_power),
            ("alarm_ids", alarm_ids),
            ("remark", remark),
        ):
            if value is not None:
                params[key] = value

        try:
            proposal = await self._service.propose_operation(kind, params)
            payload = {
                "records": build_preview_records(proposal),
                "operation_proposal": proposal.model_dump(mode="json"),
                "summary": proposal.summary,
                "source_mode": proposal.source_mode,
                "truncated": proposal.target_count > len(proposal.targets),
            }
            return _json_dumps(payload)
        except SmartLightError as exc:
            return ToolResult.error(exc.message, error_code=exc.code)


__all__ = [
    "SmartLightToolsConfig",
    "SmartLightOverviewTool",
    "SmartLightPolePatrolTool",
    "SmartLightGovernanceOverviewTool",
    "SmartLightDispatchFaultsTool",
    "SmartLightAlarmSummaryTool",
    "SmartLightAlarmListTool",
    "SmartLightLightingRateTool",
    "SmartLightEnergyTool",
    "SmartLightDailyEnergyTool",
    "SmartLightQueryPolesTool",
    "SmartLightRtuStatusTool",
    "SmartLightDiagnoseDarkAreaTool",
    "SmartLightDataHealthTool",
    "SmartLightScheduleTool",
    "SmartLightProposeOperationTool",
]

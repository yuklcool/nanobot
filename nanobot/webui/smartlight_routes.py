"""WebSocket RPC validation and dispatch for the 5-Tab SmartLight AI Canvas."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from nanobot.openui.snapshots import UiConflictError
from nanobot.runtime_admission import RuntimeMaintenanceError
from nanobot.smartlight.circuit_governance import CircuitAction, CircuitFilter
from nanobot.smartlight.errors import (
    SmartLightConfigError,
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
    SmartLightOutcomeUnknownError,
    SmartLightUnavailableError,
)
from nanobot.smartlight.governance_center import GovernanceAction
from nanobot.smartlight.operations import clip
from nanobot.smartlight.plan_governance import CLOCK, PlanAction
from nanobot.smartlight.snapshot_cache import SnapshotCache
from nanobot.smartlight.strategy_engine import StrategyRequest
from nanobot.smartlight.work_orders import NOTE_ACTION, ORDER_ACTION, WorkQuery

if TYPE_CHECKING:
    from nanobot.webui.gateway_services import GatewayServices

SMARTLIGHT_CANVAS_TIMEOUT_S = 25.0
_MAX_ERROR_CHARS = 240

_URL_RE = re.compile(r"https?://[^\s\"'<>，。；）)]+", re.IGNORECASE)
_HOST_PORT_RE = re.compile(
    r"\b(?:(?:\d{1,3}\.){3}\d{1,3}|localhost|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9-]+)*)"
    r":\d{2,5}(?:/[^\s\"'<>，。；）)]*)?",
    re.IGNORECASE,
)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(?:bearer|authorization|token|api[_-]?token|api[_-]?key|secret|password|jsessionid|cookie|x-login-id)"
    r"\s*(?:[:=]\s*|\s+)[^\s,;\"'<>，。；）)]+"
)


@dataclass(frozen=True)
class SmartLightRouteResponse:
    """Normalized outcome for a ``smartlight.*`` WebSocket RPC."""

    result: Any = None
    status: int | None = None
    message: str | None = None


class CanvasBriefingRequest(BaseModel):
    force_refresh: bool = False
    model_config = ConfigDict(extra="forbid", strict=True)


class CanvasMatrixRequest(CanvasBriefingRequest):
    window_mode: Literal["realtime", "last_night"] = "realtime"


class CanvasTopologyRequest(CanvasMatrixRequest):
    accept_gzip: bool = False
    model_config = ConfigDict(extra="forbid", strict=True)

    road: Annotated[str, Field(max_length=160)] | None = None
    cabinet_code: Annotated[str, Field(max_length=160)] | None = None
    pole_code: Annotated[str, Field(max_length=160)] | None = None
    search: Annotated[str, Field(max_length=160)] | None = None
    scope_mode: Literal["road", "cabinet"] | None = None


class CanvasControlSimRequest(BaseModel):
    dim_start: str | None = Field(default=None, pattern=CLOCK)
    dim_end: str | None = Field(default=None, pattern=CLOCK)
    model_config = ConfigDict(extra="forbid", strict=True)

    target_type: Literal["street", "cabinet", "pole"] | None = None
    target: Annotated[str, Field(max_length=160)] | None = None
    main_enabled: bool | None = None
    main_dimming: Annotated[int, Field(ge=0, le=100)] | None = None
    aux_enabled: bool | None = None
    aux_dimming: Annotated[int, Field(ge=0, le=100)] | None = None


class CanvasControlActRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step: Literal["prepare", "confirm", "revert"]
    operation_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    target_type: Literal["street", "cabinet", "pole"] | None = None
    target: Annotated[str, Field(max_length=160)] | None = None
    main_enabled: bool | None = None
    main_dimming: Annotated[int, Field(ge=0, le=100)] | None = None
    aux_enabled: bool | None = None
    aux_dimming: Annotated[int, Field(ge=0, le=100)] | None = None

    @model_validator(mode="after")
    def _validate_step_requirements(self) -> CanvasControlActRequest:
        if self.step == "prepare":
            if (
                self.target_type is None
                or self.target is None
                or not self.target.strip()
                or self.main_enabled is None
                or self.main_dimming is None
                or self.aux_enabled is None
                or self.aux_dimming is None
            ):
                raise ValueError("prepare requires target_type, target, main_enabled, main_dimming, aux_enabled, and aux_dimming")
        elif not (self.operation_id and self.operation_id.strip()):
            raise ValueError("confirm and revert require operation_id")
        return self


class CanvasAlarmsRequest(CanvasBriefingRequest):
    accept_gzip: bool = False
    snapshot_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    model_config = ConfigDict(extra="forbid", strict=True)

    filter: Literal["all", "cabinet", "lamp", "recovered", "plan_false"] | None = None


class DimmingCalibrationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    mode: Literal["global", "pct", "dim_floor"]
    band_key: str | None = Field(default=None, min_length=1, max_length=40)
    threshold_a: float | None = Field(default=None, gt=0, le=50)

    @model_validator(mode="after")
    def _check_threshold(self) -> DimmingCalibrationConfig:
        if self.mode == "global" and self.threshold_a is None:
            raise ValueError("请选择欠流下限。")
        return self


class NoiseRuleCalibrationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    event_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, min_length=1, max_length=500,
    )
    box_codes: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=200,
    )
    buffer_min: Literal[10, 15, 25] | None = None
    delay_min: Literal[10, 15, 20, 25] | None = None


class CanvasAlarmsCalibrateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["calibrate", "restore"]
    noise_only: bool = False
    dimming_config: DimmingCalibrationConfig | None = None
    rule_config: NoiseRuleCalibrationConfig | None = None
    rule_key: Literal["under05", "rating", "timing", "lit_stale", "overcurrent_mismatch", "empty_circuit",
                      "contactor_timing", "early_shutoff", "sunrise_daylit", "orphan_ledger",
                      "chronic_offline_ledger", "dimming", "ledger", "switch_window", "all"]

    @model_validator(mode="after")
    def _check_dimming(self) -> CanvasAlarmsCalibrateRequest:
        if self.dimming_config is not None and (self.action != "calibrate" or self.rule_key not in {"under05", "dimming"}):
            raise ValueError("只有处理单灯调光欠流时才能设置方案。")
        cfg = self.rule_config
        if cfg is not None:
            if self.dimming_config is not None or not cfg.model_dump(exclude_none=True):
                raise ValueError("请单独选择有效的治理设置。")
            window = self.rule_key in {"switch_window", "contactor_timing", "timing"}
            if cfg.buffer_min is not None and not window:
                raise ValueError("仅开关灯时序支持设置缓冲。")
            if cfg.delay_min is not None and self.rule_key != "sunrise_daylit":
                raise ValueError("仅清晨异常亮灯支持设置延时。")
            if cfg.box_codes is not None and not window and self.rule_key != "early_shutoff":
                raise ValueError("此项不支持按箱处理。")
            if cfg.event_ids is not None and self.rule_key not in {
                "ledger", "empty_circuit", "overcurrent_mismatch", "lit_stale", "orphan_ledger",
            }:
                raise ValueError("此项不支持逐条处理。")
        return self


class CanvasAlarmsDisposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_ids: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=128)]],
        Field(max_length=500),
    ] | None = None
    recovered_only: bool | None = None
    local_pole: Annotated[str, Field(min_length=1, max_length=128)] | None = None

    @model_validator(mode="after")
    def _validate_selection(self) -> CanvasAlarmsDisposeRequest:
        has_ids = bool(self.event_ids)
        if self.local_pole is not None and (not self.local_pole.strip() or self.recovered_only or not has_ids):
            raise ValueError("invalid pole archive")
        if not has_ids and self.recovered_only is not True:
            raise ValueError("event_ids or recovered_only=true is required")
        return self


class CanvasPolePatrolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    pole_code: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
    hours: Literal[24, 48] = 24


class CanvasPoleLastLitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    pole_code: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
    lookback_days: Literal[30, 90] = 30


class CanvasSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    query: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00]+$")]
    limit: Annotated[int, Field(ge=1, le=20)] = 8


class CanvasTrendsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    cabinet_code: Annotated[str, Field(min_length=1, max_length=80, pattern=r"^\S+$")] | None = None


class CanvasAuditRequest(CanvasBriefingRequest):
    model_config = ConfigDict(extra="forbid", strict=True)

    chart_mode: Literal["rate", "energy"] | None = None
    health_node: Annotated[str, Field(max_length=120)] | None = None


class CanvasCoordPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)
    road: str | None = Field(default=None, min_length=1, max_length=160)


class CanvasCoordAct(CanvasCoordPreview):
    action: Literal["apply_suggested", "set_point", "restore"]
    scope: Literal["pole", "road", "all"] = "pole"
    pole_code: str | None = Field(default=None, min_length=1, max_length=160)
    lng: float | None = Field(default=None, ge=110.5, le=112.5)
    lat: float | None = Field(default=None, ge=23.5, le=25.5)


class CanvasExportXlsxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    snapshot_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit", "shift_handover", "config_governance", "noise_fix_sheet"]
    node: Annotated[str, Field(max_length=120)] | None = None


def sanitize_smartlight_error(
    raw_message: str | None,
    *,
    fallback: str = "照明工作台请求处理失败，请稍后重试。",
) -> str:
    """Scrub internal URLs, host:port endpoints, IP addresses, and tokens/headers."""
    if not raw_message or not raw_message.strip():
        return fallback
    if re.search(r"\bsl\.[a-z_]\w*|[:：]\d{4,5}\b", raw_message, re.IGNORECASE | re.ASCII):
        return fallback
    cleaned = _SECRET_KV_RE.sub("[已脱敏]", raw_message)
    cleaned = _URL_RE.sub("[内部接口]", cleaned)
    cleaned = _HOST_PORT_RE.sub("[内部节点]", cleaned)
    cleaned = _IP_RE.sub("[内部地址]", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return fallback
    return clip(cleaned, _MAX_ERROR_CHARS)


def _to_jsonable(value: Any) -> Any:
    """Convert nested Pydantic models and dataclasses into plain JSON-serializable structures."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {k: _to_jsonable(v) for k, v in dataclasses.asdict(value).items()}
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in cast(dict[Any, Any], value).items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in cast(list[Any] | tuple[Any, ...], value)]
    return value


def _status_for_smartlight_error(exc: SmartLightError) -> int:
    if isinstance(exc, (SmartLightConfigError, SmartLightUnavailableError)):
        return 503
    if isinstance(exc, (SmartLightConflictError, SmartLightOutcomeUnknownError)):
        return 409
    if isinstance(exc, SmartLightNotFoundError):
        return 404
    code = (exc.code or "").upper()
    if any(token in code for token in ("UNAVAILABLE", "CONFIG", "TIMEOUT")):
        return 503
    if any(token in code for token in ("CONFLICT", "UNKNOWN", "STALE")):
        return 409
    if "NOT_FOUND" in code:
        return 404
    if any(token in code for token in ("INVALID", "BAD_REQUEST", "PARAM")):
        return 400
    msg = exc.message or ""
    if any(word in msg for word in ("过期", "冲突", "已执行", "已应用", "已取消", "未处于待确认", "状态已变", "不能重复")):
        return 409
    if any(word in msg for word in ("不存在", "未找到", "找不到")):
        return 404
    return 400


async def _invoke_service_method(
    method: Callable[..., Awaitable[Any]],
    kwargs: dict[str, Any],
    *,
    aliases: dict[str, tuple[str, ...]] | None = None,
) -> Any:
    """Bind validated kwargs to ``method`` respecting optional parameter names."""
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):
        return await method(**kwargs)

    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    bound: dict[str, Any] = {}
    alias_map = aliases or {}

    for key, value in kwargs.items():
        if key in params or accepts_var_kw:
            bound[key] = value
            continue
        for candidate in alias_map.get(key, ()):
            if candidate in params:
                bound[candidate] = value
                break

    return await method(**bound)


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


_SNAPSHOTS: dict[str, type[CanvasBriefingRequest]] = {
    "briefing": CanvasBriefingRequest, "topology": CanvasTopologyRequest, "alarms": CanvasAlarmsRequest,
    "audit": CanvasAuditRequest, "governance_overview": CanvasBriefingRequest,
    "plans_overview": CanvasBriefingRequest, "cabinet_matrix": CanvasMatrixRequest,
}


async def _snapshot_read(service: Any, name: str, request: CanvasBriefingRequest) -> Any:
    method = getattr(service, "get_canvas_" + name, None)
    if not callable(method):
        raise SmartLightUnavailableError("当前未开通这项照明工作台功能。")
    params = request.model_dump(exclude_none=True, exclude_defaults=True, exclude={"force_refresh", "accept_gzip"})
    for field in ("road", "cabinet_code", "pole_code", "search", "health_node"):
        if field in params:
            value = _strip_or_none(params.pop(field))
            if value:
                params[field] = value
    cache = getattr(service, "snapshots", None)
    if params.get("window_mode") and "window_mode" not in inspect.signature(method).parameters:
        raise SmartLightUnavailableError("当前数据源不支持历史满亮复盘。")

    async def load() -> Any:
        if request.force_refresh and isinstance(cache, SnapshotCache):
            service.refresh_sources(name)
        return await _invoke_service_method(
            cast("Callable[..., Awaitable[Any]]", method), params,
            aliases={"filter": ("filter_kind", "alarm_filter", "kind")},
        )

    if isinstance(cache, SnapshotCache):
        compress = isinstance(request, CanvasTopologyRequest | CanvasAlarmsRequest) and request.accept_gzip
        return await cache.read(name, params, load, force=request.force_refresh, accept_gzip=compress)
    return await load()


async def _dispatch_validated(service: Any, action: str, payload: dict[str, Any]) -> Any:
    name = action.removeprefix("smartlight.canvas.")
    if name in _SNAPSHOTS:
        return await _snapshot_read(service, name, _SNAPSHOTS[name].model_validate(payload))
    if action == "smartlight.canvas.circuits_preview":
        return await service.get_canvas_circuits_preview(**CircuitFilter.model_validate(payload).model_dump())
    if action == "smartlight.canvas.circuits_act":
        return await service.act_canvas_circuits(CircuitAction.model_validate(payload))
    if action == "smartlight.canvas.coords_preview":
        return await service.get_canvas_coords_preview(**CanvasCoordPreview.model_validate(payload).model_dump())
    if action == "smartlight.canvas.coords_act":
        return await service.act_canvas_coords(**CanvasCoordAct.model_validate(payload).model_dump())
    if action == "smartlight.canvas.control_sim":
        req = CanvasControlSimRequest.model_validate(payload)
        method = getattr(service, "get_canvas_control_sim", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通控灯策略沙盘功能。")
        kwargs: dict[str, Any] = {}
        if req.target_type is not None:
            kwargs["target_type"] = req.target_type
        if (target := _strip_or_none(req.target)) is not None:
            kwargs["target"] = target
        if req.dim_start:
            kwargs["dim_start"] = req.dim_start
        if req.dim_end:
            kwargs["dim_end"] = req.dim_end
        if req.main_enabled is not None:
            kwargs["main_enabled"] = req.main_enabled
        if req.main_dimming is not None:
            kwargs["main_dimming"] = req.main_dimming
        if req.aux_enabled is not None:
            kwargs["aux_enabled"] = req.aux_enabled
        if req.aux_dimming is not None:
            kwargs["aux_dimming"] = req.aux_dimming
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), kwargs)

    if action == "smartlight.canvas.control_act":
        req = CanvasControlActRequest.model_validate(payload)
        method = getattr(service, "act_canvas_control", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通受控操作执行功能。")
        kwargs = {
            "step": req.step,
            "operation_id": _strip_or_none(req.operation_id),
            "target_type": req.target_type or "street",
            "target": (req.target or "").strip(),
            "main_enabled": True if req.main_enabled is None else req.main_enabled,
            "main_dimming": 100 if req.main_dimming is None else req.main_dimming,
            "aux_enabled": True if req.aux_enabled is None else req.aux_enabled,
            "aux_dimming": 100 if req.aux_dimming is None else req.aux_dimming,
        }
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), kwargs)

    if action == "smartlight.canvas.alarms_calibrate":
        calibration = CanvasAlarmsCalibrateRequest.model_validate(payload)
        method = getattr(service, "calibrate_canvas_alarms", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通告警校准。")
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), calibration.model_dump(exclude_unset=True))

    if action == "smartlight.canvas.alarms_dispose":
        req = CanvasAlarmsDisposeRequest.model_validate(payload)
        method = getattr(service, "dispose_canvas_alarms", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通告警处置功能。")
        kwargs = {}
        if req.local_pole is not None:
            if "local_pole" not in inspect.signature(method).parameters:
                raise SmartLightUnavailableError("当前数据源不支持本地核验归档。")
            kwargs["local_pole"] = req.local_pole
        if req.event_ids is not None:
            kwargs["event_ids"] = [item.strip() for item in req.event_ids if item.strip()]
        if req.recovered_only is not None:
            kwargs["recovered_only"] = req.recovered_only
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), kwargs)

    if action == "smartlight.canvas.global_search":
        req = CanvasSearchRequest.model_validate(payload)
        method = getattr(service, "get_canvas_global_search", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通全域搜索。")
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), req.model_dump())

    if action == "smartlight.canvas.work_orders":
        return await service.get_canvas_work_orders(WorkQuery.model_validate(payload))
    if action == "smartlight.canvas.work_order_act":
        return await service.act_canvas_work_order(ORDER_ACTION.validate_python(payload))
    if action == "smartlight.canvas.shift_note_act":
        return await service.act_canvas_shift_note(NOTE_ACTION.validate_python(payload))

    if action == "smartlight.canvas.governance_act":
        return await service.act_canvas_governance(GovernanceAction.model_validate(payload))
    if action == "smartlight.canvas.strategy":
        method = getattr(service, "canvas_strategy", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前数据源未提供策略编排。")
        return await cast("Callable[[StrategyRequest], Awaitable[Any]]", method)(StrategyRequest.model_validate(payload))
    if action == "smartlight.canvas.plans_act":
        return await service.act_canvas_plans(PlanAction.model_validate(payload))
    if action == "smartlight.canvas.pole_patrol":
        patrol = CanvasPolePatrolRequest.model_validate(payload)
        method = getattr(service, "get_canvas_pole_patrol", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通单灯巡测核验。")
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), patrol.model_dump())

    if action == "smartlight.canvas.pole_last_lit":
        req = CanvasPoleLastLitRequest.model_validate(payload)
        method = getattr(service, "get_canvas_pole_last_lit", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通历史巡测末次亮灯查询。")
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), req.model_dump())

    if action == "smartlight.canvas.trends":
        req = CanvasTrendsRequest.model_validate(payload)
        method = getattr(service, "get_canvas_trends", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通多日趋势。")
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), {"cabinet_code": req.cabinet_code})

    if action == "smartlight.canvas.export_xlsx":
        req = CanvasExportXlsxRequest.model_validate(payload)
        method = getattr(service, "export_canvas_xlsx", None)
        if not callable(method):
            raise SmartLightUnavailableError("当前未开通台账导出功能。")
        kwargs = {"kind": req.kind}
        if req.snapshot_id and req.kind in {"repair_sheet", "noise_fix_sheet"}:
            kwargs["snapshot_id"] = req.snapshot_id
        if (node := _strip_or_none(req.node)) is not None:
            kwargs["node"] = node
        return await _invoke_service_method(cast("Callable[..., Awaitable[Any]]", method), kwargs)

    return None


CANVAS_ACTIONS: frozenset[str] = frozenset(
    {
        "smartlight.canvas.coords_preview",
        "smartlight.canvas.circuits_preview",
        "smartlight.canvas.circuits_act",
        "smartlight.canvas.coords_act",
        "smartlight.canvas.briefing",
        "smartlight.canvas.topology",
        "smartlight.canvas.control_sim",
        "smartlight.canvas.control_act",
        "smartlight.canvas.alarms",
        "smartlight.canvas.alarms_dispose",
        "smartlight.canvas.alarms_calibrate",
        "smartlight.canvas.global_search",
        "smartlight.canvas.work_orders",
        "smartlight.canvas.work_order_act",
        "smartlight.canvas.shift_note_act",
        "smartlight.canvas.plans_overview",
        "smartlight.canvas.governance_overview",
        "smartlight.canvas.governance_act",
        "smartlight.canvas.plans_act",
        "smartlight.canvas.strategy",
        "smartlight.canvas.cabinet_matrix",
        "smartlight.canvas.trends",
        "smartlight.canvas.pole_patrol",
        "smartlight.canvas.pole_last_lit",
        "smartlight.canvas.audit",
        "smartlight.canvas.export_xlsx",
    }
)


async def dispatch_smartlight_request(
    gateway: GatewayServices,
    *,
    action: Any,
    payload: Any,
    timeout_s: float = SMARTLIGHT_CANVAS_TIMEOUT_S,
) -> SmartLightRouteResponse:
    """Validate and execute one ``smartlight.*`` WebSocket RPC."""
    if not isinstance(action, str) or action not in CANVAS_ACTIONS:
        return SmartLightRouteResponse(status=404, message="未知的照明工作台请求动作。")
    if payload is None:
        payload_dict: dict[str, Any] = {}
    elif isinstance(payload, dict):
        payload_dict = cast(dict[str, Any], payload)
    else:
        return SmartLightRouteResponse(status=400, message="请求内容不完整，请检查后重试。")

    service = gateway.smartlight
    if service is None:
        return SmartLightRouteResponse(status=404, message="智慧照明服务未启用。")

    try:
        with gateway.http.bus.admission.activity():
            async with asyncio.timeout(timeout_s):
                raw_result = await _dispatch_validated(service, action, payload_dict)
        # Cached reads already passed through a JSON round trip, including nested models.
        if action.removeprefix("smartlight.canvas.") in _SNAPSHOTS and isinstance(getattr(service, "snapshots", None), SnapshotCache):
            return SmartLightRouteResponse(result=raw_result)
        return SmartLightRouteResponse(result=_to_jsonable(raw_result))
    except ValidationError:
        return SmartLightRouteResponse(status=400, message="请求参数校验未通过，请检查输入项。")
    except RuntimeMaintenanceError:
        return SmartLightRouteResponse(status=503, message="系统正在维护更新，请稍后重试。")
    except TimeoutError:
        logger.warning("SmartLight canvas RPC timed out action={}", action)
        return SmartLightRouteResponse(status=503, message="照明业务查询超时，请稍后重试。")
    except UiConflictError as exc:
        return SmartLightRouteResponse(
            status=409,
            message=sanitize_smartlight_error(str(exc), fallback="当前操作状态冲突，请刷新后重试。"),
        )
    except SmartLightError as exc:
        status = _status_for_smartlight_error(exc)
        fallback = (
            "照明业务系统暂时无法访问，请稍后重试。"
            if status == 503
            else "当前操作状态冲突，请刷新后重试。"
            if status == 409
            else "未找到对应的照明设备或方案。"
            if status == 404
            else "请求参数无效，请检查后重试。"
        )
        if status >= 500 and (_URL_RE.search(exc.message) or _HOST_PORT_RE.search(exc.message) or _SECRET_KV_RE.search(exc.message)):
            return SmartLightRouteResponse(status=status, message=fallback)
        return SmartLightRouteResponse(
            status=status,
            message=sanitize_smartlight_error(exc.message, fallback=fallback),
        )
    except KeyError:
        return SmartLightRouteResponse(status=404, message="未找到对应的照明记录或方案。")
    except ValueError as exc:
        return SmartLightRouteResponse(
            status=400,
            message=sanitize_smartlight_error(str(exc), fallback="请求参数无效，请检查后重试。"),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "SmartLight canvas RPC failed action={} error_type={}",
            action,
            type(exc).__name__,
        )
        return SmartLightRouteResponse(
            status=503,
            message="照明业务系统暂时无法访问，请稍后重试。",
        )

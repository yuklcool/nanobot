"""Live SmartWeb REST client and LiveSmartLightService implementation."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, cast

import httpx
from pydantic import JsonValue

from nanobot.agent.tools.smartlight_config import SmartLightToolsConfig
from nanobot.smartlight.alarm_evidence import raw_alarm_breakdown
from nanobot.smartlight.coord_governance import overlay, preview
from nanobot.smartlight.diagnosis_client import health_summary
from nanobot.smartlight.directory import search_results
from nanobot.smartlight.electrical import arm_readings, cabinet_wiring, reading
from nanobot.smartlight.errors import (
    SmartLightConfigError,
    SmartLightConflictError,
    SmartLightError,
    SmartLightNotFoundError,
    SmartLightOutcomeUnknownError,
    SmartLightUnavailableError,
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
    lamp_command,
    lamp_revision,
    selected_arms,
)
from nanobot.smartlight.ops_ledger import SmartLightOpsLedger
from nanobot.smartlight.pole_patrol import assemble_patrol, cluster_alarms
from nanobot.smartlight.shift_handover import export_shift_handover
from nanobot.smartlight.work_orders import LocalMaintenance
from nanobot.smartlight.xlsx_export import encode_xlsx_export_payload

_SUNRISE_HM = (6, 30)
_SUNSET_HM = (18, 15)


def _is_daytime(now: datetime) -> bool:
    hm = (now.hour, now.minute)
    return _SUNRISE_HM <= hm < _SUNSET_HM


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "在线", "开", "亮"}
    return False


def _pick(mapping: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _post_lamps(post: dict[str, Any]) -> list[dict[str, Any]]:
    raw = _pick(post, "AloneLamps", "aloneLamps", default=[])
    if not isinstance(raw, list) or not raw:
        return [post]
    return [cast(dict[str, Any], a) for a in cast(list[Any], raw) if isinstance(a, dict)]


def _unwrap_payload(raw: Any) -> Any:
    """Normalize SmartWeb's mixed RestResponse / Result / JsonResult / PageInfo envelopes."""
    if not isinstance(raw, dict):
        return raw
    mapping = cast(dict[str, Any], raw)
    # RestResponse / Result / JsonResult envelope
    if "data" in mapping and any(
        k in mapping for k in ("code", "isSuccess", "isSuccessed", "success", "msg", "message")
    ):
        code: Any = mapping.get("code")
        if code is not None and str(code) not in {"200", "0", "OK", "ok"}:
            raise SmartLightUnavailableError("照明业务系统未能完成请求，请稍后重试。")
        if (
            mapping.get("isSuccess") is False
            or mapping.get("isSuccessed") is False
            or mapping.get("success") is False
        ):
            raise SmartLightUnavailableError("照明业务系统未能完成请求，请稍后重试。")
        return mapping["data"]
    return mapping


def _flatten_entity_wrappers(item: dict[str, Any]) -> dict[str, Any]:
    """Unwrap SmartWeb nested MyBatis DTO keys such as ``RtuHisHitchAlarm``."""
    for wrap_key in ("RtuHisHitchAlarm", "rtuHisHitchAlarm"):
        nested = item.get(wrap_key)
        if isinstance(nested, dict):
            nested_dict = cast(dict[str, Any], nested)
            outer = {k: v for k, v in item.items() if k != wrap_key}
            return {**nested_dict, **outer}
    return item


def _extract_list_and_total(raw: Any) -> tuple[list[dict[str, Any]], int]:
    payload = _unwrap_payload(raw)
    if isinstance(payload, list):
        raw_list = cast(list[Any], payload)
        items: list[dict[str, Any]] = [
            _flatten_entity_wrappers(cast(dict[str, Any], x))
            for x in raw_list
            if isinstance(x, dict)
        ]
        return items, len(items)
    if isinstance(payload, dict):
        mapping = cast(dict[str, Any], payload)
        for list_key in (
            "list",
            "rows",
            "records",
            "items",
            "rtuAlarmList",
            "RtuHisHitchAlarm",
            "rtuHisHitchAlarm",
            "data",
        ):
            val = mapping.get(list_key)
            if isinstance(val, list):
                raw_val = cast(list[Any], val)
                items = [
                    _flatten_entity_wrappers(cast(dict[str, Any], x))
                    for x in raw_val
                    if isinstance(x, dict)
                ]
                total = _to_int(_pick(mapping, "total", "totalCount", "totalNum", default=len(items)), len(items))
                return items, max(total, len(items))
    return [], 0


class SmartWebClient:
    """Bounded async HTTP client bound strictly to the admin-configured SmartWeb api_base."""

    def __init__(
        self,
        config: SmartLightToolsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        err = config.live_config_error()
        if err is not None:
            raise SmartLightConfigError("照明服务配置不完整，请联系管理员。")
        self._config = config
        self._api_base = config.api_base.rstrip("/")
        self._transport = transport

    def _build_client(self) -> httpx.AsyncClient:
        # Never inherit environment HTTP_PROXY/HTTPS_PROXY; never log custom auth headers.
        return httpx.AsyncClient(
            base_url=self._api_base,
            headers=dict(self._config.headers),
            timeout=httpx.Timeout(self._config.timeout_seconds),
            trust_env=False,
            transport=self._transport,
        )

    def _tenant_fields(self) -> dict[str, str]:
        fields: dict[str, str] = {}
        if self._config.organ_id:
            fields["organId"] = self._config.organ_id
        if self._config.organrole_id:
            fields["organroleId"] = self._config.organrole_id
        return fields

    async def post_form(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        *,
        paged: bool = False,
        page_num: int = 1,
        page_size: int = MAX_RECORDS,
        include_tenant: bool = True,
        is_write: bool = False,
    ) -> Any:
        """Send a form-urlencoded POST request to SmartWeb. Never retries writes."""
        form: dict[str, str] = {}
        if include_tenant:
            form.update(self._tenant_fields())
        if paged:
            bounded_num = max(1, page_num)
            bounded_size = max(1, min(page_size, MAX_RECORDS))
            form["pageNum"] = str(bounded_num)
            form["pageSize"] = str(bounded_size)
        if data:
            for k, v in data.items():
                if v is None:
                    continue
                if isinstance(v, (dict, list)):
                    form[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                else:
                    form[k] = str(v)

        endpoint = path if path.startswith("/") else f"/{path}"
        try:
            async with self._build_client() as client:
                response = await client.post(
                    endpoint,
                    data=form,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
        except httpx.TimeoutException as exc:
            if is_write:
                raise SmartLightOutcomeUnknownError() from exc
            raise SmartLightUnavailableError("照明业务系统响应超时，请稍后重试。") from exc
        except httpx.HTTPError as exc:
            if is_write:
                raise SmartLightOutcomeUnknownError() from exc
            raise SmartLightUnavailableError("无法连接到照明业务系统，请检查网络或服务状态。") from exc

        if response.status_code >= 500:
            if is_write:
                raise SmartLightOutcomeUnknownError()
            raise SmartLightUnavailableError("照明业务系统服务异常，请稍后重试。")
        if response.status_code >= 400:
            raise SmartLightUnavailableError("照明业务系统拒绝了请求，请稍后重试。")

        text = response.text.strip()
        if not text:
            return None
        try:
            return response.json()
        except ValueError:
            return text


    async def dispose_alarms(
        self, rtu_ids: list[str], lamp_ids: list[str], *, remark: str, now: str, ledger: SmartLightOpsLedger,
    ) -> int:
        """Only persist complete batches. A partial count cannot identify which IDs succeeded."""
        confirmed = 0
        for source, ids in (("rtu", rtu_ids), ("lamp", lamp_ids)):
            for start in range(0, len(ids), 100):
                batch = ids[start:start + 100]
                joined = ",".join(batch)
                if source == "rtu":
                    result = await self.post_form(
                        "/rHisHitchAlarm/setRtuConductStatusDisposed", {"json": joined}, is_write=True,
                    )
                else:
                    result = await self.post_form(
                        "/lHitchAlarmReport/handlingAlarm",
                        {"ids": joined, "json": {"remark": remark, "conductDate": now}}, is_write=True,
                    )
                if str(result).strip() != str(len(batch)):
                    raise SmartLightOutcomeUnknownError(
                        f"已确认 {confirmed} 条，后续批次未收到完整回执，请刷新告警并核对。"
                    )
                ledger.mark_alarms_disposed(
                    [(aid, 1) for aid in batch], remark=remark, rehearsal=False, disposed_at=now,
                )
                confirmed += len(batch)
        return confirmed


class LiveSmartLightService(LocalMaintenance, GovernanceCenter):
    """Live SmartWeb-backed SmartLightService implementing exact contract schemas."""

    source_mode: SourceMode = "live"

    def __init__(
        self,
        config: SmartLightToolsConfig,
        *,
        data_dir: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._client = SmartWebClient(config, transport=transport)
        self._clock: Callable[[], datetime] = clock or (
            lambda: datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
        )
        self._ledger = SmartLightOpsLedger(data_dir)

    def _now(self) -> datetime:
        return self._clock()

    # ------------------------------------------------------------------
    # Read APIs (11 tools)
    # ------------------------------------------------------------------

    async def _overview_counts(self) -> dict[str, int]:
        rtu_raw = _unwrap_payload(
            await self._client.post_form("/rRtu/getRtuStateCountDataByConditionNew", {"json": {}})
        )
        lamp_raw = _unwrap_payload(
            await self._client.post_form("/lCoplog/getTotalCount", {"json": {}})
        )
        alarm_raw = _unwrap_payload(
            await self._client.post_form("/rHitchAlarm/countHitchAlarm")
        )
        rtu_d: dict[str, Any] = cast(dict[str, Any], rtu_raw) if isinstance(rtu_raw, dict) else {}
        lamp_d: dict[str, Any] = cast(dict[str, Any], lamp_raw) if isinstance(lamp_raw, dict) else {}
        alarm_d: dict[str, Any] = cast(dict[str, Any], alarm_raw) if isinstance(alarm_raw, dict) else {}

        pole_count = _to_int(_pick(lamp_d, "lampPostCount", "poleCount", default=0))
        lamp_count = _to_int(_pick(lamp_d, "lampCount", default=0))
        open_lamps = _to_int(_pick(lamp_d, "openLampCount", default=0))
        online_posts = _to_int(_pick(lamp_d, "onlinePostCount", default=0))
        rtu_all = _to_int(_pick(rtu_d, "rAllCount", default=0))
        rtu_online = _to_int(_pick(rtu_d, "rOnlineCount", default=0))
        undisposed = _to_int(
            _pick(alarm_d, "unremovedCount", "totalUnremovedCount"),
            _to_int(alarm_d.get("rtuUnremovedCount")) + _to_int(alarm_d.get("lampUnremovedCount")),
        )

        return {
            "poles": pole_count, "lamps": lamp_count, "open_lamps": open_lamps, "online_posts": online_posts,
            "rtus_total": rtu_all, "rtus_online": rtu_online, "raw_alarms": undisposed,
        }

    async def overview(self) -> SmartLightReadResult:
        counts = await self._overview_counts()
        pole_count, lamp_count = counts["poles"], counts["lamps"]
        open_lamps, online_posts = counts["open_lamps"], counts["online_posts"]
        rtu_all, rtu_online = counts["rtus_total"], counts["rtus_online"]
        undisposed = counts["raw_alarms"]
        lighting_rate = round(open_lamps * 100.0 / lamp_count, 2) if lamp_count else 0.0
        online_rate = round(online_posts * 100.0 / pole_count, 2) if pole_count else 0.0
        rtu_online_rate = round(rtu_online * 100.0 / rtu_all, 2) if rtu_all else 0.0

        raw_rows = [
            {"指标": "纳管灯杆总数", "数值": pole_count, "单位": "杆", "说明": f"纳管单灯{lamp_count}盏"},
            {"指标": "单灯亮灯率", "数值": lighting_rate, "单位": "%", "说明": f"当前亮灯{open_lamps}/{lamp_count}盏"},
            {"指标": "单灯在线率", "数值": online_rate, "单位": "%", "说明": f"在线灯杆{online_posts}/{pole_count}杆"},
            {"指标": "RTU在线率", "数值": rtu_online_rate, "单位": "%", "说明": f"在线{rtu_online}/{rtu_all}台"},
            {"指标": "未处置报警总数", "数值": undisposed, "单位": "条", "说明": "RTU与单灯未消除/未处置报警合计"},
        ]
        records = [make_record("smartlight_overview", r) for r in raw_rows]
        summary = (
            f"真实系统实时概览：灯杆{pole_count}杆、RTU在线率{rtu_online_rate}%、"
            f"单灯亮灯率{lighting_rate}%、单灯在线率{online_rate}%、未处置报警{undisposed}条。"
        )
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def _fetch_rtu_alarms(
        self,
        *,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int = MAX_RECORDS,
    ) -> tuple[list[dict[str, Any]], bool]:
        filt: dict[str, Any] = {}
        if status == "未处置":
            filt["conductStatue"] = 0
        elif status == "已处置":
            filt["conductStatue"] = 3
        if device:
            filt["_like_params"] = device
        elif road:
            filt["_like_params"] = road
        raw = await self._client.post_form(
            "/rHisHitchAlarm/getDataByRtuAlarm",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=min(limit, MAX_RECORDS),
        )
        items, total = _extract_list_and_total(raw)
        rows: list[dict[str, Any]] = []
        for it in items:
            atype = str(_pick(it, "hitchName", "hitchDicId", default="RTU报警"))
            if alarm_type and alarm_type not in atype and alarm_type != str(it.get("hitchDicId") or ""):
                continue
            rname = str(_pick(it, "streetName", "workAreaName", "rtuName", default=""))
            if road and road not in rname and road not in str(it.get("rtuName") or ""):
                continue
            cond = _to_int(it.get("conductStatue"), 0)
            st = "已处置" if cond in (2, 3) else "未处置"
            if status in {"未处置", "已处置"} and st != status:
                continue
            rows.append(
                {
                    "id": str(_pick(it, "hitchAlarmId", "id", default="")),
                    "source": "rtu",
                    "type": atype,
                    "device": str(_pick(it, "rtuCode", "rtuName", default="")),
                    "road": rname,
                    "time": str(_pick(it, "occurDate", "addDate", "lastDate", default="")),
                    "status": st,
                    "info": str(_pick(it, "hitchIntro", "remark", default=atype)),
                }
            )
        return rows, total > len(items)

    async def _fetch_lamp_alarms(
        self,
        *,
        alarm_type: str | None = None,
        road: str | None = None,
        device: str | None = None,
        status: str | None = None,
        limit: int = MAX_RECORDS,
    ) -> tuple[list[dict[str, Any]], bool]:
        filt: dict[str, Any] = {}
        if status == "未处置":
            filt["isConduct"] = 0
        elif status == "已处置":
            filt["isConduct"] = 2
        if device:
            filt["_like_lampPostCode"] = device
        raw = await self._client.post_form(
            "/lHitchAlarmReport/getDataByCondition",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=min(limit, MAX_RECORDS),
        )
        items, total = _extract_list_and_total(raw)
        rows: list[dict[str, Any]] = []
        for it in items:
            atype = str(_pick(it, "hitchName", "hitchDicId", default="单灯报警"))
            if alarm_type and alarm_type not in atype and alarm_type != str(it.get("hitchDicId") or ""):
                continue
            rname = str(_pick(it, "streetName", default=""))
            if road and road not in rname:
                continue
            cond = _to_int(it.get("isConduct"), 0)
            st = "已处置" if cond >= 2 else "未处置"
            if status in {"未处置", "已处置"} and st != status:
                continue
            rows.append(
                {
                    "id": str(_pick(it, "lampHitchAlarmId", "id", default="")),
                    "source": "lamp",
                    "type": atype,
                    "device": str(_pick(it, "lampPostCode", "aloneLampControlCode", default="")),
                    "road": rname,
                    "time": str(_pick(it, "occurDate", "reportDate", default="")),
                    "status": st,
                    "info": str(_pick(it, "hitchIntro", "remark", default=atype)),
                }
            )
        return rows, total > len(items)

    async def alarm_summary(
        self,
        *,
        source: str | None = None,
        road: str | None = None,
        only_undisposed: bool = False,
    ) -> SmartLightReadResult:
        src = (source or "").strip().lower()
        status = "未处置" if only_undisposed else None
        combined: list[dict[str, Any]] = []
        truncated = False
        if src not in {"lamp", "单灯"}:
            r_rows, r_trunc = await self._fetch_rtu_alarms(road=road, status=status)
            combined.extend(r_rows)
            truncated = truncated or r_trunc
        if src not in {"rtu", "控制箱"}:
            l_rows, l_trunc = await self._fetch_lamp_alarms(road=road, status=status)
            combined.extend(l_rows)
            truncated = truncated or l_trunc

        grouped: dict[str, list[int]] = {}
        for row in combined:
            bucket = grouped.setdefault(row["type"], [0, 0])
            bucket[0] += 1
            if row["status"] == "未处置":
                bucket[1] += 1
        ordered = sorted(grouped.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
        records = [
            make_record("smartlight_alarm_summary", {"报警类型": k, "报警条数": v[0], "未处置条数": v[1]})
            for k, v in ordered[:MAX_RECORDS]
        ]
        summary = f"统计到{len(grouped)}类报警，共{len(combined)}条，未处置{sum(v[1] for v in grouped.values())}条。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated or len(ordered) > MAX_RECORDS)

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
        cap = max(1, min(limit, MAX_RECORDS))
        src = (source or "").strip().lower()
        combined: list[dict[str, Any]] = []
        truncated = False
        if src not in {"lamp", "单灯"}:
            r_rows, r_trunc = await self._fetch_rtu_alarms(alarm_type=alarm_type, road=road, device=device, status=status, limit=cap)
            combined.extend(r_rows)
            truncated = truncated or r_trunc
        if src not in {"rtu", "控制箱"}:
            l_rows, l_trunc = await self._fetch_lamp_alarms(alarm_type=alarm_type, road=road, device=device, status=status, limit=cap)
            combined.extend(l_rows)
            truncated = truncated or l_trunc

        truncated = truncated or len(combined) > cap
        records = [
            make_record(
                "smartlight_alarm_list",
                {
                    "报警编号": r["id"],
                    "报警类型": r["type"],
                    "设备编号": r["device"],
                    "道路": r["road"],
                    "报警时间": r["time"],
                    "报警状态": r["status"],
                    "报警信息": r["info"],
                },
            )
            for r in combined[:cap]
        ]
        summary = f"查询到{len(combined)}条报警，展示前{len(records)}条。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=truncated)

    async def lighting_rate(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        days: int = 1,
    ) -> SmartLightReadResult:
        end_d = (self._now().date() - timedelta(days=1)).isoformat()
        start_d = (self._now().date() - timedelta(days=max(1, min(days, 30)))).isoformat()
        filt: dict[str, Any] = {
            "_timebegin_reportDate": start_d,
            "_timeend_reportDate": end_d,
            "reportType": "street",
        }
        raw_open = await self._client.post_form(
            "/openRate/getReportDetailByConditionWithStreet",
            {"json": filt, "_like_param": road or ""},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        raw_online = await self._client.post_form(
            "/lLampOnlineRate/getDataByCondition",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        open_items, open_total = _extract_list_and_total(raw_open)
        online_items, _ = _extract_list_and_total(raw_online)
        online_map: dict[str, float] = {}
        for it in online_items:
            name = str(_pick(it, "streetName", "name", default=""))
            if name:
                online_map[name] = round(_to_float(_pick(it, "onlineRate", "avgOnlineRate", default=0.0)), 2)

        records: list[dict[str, Any]] = []
        for it in open_items[:MAX_RECORDS]:
            sname = str(_pick(it, "streetName", "name", default=""))
            if road and road not in sname:
                continue
            area = str(_pick(it, "cantonName", "workAreaName", "district", default="默认区域"))
            if district and district not in area:
                continue
            l_rate = _to_float(_pick(it, "openRate", "avgOpenRate"))
            raw_rate_list = it.get("openRateList")
            if l_rate == 0.0 and isinstance(raw_rate_list, list) and raw_rate_list:
                rates = [
                    _to_float(cast(dict[str, Any], x).get("openRate"))
                    for x in cast(list[Any], raw_rate_list)
                    if isinstance(x, dict)
                ]
                l_rate = sum(rates) / len(rates) if rates else 0.0
            o_rate = online_map.get(sname, round(_to_float(_pick(it, "onlineRate", default=l_rate)), 2))
            records.append(
                make_record(
                    "smartlight_lighting_rate",
                    {
                        "道路": sname,
                        "区域": area,
                        "单灯亮灯率(%)": round(l_rate, 2),
                        "单灯在线率(%)": round(o_rate, 2),
                    },
                )
            )
        summary = f"查询到{len(records)}条道路近{max(1, days)}天亮灯率与在线率。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=open_total > len(records))

    async def energy(
        self,
        *,
        cabinet_code: str | None = None,
        road: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        days = max(1, min(days, 30))
        end_d = (self._now().date() - timedelta(days=1)).isoformat()
        start_d = (self._now().date() - timedelta(days=days)).isoformat()
        filt: dict[str, Any] = {
            "_timebegin_reportDate": start_d,
            "_timeend_reportDate": end_d,
        }
        raw = await self._client.post_form(
            "/rEnergyReport/getDataByCondition",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        items, total = _extract_list_and_total(raw)
        by_cab: dict[str, tuple[str, float]] = {}
        for it in items:
            code = str(_pick(it, "controlCabinetCode", "rtuName", "rtuCode", "rtuId", default=""))
            rname = str(_pick(it, "streetName", "workAreaName", default=""))
            if cabinet_code and cabinet_code.lower() not in code.lower():
                continue
            if road and road not in rname:
                continue
            val = _to_float(_pick(it, "allElectricEnergy", "electricEnergy", default=0.0))
            prev_road, prev_sum = by_cab.get(code, (rname, 0.0))
            by_cab[code] = (prev_road or rname, round(prev_sum + val, 2))

        records = [
            make_record("smartlight_energy", {"控制箱编号": code, "道路": rname or "未标注", "期间用电量(kWh)": kwh})
            for code, (rname, kwh) in sorted(by_cab.items())[:MAX_RECORDS]
        ]
        summary = f"近{days}天共统计{len(records)}台控制箱，合计用电量{round(sum(v[1] for v in by_cab.values()), 2)}kWh。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=total > len(items) or len(by_cab) > MAX_RECORDS)

    async def daily_energy(
        self,
        *,
        cabinet_code: str | None = None,
        days: int = 7,
    ) -> SmartLightReadResult:
        days = max(1, min(days, 30))
        end_d = (self._now().date() - timedelta(days=1)).isoformat()
        start_d = (self._now().date() - timedelta(days=days)).isoformat()
        filt: dict[str, Any] = {
            "_timebegin_reportDate": start_d,
            "_timeend_reportDate": end_d,
        }
        raw = await self._client.post_form(
            "/rEnergyReport/getDataByCondition",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        items, total = _extract_list_and_total(raw)
        records: list[dict[str, Any]] = []
        for it in items[:MAX_RECORDS]:
            code = str(_pick(it, "controlCabinetCode", "rtuName", "rtuCode", "rtuId", default=""))
            if cabinet_code and cabinet_code.lower() not in code.lower():
                continue
            day_str = str(_pick(it, "readDateTime", "reportDate", default=""))[:10]
            raw_kwh = _pick(it, "allElectricEnergy", "electricEnergy")
            kwh: float | None = round(_to_float(raw_kwh), 2) if raw_kwh is not None else None
            status = "缺失" if kwh is None else str(_pick(it, "dataStatus", default="正常"))
            records.append(
                make_record(
                    "smartlight_daily_energy",
                    {"日期": day_str, "控制箱编号": code, "日用电量(kWh)": kwh, "数据状态": status},
                )
            )
        summary = f"查询到{len(records)}条分日用电记录。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=total > len(items))

    async def _fetch_poles_raw(
        self,
        *,
        page: int = 1,
        road: str | None = None,
        pole_code: str | None = None,
        cabinet_code: str | None = None,
        limit: int = MAX_RECORDS,
    ) -> tuple[list[dict[str, Any]], int]:
        filt: dict[str, Any] = {}
        if pole_code:
            filt["_like_lampPostCode"] = pole_code
        elif road:
            filt["_like_streetName"] = road
        if cabinet_code:
            filt["_like_controlCabinetCode"] = cabinet_code
        raw = await self._client.post_form(
            "/lLamppost/getLampDetialList",
            {"json": filt},
            paged=True,
            page_num=page,
            page_size=min(limit, MAX_RECORDS),
        )
        return _extract_list_and_total(raw)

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
        cap = max(1, min(limit, MAX_RECORDS))
        posts, total = await self._fetch_poles_raw(road=road, pole_code=pole_code, cabinet_code=cabinet_code, limit=cap)
        records: list[dict[str, Any]] = []
        for post in posts:
            pcode = str(_pick(post, "LampPostCode", "lampPostCode", default=""))
            sname = str(_pick(post, "StreetName", "streetName", default=""))
            if road and road not in sname and road not in pcode:
                continue
            for lp in _post_lamps(post):
                eff = str(_pick(lp, "Effect", "effect", "lampEffect", default="主道灯"))
                if lamp_effect and lamp_effect not in {"全部", "all"} and lamp_effect not in eff:
                    continue
                is_online = _to_bool(_pick(lp, "IsOnline", "isOnline", "online", default=0))
                is_on = _to_bool(_pick(lp, "IsSwitchOn", "isSwitchOn", "switchOn", default=0))
                dim = _to_int(_pick(lp, "dimmingValue", "DimmingValue", default=0))
                power = round(_to_float(_pick(lp, "Ap", "activePower", "power", default=0.0)), 1)
                if only_abnormal and is_online and is_on:
                    continue
                records.append(
                    make_record(
                        "smartlight_query_poles",
                        {
                            "灯杆编号": pcode,
                            "道路": sname,
                            "灯具": eff,
                            "在线状态": "在线" if is_online else "离线",
                            "开关状态": "开" if is_on else "关",
                            "调光值(%)": dim,
                            "功率(W)": power,
                            "末次上报时间": str(_pick(lp, "copDate", "deviceTime", default="")),
                        },
                    )
                )
                if len(records) >= cap:
                    break
            if len(records) >= cap:
                break
        summary = f"查询到{len(records)}条单灯状态记录。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=total > len(posts) or len(records) >= cap)

    async def _fetch_rtu_status(
        self, rtu_code: str | None, cabinet_code: str | None, road: str | None,
    ) -> tuple[list[dict[str, Any]], int]:
        filt: dict[str, Any] = {}
        if rtu_code:
            filt["_like_params"] = rtu_code
        elif cabinet_code:
            filt["_like_params"] = cabinet_code
        elif road:
            filt["_like_params"] = road
        raw = await self._client.post_form(
            "/rHisCoplogPhase/getRtuRealTimeStatusList",
            {"json": filt},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        return _extract_list_and_total(raw)

    async def rtu_status(
        self,
        *,
        rtu_code: str | None = None,
        cabinet_code: str | None = None,
        road: str | None = None,
        only_abnormal: bool = False,
    ) -> SmartLightReadResult:
        items, total = await self._fetch_rtu_status(rtu_code, cabinet_code, road)
        records: list[dict[str, Any]] = []
        for it in items[:MAX_RECORDS]:
            online = _to_bool(_pick(it, "isOnline", "workState", default=True))
            alarms = str(_pick(it, "hitchIntro", "HisHitchAlarm", default="") or "")
            if only_abnormal and online and not alarms:
                continue
            on_relays = str(_pick(it, "onRelayIds", "openStates", default=""))
            off_relays = str(_pick(it, "offRelayIds", default=""))
            relay_str = str(_pick(it, "rtuRelay", default="")) or f"合:{on_relays or '-'} / 分:{off_relays or '-'}"
            records.append(
                make_record(
                    "smartlight_rtu_status",
                    {
                        "RTU编号": str(_pick(it, "rtuCode", default="")),
                        "控制箱": str(_pick(it, "controlCabInet", "rtuName", default="")),
                        "在线状态": "在线" if online else "离线",
                        "支路状态": relay_str,
                        "A相电压(V)": round(_to_float(_pick(it, "rtuScaleU1", "uA", default=0.0)), 1),
                        "总电流(A)": round(_to_float(_pick(it, "phaseCurrentSum", "relayCurrentSum", default=0.0)), 1),
                        "当前报警": alarms or "无",
                        "末次上报时间": str(_pick(it, "copDateString", "copDate", default="")),
                    },
                )
            )
        summary = f"查询到{len(records)}台控制箱/RTU状态。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=total > len(records))

    async def diagnose_dark_area(
        self,
        *,
        road: str | None = None,
        district: str | None = None,
        cabinet_code: str | None = None,
    ) -> SmartLightReadResult:
        rtu_res = await self.rtu_status(cabinet_code=cabinet_code, road=road)
        pole_res = await self.query_poles(road=road, district=district, cabinet_code=cabinet_code, limit=MAX_RECORDS)
        alarm_res = await self.alarm_list(road=road, status="未处置", limit=MAX_RECORDS)

        offline_rtus = sum(1 for r in rtu_res.records if r["在线状态"] != "在线")
        offline_lamps = sum(1 for r in pole_res.records if r["在线状态"] != "在线")
        unlit_online = sum(1 for r in pole_res.records if r["在线状态"] == "在线" and r["开关状态"] != "开")
        rows = [
            {
                "诊断项": "上游控制箱/RTU状态",
                "结论": f"离线{offline_rtus}/{len(rtu_res.records)}台" if offline_rtus else (f"涉及{len(rtu_res.records)}台RTU均在线" if rtu_res.records else "未匹配到 RTU"),
                "涉及数量": offline_rtus,
                "建议": "优先排查离线RTU供电与通信" if offline_rtus else "排查支路合闸状态及下游单灯",
            },
            {
                "诊断项": "下游单灯离线排查",
                "结论": f"离线单灯{offline_lamps}盏",
                "涉及数量": offline_lamps,
                "建议": "结合白天断电时段规则与控制箱支路状态确认是否成片无电",
            },
            {
                "诊断项": "在线未亮灯具排查",
                "结论": f"在线但未亮{unlit_online}盏",
                "涉及数量": unlit_online,
                "建议": "重点核查光源驱动或临时手动关灯状态",
            },
            {
                "诊断项": "关联未处置报警",
                "结论": f"当前关联未处置报警{len(alarm_res.records)}条",
                "涉及数量": len(alarm_res.records),
                "建议": "结合报警明细核查接触器失效、漏电或灯源故障",
            },
        ]
        records = [make_record("smartlight_diagnose_dark_area", r) for r in rows]
        summary = f"已完成{road or cabinet_code or '目标区域'}黑灯排查。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def data_health(self, *, severity: str | None = None) -> SmartLightReadResult:
        dev_raw = await self._client.post_form("/lampPowerDeviation/getDataByCondition", {"json": {}}, paged=True, page_num=1, page_size=MAX_RECORDS)
        off_raw = await self._client.post_form("/lLampTelemetry/getLampOffLineAnalysis", {"json": {}}, paged=True, page_num=1, page_size=MAX_RECORDS)
        mismatch_raw = _unwrap_payload(await self._client.post_form("/lCoplog/getNotMatchedCount", {"json": {}}))
        _, dev_total = _extract_list_and_total(dev_raw)
        _, off_total = _extract_list_and_total(off_raw)
        mismatch_cnt = _to_int(
            mismatch_raw
            if not isinstance(mismatch_raw, dict)
            else _pick(cast(dict[str, Any], mismatch_raw), "count", "total", default=0)
        )
        rows = [
            {"体检项": "单灯功率偏差异常", "异常数量": dev_total, "严重程度": "高" if dev_total >= 10 else "中", "说明": "实测功率与额定功率显著偏离"},
            {"体检项": "单灯长期离线巡测", "异常数量": off_total, "严重程度": "高" if off_total > 0 else "低", "说明": "连续多日无有效巡测上报"},
            {"体检项": "实际状态与策略不符", "异常数量": mismatch_cnt, "严重程度": "中" if mismatch_cnt > 0 else "低", "说明": "亮灭/调光状态偏离生效方案"},
        ]
        if severity in {"高", "中", "低"}:
            rows = [r for r in rows if r["严重程度"] == severity]
        records = [make_record("smartlight_data_health", r) for r in rows]
        summary = f"真实系统数据健康体检完成，共{len(records)}项。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=False)

    async def schedule(self, *, road: str | None = None) -> SmartLightReadResult:
        raw = await self._client.post_form(
            "/rRturelay/getRtuRelayOnOffTime",
            {"json": {"_like_params": road} if road else {}},
            paged=True,
            page_num=1,
            page_size=MAX_RECORDS,
        )
        items, total = _extract_list_and_total(raw)
        records = [
            make_record(
                "smartlight_schedule",
                {
                    "对象": str(_pick(it, "rturelayName", "rtuName", "controlCabinetName", default="支路")),
                    "今日开灯": str(_pick(it, "onTime1", "sunSetTime", default="18:15")),
                    "今日关灯": str(_pick(it, "offTime1", "sunRiseTime", default="06:30")),
                    "控制方式": str(_pick(it, "workModelName", default="定时控制")),
                    "状态": "常电保护" if _to_bool(it.get("externalPowerFlag")) else "自动计划",
                },
            )
            for it in items[:MAX_RECORDS]
        ]
        summary = f"查询到{len(records)}条今日开关灯计划。"
        return SmartLightReadResult(records=records, summary=summary, source_mode=self.source_mode, truncated=total > len(records))

    # ------------------------------------------------------------------
    # Controlled write operations (propose -> human confirm -> execute)
    # ------------------------------------------------------------------

    async def _resolve_live_lamps(self, params: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, JsonValue], str]:
        raw_poles = params.get("pole_codes") or params.get("pole_code")
        pole_codes: list[str] = []
        if isinstance(raw_poles, str) and raw_poles.strip():
            pole_codes = [p.strip() for p in raw_poles.replace("，", ",").split(",") if p.strip()]
        elif isinstance(raw_poles, list):
            pole_codes = [str(p).strip() for p in cast(list[Any], raw_poles) if str(p).strip()]
        street = str(params.get("street") or params.get("road") or "").strip()
        effect = str(params.get("lamp_effect") or "").strip() or None
        if effect in {"全部", "所有", "all", "ALL"}:
            effect = None
        scope = str(params.get("scope") or ("pole" if pole_codes else "street")).strip().lower()
        if scope not in {"pole", "street"}:
            raise SmartLightError("控灯范围仅支持灯杆或道路。")

        if str(params.get("switch_on_mode") or "all").lower() != "all":
            raise SmartLightError("当前照明系统不提供可核验的单双号杆序，请指定灯杆编号。")
        posts: list[dict[str, Any]] = []
        if scope == "pole":
            if not pole_codes or len(pole_codes) > MAX_RECORDS:
                raise SmartLightError(f"请提供 1 至 {MAX_RECORDS} 个灯杆编号。")
            for pcode in sorted(set(pole_codes)):
                batch, total = await self._fetch_poles_raw(pole_code=pcode, limit=10)
                matches = [p for p in batch if _pick(p, "LampPostCode", "lampPostCode") == pcode]
                if len(batch) != total or len(matches) != 1:
                    raise SmartLightConflictError(f"灯杆 {pcode} 未找到、编号不唯一或结果不完整。")
                posts.extend(matches)
        else:
            if not street:
                raise SmartLightError("按道路控灯时必须提供道路名称。")
            batch, total = await self._fetch_poles_raw(road=street, limit=MAX_RECORDS)
            posts = [p for p in batch if _pick(p, "StreetName", "streetName") == street]
            streets = {_pick(p, "StreetID", "streetId") for p in posts}
            if len(batch) != total or len(streets) != 1 or not all(streets):
                raise SmartLightConflictError("道路未找到、重名或结果不完整，请指定灯杆编号。")

        resolved: list[dict[str, Any]] = []
        for post in posts:
            post_id = str(_pick(post, "LampPostID", "lampPostId", "id", default=""))
            post_code = str(_pick(post, "LampPostCode", "lampPostCode", default=""))
            raw_lamps = _pick(post, "AloneLamps", "aloneLamps", default=[])
            if not post_id or not post_code or not isinstance(raw_lamps, list) or not raw_lamps:
                raise SmartLightError("灯杆标识或灯具数据缺失，无法确认控制范围。")
            for item in cast(list[Any], raw_lamps):
                if not isinstance(item, dict):
                    raise SmartLightError("灯具数据异常。")
                lp = cast(dict[str, Any], item)
                eff_name = str(_pick(lp, "Effect", "effect", default=""))
                eff_id = str(_pick(lp, "EffectId", "lampEffectId", default=""))
                lamp_id = str(_pick(lp, "AloneLampId", "aloneLampId", default=""))
                if not eff_id or not eff_name or not lamp_id:
                    raise SmartLightError("缺少灯具标识或用途，无法确认控制范围。")
                if effect and effect != eff_name:
                    continue
                resolved.append(
                    {
                        "lamp_id": lamp_id,
                        "post_id": post_id,
                        "post_code": post_code,
                        "effect_id": eff_id,
                        "effect_name": eff_name,
                        "is_online": _to_bool(_pick(lp, "IsOnline", "online", default=False)),
                        "is_switch_on": _to_bool(_pick(lp, "IsSwitchOn", "switchOn", default=False)),
                        "dimming_value": _to_int(_pick(lp, "dimmingValue", default=0)),
                        "power_curb": _to_int(_pick(lp, "powerCurb", default=0)),
                    }
                )
        if not resolved:
            raise SmartLightError("未在照明系统中找到匹配的目标灯杆或灯具。")
        resolved.sort(key=lambda x: (x["post_code"], x["effect_name"], x["lamp_id"]))
        norm: dict[str, JsonValue] = {
            "scope": scope,
            "street": street or None,
            "district": str(params.get("district") or "").strip() or None,
            "pole_codes": cast(JsonValue, sorted(set(pole_codes))),
            "lamp_effect": effect,
            "switch_on_mode": str(params.get("switch_on_mode") or "all").strip().lower(),
        }
        if "main_enabled" in params:
            norm.update({key: params[key] for key in ("main_enabled", "main_dimming", "aux_enabled", "aux_dimming")})
            resolved = selected_arms(
                resolved, params["main_enabled"], params["main_dimming"], params["aux_enabled"], params["aux_dimming"],
            )
        if scope == "pole" and {x["post_code"] for x in resolved} != set(pole_codes):
            raise SmartLightNotFoundError("部分灯杆没有所选灯臂，请重新确认。")
        norm["lamp_set"] = lamp_revision(resolved, include_state=False)
        label = street if scope == "street" else "、".join(sorted({x["post_code"] for x in resolved})[:3])
        return resolved, norm, label

    async def _resolve_live_rtu(self, params: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[str, JsonValue]]:
        rtu_code = str(params.get("rtu_code") or "").strip()
        cabinet_code = str(params.get("cabinet_code") or "").strip()
        action = str(params.get("action") or "").strip().lower()
        if action not in {"on", "off"}:
            raise SmartLightError("支路操作请选择合闸或分闸。")
        query = rtu_code or cabinet_code
        if not query:
            raise SmartLightError("必须提供控制箱或终端编号。")

        raw_rtu = await self._client.post_form(
            "/rRtu/getDataByCondition",
            {"json": {"_like_params": query}},
            paged=True,
            page_num=1,
            page_size=10,
        )
        rtus, total = _extract_list_and_total(raw_rtu)
        matches = [r for r in rtus if (not rtu_code or r.get("rtuCode") == rtu_code)
                   and (not cabinet_code or cabinet_code in (r.get("controlCabinetCode"), r.get("controlCabinetName")))]
        if len(rtus) != total or len(matches) != 1:
            raise SmartLightConflictError("控制箱/RTU 不存在、编号不唯一或查询不完整。")
        rtu = matches[0]
        rtu_id = str(_pick(rtu, "rtuId", "id", default=""))
        resolved_code = str(rtu.get("rtuCode") or "")
        if not rtu_id or not resolved_code:
            raise SmartLightError("控制箱缺少唯一标识。")
        raw_relays = await self._client.post_form(
            "/rRturelay/getDataByCondition",
            {"json": {"rtuId": rtu_id}},
            paged=True,
            page_num=1,
            page_size=20,
        )
        relays, total = _extract_list_and_total(raw_relays)
        if len(relays) != total:
            raise SmartLightConflictError("支路列表不完整，请核对设备台账。")
        req_nums = [int(x) for x in params["relays"]] if isinstance(params.get("relays"), list) else None
        exclude_ext = action == "off" or bool(params.get("exclude_ext_power", True))
        switchable: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for rel in relays:
            num = _to_int(_pick(rel, "rturelayNumber", "relayNumber", default=0))
            if req_nums is not None and num not in req_nums:
                continue
            if num <= 0 or str(rel.get("rtuId", rtu_id)) != rtu_id:
                raise SmartLightConflictError("支路编号或归属异常。")
            rel["rturelayNumber"] = num
            if exclude_ext and str(rel.get("externalPowerFlag")).lower() not in {"false", "0"}:
                excluded.append(rel)
            else:
                switchable.append(rel)
        if not switchable:
            raise SmartLightError("无可切换的照明支路（外接电保护支路已自动排除）。")
        norm: dict[str, JsonValue] = {
            "rtu_code": resolved_code,
            "rtu_id": rtu_id,
            "cabinet_code": str(_pick(rtu, "controlCabinetCode", "controlCabinetName", default=cabinet_code)),
            "action": action,
            "relays": cast(JsonValue, sorted(_to_int(_pick(r, "rturelayNumber", default=0)) for r in switchable)),
            "exclude_ext_power": exclude_ext,
        }
        return rtu, switchable, excluded, norm

    async def propose_operation(
        self,
        kind: OperationKind,
        params: dict[str, Any],
    ) -> OperationProposal:
        proposal = await self._build_proposal(kind, params)
        self._ledger.save_prepared_operation(
            proposal, target_type=kind, target=proposal.title, rehearsal=not self._config.allow_live_control,
        )
        return proposal

    async def _build_proposal(self, kind: OperationKind, params: dict[str, Any]) -> OperationProposal:
        now = self._now()
        daytime = _is_daytime(now)
        warnings: list[str] = []
        if not self._config.allow_live_control:
            warnings.append("当前真实系统控制保护已开启，仅可预览，确认下发将被拒绝")

        if kind in ("lamp.control", "lamp.cancel_override"):
            lamps, norm, scope_label = await self._resolve_live_lamps(params)
            if kind == "lamp.control":
                action = str(params.get("action") or "").strip().lower()
                raw_dim = params.get("dimming")
                if action not in {"on", "off", "dim"}:
                    raise SmartLightError("单灯操作请选择开灯、关灯或调光。")
                dimming = 0 if action == "off" else (100 if action == "on" and raw_dim is None else int(raw_dim))  # type: ignore[arg-type]
                if dimming < 0 or dimming > 100:
                    raise SmartLightError("调光值必须在 0 到 100 之间。")
                norm["action"] = "off" if dimming == 0 else action
                norm["dimming"] = dimming
                action_text = "关灯(0%)" if dimming == 0 else ("全亮(100%)" if dimming == 100 else f"调光至{dimming}%")
            else:
                dimming = -1
                action_text = "解除临时控制"

            if "main_enabled" in norm:
                action_text = "、".join(sorted({f"{r['effect_name']} {r['_target_dimming']}%" for r in lamps}))
            offline_cnt = sum(1 for x in lamps if not x["is_online"])
            if daytime and any(x["power_curb"] == 0 for x in lamps):
                warnings.append("当前为白天时段，常规回路单灯可能未上电，远程控灯指令无法立即生效")
            if offline_cnt > 0:
                warnings.append(clip(f"其中{offline_cnt}盏单灯当前离线，指令可能无法生效", 120))
            if norm.get("lamp_effect"):
                warnings.append(clip(f"仅控制指定灯具（{norm['lamp_effect']}），同杆其他灯具保持原状态不变", 120))

            targets = [
                OperationTarget(
                    label=clip(f"{x['post_code']} ({x['effect_name']})", 80),
                    detail=clip(
                        f"{'在线' if x['is_online'] else '离线'}/{'开' if x['is_switch_on'] else '关'} {x['dimming_value']}% -> {action_text}",
                        120,
                    ),
                )
                for x in lamps[:20]
            ]
            rev = lamp_revision(lamps)
            risk: Literal["low", "medium", "high"] = (
                "high" if (kind == "lamp.control" and any(x.get("_target_dimming", dimming) == 0 for x in lamps) and not daytime) or len(lamps) >= 30
                else ("medium" if len(lamps) >= 5 or norm["scope"] == "street" else "low")
            )
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"{scope_label} {action_text}", 80),
                summary=clip(f"拟对真实系统「{scope_label}」共{len(lamps)}盏灯具执行{action_text}。", 300),
                params=norm,
                targets=targets,
                target_count=len(lamps),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        if kind == "rtu.switch":
            _, switchable, excluded, norm = await self._resolve_live_rtu(params)
            action = str(norm["action"])
            action_cn = "合闸开灯" if action == "on" else "分闸关灯"
            if excluded:
                warnings.append("已自动排除24小时外接电支路，保护常电设备不断电")
            targets = [
                OperationTarget(
                    label=clip(f"{norm['rtu_code']} 支路{_to_int(r.get('rturelayNumber'))}", 80),
                    detail=clip(f"当前:{r.get('onOffState') or '未知'} -> {action_cn}", 120),
                )
                for r in switchable[:20]
            ]
            rev = compute_revision([
                norm["rtu_id"], norm["rtu_code"], norm["cabinet_code"],
                [[r.get("rturelayId"), r["rturelayNumber"], r.get("onOffState"), r.get("externalPowerFlag")] for r in switchable],
            ])
            risk = "high" if action == "off" and not daytime else "medium"
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"{norm['cabinet_code']} 支路{action_cn}", 80),
                summary=clip(f"拟对真实系统{norm['rtu_code']}共{len(switchable)}条支路执行{action_cn}。", 300),
                params=norm,
                targets=targets,
                target_count=len(switchable),
                risk=risk,
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        if kind == "alarm.dispose":
            raw_ids = params.get("alarm_ids")
            if isinstance(raw_ids, str):
                ids = [s.strip() for s in raw_ids.split(",") if s.strip()]
            elif isinstance(raw_ids, list):
                ids = [str(x).strip() for x in cast(list[Any], raw_ids) if str(x).strip()]
            else:
                ids = []
            if not ids:
                raise SmartLightError("请至少提供一条待处置的报警编号。")
            remark = clip(str(params.get("remark") or "运维确认已处置").strip(), 200)
            rtu_rows, _ = await self._fetch_rtu_alarms(status="未处置", limit=MAX_RECORDS)
            lamp_rows, _ = await self._fetch_lamp_alarms(status="未处置", limit=MAX_RECORDS)
            by_id = {r["id"]: r for r in (*rtu_rows, *lamp_rows) if r["id"]}
            resolved_alarms = [by_id[i] for i in ids if i in by_id]
            if len(resolved_alarms) != len(set(ids)) or len(ids) != len(resolved_alarms):
                raise SmartLightError("未找到对应的未处置报警，可能已被处置或编号无效。")
            resolved_alarms.sort(key=lambda r: r["id"])
            norm_a: dict[str, JsonValue] = {
                "alarm_ids": [r["id"] for r in resolved_alarms],
                "rtu_alarm_ids": [r["id"] for r in resolved_alarms if r["source"] == "rtu"],
                "lamp_alarm_ids": [r["id"] for r in resolved_alarms if r["source"] == "lamp"],
                "remark": remark,
            }
            targets = [
                OperationTarget(
                    label=clip(f"{r['id']} {r['type']} ({r['device']})", 80),
                    detail=clip(f"未处置 -> 已处置({remark})", 120),
                )
                for r in resolved_alarms[:20]
            ]
            rev = compute_revision([[r["id"], r["status"], r["source"]] for r in resolved_alarms])
            return OperationProposal(
                operation_id=uuid.uuid4().hex,
                kind=kind,
                title=clip(f"批量处置{len(resolved_alarms)}条报警", 80),
                summary=clip(f"拟将真实系统{len(resolved_alarms)}条未处置报警标记为已处置。", 300),
                params=norm_a,
                targets=targets,
                target_count=len(resolved_alarms),
                risk="medium" if len(resolved_alarms) > 5 else "low",
                warnings=warnings[:5],
                expected_revision=rev,
                source_mode=self.source_mode,
                created_at=time.time(),
            )

        raise SmartLightError("暂不支持此类照明操作。")

    async def execute_operation(self, proposal: OperationProposal) -> OperationResult:
        """Re-resolve, check allow_live_control & revision, dispatch once (never auto-retry)."""
        ts = time.time()
        if proposal.source_mode != self.source_mode:
            return OperationResult(status="conflict", message="数据源模式已变化，已中止执行。", receipt_code=None, executed_at=ts, affected=0)
        if not self._config.allow_live_control:
            return OperationResult(
                status="failed",
                message="真实系统写入控制开关未开启，已拒绝执行。",
                receipt_code=None,
                executed_at=ts,
                affected=0,
            )

        original = self._ledger.get_operation(proposal.operation_id)
        if original is None or original.proposal != proposal or original.target_type != proposal.kind:
            return OperationResult(status="conflict", message="预览记录不匹配，请重新预览。", executed_at=ts)
        try:
            self._ledger.claim_operation(proposal.operation_id, rehearsal=False)
        except SmartLightConflictError as exc:
            return OperationResult(status="conflict", message=exc.message, executed_at=ts)
        result = await self._dispatch(proposal)
        self._ledger.finalize_operation(proposal.operation_id, status=result.status, result=result, rehearsal=False)
        return result

    async def _dispatch(self, proposal: OperationProposal, *, revert: bool = False) -> OperationResult:
        ts = time.time()
        receipt = f"LIVE-{proposal.operation_id[:8].upper()}"

        if proposal.kind in ("lamp.control", "lamp.cancel_override"):
            try:
                lamps, norm, _ = await self._resolve_live_lamps(dict(proposal.params))
            except SmartLightError as exc:
                return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
            cur_rev = lamp_revision(lamps, include_state=not revert)
            if cur_rev != (proposal.params["lamp_set"] if revert else proposal.expected_revision):
                return OperationResult(status="conflict", message="目标灯具状态已变更，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

            cancel = revert or proposal.kind == "lamp.cancel_override"
            resp = await self._client.post_form(
                "/singlelamp/cancelSwitch" if cancel else "/singlelamp/switch",
                lamp_command(lamps, dimming=_to_int(proposal.params.get("dimming"), 100), cancel=cancel),
                is_write=True,
            )
            ok = resp is True or str(resp).strip().lower() == "true"
            if not ok:
                return OperationResult(status="failed", message="照明系统返回执行失败，请检查设备与参数。", receipt_code=None, executed_at=time.time(), affected=0)
            return OperationResult(
                status="applied",
                message=clip(f"已向真实系统下发指令，目标灯具{len(lamps)}盏。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=len(lamps),
            )

        if proposal.kind == "rtu.switch":
            try:
                _, switchable, _, norm = await self._resolve_live_rtu(dict(proposal.params))
            except SmartLightError as exc:
                return OperationResult(status="conflict", message=clip(exc.message, 300), receipt_code=None, executed_at=ts, affected=0)
            cur_rev = compute_revision([
                norm["rtu_id"], norm["rtu_code"], norm["cabinet_code"],
                [[r.get("rturelayId"), r["rturelayNumber"], r.get("onOffState"), r.get("externalPowerFlag")] for r in switchable],
            ])
            if cur_rev != proposal.expected_revision:
                return OperationResult(status="conflict", message="目标控制箱支路状态已变化，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

            relay_nums = [str(n) for n in norm["relays"]]  # type: ignore[union-attr]
            operate_param = [{"rtuCode": norm["rtu_code"], "rturelayNumberList": relay_nums}]
            resp = await self._client.post_form(
                "/rtuCommand/rtuSwitch",
                {
                    "operateType": norm["action"],
                    "operateParam": operate_param,
                    "excludeExtPower": "1" if norm.get("exclude_ext_power", True) else "0",
                },
                is_write=True,
            )
            resp_dict = cast(dict[str, Any], resp) if isinstance(resp, dict) else {}
            raw_failed = resp_dict.get("list")
            failed_items: list[Any] = cast(list[Any], raw_failed) if isinstance(raw_failed, list) else []
            if not isinstance(raw_failed, list):
                raise SmartLightOutcomeUnknownError("未收到有效支路回执，请核对现场状态。")
            if failed_items:
                return OperationResult(status="failed", message=clip(f"部分支路切换失败（失败项{len(failed_items)}个）。", 300), receipt_code=receipt, executed_at=time.time(), affected=0)
            return OperationResult(
                status="applied",
                message=clip(f"已向{norm['rtu_code']}下发{len(relay_nums)}条支路控制指令。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=len(relay_nums),
            )

        if proposal.kind == "alarm.dispose":
            ids = [str(x) for x in (proposal.params.get("alarm_ids") or [])]  # type: ignore[union-attr]
            rtu_rows, _ = await self._fetch_rtu_alarms(status="未处置", limit=MAX_RECORDS)
            lamp_rows, _ = await self._fetch_lamp_alarms(status="未处置", limit=MAX_RECORDS)
            by_id = {r["id"]: r for r in (*rtu_rows, *lamp_rows) if r["id"]}
            resolved_alarms = sorted([by_id[i] for i in ids if i in by_id], key=lambda r: r["id"])
            cur_rev = compute_revision([[r["id"], r["status"], r["source"]] for r in resolved_alarms])
            if cur_rev != proposal.expected_revision:
                return OperationResult(status="conflict", message="部分报警状态已变化，请重新预览。", receipt_code=None, executed_at=ts, affected=0)

            rtu_ids = [r["id"] for r in resolved_alarms if r["source"] == "rtu"]
            lamp_ids = [r["id"] for r in resolved_alarms if r["source"] == "lamp"]
            remark = str(proposal.params.get("remark") or "运维确认已处置")
            affected = await self._client.dispose_alarms(
                rtu_ids, lamp_ids, remark=remark, now=self._now().strftime("%Y-%m-%d %H:%M:%S"), ledger=self._ledger,
            )
            return OperationResult(
                status="applied",
                message=clip(f"已完成{affected}条报警处置标记。", 300),
                receipt_code=receipt,
                executed_at=time.time(),
                affected=affected,
            )

        return OperationResult(status="failed", message="暂不支持此类照明操作。", receipt_code=None, executed_at=ts, affected=0)

    # ------------------------------------------------------------------
    # Canvas WS RPCs (SmartWeb fallback implementation)
    # ------------------------------------------------------------------

    async def get_canvas_briefing(self) -> dict[str, Any]:
        counts = await self._overview_counts()
        now = self._now()
        daytime = _is_daytime(now)
        poles, lamps = counts["poles"], counts["lamps"]
        raw_alarms = counts["raw_alarms"]
        return {
            "source_mode": self.source_mode,
            "live_control": bool(self._config.allow_live_control),
            "clock": {
                "date": now.date().isoformat(),
                "sunrise": "06:30",
                "sunset": "18:15",
                "is_daytime_cut": daytime,
            },
            "scale": {
                "rtus_total": counts["rtus_total"],
                "rtus_online": counts["rtus_online"],
                "rtus_offline": max(0, counts["rtus_total"] - counts["rtus_online"]),
                "poles": poles, "lamps": lamps,
            },
            "kpis": {
                "open_rate_pct": round(100 * counts["open_lamps"] / lamps, 2) if lamps else None,
                "online_rate_pct": round(100 * counts["online_posts"] / poles, 2) if poles else None,
                "raw_alarms": raw_alarms,
                "actionable_events": raw_alarms,
                "saving_potential_kwh_month": None,
            },
            "insights": [
                {
                    "id": "live-insight-1",
                    "level": "critical" if raw_alarms else "info",
                    "badge": "实时告警",
                    "title": f"当前未处置告警 {raw_alarms} 条",
                    "detail": "按最新上报告警统计。",
                    "target_tab": "alarms",
                    "focus": {},
                    "ask_prompt": "帮我查看当前未处置的照明报警并给出处置建议",
                }
            ],
        }

    @staticmethod
    def _point(post: dict[str, Any]) -> dict[str, Any]:
        return {"pole_code": str(_pick(post, "LampPostCode", "lampPostCode", default="")),
                "road": str(_pick(post, "StreetName", "streetName", default="")),
                "cabinet_code": str(post.get("rtuCode") or post.get("controlCabinetCode") or ""),
                "lng": reading(_pick(post, "gcjxTude", "gcjXTude", "GcjxTude")),
                "lat": reading(_pick(post, "gcjyTude", "gcjYTude", "GcjyTude"))}

    async def _coordinate_rows(self) -> list[dict[str, Any]]:
        posts, total = await self._fetch_poles_raw()
        for page in range(2, (total + MAX_RECORDS - 1) // MAX_RECORDS + 1):
            batch, _ = await self._fetch_poles_raw(page=page)
            posts.extend(batch)
        if len(posts) != total:
            raise SmartLightError("灯杆台账不完整，请刷新后重试。")
        return [self._point(p) for p in posts]

    async def get_canvas_topology(
        self,
        *,
        road: str | None = None,
        cabinet_code: str | None = None,
        search: str | None = None,
        pole_code: str | None = None,
        scope_mode: Literal["road", "cabinet"] | None = None,
    ) -> dict[str, Any]:
        if scope_mode == "cabinet" and cabinet_code:
            road = None
        (items, _), (posts, _) = await asyncio.gather(
            self._fetch_rtu_status(None, cabinet_code, road),
            self._fetch_poles_raw(road=road, cabinet_code=cabinet_code, pole_code=pole_code or search),
        )
        cabs: list[dict[str, Any]] = []
        for item in items[:MAX_RECORDS]:
            rtu = str(item.get("rtuCode") or "")
            name = str(_pick(item, "controlCabInet", "rtuName", default=""))
            online = _to_bool(_pick(item, "isOnline", "workState", default=True))
            alarm = bool(_pick(item, "hitchIntro", "HisHitchAlarm"))
            sample: dict[str, Any] = {"online_state": "online" if online else "offline"}
            for index, key in enumerate("abc", 1):
                sample[f"u_{key}"] = _pick(item, f"rtuScaleU{index}", f"u{key.upper()}")
                sample[f"i_{key}"] = item.get(f"rtuScaleIsp{index}")
                sample[f"{key}_power_factor"] = item.get(f"{key}PowerFactor")
            cabs.append({
                "cabinet_id": rtu, "cabinet_code": name, "rtu_id": rtu, "rtu_code": rtu, "name": name,
                "road": road or "", "status": "offline" if not online else ("alarm" if alarm else "online"),
                **{k: _to_float(v) for k, v in sample.items() if k.startswith(("u_", "i_"))},
                "total_current_a": _to_float(_pick(item, "phaseCurrentSum", "relayCurrentSum")),
                "alarm_count": int(alarm), "cop_date": str(_pick(item, "copDateString", "copDate", default="")),
                "downstream_poles": 0, "downstream_faults": 0,
                "wiring": cabinet_wiring(sample, []),
            })
        poles: list[dict[str, Any]] = []
        for post in posts:
            code = str(_pick(post, "LampPostCode", "lampPostCode", default=""))
            street = str(_pick(post, "StreetName", "streetName", default=""))
            if road and road not in street and road not in code:
                continue
            arms: list[dict[str, Any]] = []
            for lamp in _post_lamps(post):
                rated = _pick(lamp, "lampPower", "LampPower", "ratedPower")
                watts = _pick(lamp, "Ap", "activePower", "power")
                voltage = reading(_pick(lamp, "voltage", "Voltage"))
                last = _pick(lamp, "copDate", "deviceTime") if voltage and voltage > 0 else None
                arms.append({
                    "alone_lamp_id": str(_pick(lamp, "AloneLampId", "aloneLampId", default="")),
                    "effect": str(_pick(lamp, "Effect", "effect", "lampEffect", default="未分类")),
                    "rated_w": _to_float(rated), "active_w": round(_to_float(watts), 1),
                    "switch_on": _to_bool(_pick(lamp, "IsSwitchOn", "isSwitchOn", "switchOn")),
                    "dimming": _to_int(_pick(lamp, "dimmingValue", "DimmingValue")),
                    **arm_readings(rated=rated, power=watts, voltage=voltage, current=lamp.get("lampIsp"),
                                   factor=lamp.get("powerFactor"), last_at=last, alarms=str(lamp.get("warningInfo") or "")),
                })
            poles.append({
                **self._point(post), "pole_id": code,
                "cabinet_code": str(post.get("rtuCode") or cabinet_code or ""),
                "status": "lit" if any(a["switch_on"] for a in arms) else "unlit",
                "power_w": sum(a["active_w"] for a in arms), "arms": arms,
            })
        overlay(poles, preview(poles, self._ledger.pole_coordinates())["items"])
        focused = next(
            (c for c in cabs if cabinet_code and cabinet_code in {c["rtu_code"], c["cabinet_code"]}),
            None,
        )
        is_fault = focused["status"] in {"offline", "alarm"} if focused is not None else any(c["status"] in {"offline", "alarm"} for c in cabs)
        return {
            "streets": [],
            "selected": {"road": road or "", "cabinet_code": cabinet_code or "", "search": search or ""},
            "cabinets": cabs,
            "poles": poles,
            "causal_chain": {
                "verdict_level": "cabinet_root_cause" if is_fault else "unknown",
                "verdict_title": "配电箱终端告警/离线" if is_fault else "缺少供电拓扑数据",
                "verdict_detail": "仅有本次巡测记录，无法确认完整供电链路。",
                "scope": "cabinet" if focused is not None else "road",
                "focus_cabinet_code": str(focused["rtu_code"] if focused else ""),
                "nodes": [],
            },
        }

    async def get_canvas_control_sim(
        self,
        *,
        target_type: Literal["street", "pole"] = "street",
        target: str | None = None,
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        dim_start: str = "22:30",
        dim_end: str | None = None,
    ) -> dict[str, Any]:
        sel = (target or "").strip()
        if not sel and target_type == "street":
            rows, _ = await self._fetch_poles_raw(limit=1)
            sel = str(_pick(rows[0], "StreetName", "streetName", default="")) if rows else ""
        lamps, _, _ = await self._resolve_live_lamps({
            "scope": target_type, "street": sel if target_type == "street" else None,
            "pole_codes": [sel] if target_type == "pole" else None,
        })
        poles = len({x["post_id"] for x in lamps})
        main = sum("主道" in x["effect_name"] for x in lamps)
        aux = sum("辅道" in x["effect_name"] for x in lamps)
        eff_main = main_dimming if main_enabled else 100
        eff_aux = aux_dimming if aux_enabled else 100
        return {
            "targets": [{"target_type": target_type, "value": sel, "label": sel, "poles": poles, "lamps": len(lamps)}],
            "selected_target": {
                "target_type": target_type, "target": sel, "poles": poles,
                "main_lamps": main, "aux_lamps": aux, "other_lamps": len(lamps) - main - aux,
            },
            "relays": [],
            "existing_plans": [],
            "simulation": {
                "sunrise": "06:30",
                "sunset": "18:15",
                "is_daytime_cut": _is_daytime(self._now()),
                "nightly_saved_kwh": None,
                "monthly_saved_kwh": None,
                "monthly_saved_cny": None,
                "curve": [
                    {"time": "18:15", "main_pct": 100, "aux_pct": 100},
                    {"time": dim_start, "main_pct": eff_main, "aux_pct": eff_aux},
                    *([{"time": dim_end, "main_pct": 100, "aux_pct": 100}] if dim_end else []),
                    {"time": "06:30", "main_pct": 0, "aux_pct": 0},
                ],
            },
            "recent_operations": self._ledger.recent_operations(rehearsal=not self._config.allow_live_control, origin="live.canvas"),
            "live_control": bool(self._config.allow_live_control),
        }

    async def act_canvas_control(
        self,
        *,
        step: Literal["prepare", "confirm", "revert"],
        target_type: Literal["street", "pole"] = "street",
        target: str = "",
        main_enabled: bool = True,
        main_dimming: int = 100,
        aux_enabled: bool = True,
        aux_dimming: int = 50,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        rehearsal = not self._config.allow_live_control
        if step == "prepare":
            params: dict[str, Any] = {
                "scope": target_type,
                "street": target if target_type == "street" else None,
                "pole_codes": [target] if target_type == "pole" else None,
                "main_enabled": main_enabled, "main_dimming": main_dimming,
                "aux_enabled": aux_enabled, "aux_dimming": aux_dimming,
                "action": "dim", "dimming": main_dimming if main_enabled else aux_dimming,
            }
            prop = await self._build_proposal("lamp.control", params)
            self._ledger.save_prepared_operation(
                prop, target_type=target_type, target=target, rehearsal=rehearsal, extra_params={"origin": "live.canvas"},
            )
            return {"stage": "prepared", "proposal": prop.model_dump(mode="json"), "rehearsal": rehearsal}

        if not operation_id or step not in {"confirm", "revert"}:
            raise SmartLightError("确认或解除必须提供原操作单编号。")
        original = self._ledger.get_operation(operation_id)
        if (original is None or original.params.get("origin") != "live.canvas"
                or (target and (target != original.target or target_type != original.target_type))):
            raise SmartLightConflictError("操作单与目标不一致，请重新核对。")
        revert = step == "revert"
        stored = self._ledger.claim_operation(operation_id, rehearsal=rehearsal, revert=revert)
        if rehearsal:
            res = OperationResult(
                status="applied", message="已记录控灯预演，未下发现场。",
                receipt_code=f"REHEARSAL-{operation_id[:8].upper()}",
                executed_at=time.time(), affected=stored.proposal.target_count,
            )
        else:
            res = await self._dispatch(stored.proposal, revert=revert)
        if revert and res.status == "applied":
            self._ledger.mark_reverted(operation_id=operation_id, receipt_code=res.receipt_code)
            return {"stage": "reverted", "operation_id": operation_id, "rehearsal": rehearsal,
                    "message": "已记录解除预演，未下发现场。" if rehearsal else "原操作灯臂的解除指令已下发，请核对巡测结果。"}
        self._ledger.finalize_operation(operation_id, status=res.status, result=res, rehearsal=rehearsal)
        return {"stage": res.status, "proposal": stored.proposal.model_dump(mode="json"),
                "result": res.model_dump(mode="json"), "rehearsal": rehearsal}

    async def get_canvas_alarms(
        self,
        *,
        filter: Literal["all", "cabinet", "lamp", "recovered"] = "all",
    ) -> dict[str, Any]:
        rtu, _ = await self._fetch_rtu_alarms(limit=MAX_RECORDS)
        lamp, _ = await self._fetch_lamp_alarms(limit=MAX_RECORDS)
        disposed = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
        clusters: list[dict[str, Any]] = []
        for row in (*rtu, *lamp):
            aid = row["id"]
            eid = f"{row['source'].upper()}-{aid}"
            clusters.append({
                "event_id": eid,
                "kind": "cabinet" if row["source"] == "rtu" else "lamp",
                "severity": "medium",
                "title": f"{row['device']} / {row['type']}",
                "road": row["road"], "device_code": row["device"], "raw_count": 1,
                "evidence": row["info"], "sample_poles": [row["device"]] if row["source"] == "lamp" else [],
                "recovered": False,
                "disposed": row["status"] == "已处置" or aid in disposed or eid in disposed,
                "disposed_at": disposed.get(aid) or disposed.get(eid),
            })
        if filter in {"cabinet", "lamp", "recovered"}:
            vis = [c for c in clusters if c["kind"] == filter]
        else:
            vis = clusters
        return {
            "funnel": {
                "raw_total": len(clusters),
                "raw_breakdown": raw_alarm_breakdown(
                    (row["type"] for row in lamp), (row["type"] for row in rtu),
                ),
                "daytime_or_transient_filtered": 0,
                "chronic_comm_offline": 0,
                "self_recovered": 0,
                "clustered_lamp_alarms": 0,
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
    ) -> dict[str, Any]:
        rehearsal = not self._config.allow_live_control
        alarms = await self.get_canvas_alarms()
        pending = {c["event_id"] for c in alarms["clusters"] if not c["disposed"]}
        ids = set(event_ids or [])
        if recovered_only or not ids or not ids.issubset(pending):
            raise SmartLightConflictError("未找到可处置的对应事件，请刷新后重新选择。")
        rtu_ids = [i[4:] for i in ids if i.startswith("RTU-")]
        lamp_ids = [i[5:] for i in ids if i.startswith("LAMP-")]
        if not all(rtu_ids + lamp_ids) or set(rtu_ids).intersection(lamp_ids):
            raise SmartLightConflictError("告警编号缺失或有冲突，请核对。")
        now = self._now().strftime("%Y-%m-%d %H:%M:%S")
        if rehearsal:
            count, _ = self._ledger.mark_alarms_disposed([(eid, 1) for eid in ids], rehearsal=True, disposed_at=now)
        else:
            count = await self._client.dispose_alarms(
                rtu_ids, lamp_ids, remark="照明工作台确认处置归档", now=now, ledger=self._ledger,
            )
        return {"disposed_count": count, "raw_archived": count, "rehearsal": rehearsal,
                "alarms": await self.get_canvas_alarms()}

    async def get_canvas_plans_overview(self) -> dict[str, Any]:
        raise SmartLightUnavailableError("当前数据源未提供完整的节能方案与灯具范围。")

    async def get_canvas_cabinet_matrix(self) -> dict[str, Any]:
        # The legacy endpoint does not report downstream coverage or complete cabinet counts.
        raise SmartLightUnavailableError("当前数据源未提供完整的配电箱健康台账。")

    async def get_canvas_global_search(self, *, query: str, limit: int = 8) -> dict[str, Any]:
        topo, alarms, rates = await asyncio.gather(
            self.get_canvas_topology(search=query), self.get_canvas_alarms(), self.lighting_rate(),
        )
        term = query.casefold()
        roads = [{"road": r["道路"], "open_rate_pct": r["单灯亮灯率(%)"]}
                 for r in rates.records if term in str(r["道路"]).casefold()]
        boxes = [{**c, "online_state": c["status"]} for c in topo["cabinets"]
                 if term in c["rtu_code"].casefold() or term in c["name"].casefold()]
        return search_results(query, limit, roads, boxes, topo["poles"], alarms["clusters"])

    async def get_canvas_pole_patrol(self, *, pole_code: str, hours: int = 24) -> dict[str, Any]:
        topology, alarms = await asyncio.gather(
            self.get_canvas_topology(pole_code=pole_code), self.get_canvas_alarms(filter="lamp"),
        )
        pole = next((p for p in topology["poles"] if p["pole_code"] == pole_code), None)
        if not pole:
            raise SmartLightNotFoundError("未找到该灯杆。")
        cab = next((c for c in topology["cabinets"] if c["rtu_code"] == pole["cabinet_code"]), dict[str, Any]())
        pole.update(cabinet_name=cab.get("name"), rtu_code=cab.get("rtu_code"))
        arms = [{**a, "lamp_effect_name": a["effect"]} for a in pole["arms"]]
        end = self._now().replace(tzinfo=None)
        # This adapter exposes only the latest state. Never repeat it as historical samples.
        return assemble_patrol(pole, arms, cluster_alarms(alarms, pole_code), [], end - timedelta(hours=hours), end)

    async def get_canvas_pole_last_lit(self, *, pole_code: str, lookback_days: int = 30) -> dict[str, Any]:
        return {
            "pole_code": pole_code.strip(),
            "lookback_days": lookback_days,
            "scanned_days": lookback_days,
            "partial": True,
            "arms": [],
        }

    async def get_canvas_trends(self, *, cabinet_code: str | None = None) -> dict[str, Any]:
        # The legacy endpoint only returns a partial page of meters and no hourly patrols.
        return {"days": [], "hours": [], "unavailable": "当前数据源未提供完整历史，暂无法展示趋势。"}

    async def get_canvas_audit(
        self,
        *,
        chart_mode: Literal["rate", "energy"] = "rate",
        health_node: str | None = None,
    ) -> dict[str, Any]:
        rates = await self.lighting_rate()
        health = await self.data_health()
        groups = [("hardware", "复核功率和驱动状态。"), ("records", "核查控制器供电和通信。"),
                  ("safety", "核对开关计划与现场反馈。")]
        cards: list[dict[str, Any]] = [
            {"node": f"node_{idx}", "title": str(r["体检项"]), "count": _to_int(r["异常数量"]),
             "severity": "high" if r["严重程度"] == "高" else "medium", "summary": str(r["说明"]),
             "category": group, "advice": advice}
            for idx, (r, (group, advice)) in enumerate(zip(health.records, groups, strict=True))
        ]
        return {
            "chart_mode": chart_mode,
            "rate_ranking": [
                {
                    "road": str(r["道路"]),
                    "poles": 20,
                    "open_rate_pct": _to_float(r["单灯亮灯率(%)"]),
                    "online_rate_pct": _to_float(r["单灯在线率(%)"]),
                    "unlit_count": 0,
                    "status": "ok" if _to_float(r["单灯亮灯率(%)"]) >= 95 else "warn",
                }
                for r in rates.records
            ],
            "energy_anomalies": [],
            "health_cards": cards,
            "health_summary": health_summary(cards),
            "health_detail": None,
        }

    async def export_canvas_xlsx(
        self,
        *,
        kind: Literal["repair_sheet", "subhealth_sheet", "energy_audit", "shift_handover", "config_governance"] = "repair_sheet",
        node: str | None = None,
    ) -> dict[str, Any]:
        if kind not in {"repair_sheet", "shift_handover"}:
            raise SmartLightError("当前照明系统不支持该类稽核导出。")
        al = await self.alarm_list(status="未处置", limit=MAX_RECORDS)
        if al.truncated:
            raise SmartLightError("当前告警清单不完整，已停止导出。")
        cols = list(al.records[0].keys()) if al.records else ["报警编号", "报警类型", "设备编号"]
        if kind == "shift_handover":
            briefing = await self.get_canvas_briefing()
            disposed = self._ledger.get_disposed_map(rehearsal=not self._config.allow_live_control)
            archived = {key.removeprefix("LAMP-").removeprefix("RTU-") for key in disposed}
            pending = [r for r in al.records if str(r["报警编号"]) not in archived and r["报警状态"] != "已处置"]
            return export_shift_handover(
                day=self._now().date().isoformat(), briefing=briefing, repair_columns=cols,
                repairs=pending, readings=None, ledger=self._ledger,
            )
        return encode_xlsx_export_payload(
            filename=f"照明导出_{self._now().date().isoformat()}.xlsx",
            sheet_title="照明导出台账",
            columns=cols,
            rows=al.records,
        )

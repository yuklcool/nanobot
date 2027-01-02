"""Async client for the Hezhou `:5100` lighting diagnosis & sub-health engine.

Rules enforced per ``hezhou_verified_queries.md`` §5:
- Pagination parameters MUST use camelCase ``pageNum`` & ``pageSize``.
- Fast endpoints only (``<2s``) on synchronous tab loads; NEVER call
  ``/api/v0/light/ops/abnormal-device`` (`~17.8s`) during tab load.
- Negative counts in ``/summary`` (e.g. ``C1: -1``) denote disabled/N/A nodes,
  never abnormal counts.
- Graceful partial fallback: timeouts or HTTP errors from ``:5100`` return
  ``None`` / empty lists so the Canvas and Agent tools remain 100% available
  via PostgreSQL.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from urllib.parse import parse_qsl

import httpx


@dataclass(frozen=True)
class DiagnosisNodeSpec:
    node: str
    path: str
    title: str
    severity: str
    category: str
    advice: str


METER_CHECKS = {"no_energy", "branch_missing", "branch_energy"}


def _display_row(raw: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key, value in raw.items():
        if key in {"灯杆ID", "回路ID", "控制箱ID"}:
            continue
        if key == "电源类型" and value in ("A", "B", "C"):
            key, value = "相别", f"{value}相"
        if key == "单灯控制器IMEI":
            key = "控制器识别码"
        if isinstance(value, str) and len(value) >= 19 and value[10] in ("T", " "):
            try:
                stamp = datetime.fromisoformat(value)
            except ValueError:
                pass
            else:
                if stamp.tzinfo is not None:
                    value = stamp.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        row[key] = value
    return row


# Empty paths use the same cabinet / meter snapshot as the rest of the audit.
def _rule(node: str, path: str, title: str, severity: str, category: str, advice: str) -> DiagnosisNodeSpec:
    return DiagnosisNodeSpec(node, "/api/v0/light/" + path if path else "", title, severity, category, advice)


FAST_DIAGNOSIS_NODES = (
    _rule("power_deviation", "power/deviation", "实测功率与额定功率不符", "high", "hardware", "先核对开关反馈和调光值，再调至全亮重新测量，检查驱动电源和灯珠。"),
    _rule("dimming_zero", "ops/dimming-zero", "调光为零仍有电流", "high", "safety", "核对调光指令和开关状态，排查触点粘连和线路漏电。"),
    _rule("lamppost_coplog", "audit/lamppost-coplog?type=2", "单灯控制器长期无上报", "medium", "records", "检查近 30 天无上报控制器的供电、通信卡和天线。"),
    _rule("rtu_energy", "", "配电箱日用电量异常波动", "high", "meter", "与前 7 天的平均用电量对比，核对电表倍率，检查是否跳闸或白天常亮。"),
    _rule("electric_mutation", "electric/mutation", "回路电流与前一天相差较大", "medium", "safety", "比对同一时段负荷，核查支路断线或新增负载。"),
    _rule("coords_quality", "quality/coords", "控制箱坐标不一致", "low", "records", "比对箱体和终端登记位置，现场复测后校正。"),
    _rule("leakage", "electric/leakage", "断电后漏电预警", "critical", "safety", "先隔离风险区域，由持证人员检测回路绝缘。"),
    _rule("cabinet_alarm", "", "配电箱当前告警", "high", "safety", "先核对告警类型和供电范围，再安排现场排查。"),
    _rule("frequent_alarm", "alarm/frequent-alarm", "支路频繁报警", "high", "safety", "比对支路重复告警，排查接触器与负载波动。"),
    _rule("short_circuit", "electric/short-circuit", "回路短路保护参数未设", "high", "safety", "按设计图纸核实保护值并登记。"),
    _rule("rating_isp", "electric/rating-isp", "回路额定电流未设", "medium", "safety", "按回路设计容量核查额定电流。"),
    _rule("reversed", "power/reversed", "主辅灯源疑似接反", "medium", "hardware", "比对两臂功率和接线标识，核实输出顺序。"),
    _rule("fault_rate", "alarm/fault-rate", "高故障率道路", "high", "hardware", "优先抽检集中故障灯具的驱动与防水情况。"),
    _rule("no_source", "audit/lamppost-info?type=4", "灯杆未关联光源", "medium", "hardware", "清点灯具数量，补填灯具信息。"),
    _rule("output_missing", "audit/lamppost-info?type=5", "单灯输出序号缺失", "low", "hardware", "对照控制器接线端子，补填灯臂输出序号。"),
    _rule("duplicate_source", "audit/lamppost-info?type=6", "灯源序号重复", "low", "hardware", "核实同杆各灯臂编号与接线对应关系。"),
    _rule("open_change", "report/open-rate-streets", "道路亮灯率明显变化", "medium", "hardware", "对照开灯计划复核暗区和灯具状态。"),
    _rule("missing_upload", "", "电表未抄表待补抄", "medium", "meter", "检查电表通信和采集模块，补抄后再核对用电变化。"),
    _rule("no_energy", "audit/rtu-energy?type=1", "终端未检出用电量", "medium", "meter", "核对电表地址和抄表间隔。"),
    _rule("branch_missing", "audit/rtu-energy?type=3", "支路未检出用电量", "medium", "meter", "检查分支计量接线和采集状态。"),
    _rule("branch_energy", "audit/rtu-energy?type=4", "支路能耗异常", "medium", "meter", "核对支路电量、互感器倍率与负荷变化。"),
    _rule("never_online", "audit/lamppost-coplog?type=1", "安装后从未上报数据", "medium", "records", "检查设备是否启用、通信卡是否激活并绑定。"),
    _rule("clock_drift", "ops/time-deviation-statistics?deviationMinutes=5", "单灯时钟偏差超过5分钟", "medium", "records", "核对昨日至今的设备时间与自动校时是否正常。"),
    _rule("pole_coords", "quality/lack-info?validateType=1", "灯杆坐标缺失", "low", "records", "到现场确认灯杆位置并补填坐标。"),
    _rule("pole_road", "quality/lack-info?validateType=2", "灯杆归属道路缺失", "low", "records", "核对杆号和供电范围，补填所属道路。"),
    _rule("duplicate_label", "quality/repeat-label?validateType=1", "灯杆编号重复", "low", "records", "核对铭牌并消除重复编号。"),
    _rule("cabinet_offline", "", "配电箱终端离线", "high", "records", "核对最近一次上报时间，检查终端供电和通信。"),
    _rule("online_change", "report/online-rate-streets", "道路设备在线率明显变化", "medium", "records", "排查集中离线区域的通信覆盖。"),
)

DIAGNOSIS_NODE_BY_KEY: dict[str, DiagnosisNodeSpec] = {spec.node: spec for spec in FAST_DIAGNOSIS_NODES}


DIMENSIONS = {
    "safety": "安全与供电隐患", "hardware": "光源与硬件衰减",
    "meter": "计量与电表健康", "records": "通信与档案完整性",
}


def health_summary(cards: list[dict[str, Any]]) -> dict[str, Any]:
    """Score risk signals, not unique assets. Missing probes never count as a clean check."""
    dimensions: list[dict[str, Any]] = []
    for category, title in DIMENSIONS.items():
        checks = [c for c in cards if c["category"] == category]
        known = [c for c in checks if c.get("available", True)]
        for c in known:
            n = c["count"]
            tier = sum(n >= threshold for threshold in (1, 10, 50, 200))
            weight = {"critical": 8, "high": 6, "medium": 4, "low": 2}[c["severity"]]
            deduction = tier * weight
            original = c.get("original_count", n)
            if 0 < n < original:
                baseline = sum(original >= threshold for threshold in (1, 10, 50, 200)) * weight
                deduction = min(deduction, max(0.1, round(baseline * n / original, 1)))
            c["deduction"] = deduction
        score = round(max(0, 100 - sum(c["deduction"] for c in known)), 1) if known else None
        dimensions.append({"category": category, "title": title, "score": score,
                           "checked": len(known), "total": len(checks)})
    scores = [d["score"] for d in dimensions if d["score"] is not None]
    overall = round(sum(scores) / 4, 1) if len(scores) == 4 else None
    if overall is not None and overall == int(overall):
        overall = int(overall)
    original_score = overall
    if any(c.get("original_count", c["count"]) != c["count"] for c in cards):
        original_score = health_summary([dict(c, count=c.get("original_count", c["count"])) for c in cards])["score"]
    grade = ("数据不足" if overall is None else "优秀" if overall >= 90 else "良好" if overall >= 75
             else "需关注" if overall >= 60 else "高风险")
    return {
        "score": overall, "original_score": original_score, "grade": grade, "dimensions": dimensions,
        "checked": sum(d["checked"] for d in dimensions), "total": len(cards),
        "rule": "每类检查从 100 分起，最低 0 分。每个检查项的异常数达到 1、10、50、200 条时各扣一档。紧急、高、中、低风险每档分别扣 8、6、4、2 分。"
                "异常减少后，按剩余比例折算原扣分，与当前档位扣分取较小值。综合分取四类评分的平均值，保留一位小数。90 分起为优秀，75 分起为良好，60 分起为需关注，低于 60 分为高风险。获取失败的检查项不扣分。",
    }


def _copy_pages(
    pages: dict[str, tuple[list[dict[str, Any]], int] | None],
) -> dict[str, tuple[list[dict[str, Any]], int] | None]:
    return {
        key: ([dict(row) for row in val[0]], val[1]) if val is not None else None
        for key, val in pages.items()
    }


class HezhouDiagnosisClient:
    """Bounded async HTTP client for ``http://10.10.50.138:5100/api/v0/light/*``."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 6.0,
        transport: httpx.AsyncBaseTransport | None = None,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        # Bound `:5100` fast-endpoint timeout so slow analytics never block live SQL views.
        self._timeout = min(max(1.0, timeout_seconds), 8.0)
        self._transport = transport
        self._cache_ttl = (45.0 if transport is None else 0.0) if cache_ttl_seconds is None else max(0.0, cache_ttl_seconds)
        self._audit_cache: tuple[float, dict[str, tuple[list[dict[str, Any]], int] | None]] | None = None
        self._audit_inflight: tuple[
            asyncio.AbstractEventLoop,
            asyncio.Task[dict[str, tuple[list[dict[str, Any]], int] | None]],
        ] | None = None
        self._client_loop: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None

    def invalidate_cache(self) -> None:
        self._audit_cache = None

    def _shared_client(self) -> httpx.AsyncClient | None:
        if self._transport is not None or not self._base_url:
            return None
        loop = asyncio.get_running_loop()
        if self._client_loop is not None:
            prev_loop, prev_client = self._client_loop
            if prev_loop is loop and not prev_client.is_closed:
                return prev_client
        client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout),
            trust_env=False,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=12),
        )
        self._client_loop = (loop, client)
        return client

    @property
    def enabled(self) -> bool:
        return bool(self._base_url)

    async def get_summary(self) -> dict[str, int] | None:
        """Fetch ``GET /api/v0/light/summary`` (`~65ms`), filtering out ``< 0`` N/A flags."""
        if not self._base_url:
            return None
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout),
                trust_env=False,
                transport=self._transport,
            ) as client:
                resp = await client.get("/api/v0/light/summary")
            if resp.status_code != 200:
                return None
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        if not isinstance(payload, dict):
            return None
        payload_dict = cast(dict[str, Any], payload)
        raw_data = payload_dict.get("data")
        if not isinstance(raw_data, dict):
            return None
        clean: dict[str, int] = {}
        for k, v in cast(dict[str, Any], raw_data).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                iv = int(v)
                if iv >= 0:
                    clean[str(k)] = iv
        return clean

    async def _fetch_page_with_client(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        page_num: int,
        page_size: int,
    ) -> tuple[list[dict[str, Any]], int] | None:
        if "abnormal-device" in path:
            return None
        params = {
            "pageNum": str(max(1, int(page_num))),
            "pageSize": str(max(1, min(int(page_size), 5000))),
        }
        endpoint, _, query = path.partition("?")
        params.update(parse_qsl(query))
        if endpoint.endswith(("/dimming-zero", "/time-deviation-statistics")):
            today = datetime.now(timezone(timedelta(hours=8))).date()
            params.update(startDate=str(today - timedelta(days=1)), endDate=str(today))
        try:
            resp = await client.get(endpoint, params=params)
            if resp.status_code != 200:
                return None
            payload = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        if not isinstance(payload, dict):
            return None
        payload_dict = cast(dict[str, Any], payload)
        raw_rows = payload_dict.get("data")
        if not isinstance(raw_rows, list):
            return None
        items = cast(list[Any], raw_rows)
        rows = [_display_row(cast(dict[str, Any], item)) for item in items if isinstance(item, dict)]
        raw_total = str(payload_dict.get("total"))
        if not raw_total.isascii() or not raw_total.isdigit():
            return None
        total = int(raw_total)
        if total < len(rows) or len(rows) != len(items) or str(payload_dict.get("pageNum", page_num)) != str(page_num):
            return None
        return rows, total

    async def get_paged(
        self,
        path: str,
        *,
        page_num: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int] | None:
        """Fetch a paged `:5100` diagnosis endpoint using camelCase ``pageNum`` & ``pageSize``."""
        if not self._base_url or "abnormal-device" in path:
            return None
        shared = self._shared_client()
        if shared is not None:
            return await self._fetch_page_with_client(shared, path, page_num=page_num, page_size=page_size)
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout),
            trust_env=False,
            transport=self._transport,
        ) as client:
            return await self._fetch_page_with_client(
                client,
                path,
                page_num=page_num,
                page_size=page_size,
            )

    async def _fetch_all_specs(
        self, specs: list[DiagnosisNodeSpec], selected: str | None,
    ) -> dict[str, tuple[list[dict[str, Any]], int] | None]:
        gate = asyncio.Semaphore(12)

        async def run_with_client(client: httpx.AsyncClient) -> dict[str, tuple[list[dict[str, Any]], int] | None]:
            async def fetch(spec: DiagnosisNodeSpec) -> tuple[list[dict[str, Any]], int] | None:
                async with gate:
                    size = 50 if selected == spec.node else 3 if spec.node == "power_deviation" else 1
                    if spec.node in METER_CHECKS:
                        size = 500
                    return await self._fetch_page_with_client(client, spec.path, page_num=1, page_size=size)

            async def bounded(spec: DiagnosisNodeSpec) -> tuple[list[dict[str, Any]], int] | None:
                try:
                    # Include queue time, allowing the heavy power_deviation scan to finish during concurrent refreshes.
                    cap = 8.0 if selected == spec.node or spec.node == "power_deviation" else 4.5
                    return await asyncio.wait_for(fetch(spec), timeout=min(self._timeout, cap))
                except asyncio.TimeoutError:
                    return None

            results = await asyncio.gather(*(bounded(s) for s in specs))
            return {spec.node: res for spec, res in zip(specs, results, strict=True)}

        shared = self._shared_client()
        if shared is not None:
            return await run_with_client(shared)
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=httpx.Timeout(self._timeout), trust_env=False, transport=self._transport,
        ) as client:
            return await run_with_client(client)

    async def get_live_node_pages(
        self, *, audit: bool = False, selected: str | None = None,
    ) -> dict[str, tuple[list[dict[str, Any]], int] | None]:
        """Use the selected page for both count and preview. Bound total wait for slow probes."""
        specs = [s for s in FAST_DIAGNOSIS_NODES if s.path and (audit or s.node in {
            "power_deviation", "dimming_zero", "lamppost_coplog", "electric_mutation", "coords_quality",
        })]
        if not self._base_url:
            return {spec.node: None for spec in specs}

        if audit and self._cache_ttl > 0:
            cached = self._audit_cache
            if cached is not None and time.monotonic() - cached[0] < self._cache_ttl:
                copied = _copy_pages(cached[1])
                if selected is not None and selected not in METER_CHECKS:
                    sel_spec = DIAGNOSIS_NODE_BY_KEY.get(selected)
                    if sel_spec is not None and sel_spec.path:
                        try:
                            copied[selected] = await asyncio.wait_for(
                                self.get_paged(sel_spec.path, page_num=1, page_size=50),
                                timeout=min(self._timeout, 8.0),
                            )
                        except asyncio.TimeoutError:
                            copied[selected] = None
                return copied

            if selected is None:
                loop = asyncio.get_running_loop()
                if self._audit_inflight is not None and self._audit_inflight[0] is loop and not self._audit_inflight[1].done():
                    base = await self._audit_inflight[1]
                    return _copy_pages(base)
                task = loop.create_task(self._fetch_all_specs(specs, None))
                self._audit_inflight = (loop, task)
                try:
                    base = await task
                finally:
                    if self._audit_inflight is not None and self._audit_inflight[1] is task:
                        self._audit_inflight = None
                if any(v is not None for v in base.values()):
                    self._audit_cache = (time.monotonic(), _copy_pages(base))
                return _copy_pages(base)

        return await self._fetch_all_specs(specs, selected)

    async def get_all_paged(
        self,
        path: str,
        *,
        page_size: int = 100,
        max_pages: int = 50,
    ) -> tuple[list[dict[str, Any]], int] | None:
        """Fetch 100% of rows across all pages for lossless `.xlsx` export."""
        if not self._base_url or "abnormal-device" in path:
            return None
        bounded_size = max(1, min(int(page_size), 5000))
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(max(self._timeout, 8.0)),
            trust_env=False,
            transport=self._transport,
        ) as client:
            first = await self._fetch_page_with_client(
                client,
                path,
                page_num=1,
                page_size=bounded_size,
            )
            if first is None:
                return None
            first_rows, total = first
            if not first_rows or len(first_rows) >= total:
                return first_rows, total

            bounded_size = min(bounded_size, len(first_rows))
            needed_pages = (total + bounded_size - 1) // bounded_size
            if needed_pages > max_pages:
                return None
            if needed_pages <= 1:
                return first_rows, total

            sem = asyncio.Semaphore(6)

            async def _load_page(pnum: int) -> list[dict[str, Any]]:
                async with sem:
                    page_res = await self._fetch_page_with_client(
                        client,
                        path,
                        page_num=pnum,
                        page_size=bounded_size,
                    )
                    return page_res[0] if page_res is not None and page_res[1] == total else []

            rest_pages = await asyncio.gather(*(_load_page(p) for p in range(2, needed_pages + 1)))
            all_rows = list(first_rows)
            for chunk in rest_pages:
                if not chunk:
                    return None
                all_rows.extend(chunk)
            return all_rows, total

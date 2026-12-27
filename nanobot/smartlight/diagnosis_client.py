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
from dataclasses import dataclass
from typing import Any, cast

import httpx


@dataclass(frozen=True)
class DiagnosisNodeSpec:
    node: str
    path: str
    title: str
    severity: str
    summary_keys: tuple[str, ...]
    default_desc: str


# Fast (< 2.0s) verified `:5100` sub-health endpoints.
FAST_DIAGNOSIS_NODES: tuple[DiagnosisNodeSpec, ...] = (
    DiagnosisNodeSpec(
        node="power_deviation",
        path="/api/v0/light/power/deviation",
        title="满亮有功功率严重偏离额定值",
        severity="high",
        summary_keys=("E1",),
        default_desc="100%调光下实测有功功率显著低于登记额定功率，疑似驱动电源或灯珠模组衰减",
    ),
    DiagnosisNodeSpec(
        node="dimming_zero",
        path="/api/v0/light/ops/dimming-zero",
        title="夜间带电期调光值为0%异常",
        severity="high",
        summary_keys=("F1",),
        default_desc="夜间亮灯时段控制器在线有电压但调光指令停留在0%，导致灯具不亮",
    ),
    DiagnosisNodeSpec(
        node="lamppost_coplog",
        path="/api/v0/light/audit/lamppost-coplog",
        title="单灯控制器长期无巡测上报",
        severity="medium",
        summary_keys=("D2_T2",),
        default_desc="单灯控制器近30天无有效巡测记录，建议排查NB-IoT/通信卡或供电",
    ),
    DiagnosisNodeSpec(
        node="rtu_energy",
        path="/api/v0/light/audit/rtu-energy",
        title="配电箱日用电量剧烈异动",
        severity="high",
        summary_keys=("A2",),
        default_desc="控制箱日抄表电量相比近期基准出现断崖跌落或异常激增",
    ),
    DiagnosisNodeSpec(
        node="electric_mutation",
        path="/api/v0/light/electric/mutation",
        title="供电回路电流日间突变",
        severity="medium",
        summary_keys=("D4_T2",),
        default_desc="同一回路连续夜间巡测电流发生显著比例突变，提示支路负载异常",
    ),
    DiagnosisNodeSpec(
        node="coords_quality",
        path="/api/v0/light/quality/coords",
        title="控制箱空间坐标缺失或越界",
        severity="low",
        summary_keys=("B1",),
        default_desc="控制箱登记经纬度缺失或偏离贺州辖区范围，需现场复核补录",
    ),
)

DIAGNOSIS_NODE_BY_KEY: dict[str, DiagnosisNodeSpec] = {spec.node: spec for spec in FAST_DIAGNOSIS_NODES}


class HezhouDiagnosisClient:
    """Bounded async HTTP client for ``http://10.10.50.138:5100/api/v0/light/*``."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 6.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        # Bound `:5100` fast-endpoint timeout so slow analytics never block live SQL views.
        self._timeout = min(max(1.0, timeout_seconds), 8.0)
        self._transport = transport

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
            "pageSize": str(max(1, min(int(page_size), 100))),
        }
        endpoint = path if path.startswith("/") else f"/{path}"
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
        rows = [cast(dict[str, Any], item) for item in items if isinstance(item, dict)]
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

    async def get_live_node_pages(self) -> dict[str, tuple[list[dict[str, Any]], int] | None]:
        """Fetch live ``total`` counts for all non-SQL `:5100` nodes concurrently (bypassing stale `/summary` cache)."""
        target_specs = [spec for spec in FAST_DIAGNOSIS_NODES if spec.node != "rtu_energy"]
        if not self._base_url:
            return {spec.node: None for spec in target_specs}

        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout),
            trust_env=False,
            transport=self._transport,
        ) as client:
            results = await asyncio.gather(
                *(
                    self._fetch_page_with_client(
                        client,
                        spec.path,
                        page_num=1,
                        page_size=3 if spec.node == "power_deviation" else 1,
                    )
                    for spec in target_specs
                )
            )
        return {spec.node: res for spec, res in zip(target_specs, results, strict=False)}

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
        bounded_size = max(1, min(int(page_size), 100))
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

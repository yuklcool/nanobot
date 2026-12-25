"""Explicit field allowlists between authorized tool output and public UI data."""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from nanobot.config_base import Base

ShortText = Annotated[str, Field(max_length=256)]
Cell = ShortText | bool | int | Annotated[float, Field(allow_inf_nan=False)] | None


class TableAdapterConfig(Base):
    title: Annotated[str, Field(min_length=1, max_length=160)]
    result_format: Literal["records", "sql_readonly"] = "records"
    records_key: Annotated[str, Field(max_length=128)] = "records"
    id_field: Annotated[str, Field(min_length=1, max_length=128)] | None = "id"
    columns: Annotated[dict[str, str], Field(min_length=1, max_length=32)]
    max_rows: Annotated[int, Field(ge=1, le=50)] = 50

    @model_validator(mode="after")
    def valid_columns(self) -> TableAdapterConfig:
        if self.result_format != "sql_readonly" and len(self.columns) > 8:
            raise ValueError("display records support at most eight columns")
        if any(not key or len(key) > 128 or not label or len(label) > 160
               for key, label in self.columns.items()):
            raise ValueError("invalid display columns")
        return self


LightingAction = Literal["lamp_evidence", "daily_energy", "none"]
_RATE_LABELS = {"单灯亮灯率(%)", "单灯在线率(%)", "亮灯率(%)", "在线率(%)"}
_ENERGY_LABEL = "期间用电量(kwh)"
_SCOPE_LABELS = {"道路", "道路名称", "道路编号", "区域", "控制箱编号", "rtu编号"}


def is_lighting_scope(label: str) -> bool:
    return unicodedata.normalize("NFKC", label).casefold() in _SCOPE_LABELS


def _lighting_metric(value: Cell) -> int | float | Decimal | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value.strip()):
        # The SQL service serializes DECIMAL columns as strings.
        return Decimal(value.strip())
    return None


def lighting_summary_action(columns: dict[str, str], values: dict[str, Cell]) -> LightingAction | None:
    fields = {unicodedata.normalize("NFKC", label).casefold(): values[key] for key, label in columns.items()}
    rates = fields.keys() & _RATE_LABELS
    if not rates and _ENERGY_LABEL not in fields:
        return None
    scopes = fields.keys() & _SCOPE_LABELS
    if (not scopes or scopes == {"区域"} or len(fields) != len(columns)
            or fields.keys() - _SCOPE_LABELS - _RATE_LABELS - {_ENERGY_LABEL}
            or any(type(fields[k]) not in (str, int) or str(fields[k]).strip() in {"", "合计", "总计", "全部"}
                   for k in scopes)):
        return "none"
    if _ENERGY_LABEL in fields:
        energy = _lighting_metric(fields[_ENERGY_LABEL])
        if not rates and energy is not None and energy >= 0:
            return "daily_energy"
        return "none"
    if not scopes & {"道路", "道路名称", "道路编号"}:
        return "none"
    for key in rates:
        rate = _lighting_metric(fields[key])
        if rate is not None and 0 <= rate < 100:
            return "lamp_evidence"
    return "none"


class DisplayRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: Annotated[str, Field(min_length=1, max_length=128)]
    values: dict[str, Cell]
    alarm_action: Literal["details", "analyze"] | None = Field(default=None, exclude_if=lambda value: value is None)
    lighting_action: LightingAction | None = Field(default=None, exclude_if=lambda value: value is None)


class SessionQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    query: Annotated[str, Field(min_length=1, max_length=500)]
    exclude_session_key: Annotated[str, Field(min_length=1, max_length=512)]
    session_keys: Annotated[list[Annotated[str, Field(min_length=1, max_length=512)]], Field(max_length=5)] | None = None


class SessionDetailMessage(BaseModel):
    model_config = ConfigDict(strict=True)
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(max_length=4002)]


class SessionDetail(BaseModel):
    model_config = ConfigDict(strict=True)
    title: Annotated[str, Field(max_length=160)]
    messages: Annotated[list[SessionDetailMessage], Field(max_length=8)]


class DisplayTable(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    data_ref: Annotated[str, Field(min_length=1, max_length=128)]
    title: Annotated[str, Field(min_length=1, max_length=160)]
    columns: Annotated[dict[str, str], Field(min_length=1, max_length=8)]
    rows: Annotated[list[DisplayRow], Field(max_length=50)]
    source_tool: str
    source_call_id: str
    captured_at: float
    total_rows: Annotated[int, Field(ge=0)] = 0
    source_truncated: bool = False
    session_query: SessionQuery | None = None

    @field_validator("rows")
    @classmethod
    def alarm_row_actions(cls, rows: list[DisplayRow], info: ValidationInfo) -> list[DisplayRow]:
        # The lighting adapter exposes these labels even when a report projects only its alarm type.
        columns = info.data.get("columns", {})
        labels = {key: label.casefold() for key, label in columns.items()}
        for index, row in enumerate(rows):
            fields = {labels[key] for key, value in row.values.items()
                      if key in labels and value is not None and str(value).strip()}
            alarm_type = bool(fields & {"报警类型", "alarm type"})
            event_id = bool(fields & {"报警编号", "报警id", "alarm id"})
            event_time = bool(fields & {"报警时间", "alarm time"})
            device = bool(fields & {"rtu编号", "灯杆编号", "设备编号", "回路编号", "device id"})
            grouped = bool(fields & {"报警条数", "报警数量", "alarm count", "数量", "占比", "count", "share"})
            location = bool(fields & {"道路", "道路名称", "控制箱", "控制箱编号", "rtu编号", "road", "controller"})
            alarm_count = bool(fields & {"报警条数", "报警数量", "alarm count"})
            action = None
            if (event_id or (event_time and device)) and not grouped:
                action = "analyze"
            elif alarm_type or (location and alarm_count):
                action = "details"
            if action != row.alarm_action:
                rows[index] = row.model_copy(update={"alarm_action": action})
        return rows

    def descriptor(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "data_ref": self.data_ref, "title": self.title,
            "columns": dict(self.columns), "row_count": len(self.rows),
            "total_rows": self.total_rows,
            "source_truncated": self.source_truncated,
            "source_tool": self.source_tool, "captured_at": self.captured_at,
            "numeric_columns": [key for key in self.columns if self.rows
                                and any(type(row.values.get(key)) in (int, float) for row in self.rows)
                                and all(row.values.get(key) is None or type(row.values.get(key)) in (int, float) for row in self.rows)],
            "category_columns": [key for key in self.columns if self.rows
                                 and all(type(row.values.get(key)) in (str, int, float) for row in self.rows)],
        }
        if self.session_query is not None:
            result["search_query"] = self.session_query.query
            result["selection_applied"] = self.session_query.session_keys is not None
        return result


def capture_table(
    config: TableAdapterConfig, *, tool_name: str, call_id: str, result: object,
) -> DisplayTable:
    if not isinstance(result, str) or len(result.encode("utf-8")) > 256 * 1024:
        raise ValueError("display adapter requires bounded JSON text")
    parsed: JsonValue = TypeAdapter(JsonValue).validate_json(result)
    source_truncated = False
    if config.result_format == "sql_readonly":
        if not isinstance(parsed, dict) or parsed.get("ok") is not True:
            raise ValueError("display SQL query did not succeed")
        meta = parsed.get("meta")
        truncated = meta.get("truncated") if isinstance(meta, dict) else None
        if not isinstance(truncated, bool):
            raise ValueError("display SQL result requires truncation metadata")
        source_truncated = truncated
        records: object = parsed.get("rows")
    else:
        truncated = parsed.get("truncated") if isinstance(parsed, dict) else None
        if isinstance(truncated, bool):
            source_truncated = truncated
        records = parsed.get(config.records_key) if isinstance(parsed, dict) and config.records_key else parsed
    if not isinstance(records, list):
        raise ValueError("display records must be an array")
    columns = config.columns
    if not records and len(columns) > 8:
        # An empty SQL result has no projected column names.
        raise ValueError("empty SQL result has no display projection")
    if config.result_format == "sql_readonly" and records:
        if not isinstance(records[0], dict):
            raise ValueError("display record must be an object")
        columns = {key: label for key, label in columns.items() if key in records[0]}
        if not columns:
            raise ValueError("display SQL result has no allowed columns")
        if len(columns) > 8:
            raise ValueError("SQL display projection exceeds eight columns")
    rows: list[DisplayRow] = []
    seen: set[str] = set()
    for index, raw in enumerate(records[:config.max_rows]):
        if not isinstance(raw, dict):
            raise ValueError("display record must be an object")
        if any(key not in raw for key in columns):
            raise ValueError("display field missing")
        # Snapshot IDs address captured rows only; they never identify a live resource.
        identity = raw.get(config.id_field) if config.id_field is not None else f"row_{index + 1}"
        if not isinstance(identity, str) or identity in seen:
            raise ValueError("display IDs must be unique strings")
        seen.add(identity)
        # JSON numbers beyond JavaScript's safe integer range lose digits in
        # transit. Keep their exact decimal representation as literal cells.
        values = {key: str(value) if type(value) is int and abs(value) > 2**53 - 1 else value
                  for key in columns for value in [raw.get(key)]}
        row = DisplayRow.model_validate({"id": identity, "values": values})
        action = lighting_summary_action(columns, row.values)
        if action is not None:
            # An unregistered grouping dimension cannot safely be carried into a drill-down.
            # A records adapter's row identity is not a grouping dimension.
            identity_key: set[str] = {config.id_field} if config.result_format == "records" and config.id_field else set()
            row = row.model_copy(update={"lighting_action": action if raw.keys() - identity_key == columns.keys() else "none"})
        rows.append(row)
    data_ref = "data_" + hashlib.sha256(f"{tool_name}:{call_id}".encode()).hexdigest()[:24]
    table = DisplayTable(data_ref=data_ref, title=config.title, columns=columns,
                         rows=rows, source_tool=tool_name, source_call_id=call_id, captured_at=time.time(),
                         total_rows=len(records), source_truncated=source_truncated)
    if len(table.model_dump_json().encode()) > 64 * 1024:
        raise ValueError("display table exceeds size budget")
    return table

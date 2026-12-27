"""Validated local maintenance actions shared by the canvas and conversation tools."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

if TYPE_CHECKING:
    from nanobot.smartlight.ops_ledger import SmartLightOpsLedger

Status = Literal["pending", "in_progress", "verified", "closed"]
OrderId = Annotated[str, Field(pattern=r"^WO-[0-9]{8}-[0-9]{3,12}$")]
Short = Annotated[str, Field(max_length=160)]
Text = Annotated[str, Field(max_length=2000)]
Crew = Annotated[str, Field(min_length=1, max_length=60)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class WorkQuery(Request):
    status: Status | None = None
    query: Short = ""


class CreateOrder(Request):
    action: Literal["create"]
    source_kind: Literal["alarm_cluster", "pole", "cabinet", "subhealth", "manual"] = "manual"
    source_ref: str = Field(default="", max_length=401)
    title: str = Field(min_length=1, max_length=240)
    road: Short = ""
    cabinet_code: Short = ""
    pole_code: Short = ""
    lng: float | None = Field(default=None, ge=-180, le=180)
    lat: float | None = Field(default=None, ge=-90, le=90)
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    diagnosis: Text = ""
    suggested_parts: str = Field(default="", max_length=500)
    crew: Crew = "待指派"
    note: Text = ""

    @model_validator(mode="after")
    def check_source(self) -> CreateOrder:
        if (self.lng is None) != (self.lat is None):
            raise ValueError("请同时提供经纬度")
        if self.source_kind == "pole":
            self.source_ref = self.pole_code or self.source_ref
        elif self.source_kind == "cabinet":
            self.source_ref = self.cabinet_code or self.source_ref
        elif self.source_kind == "manual" and not self.source_ref:
            self.source_ref = self.pole_code or self.cabinet_code or self.road + "/" + self.title
        if not self.source_ref:
            raise ValueError("请提供工单关联对象")
        if not self.suggested_parts:
            if self.pole_code:
                self.suggested_parts = "LED 驱动电源、光源、单灯控制器"
            elif self.cabinet_code:
                self.suggested_parts = "交流接触器、空开、互感器"
        return self


class UpdateOrder(Request):
    action: Literal["update_status"]
    order_id: OrderId
    status: Status | None = None
    crew: Crew | None = None
    note: Text | None = None
    revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_update(self) -> UpdateOrder:
        if self.status is None and self.crew is None and self.note is None:
            raise ValueError("缺少工单更新内容")
        return self


class DeleteOrder(Request):
    action: Literal["delete"]
    order_id: OrderId
    revision: int | None = Field(default=None, ge=1)


class CreateNote(Request):
    action: Literal["create"]
    shift_type: Literal["白班", "夜班", "交接提醒"] = "交接提醒"
    author: Crew = "当班值班长"
    content: str = Field(min_length=1, max_length=1000)
    pinned: bool = False


class ChangeNote(Request):
    action: Literal["toggle_pin", "delete"]
    note_id: str = Field(pattern=r"^SN-[a-f0-9]{32}$")


OrderAction = Annotated[CreateOrder | UpdateOrder | DeleteOrder, Field(discriminator="action")]
NoteAction = Annotated[CreateNote | ChangeNote, Field(discriminator="action")]
ORDER_ACTION = TypeAdapter(OrderAction)
NOTE_ACTION = TypeAdapter(NoteAction)


class LocalMaintenance:
    """Local records only. No path to the device or alarm write clients."""

    _ledger: SmartLightOpsLedger

    async def get_canvas_work_orders(self, req: WorkQuery) -> dict[str, Any]:
        return await asyncio.to_thread(self._ledger.work_orders, status=req.status, query=req.query)

    async def act_canvas_work_order(self, req: OrderAction) -> dict[str, Any]:
        return await asyncio.to_thread(self._ledger.act_work_order, req)

    async def act_canvas_shift_note(self, req: NoteAction) -> dict[str, Any]:
        return await asyncio.to_thread(self._ledger.act_shift_note, req)

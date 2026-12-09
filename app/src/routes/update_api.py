"""In-app self-update HTTP routes."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field


class UpdateConfigEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_check: bool | None = None
    check_interval_hours: int | None = Field(default=None, ge=1, le=720)
    channel: Literal["stable", "test"] | None = None


def create_update_router(get_updater):
    router = APIRouter()

    def updater():
        current = get_updater()
        if current is None:
            raise HTTPException(503, "更新服务尚未准备好")
        return current

    @router.get("/api/update")
    def update_status():
        return updater().snapshot()

    @router.patch("/api/update/config")
    @router.post("/api/update/config")
    def update_config(edit: UpdateConfigEdit):
        if edit.auto_check is None and edit.check_interval_hours is None and edit.channel is None:
            raise HTTPException(422, "请选择要修改的更新设置")
        try:
            updater().save_config(
                auto_check=edit.auto_check,
                check_interval_hours=edit.check_interval_hours,
                channel=edit.channel,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return updater().snapshot()

    @router.post("/api/update/check")
    def check_updates():
        return updater().check_now()

    @router.post("/api/update/download")
    def start_download():
        try:
            return updater().start_download()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/update/cancel")
    def cancel_download():
        return updater().cancel_download()

    @router.post("/api/update/apply")
    def apply_update():
        try:
            return updater().apply_now()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/update/dismiss-result")
    def dismiss_result():
        return updater().dismiss_last_result()

    return router

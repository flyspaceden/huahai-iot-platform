"""保险公司查看接口：地块相机照片（大屏看相机照片 Task 5）。经 insurer_api.Ctx 取身份、开查看事务。

能看 = 地块在这家保险公司某条有效授权里，且（这条授权勾了 CAMERA 或这家保险公司的总开关已开）；
这套判断在库函数 insurer_visible_units（迁移 148）里，这里只按种类 CAMERA 走 ctx.unit。看不了一律 404。
只给视角名、编号、拍照时间、图片编号（camera_reads 的投影）；不给相机地址、型号、相机编号、盒子。
图片经 insurer_media 的文件凭据与下载（种类 CAMERA，按照片所在地块判断）。"""

from __future__ import annotations

from uuid import UUID

from fastapi import Query, Request

from . import camera_reads


def install(router, ctx):
    @router.get("/insurer/units/{unit_id}/cameras")
    def insurer_cameras(request: Request, unit_id: UUID):
        return ctx.unit(request, unit_id, "CAMERA", lambda tx: {"views": camera_reads.views(tx, unit_id)})

    @router.get("/insurer/units/{unit_id}/cameras/{view_id}/photos")
    def insurer_camera_photos(
        request: Request, unit_id: UUID, view_id: UUID,
        before: str | None = Query(None, max_length=200), limit: int = Query(12, ge=1, le=50),
    ):
        return ctx.unit(
            request, unit_id, "CAMERA",
            lambda tx: camera_reads.photos(tx, unit_id, view_id, before=before, limit=limit),
        )

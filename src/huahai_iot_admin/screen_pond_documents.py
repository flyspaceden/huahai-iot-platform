"""已发布塘口的资料目录和原件；复用既有资料关联、基地共享阅读及媒体授权。"""

from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
from uuid import UUID
import re

from huahai_iot_farm import lab_documents, media, quality_reports
from huahai_iot_farm.repository import fail, items

from .screen_ponds import _actor, _context

TYPES = {"application/pdf": (".pdf",), "image/jpeg": (".jpg", ".jpeg"), "image/png": (".png",)}


def filename(value, title, content_type):
    name = str(value or title or "检测资料").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(char for char in name if ord(char) >= 32 and char not in "\x7f\r\n").strip()[:280]
    if not name:
        name = "检测资料"
    if not name.lower().endswith(TYPES[content_type]):
        name += TYPES[content_type][0]
    return name


def _run(service, user, station, operation):
    actor = _actor(service, user, station)
    # 大屏读取事务：只看大屏的人 / 大屏幕账号在这里能只读本基地塘口的化验单（见 quality_reports.read_scope_sql）
    options = {"screen_account": True} if actor.get("screen_account") else {"screen_surface": True}
    return service.repository.run(
        actor["user_id"], station.organization_id, operation, read_only=True,
        admin_id=user.user_id, iam_stations=actor["iam_stations"], **options,
    )


def _rows(tx, unit_id):
    """本塘大屏资料：公司级、塘当前基地的基地级、本塘塘级（含 v1/v2 塘快照核对），再叠加三层可见。
    调用前须设好 tx.pagination。"""
    scope, scope_args = quality_reports.lab_visibility_sql(tx, "d")
    return tx.page(
        f"""SELECT d.document_id,d.title,d.current_version AS version,d.current_version,d.created_at,
        d.category,d.scope_level,d.valid_until,
        v.asset_id,v.payload->>'filename' AS filename,a.content_type,a.byte_size,a.sha256
        FROM farm.lab_documents d JOIN farm.lab_document_versions v
        ON v.organization_id=d.organization_id AND v.document_id=d.document_id AND v.version=d.current_version
        JOIN farm.media_assets a ON a.organization_id=v.organization_id AND a.asset_id=v.asset_id
        WHERE d.organization_id=%s AND d.status='ACTIVE' AND {quality_reports.pond_documents_sql("d")}
        AND ({scope})
        AND a.upload_state='VERIFIED' AND a.upload_purpose='LAB_REPORT'
        AND a.content_type IN ('application/pdf','image/jpeg','image/png')
        ORDER BY d.created_at DESC,d.document_id DESC""",
        (tx.org, str(unit_id), *scope_args), id_key="document_id",
    )


def list_documents(service, user, station, revision_id, unit_id, *, page_key, cursor=None, limit=20):
    def read(tx):
        frame, _, _, _ = _context(tx, user, station, revision_id, unit_id, ("POND", "FIELD"))
        quality_reports.require_any(tx, {"lab.read", "lab.edit"})
        tx.pagination = (page_key, cursor, limit, {"screen_scope": frame["scope_fingerprint"], "unit_id": str(unit_id)})
        rows = _rows(tx, unit_id)
        result = items(rows)
        result["items"] = [{
            **row,
            "valid_until": row["valid_until"].isoformat() if row.get("valid_until") else None,
            "filename": filename(row["filename"], row["title"], row["content_type"]),
            "download_path": (
                f"/screens/{station.station_id}/ponds/{unit_id}/documents/{row['document_id']}"
                f"/versions/{row['version']}/original"
            ),
        } for row in rows]
        return {**frame, "unit_id": str(unit_id), "read_only": True, **result}

    return _run(service, user, station, read)


def original_metadata(service, user, station, revision_id, unit_id, document_id, version):
    def read(tx):
        frame, _, chosen, _ = _context(tx, user, station, revision_id, unit_id, ("POND", "FIELD"))
        document = lab_documents.authorize_document_read(tx, document_id)
        if document["status"] != "ACTIVE":
            fail()
        if (document.get("scope_level") or "UNIT") == "UNIT":
            if str(unit_id) not in set(map(str, document["unit_ids"])):
                fail()
        elif not tx.one(
            f"SELECT 1 FROM farm.lab_documents d WHERE d.organization_id=%s AND d.document_id=%s "
            f"AND {quality_reports.pond_documents_sql('d', payload_check=False)}",
            (tx.org, document_id, str(unit_id)),
        ):
            # 公司级 / 基地级：按塘当前所属基地判断这口塘是否应列出它
            fail()
        row = tx.one(
            "SELECT * FROM farm.lab_document_versions WHERE organization_id=%s AND document_id=%s AND version=%s",
            (tx.org, document_id, version),
        )
        if not row:
            fail()
        payload = row["payload"]
        # 所读版本也按保存时的归属快照核对：公司级不限塘；基地级须含这口塘当前基地；
        # 塘级（含旧版本）按批次覆盖的明确快照，不按现在的流转关系猜测旧文件归属。
        saved_scope = payload.get("scope_level") or "UNIT"
        if saved_scope == "STATION":
            if str(chosen["station_id"]) not in set(map(str, payload.get("station_ids") or [])):
                fail()
        elif saved_scope != "COMPANY":
            bound = payload.get("unit_ids")
            if not bound and payload.get("schema_version") in (None, 1):
                bound = [payload["unit_id"]] if payload.get("unit_id") else []
            if not isinstance(bound, list) or str(unit_id) not in set(map(str, bound)):
                fail()
        asset = media.asset_access(tx, row["asset_id"], purpose="DOWNLOAD")
        if asset.get("upload_purpose") != "LAB_REPORT" or asset.get("content_type") not in TYPES:
            fail()
        size, digest = asset.get("byte_size"), asset.get("sha256")
        if type(size) is not int or not 0 < size <= media.MAX_BYTES or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            fail("DEPENDENCY_NOT_READY", "原件校验信息不完整，请联系公司管理员", 409)
        return {
            **frame, "unit_id": str(unit_id), "document_id": str(document_id), "version": version,
            "current_version": document["current_version"], "asset_id": str(asset["asset_id"]),
            "filename": filename(payload.get("filename"), payload.get("title") or document["title"], asset["content_type"]),
            "content_type": asset["content_type"], "byte_size": size, "sha256": digest,
        }

    return _run(service, user, station, read)


def original_bytes(service, metadata):
    path = Path(service.private_storage_root) / str(UUID(metadata["asset_id"]))
    if path.is_symlink() or not path.is_file():
        fail("DEPENDENCY_NOT_READY", "原件暂不可用，请联系公司管理员", 409)
    try:
        with path.open("rb") as source:
            content = source.read(metadata["byte_size"] + 1)
    except OSError:
        fail("DEPENDENCY_NOT_READY", "原件暂不可读取，请稍后重试", 409)
    if len(content) != metadata["byte_size"] or sha256(content).hexdigest() != metadata["sha256"]:
        fail("MEDIA_INTEGRITY_FAILED", "原件校验不一致，请联系公司管理员", 409)
    return content


def original_headers(metadata):
    return {
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(metadata["filename"], safe=""),
        "X-Screen-Scope-Fingerprint": metadata["scope_fingerprint"],
        "X-Screen-Organization-Id": metadata["organization_id"],
        "X-Screen-Station-Id": metadata["station_id"], "X-Screen-Unit-Id": metadata["unit_id"],
        "X-Document-Id": metadata["document_id"], "X-Document-Version": str(metadata["version"]),
        "X-Document-Current-Version": str(metadata["current_version"]),
        "X-Asset-Id": metadata["asset_id"], "X-Content-SHA256": metadata["sha256"],
    }

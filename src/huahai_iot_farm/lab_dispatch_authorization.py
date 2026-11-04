"""后台受理记录：只封存公司已授权的原件，不表示已允许或已经外发。"""

from .repository import fail


def issue(tx, job, document_version):
    if not getattr(tx, "lab_dispatch_authority", False) or job is None:
        return
    tx.require("lab.edit")
    if not tx.one(
        "SELECT CASE WHEN to_regrole('huahai_lab_api_authority') IS NULL THEN false "
        "ELSE pg_has_role(session_user,to_regrole('huahai_lab_api_authority'),'MEMBER') END "
        "AND to_regclass('farm.lab_dispatch_authorizations') IS NOT NULL AS allowed"
    )["allowed"]:
        fail("DEPENDENCY_NOT_READY", "后台资料受理身份未配置，资料尚未提交", 503)
    acceptor = tx.one("SELECT status FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    if not acceptor or acceptor["status"] != "ACTIVE":
        fail("AUTH_REQUIRED", "当前账号已停用，资料尚未提交", 401)
    evidence = job.get("source_evidence") or {}
    if not evidence.get("evidence_sha256"):
        fail("DEPENDENCY_NOT_READY", "原件证据尚未就绪，资料尚未提交", 409)
    from .lab_documents import _document, _write_units

    document = _document(tx, job["document_id"], lock=True)
    _write_units(tx, document["unit_ids"])
    # 重试由原业务命令回执处理；相同任务的新人工版本追加受理历史。
    tx.insert("lab_dispatch_authorizations", {
        "organization_id": tx.org, "job_id": job["job_id"], "document_id": job["document_id"],
        "accepted_version": document_version, "source_generation": job["source_generation"],
        "source_asset_id": job["source_asset_id"], "source_sha256": job["source_sha256"],
        "byte_size": job["byte_size"], "content_type": job["content_type"],
        "evidence_sha256": evidence["evidence_sha256"], "unit_ids": document["unit_ids"],
        "accepted_by": tx.actor,
    })

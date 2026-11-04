"""只读取独立出口回执；普通任务的旧缓存不是图片识别来源。"""

from . import lab_documents

PROFILE = "LAB_VERIFIED_FIELDS_V1"


def read(tx, job_id):
    if not getattr(tx, "lab_dispatch_receipts", False):
        return None
    return tx.one("SELECT * FROM farm.lab_dispatch_receipt(%s,%s)", (tx.org, job_id))


def preparation(tx, job_id):
    if not getattr(tx, "lab_dispatch_receipts", False):
        return None
    return tx.one("SELECT * FROM farm.lab_dispatch_preflight_state(%s,%s)", (tx.org, job_id))


def for_document(tx, document_id, asset_id):
    if not document_id or not getattr(tx, "lab_dispatch_receipts", False):
        return None
    document = lab_documents.authorize_document_read(tx, document_id)
    current = lab_documents._current_payload(tx, document)
    if not current.get("source"):
        return None
    job = tx.one(
        "/*lab_v2:source_job*/ SELECT * FROM farm.lab_extraction_jobs WHERE organization_id=%s "
        "AND document_id=%s AND source_generation=%s AND extractor_profile=%s",
        (tx.org, document_id, current["source"]["generation"], current["source"].get("extractor_profile")),
    )
    if not job or str(job["source_asset_id"]) != str(asset_id):
        return None
    lab_documents._current_source(tx, document, job)
    return read(tx, job["job_id"])


def require_contract(connection):
    ready = connection.execute(
        "SELECT to_regprocedure('farm.lab_dispatch_receipt(uuid,uuid)') IS NOT NULL "
        "AND to_regprocedure('farm.lab_dispatch_in_flight(uuid)') IS NOT NULL "
        "AND to_regprocedure('farm.lab_dispatch_preflight_state(uuid,uuid)') IS NOT NULL "
        "AND has_function_privilege(current_user,"
        "to_regprocedure('farm.lab_dispatch_preflight_state(uuid,uuid)'),'EXECUTE') "
        "AND has_function_privilege(current_user,to_regprocedure('farm.lab_dispatch_receipt(uuid,uuid)'),"
        "'EXECUTE') AND (SELECT count(*)=2 FROM pg_class c WHERE c.oid IN "
        "(to_regclass('farm.lab_dispatch_attempts'),to_regclass('farm.lab_dispatch_receipts')) "
        "AND c.relrowsecurity AND c.relforcerowsecurity AND EXISTS(SELECT 1 FROM pg_trigger t "
        "WHERE t.tgrelid=c.oid AND t.tgname='immutable_history' AND NOT t.tgisinternal "
        "AND t.tgenabled IN('O','A') AND t.tgfoid=to_regprocedure('farm.reject_history_mutation()')) "
        "AND NOT has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE') "
        "AND NOT has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE'))"
    ).fetchone()[0]
    if ready is not True:
        raise RuntimeError("识别回执的独立来源或数据库保护未就绪")

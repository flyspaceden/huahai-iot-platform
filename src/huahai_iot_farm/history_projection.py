"""历史索引薄适配；沿用调用方功能门禁和SQL里的当前公司/塘权限。"""

import psycopg
from psycopg.types.json import Jsonb

from .repository import fail

TRIAL_UNIT_ID = "1327ab79-6d23-4164-8217-cd583fa8b3cf"

CATALOG_SIGNATURE = "farm.history_index_catalog(uuid,bigint,bigint)"
SERIES_SIGNATURE = (
    "farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,"
    "uuid,uuid,text,integer,text,boolean)"
)
SERIES_PAGE_SIGNATURE = (
    "farm.history_index_series_page(uuid,integer,bigint,bigint,boolean,uuid,text,"
    "uuid,uuid,text,integer,text,boolean,text,integer,boolean,jsonb)"
)
REQUEST_SIGNATURE = "farm.history_request_window(uuid,bigint,bigint)"
EXACT_SERIES_SIGNATURE = "farm.iot_unit_indexed_source_telemetry(uuid,jsonb,bigint,bigint,integer)"
STATES = {"READY", "BUILDING", "STALE", "CONTRACT_MISMATCH", "UNAVAILABLE"}


def complete_items(result):
    if result["state"] == "READY":
        return result["items"]
    if result["state"] == "UNAVAILABLE" and result.get("reason_code") == "HISTORY_INDEX_NOT_INSTALLED":
        return None
    updating = result["state"] in {"BUILDING", "STALE"}
    fail("HISTORY_INDEX_UPDATING" if updating else "HISTORY_INDEX_UNAVAILABLE",
         "历史资料正在更新，请稍后重试" if updating else "历史资料暂不可用，请稍后重试", 503)


def _rpc_one(tx, statement, parameters):
    try:
        return tx.one(statement, parameters)
    except psycopg.errors.RaiseException as error:
        if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
            fail()
        if error.diag.message_primary == "HUAI_REASON:VALIDATION_FAILED":
            fail("VALIDATION_FAILED", "历史查询范围无效", 422)
        raise


def _valid_contract(value):
    contract = value.get("contract_hash")
    return (
        isinstance(contract, str)
        and len(contract) == 64
        and all(char in "0123456789abcdef" for char in contract)
    )


def _read(tx, signature, statement, parameters, maximum, request_context):
    available = tx.one("SELECT to_regprocedure(%s) IS NOT NULL AS available", (signature,))
    if not available or available.get("available") is not True:
        return {"state": "UNAVAILABLE", "items": [], "reason_code": "HISTORY_INDEX_NOT_INSTALLED"}
    row = _rpc_one(tx, statement, parameters)
    value = row.get("value") if isinstance(row, dict) else None
    if not isinstance(value, dict) or value.get("state") not in STATES:
        fail("HISTORY_INDEX_RESPONSE_INVALID", "历史索引返回格式不完整", 503)
    items = value.get("items")
    if not isinstance(items, list) or len(items) > maximum:
        fail("HISTORY_INDEX_RESPONSE_INVALID", "历史索引返回内容不完整", 503)
    if value["state"] != "READY" and items:
        fail("HISTORY_INDEX_RESPONSE_INVALID", "历史索引尚未完成，不能显示为完整结果", 503)
    if value["state"] == "UNAVAILABLE" and value.get("reason_code") == "HISTORY_INDEX_NOT_INSTALLED":
        fail("HISTORY_INDEX_RESPONSE_INVALID", "已安装的历史索引不能声明为未安装", 503)
    if value["state"] == "READY" and not _valid_contract(value):
        fail("HISTORY_INDEX_RESPONSE_INVALID", "历史索引依据版本缺失", 503)
    if value["state"] == "BUILDING" and value.get("reason_code") == "HISTORY_INDEX_MISSING_COVERAGE":
        writable = tx.one("SELECT current_setting('transaction_read_only')='off' AS writable")
        if writable and writable.get("writable") is True:
            request_available = tx.one(
                "SELECT to_regprocedure(%s) IS NOT NULL AS available", (REQUEST_SIGNATURE,)
            )
            if request_available and request_available.get("available") is True:
                # SQL再次按当前actor/公司/塘核权；这里只排派生任务，不写投影。
                # 调用方须正常提交UPDATING响应，不能随后抛错回滚这次排队。
                tx.one("SELECT farm.history_request_window(%s,%s,%s) AS queued", request_context)
        elif (
            hasattr(tx, "history_bootstrap_requests") and request_context not in tx.history_bootstrap_requests
        ):
            # 长读结束后由调用方在独立短事务重新核权、排队。
            tx.history_bootstrap_requests.append(request_context)
    return {key: value[key] for key in ("state", "items", "contract_hash", "reason_code") if key in value}


def request_window(tx, unit_id, since_ms, until_ms):
    """只排派生任务；调用方须在新的短事务重新核对当前权限。"""
    available = tx.one("SELECT to_regprocedure(%s) IS NOT NULL AS available", (REQUEST_SIGNATURE,))
    if not available or available.get("available") is not True:
        fail("HISTORY_INDEX_UNAVAILABLE", "历史初始化暂不可用，请稍后重试", 503)
    row = _rpc_one(
        tx, "SELECT farm.history_request_window(%s,%s,%s) AS queued", (unit_id, since_ms, until_ms)
    )
    if not isinstance(row, dict) or type(row.get("queued")) is not int or row["queued"] < 0:
        fail("HISTORY_INDEX_RESPONSE_INVALID", "历史初始化返回格式不完整", 503)
    if row["queued"] == 0:
        # 0也可能表示合同失配。只探同塘1ms子窗，不重读整个历史范围。
        probe = _rpc_one(
            tx, "SELECT farm.history_index_catalog(%s,%s,%s) AS value", (unit_id, since_ms, since_ms + 1)
        )
        value = probe.get("value") if isinstance(probe, dict) else None
        if not isinstance(value, dict) or value.get("state") not in STATES:
            fail("HISTORY_INDEX_RESPONSE_INVALID", "历史初始化依据格式不完整", 503)
        if value["state"] not in {"READY", "BUILDING", "STALE"}:
            fail("HISTORY_INDEX_UNAVAILABLE", "历史初始化依据暂不可用，请稍后重试", 503)
        items = value.get("items")
        if (
            not _valid_contract(value)
            or not isinstance(items, list)
            or len(items) > 1000
            or (value["state"] != "READY" and items)
        ):
            fail("HISTORY_INDEX_RESPONSE_INVALID", "历史初始化依据格式不完整", 503)
    return row["queued"]


def read_catalog(tx, unit_id, since_ms, until_ms):
    """READY才可解包items；其余状态交给现有页面的局部重试/显式canonical回退。"""
    return _read(
        tx,
        CATALOG_SIGNATURE,
        "SELECT farm.history_index_catalog(%s,%s,%s) AS value",
        (unit_id, since_ms, until_ms),
        1000,
        (unit_id, since_ms, until_ms),
    )


def read_exact_series(tx, unit_id, source, since_ms, until_ms, buckets):
    return _read(
        tx, EXACT_SERIES_SIGNATURE,
        "SELECT farm.iot_unit_indexed_source_telemetry(%s,%s,%s,%s,%s) AS value",
        (unit_id, Jsonb(source), since_ms, until_ms, buckets), buckets, (unit_id, since_ms, until_ms),
    )


def read_series(
    tx,
    unit_id,
    metric,
    since_ms,
    until_ms,
    *,
    gateway=None,
    channel=None,
    point=None,
    physical=None,
    asset=None,
    buckets=48,
    output_unit=None,
    unregistered_source=False,
    page=None,
):
    """只读历史。实时latest继续走原canonical接口，不经历史索引。"""
    params = (
        unit_id, metric, since_ms, until_ms, gateway, channel, point, physical, asset,
        buckets, output_unit, unregistered_source,
    )
    context = (unit_id, since_ms, until_ms)
    if page is not None:
        _, limit, _ = page
        result = _read(
            tx,
            SERIES_PAGE_SIGNATURE,
            "SELECT farm.history_index_series_page(%s,%s,%s,%s,false,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS value",
            (*params, *page), limit + 1, context,
        )
        if result.get("reason_code") != "HISTORY_INDEX_NOT_INSTALLED":
            return result
    return _read(
        tx,
        SERIES_SIGNATURE,
        "SELECT farm.history_index_series(%s,%s,%s,%s,false,%s,%s,%s,%s,%s,%s,%s,%s) AS value",
        params,
        500,
        context,
    )

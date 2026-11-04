"""照片日期只来自冻结的基地时区与拍摄时刻；读取不补填旧照片。"""

from datetime import date

import psycopg

from .repository import fail


def freeze(tx, photo_id, cause):
    try:
        return tx.one("SELECT farm.freeze_photo_capture_date(%s,%s) AS id", (photo_id, cause))["id"]
    except psycopg.errors.RaiseException as exc:
        if "HUAI_REASON:SCOPE_FORBIDDEN" in str(exc):
            fail("SCOPE_FORBIDDEN", "当前照片日期依据不可修改", 403)
        if "HUAI_REASON:RESOURCE_NOT_FOUND" in str(exc):
            fail()
        if "HUAI_REASON:CAPTURE_DATE_INVALID" in str(exc):
            fail("VALIDATION_FAILED", "拍摄时间按基地时区换算后超出支持日期，请核对", 422)
        raise


def validate_filter(value):
    if value in {None, "", "UNKNOWN"}:
        return value or None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        fail("VALIDATION_FAILED", "拍摄日期须为YYYY-MM-DD或UNKNOWN", 422)
    if parsed.isoformat() != value:
        fail("VALIDATION_FAILED", "拍摄日期须为YYYY-MM-DD或UNKNOWN", 422)
    return value

"""私有媒体URL含短时凭证；日志保留请求事实，但不保存凭证路径。"""

from __future__ import annotations

import logging
from urllib.parse import unquote

PRIVATE_MEDIA_PREFIX = "/api/iot/farm/v1/media/private"
PRIVATE_MEDIA_REDACTED = PRIVATE_MEDIA_PREFIX + "/[凭证已隐藏]"


def redact_private_request_path(value):
    if isinstance(value, str) and PRIVATE_MEDIA_PREFIX in unquote(value).casefold():
        return PRIVATE_MEDIA_REDACTED
    return value


class PrivateRequestPathFilter(logging.Filter):
    def filter(self, record):
        record.msg = redact_private_request_path(record.msg)
        for name in ("message", "color_message"):
            if hasattr(record, name):
                setattr(record, name, redact_private_request_path(getattr(record, name)))
        if isinstance(record.args, tuple):
            record.args = tuple(redact_private_request_path(value) for value in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: redact_private_request_path(value) for key, value in record.args.items()}
        return True


def install_private_request_path_filter():
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(existing, PrivateRequestPathFilter) for existing in logger.filters):
        logger.addFilter(PrivateRequestPathFilter())

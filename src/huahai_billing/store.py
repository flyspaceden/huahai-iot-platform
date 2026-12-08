"""收费服务的数据库访问：只调 billing 区授权给服务角色的函数（迁移 110）。

每次调用新开连接、READ COMMITTED、每个语句前 5 秒超时、成功后提交。
函数抛的 HUAI_REASON:<CODE> 映射成 401 / 403 / 422；其余任何异常一律 503，不透出内部信息。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import closing

import psycopg
from psycopg.types.json import Jsonb

logger = logging.getLogger(__name__)

_REASONS = {
    "BILLING_UNAUTHORIZED": 401,
    "BILLING_SCOPE_FORBIDDEN": 403,
    "BILLING_REQUEST_INVALID": 422,
}
_REASON_PATTERN = re.compile(r"HUAI_REASON:(BILLING_[A-Z_]+)")
_CONTRACT = (
    "billing.authorize(text, jsonb)",
    "billing.record_usage(text, jsonb)",
    "billing.admin_models(text)",
    "billing.admin_model_save(text, text, jsonb)",
    "billing.admin_features(text)",
    "billing.admin_feature_save(text, text, text, jsonb)",
    "billing.admin_usage_summary(text, jsonb)",
    "billing.admin_usage_records(text, jsonb)",
)


class StoreError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class PostgresBillingStore:
    def __init__(self, connect_factory: Callable[[], psycopg.Connection]):
        self._connect = connect_factory

    def __repr__(self) -> str:
        return "PostgresBillingStore()"

    # ---- 接口函数 ----

    def authorize(self, token_sha256: str, request: dict) -> dict:
        return self._call("billing.authorize(%s, %s)", token_sha256, Jsonb(request))

    def record_usage(self, token_sha256: str, request: dict) -> dict:
        return self._call("billing.record_usage(%s, %s)", token_sha256, Jsonb(request))

    def models(self, token_sha256: str) -> dict:
        return self._call("billing.admin_models(%s)", token_sha256)

    def model_save(self, token_sha256: str, model_code: str, request: dict) -> dict:
        return self._call("billing.admin_model_save(%s, %s, %s)", token_sha256, model_code, Jsonb(request))

    def features(self, token_sha256: str) -> dict:
        return self._call("billing.admin_features(%s)", token_sha256)

    def feature_save(self, token_sha256: str, system: str, feature: str, request: dict) -> dict:
        return self._call(
            "billing.admin_feature_save(%s, %s, %s, %s)", token_sha256, system, feature, Jsonb(request)
        )

    def usage_summary(self, token_sha256: str, filter: dict) -> dict:
        return self._call("billing.admin_usage_summary(%s, %s)", token_sha256, Jsonb(filter))

    def usage_records(self, token_sha256: str, filter: dict) -> dict:
        return self._call("billing.admin_usage_records(%s, %s)", token_sha256, Jsonb(filter))

    def check_contract(self) -> None:
        """启动自检：8 个函数都在、当前身份都能执行；否则进程不起。"""
        try:
            with closing(self._open()) as connection:
                ok = connection.execute(
                    "SELECT has_schema_privilege('billing', 'USAGE') AND bool_and("
                    "to_regprocedure(sig) IS NOT NULL"
                    " AND has_function_privilege(to_regprocedure(sig), 'EXECUTE'))"
                    " FROM unnest(%s::text[]) AS sig",
                    (list(_CONTRACT),),
                ).fetchone()[0]
                connection.rollback()
        except Exception as exc:  # noqa: BLE001 - 任何失败都按契约不满足处理
            logger.error("billing contract check failed: %s", type(exc).__name__)
            raise RuntimeError("BILLING_CONTRACT_REQUIRED") from None
        if ok is not True:
            raise RuntimeError("BILLING_CONTRACT_REQUIRED")

    # ---- 内部 ----

    def _open(self) -> psycopg.Connection:
        connection = self._connect()
        try:
            connection.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            connection.execute("SET LOCAL statement_timeout = '5s'")
        except BaseException:
            connection.close()
            raise
        return connection

    def _call(self, function_sql: str, *params) -> dict:
        try:
            with closing(self._open()) as connection:
                value = connection.execute(f"SELECT {function_sql}", params).fetchone()[0]
                connection.commit()
        except psycopg.Error as exc:
            match = _REASON_PATTERN.search(str(exc))
            if match and match.group(1) in _REASONS:
                raise StoreError(_REASONS[match.group(1)], match.group(1)) from None
            logger.error("billing store call failed: %s", type(exc).__name__)
            raise StoreError(503, "BILLING_UNAVAILABLE") from None
        except Exception as exc:  # noqa: BLE001 - 不透出内部信息
            logger.error("billing store call failed: %s", type(exc).__name__)
            raise StoreError(503, "BILLING_UNAVAILABLE") from None
        if not isinstance(value, dict):
            logger.error("billing store returned non-object")
            raise StoreError(503, "BILLING_UNAVAILABLE")
        return value

"""设备进出库（只平台超管）：型号、设备、进货单、出库单、零售客户、单据。

接口清单、请求和返回的形状见 docs/plans/DEVICE_STOCK_STEP1_PLAN_20261221.md“接口约定”。
平台超管在这里先判一次，数据库函数（迁移 151 的 admin_rpc.stock_*）按本事务会话再判一次。
写接口要求 CSRF + Idempotency-Key；同一人、同一操作、同一 Key → 同一个操作编号，数据库据此重放。
业务规则（锁设备、发号、能不能作废）都由数据库判，这里只校验格式，并把原因换成中文。
单据原件、识别内容和电话不进日志和审计事件：审计只带操作名和编号。
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import time
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from .insurer_admin import _ERRORS as _INSURER_ERRORS
from .insurer_admin import platform_write_helpers
from .metadata_repository import MetadataRepositoryError

PREFIX = "/api/iot/admin/v1/stock"
ACTION = "surface.backend.access"
RECOGNITION_ENV = "HUAI_STOCK_RECOGNITION_ENABLED"  # 和识别进程用同一个开关
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 10
_FILE_HEADS = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png", b"%PDF-": "application/pdf"}
_SHARED = (
    "ROLE_FORBIDDEN", "FUNCTION_FORBIDDEN", "SCOPE_FORBIDDEN", "VALIDATION_FAILED", "RESOURCE_NOT_FOUND",
    "VERSION_CONFLICT", "IDEMPOTENCY_KEY_REUSED", "IDEMPOTENCY_REQUEST_IN_PROGRESS", "SERIALIZATION_CONFLICT",
    "AUTH_SESSION_INVALID", "AUTH_SESSION_REVOKED",
)
_ERRORS: dict[str, tuple[int, str]] = {
    **{code: _INSURER_ERRORS[code] for code in _SHARED},
    "IDEMPOTENCY_STATE_INVALID": (409, "请求已失效，请刷新后重试。"),
    "STOCK_MODEL_TAKEN": (409, "已经有同名同厂家的型号"),
    "STOCK_MODEL_DISABLED": (409, "有型号已停用，请换一个"),
    "STOCK_DEVICE_TAKEN": (409, "有设备刚被出库或状态变了，请刷新后重选"),
    "STOCK_PART_SHORT": (409, "配件库存不够"),
    "STOCK_RECEIPT_IN_USE": (409, "这张单的设备已经出库或报损，不能作废"),
    "STOCK_SHIPMENT_IN_USE": (409, "这张单里有设备已报废，不能作废"),
    "STOCK_CONTRACT_REQUIRED": (422, "合同出库要填合同编号"),
    "STOCK_REPLACED_INVALID": (409, "被换下的设备不是这位客户的已出库设备"),
    "STOCK_DOCUMENT_STATE": (409, "这份单据的状态已经变了，请刷新"),
    "STOCK_DOCUMENT_LIMIT": (422, "一份单据最多 10 个文件，每个不超过 8 MB"),
    "STOCK_DOCUMENT_TYPE": (422, "只能上传照片（JPG、PNG）或 PDF"),
    "STOCK_RECOGNITION_OFF": (409, "自动识别还没打开，请手工填写"),
}

_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_CODE = r"[BTC][0-9]{4}-[0-9]{4,9}"
_POSITIVE = r"(?:[1-9][0-9]{0,7}(?:\.[0-9]{1,2})?|0\.(?:0[1-9]|[1-9][0-9]?))"


def _real_day(value: str) -> str:
    date.fromisoformat(value)
    return value


Text16 = Annotated[str, Field(min_length=1, max_length=16)]
Text128 = Annotated[str, Field(min_length=1, max_length=128)]
Reason = Annotated[str, Field(min_length=1, max_length=200)]
# 选填的文字：空串和 null 一样当没填，由数据库统一处理；长度上限和迁移 151 一致
Optional32 = Annotated[str, Field(max_length=32)] | None
Optional64 = Annotated[str, Field(max_length=64)] | None
Optional128 = Annotated[str, Field(max_length=128)] | None
Optional500 = Annotated[str, Field(max_length=500)] | None
Money = Annotated[str, Field(pattern=r"^[0-9]{1,10}(?:\.[0-9]{1,2})?$")]
Quantity = Annotated[str, Field(pattern=f"^{_POSITIVE}$")]
Delta = Annotated[str, Field(pattern=f"^-?{_POSITIVE}$")]
Day = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_real_day)]
DeviceCode = Annotated[str, Field(pattern=f"^{_CODE}$")]
Version = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
Kind = Literal["BOX", "PROBE", "CAMERA", "PART"]
Purpose = Literal["RECEIPT", "SHIPMENT"]
After = Annotated[str | None, Query(max_length=20, pattern=r"^[A-Z0-9-]+$")]
Limit = Annotated[int, Query(ge=1, le=500)]
ContractNo = Annotated[str, Query(max_length=64)]


class _Body(BaseModel):
    """没写“| None”又默认 None 的字段：可以不传，但不能传 null。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Versioned(_Body):
    expected_version: Version


class ReasonRequest(_Versioned):
    reason: Reason


class ModelCreate(_Body):
    kind: Kind
    name: Text128
    manufacturer: str = Field(max_length=128)
    unit: Text16


class ModelUpdate(_Versioned):
    name: Text128 = None
    manufacturer: str = Field(default=None, max_length=128)
    status: Literal["ACTIVE", "DISABLED"] = None


class PartAdjust(_Body):
    delta: Delta
    reason: Reason


class DeviceUpdate(_Versioned):
    factory_serial: Optional64


class DeviceStateChange(ReasonRequest):
    action: Literal["DAMAGE", "UNDO_DAMAGE", "SCRAP", "UNDO_SCRAP"]


class BundleItem(_Body):
    model_id: UUID
    quantity: Quantity


class ModelAlias(_Body):
    text: Text128
    model_id: UUID


class BundleAlias(_Body):
    text: Text128
    bundle: list[BundleItem] = Field(min_length=1, max_length=20)


Aliases = Annotated[list[ModelAlias | BundleAlias], Field(max_length=100)]


class ReceiptLine(_Body):
    model_id: UUID
    quantity: Quantity
    unit_price: Money | None = None
    serials: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default=[], max_length=500)


class ReceiptCreate(_Body):
    received_on: Day
    supplier: Optional128 = None
    contract_no: Optional64 = None
    total_amount: Money | None = None
    note: Optional500 = None
    document_id: UUID | None = None
    lines: list[ReceiptLine] = Field(min_length=1, max_length=50)
    aliases: Aliases = []


class LinePrice(_Body):
    line_id: UUID
    unit_price: Money | None


class ReceiptUpdate(_Versioned):
    supplier: Optional128 = None
    contract_no: Optional64 = None
    total_amount: Money | None = None
    note: Optional500 = None
    lines: list[LinePrice] = Field(default=None, min_length=1, max_length=50)


class ToOrganization(_Body):
    organization_id: UUID


class ToCustomer(_Body):
    customer_id: UUID


class CustomerCreate(_Body):
    name: Text128
    phone: Optional32 = None


class ToNewCustomer(_Body):
    customer: CustomerCreate


class ShipmentDevice(_Body):
    device_code: DeviceCode
    unit_price: Money | None = None
    replaces_code: DeviceCode | None = None


class ShipmentPart(_Body):
    model_id: UUID
    quantity: Quantity
    unit_price: Money | None = None


class ShipmentCreate(_Body):
    recipient: ToOrganization | ToCustomer | ToNewCustomer
    method: Literal["RETAIL", "CONTRACT", "REPLACE"]
    contract_no: Optional64 = None
    shipped_on: Day
    total_amount: Money | None = None
    note: Optional500 = None
    document_id: UUID | None = None
    lines: list[ShipmentDevice | ShipmentPart] = Field(min_length=1, max_length=500)
    aliases: Aliases = []


class ShipmentUpdate(_Versioned):
    contract_no: Optional64 = None
    total_amount: Money | None = None
    note: Optional500 = None
    document_id: UUID = None
    lines: list[LinePrice] = Field(default=None, min_length=1, max_length=500)


class CustomerUpdate(_Versioned):
    name: Text128 = None
    phone: Optional32 = None
    organization_id: UUID | None = None


class DocumentCreate(_Body):
    purpose: Purpose


class DocumentFile(_Body):
    file_no: int = Field(strict=True, ge=1)
    content_type: str = Field(max_length=128)
    content_base64: str


def _sent(payload: BaseModel) -> dict[str, Any]:
    """只交网页真的传了的字段：没填的价格是 null，不会变成 0；没传的字段不改。"""
    return payload.model_dump(mode="json", exclude_unset=True, exclude={"expected_version"})


# 固定的数据库函数（迁移 151）和各参数类型；写函数最后一个参数都是 command_value。
_READS = {
    "stock_models": (),
    "stock_devices": ("jsonb",),
    "stock_device": ("text",),
    "stock_purchases": ("text", "int", "text"),
    "stock_purchase": ("uuid",),
    "stock_shipments": ("text", "int", "text"),
    "stock_shipment": ("uuid",),
    "stock_customers": (),
    "stock_documents": ("text",),
    "stock_document": ("uuid",),
    "stock_document_file": ("uuid", "int"),
}
_WRITES = {
    "stock_model_create": ("jsonb", "jsonb"),
    "stock_model_update": ("uuid", "jsonb", "bigint", "jsonb"),
    "stock_part_adjust": ("uuid", "numeric", "text", "jsonb"),
    "stock_device_update": ("text", "text", "bigint", "jsonb"),
    "stock_device_state": ("text", "text", "text", "bigint", "jsonb"),
    "stock_purchase_create": ("jsonb", "jsonb"),
    "stock_purchase_update": ("uuid", "jsonb", "bigint", "jsonb"),
    "stock_purchase_void": ("uuid", "text", "bigint", "jsonb"),
    "stock_shipment_create": ("jsonb", "jsonb"),
    "stock_shipment_update": ("uuid", "jsonb", "bigint", "jsonb"),
    "stock_shipment_void": ("uuid", "text", "bigint", "jsonb"),
    "stock_customer_create": ("jsonb", "jsonb"),
    "stock_customer_update": ("uuid", "jsonb", "bigint", "jsonb"),
    "stock_document_create": ("text", "jsonb"),
    "stock_document_file_add": ("uuid", "int", "text", "bytea", "jsonb"),
    "stock_document_submit": ("uuid", "boolean", "bigint", "jsonb"),
    "stock_document_retry": ("uuid", "bigint", "jsonb"),
    "stock_document_discard": ("uuid", "bigint", "jsonb"),
}


class PostgresStockStore:
    """固定 RPC；每次调用先由 iam.authorize_request 绑定本事务会话。"""

    def __init__(self, repo):
        self.repo = repo

    def stock_call(self, name: str, *args) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        write = name in _WRITES
        types = _WRITES[name] if write else _READS[name]
        statement = f"SELECT admin_rpc.{name}({','.join('%s::' + kind for kind in types)})"
        params = tuple(Jsonb(arg) if kind == "jsonb" else arg for kind, arg in zip(types, args, strict=True))
        for attempt in range(5):
            try:
                value = self.repo._protected_rpc(ACTION, statement, params, write=write)
                break
            except MetadataRepositoryError as error:
                # 两个人同时出同一台时，后一个整笔已回滚；用同一编号重做，才能看到“这台刚被出库了”。
                state = getattr(error.__cause__, "sqlstate", None)
                if not write or state not in {"40001", "40P01"} or attempt == 4:
                    raise
                time.sleep(0.01 * 2**attempt)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value


def install_stock_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresStockStore(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )
    recognition_enabled = os.getenv(RECOGNITION_ENV) == "true"
    require_platform, _idempotency_key, command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    def failure(code: str):
        status, message = _ERRORS[code]
        return api_error(status, code, message)

    def rpc(name: str, *args) -> dict[str, Any]:
        call = getattr(store, "stock_call", None)
        if call is None:
            raise api_error(503, "STOCK_UNAVAILABLE", "当前环境不支持此操作。")
        try:
            return call(name, *args)
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    # 编号写错和找不到一样返回 404，不进数据库。
    def matched(pattern: str | re.Pattern, value: str) -> str:
        if not re.fullmatch(pattern, value):
            raise failure("RESOURCE_NOT_FOUND")
        return value

    # 不是平台超管的，在看编号和请求体之前就拒绝。
    def platform_reader(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "stock.read")

    def platform_writer(request: Request, principal=write_dependency):
        require_platform(request, principal, "stock.write")
        return principal

    reader, writer = Depends(platform_reader), Depends(platform_writer)

    def write(request, principal, action: str, target: str, name: str, *args, status_code: int = 200):
        command = command_value(request, principal, action, target)
        return success(request, rpc(name, *args, command), status_code=status_code)

    def patch_of(payload: BaseModel) -> dict[str, Any]:
        patch = _sent(payload)
        if not patch:
            raise failure("VALIDATION_FAILED")
        return patch

    # 型号
    @app.get(f"{PREFIX}/models")
    def stock_models(request: Request, _principal=reader):
        value = rpc("stock_models")
        return success(request, {**value, "recognition_enabled": recognition_enabled})

    @app.post(f"{PREFIX}/models")
    def stock_model_create(request: Request, payload: ModelCreate, principal=writer):
        return write(request, principal, "stock.model.create", "new", "stock_model_create", _sent(payload),
                     status_code=201)

    @app.patch(f"{PREFIX}/models/{{model_id}}")
    def stock_model_update(request: Request, model_id: str, payload: ModelUpdate, principal=writer):
        return write(request, principal, "stock.model.update", model_id, "stock_model_update",
                     matched(_UUID, model_id), patch_of(payload), payload.expected_version)

    @app.post(f"{PREFIX}/models/{{model_id}}/adjustments")
    def stock_part_adjust(request: Request, model_id: str, payload: PartAdjust, principal=writer):
        return write(request, principal, "stock.part.adjust", model_id, "stock_part_adjust",
                     matched(_UUID, model_id), payload.delta, payload.reason)

    # 设备
    @app.get(f"{PREFIX}/devices")
    def stock_devices(
        request: Request,
        model_id: UUID | None = None,
        state: Literal["IN_STOCK", "SHIPPED", "DAMAGED", "SCRAPPED", "VOID"] | None = None,
        organization_id: UUID | None = None,
        q: Annotated[str, Query(max_length=64)] = "",
        after: After = None,
        limit: Limit = 50,
        _principal=reader,
    ):
        wanted = {
            "model_id": model_id and str(model_id),
            "state": state,
            "organization_id": organization_id and str(organization_id),
            "q": q.strip() or None,
            "after": after,
            "limit": limit,
        }
        chosen = {name: value for name, value in wanted.items() if value is not None}
        return success(request, rpc("stock_devices", chosen))

    @app.get(f"{PREFIX}/devices/{{device_code}}")
    def stock_device(request: Request, device_code: str, _principal=reader):
        return success(request, rpc("stock_device",
                                     matched(_CODE, device_code)))

    @app.patch(f"{PREFIX}/devices/{{device_code}}")
    def stock_device_update(request: Request, device_code: str, payload: DeviceUpdate,
                            principal=writer):
        return write(request, principal, "stock.device.update", device_code, "stock_device_update",
                     matched(_CODE, device_code), payload.factory_serial, payload.expected_version)

    @app.post(f"{PREFIX}/devices/{{device_code}}/state")
    def stock_device_state(request: Request, device_code: str, payload: DeviceStateChange,
                           principal=writer):
        return write(request, principal, "stock.device.state", device_code, "stock_device_state",
                     matched(_CODE, device_code), payload.action, payload.reason, payload.expected_version)

    # 进货单
    @app.get(f"{PREFIX}/receipts")
    def stock_receipts(request: Request, after: After = None, limit: Limit = 50,
                       contract_no: ContractNo = "", _principal=reader):
        return success(request, rpc("stock_purchases", after, limit, contract_no.strip() or None))

    @app.get(f"{PREFIX}/receipts/{{receipt_id}}")
    def stock_receipt(request: Request, receipt_id: str, _principal=reader):
        return success(request, rpc("stock_purchase",
                                     matched(_UUID, receipt_id)))

    @app.post(f"{PREFIX}/receipts")
    def stock_receipt_create(request: Request, payload: ReceiptCreate, principal=writer):
        return write(request, principal, "stock.receipt.create", "new", "stock_purchase_create",
                     _sent(payload), status_code=201)

    @app.patch(f"{PREFIX}/receipts/{{receipt_id}}")
    def stock_receipt_update(request: Request, receipt_id: str, payload: ReceiptUpdate,
                             principal=writer):
        return write(request, principal, "stock.receipt.update", receipt_id, "stock_purchase_update",
                     matched(_UUID, receipt_id), patch_of(payload), payload.expected_version)

    @app.post(f"{PREFIX}/receipts/{{receipt_id}}/void")
    def stock_receipt_void(request: Request, receipt_id: str, payload: ReasonRequest,
                           principal=writer):
        return write(request, principal, "stock.receipt.void", receipt_id, "stock_purchase_void",
                     matched(_UUID, receipt_id), payload.reason, payload.expected_version)

    # 出库单
    @app.get(f"{PREFIX}/shipments")
    def stock_shipments(request: Request, after: After = None, limit: Limit = 50,
                        contract_no: ContractNo = "", _principal=reader):
        return success(request, rpc("stock_shipments", after, limit, contract_no.strip() or None))

    @app.get(f"{PREFIX}/shipments/{{shipment_id}}")
    def stock_shipment(request: Request, shipment_id: str, _principal=reader):
        return success(request, rpc("stock_shipment",
                                     matched(_UUID, shipment_id)))

    @app.post(f"{PREFIX}/shipments")
    def stock_shipment_create(request: Request, payload: ShipmentCreate, principal=writer):
        return write(request, principal, "stock.shipment.create", "new", "stock_shipment_create",
                     _sent(payload), status_code=201)

    @app.patch(f"{PREFIX}/shipments/{{shipment_id}}")
    def stock_shipment_update(request: Request, shipment_id: str, payload: ShipmentUpdate,
                              principal=writer):
        return write(request, principal, "stock.shipment.update", shipment_id, "stock_shipment_update",
                     matched(_UUID, shipment_id), patch_of(payload), payload.expected_version)

    @app.post(f"{PREFIX}/shipments/{{shipment_id}}/void")
    def stock_shipment_void(request: Request, shipment_id: str, payload: ReasonRequest,
                            principal=writer):
        return write(request, principal, "stock.shipment.void", shipment_id, "stock_shipment_void",
                     matched(_UUID, shipment_id), payload.reason, payload.expected_version)

    # 零售客户
    @app.get(f"{PREFIX}/customers")
    def stock_customers(request: Request, _principal=reader):
        return success(request, rpc("stock_customers"))

    @app.post(f"{PREFIX}/customers")
    def stock_customer_create(request: Request, payload: CustomerCreate, principal=writer):
        return write(request, principal, "stock.customer.create", "new", "stock_customer_create",
                     _sent(payload), status_code=201)

    @app.patch(f"{PREFIX}/customers/{{customer_id}}")
    def stock_customer_update(request: Request, customer_id: str, payload: CustomerUpdate,
                              principal=writer):
        return write(request, principal, "stock.customer.update", customer_id, "stock_customer_update",
                     matched(_UUID, customer_id), patch_of(payload), payload.expected_version)

    # 单据
    @app.get(f"{PREFIX}/documents")
    def stock_documents(request: Request, purpose: Purpose, _principal=reader):
        return success(request, rpc("stock_documents", purpose))

    @app.get(f"{PREFIX}/documents/{{document_id}}")
    def stock_document(request: Request, document_id: str, _principal=reader):
        return success(request, rpc("stock_document",
                                     matched(_UUID, document_id)))

    @app.post(f"{PREFIX}/documents")
    def stock_document_create(request: Request, payload: DocumentCreate, principal=writer):
        return write(request, principal, "stock.document.create", "new", "stock_document_create",
                     payload.purpose, status_code=201)

    def file_content(payload: DocumentFile) -> bytes:
        # 先看长度再解码；真实类型按开头字节判断，和声明的不一致就拒绝。
        if payload.file_no > MAX_FILES or len(payload.content_base64) > (MAX_FILE_BYTES + 2) // 3 * 4:
            raise failure("STOCK_DOCUMENT_LIMIT")
        try:
            content = base64.b64decode(payload.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise failure("VALIDATION_FAILED") from exc
        if len(content) > MAX_FILE_BYTES:
            raise failure("STOCK_DOCUMENT_LIMIT")
        actual = next((kind for head, kind in _FILE_HEADS.items() if content.startswith(head)), None)
        if actual is None or actual != payload.content_type:
            raise failure("STOCK_DOCUMENT_TYPE")
        return content

    @app.post(f"{PREFIX}/documents/{{document_id}}/files")
    def stock_document_file_add(request: Request, document_id: str, payload: DocumentFile,
                                principal=writer):
        return write(request, principal, "stock.document.file", f"{document_id}:{payload.file_no}",
                     "stock_document_file_add", matched(_UUID, document_id), payload.file_no,
                     payload.content_type, file_content(payload))

    @app.post(f"{PREFIX}/documents/{{document_id}}/submit")
    def stock_document_submit(request: Request, document_id: str, payload: _Versioned,
                              principal=writer):
        return write(request, principal, "stock.document.submit", document_id, "stock_document_submit",
                     matched(_UUID, document_id), recognition_enabled, payload.expected_version)

    @app.post(f"{PREFIX}/documents/{{document_id}}/retry")
    def stock_document_retry(request: Request, document_id: str, payload: _Versioned,
                             principal=writer):
        if not recognition_enabled:
            raise failure("STOCK_RECOGNITION_OFF")
        return write(request, principal, "stock.document.retry", document_id, "stock_document_retry",
                     matched(_UUID, document_id), payload.expected_version)

    @app.post(f"{PREFIX}/documents/{{document_id}}/discard")
    def stock_document_discard(request: Request, document_id: str, payload: _Versioned,
                               principal=writer):
        return write(request, principal, "stock.document.discard", document_id, "stock_document_discard",
                     matched(_UUID, document_id), payload.expected_version)

    @app.get(f"{PREFIX}/documents/{{document_id}}/files/{{file_no}}")
    def stock_document_file(request: Request, document_id: str, file_no: str,
                            _principal=reader):
        value = rpc("stock_document_file",
                     matched(_UUID, document_id), int(matched(r"[1-9]|10", file_no)))
        return Response(
            base64.b64decode(value["content_base64"]), media_type=value["content_type"],
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Content-Disposition": "inline"},
        )

"""Protected-RPC repository for the sensor-template catalog.

The adapter never performs table DML.  It carries typed draft/publication
payloads to the candidate ``sensor_config/002`` RPCs, which enforce
organization scope, optimistic revisions, idempotency and append-only
published versions in one serializable transaction.  No OCR, network fetch,
credential handling or device dispatch is performed here.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from huahai_iot.sensor_configuration import MAX_BIGINT, GatewayConfiguration, Template, encoded

from .sensor_catalog import (
    TemplateCatalogError,
    TemplateDraft,
    TemplateDraftInput,
    canonical_template,
    draft_payload,
    template_sha256,
    validate_draft_for_publish,
)

_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


class SensorTemplateCatalogRepository:
    """Repository boundary for the organization-scoped template catalog."""

    def __init__(self, repository: Any):
        self.repository = repository

    @staticmethod
    def _uuid(value: UUID | str, *, reason_code: str = "IDENTIFIER_INVALID") -> UUID:
        if isinstance(value, UUID):
            return value
        if type(value) is not str:
            raise TemplateCatalogError(reason_code)
        try:
            return UUID(value)
        except ValueError as exc:
            raise TemplateCatalogError(reason_code) from exc

    @staticmethod
    def _template_id(value: str) -> str:
        if type(value) is not str or not _TEMPLATE_ID_RE.fullmatch(value):
            raise TemplateCatalogError("TEMPLATE_ID_INVALID")
        return value

    @staticmethod
    def _revision(value: int, *, allow_zero: bool = False) -> int:
        minimum = 0 if allow_zero else 1
        if type(value) is not int or not minimum <= value <= MAX_BIGINT:
            raise TemplateCatalogError("REVISION_INVALID")
        return value

    @staticmethod
    def _idempotency_key(value: str) -> str:
        if (
            type(value) is not str
            or not 1 <= len(value) <= 256
            or any(ord(character) < 33 or ord(character) > 126 for character in value)
        ):
            raise TemplateCatalogError("IDEMPOTENCY_KEY_INVALID")
        return value

    @classmethod
    def _trace_id(cls, value: str | UUID | None) -> UUID:
        if value is None:
            return uuid4()
        return cls._uuid(value, reason_code="TRACE_ID_INVALID")

    def _call(
        self,
        action: str,
        statement: str,
        params: tuple[object, ...] = (),
        *,
        organization_id: UUID | str | None = None,
        write: bool = False,
    ) -> object:
        protected = getattr(self.repository, "_protected_rpc", None)
        if not callable(protected):
            raise TemplateCatalogError("CATALOG_REPOSITORY_UNAVAILABLE")
        return protected(
            action,
            statement,
            params,
            organization_id=str(organization_id) if organization_id is not None else None,
            write=write,
        )

    @staticmethod
    def _unwrap_write(value: object) -> dict[str, object]:
        if not isinstance(value, Mapping):
            raise TemplateCatalogError("CATALOG_RESPONSE_INVALID")
        inner = value.get("value")
        if not isinstance(inner, Mapping):
            raise TemplateCatalogError("CATALOG_RESPONSE_INVALID")
        result = dict(inner)
        replayed = value.get("replayed", False)
        if type(replayed) is not bool:
            raise TemplateCatalogError("CATALOG_RESPONSE_INVALID")
        result["replayed"] = replayed
        return result

    def list_templates(self, organization_id: UUID | str | None = None) -> object:
        """List only rows visible to the current protected session."""

        org = (
            self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
            if organization_id is not None
            else None
        )
        if org is None:
            return self._call("sensor.read", "SELECT admin_rpc.sensor_template_list()")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_template_list(%s::uuid)",
            (org,),
            organization_id=org,
        )

    def list_summary(self, organization_id: UUID | str) -> object:
        org = self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_template_catalog_summary(%s::uuid)",
            (org,),
            organization_id=org,
        )

    def get_draft(self, draft_id: UUID | str) -> object:
        identifier = self._uuid(draft_id, reason_code="DRAFT_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_template_draft_get(%s::uuid)",
            (identifier,),
        )

    def get_template(
        self,
        template_id: str,
        version: int,
        *,
        organization_id: UUID | str,
    ) -> object:
        identifier = self._template_id(template_id)
        revision = self._revision(version)
        org = self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
        return self._call(
            "sensor.read",
            "SELECT admin_rpc.sensor_template_version_get(%s::uuid,%s::text,%s::bigint)",
            (org, identifier, revision),
            organization_id=org,
        )

    def create_draft(
        self,
        draft: TemplateDraftInput,
        *,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        """Create an incomplete draft and retain all supplied evidence refs."""

        if not isinstance(draft, TemplateDraftInput):
            try:
                draft = TemplateDraftInput.model_validate(draft)
            except Exception as exc:
                raise TemplateCatalogError("DRAFT_INVALID") from exc
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        payload = draft_payload(draft)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(encoded({"operation": "create", "draft": payload})).hexdigest()
        value = self._call(
            "sensor.update",
            "SELECT admin_rpc.sensor_template_draft_create(%s::jsonb,%s::char(64),%s::char(64),%s::uuid)",
            (Jsonb(payload), key_hash, request_hash, trace),
            organization_id=draft.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def update_draft(
        self,
        draft_id: UUID | str,
        draft: TemplateDraftInput,
        *,
        expected_revision: int,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        """Edit a DRAFT while retaining all prior evidence rows."""

        identifier = self._uuid(draft_id, reason_code="DRAFT_ID_INVALID")
        revision = self._revision(expected_revision)
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        raw_current = self.get_draft(identifier)
        try:
            current = TemplateDraft.model_validate(raw_current)
            desired = TemplateDraftInput.model_validate(draft)
        except Exception as exc:
            raise TemplateCatalogError("DRAFT_STORED_INVALID") from exc
        if current.status != "DRAFT":
            raise TemplateCatalogError("TEMPLATE_DRAFT_NOT_EDITABLE")
        if desired.organization_id != current.organization_id or desired.template_id != current.template_id:
            raise TemplateCatalogError("DRAFT_IDENTITY_IMMUTABLE")
        # Evidence is append-only.  Existing IDs must retain their exact
        # immutable record; a request may add new evidence but cannot delete or
        # rewrite source provenance.
        existing = {item.evidence_id: item for item in current.evidence}
        incoming = {item.evidence_id: item for item in desired.evidence}
        if any(identifier not in incoming for identifier in existing):
            raise TemplateCatalogError("DRAFT_EVIDENCE_REMOVAL_FORBIDDEN")
        if any(existing[key] != incoming[key] for key in existing):
            raise TemplateCatalogError("DRAFT_EVIDENCE_MUTATED")
        merged_evidence = tuple(existing.values()) + tuple(
            item for key, item in incoming.items() if key not in existing
        )
        desired = TemplateDraftInput.model_validate(
            {**draft_payload(desired), "evidence": merged_evidence}
        )
        payload = draft_payload(desired)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            encoded(
                {
                    "operation": "update",
                    "draft_id": str(identifier),
                    "expected_revision": revision,
                    "draft": payload,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_template_draft_update("
                "%s::uuid,%s::bigint,%s::jsonb,%s::char(64),"
                "%s::char(64),%s::uuid)"
            ),
            (identifier, revision, Jsonb(payload), key_hash, request_hash, trace),
            organization_id=current.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def publish_draft(
        self,
        draft_id: UUID | str,
        *,
        expected_revision: int,
        confirmed: bool,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        """Validate and publish a draft as one new immutable template version."""

        identifier = self._uuid(draft_id, reason_code="DRAFT_ID_INVALID")
        revision = self._revision(expected_revision)
        if type(confirmed) is not bool or not confirmed:
            raise TemplateCatalogError("PUBLISH_CONFIRMATION_REQUIRED")
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        raw_draft = self.get_draft(identifier)
        try:
            draft = TemplateDraft.model_validate(raw_draft)
        except Exception as exc:
            raise TemplateCatalogError("DRAFT_STORED_INVALID") from exc
        if actor_id is not None and self._uuid(actor_id, reason_code="ACTOR_ID_INVALID") != draft.created_by:
            raise TemplateCatalogError("TEMPLATE_PUBLISH_SAME_USER_REQUIRED")
        if draft.status == "DRAFT":
            template = validate_draft_for_publish(draft)
        else:
            # Allow the database idempotency lookup to replay an already
            # completed publication.  A new key still receives the SQL
            # terminal-state rejection below.
            try:
                template = Template.model_validate(draft.candidate)
            except Exception as exc:
                raise TemplateCatalogError("TEMPLATE_DRAFT_NOT_PUBLISHABLE") from exc
        candidate = canonical_template(template)
        candidate_hash = template_sha256(template)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            encoded(
                {
                    "operation": "publish",
                    "draft_id": str(identifier),
                    "expected_revision": revision,
                    "confirmed": confirmed,
                    "candidate": candidate,
                    "template_hash": candidate_hash,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_template_draft_publish("
                "%s::uuid,%s::bigint,%s::boolean,%s::jsonb,%s::char(64),"
                "%s::char(64),%s::char(64),%s::uuid)"
            ),
            (
                identifier,
                revision,
                confirmed,
                Jsonb(candidate),
                candidate_hash,
                key_hash,
                request_hash,
                trace,
            ),
            organization_id=draft.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def discard_draft(
        self,
        draft_id: UUID | str,
        *,
        expected_revision: int,
        confirmed: bool,
        idempotency_key: str,
        trace_id: str | UUID | None = None,
        actor_id: str | UUID | None = None,
    ) -> dict[str, object]:
        """Move an editable draft to ``REJECTED`` without deleting evidence.

        The protected RPC performs the terminal-state check, revision check,
        idempotency replay and append-only audit in one serializable
        transaction.  In particular, do not reject a non-DRAFT value here
        before the RPC: a retry with the original idempotency key must still
        replay the committed discard result.
        """

        identifier = self._uuid(draft_id, reason_code="DRAFT_ID_INVALID")
        revision = self._revision(expected_revision)
        if type(confirmed) is not bool or not confirmed:
            raise TemplateCatalogError("DISCARD_CONFIRMATION_REQUIRED")
        key = self._idempotency_key(idempotency_key)
        trace = self._trace_id(trace_id)
        if actor_id is not None:
            self._uuid(actor_id, reason_code="ACTOR_ID_INVALID")
        raw_draft = self.get_draft(identifier)
        try:
            draft = TemplateDraft.model_validate(raw_draft)
        except Exception as exc:
            raise TemplateCatalogError("DRAFT_STORED_INVALID") from exc
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            encoded(
                {
                    "operation": "discard",
                    "draft_id": str(identifier),
                    "expected_revision": revision,
                    "confirmed": confirmed,
                }
            )
        ).hexdigest()
        value = self._call(
            "sensor.update",
            (
                "SELECT admin_rpc.sensor_template_draft_discard("
                "%s::uuid,%s::bigint,%s::boolean,%s::char(64),"
                "%s::char(64),%s::uuid)"
            ),
            (identifier, revision, confirmed, key_hash, request_hash, trace),
            organization_id=draft.organization_id,
            write=True,
        )
        return self._unwrap_write(value)

    def validate_published_templates(
        self,
        configuration: GatewayConfiguration,
        *,
        organization_id: UUID | str,
    ) -> bool:
        """Verify each config template by scoped id/version/content/hash."""

        if not isinstance(configuration, GatewayConfiguration):
            raise TemplateCatalogError("CONFIGURATION_INVALID")
        org = self._uuid(organization_id, reason_code="ORGANIZATION_ID_INVALID")
        templates: dict[tuple[str, int], Template] = {}
        for device in configuration.devices:
            key = (device.template.template_id, device.template.version)
            templates.setdefault(key, device.template)
        for (template_id, version), template in sorted(templates.items()):
            candidate = canonical_template(template)
            value = self._call(
                "sensor.read",
                (
                    "SELECT admin_rpc.sensor_template_validate("
                    "%s::uuid,%s::text,%s::bigint,%s::jsonb,%s::char(64))"
                ),
                (org, template_id, version, Jsonb(candidate), template_sha256(template)),
                organization_id=org,
            )
            if isinstance(value, Mapping):
                value = value.get("valid")
            if type(value) is not bool:
                raise TemplateCatalogError("CATALOG_RESPONSE_INVALID")
            if not value:
                return False
        return True

    # Name used by the configuration HTTP factory/wiring code.
    validate_configuration_templates = validate_published_templates


__all__ = ["SensorTemplateCatalogRepository"]

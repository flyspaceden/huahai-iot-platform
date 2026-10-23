from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import media, models
from huahai_iot_farm.repository import FarmError


class Tx:
    def __init__(self, codes, row=None):
        self.org, self.actor, self.codes, self.row = uuid4(), uuid4(), set(codes), row
        self.created = []

    def permissions(self):
        return self.codes

    def membership(self):
        return {"status": "ACTIVE"}

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def one(self, *args):
        return self.row

    def insert(self, table, values):
        self.created.append((table, values))
        return {**values, "asset_id": uuid4(), "upload_state": "PENDING"}

    def execute(self, *args):
        return None


def ticket(purpose="ALERT_RULE_IMPORT"):
    return models.UploadTicket(
        client_asset_id=uuid4(), content_type="application/pdf", byte_size=100, purpose=purpose
    )


def test_import_editor_can_upload_pdf_but_not_photos():
    tx = Tx({"iot.alert_imports.edit"})
    result = media.ticket(tx, ticket(), None)
    assert result["upload_state"] == "PENDING"
    assert tx.created[0][1]["upload_purpose"] == "ALERT_RULE_IMPORT"
    assert media.may_upload(tx)
    with pytest.raises(FarmError):
        media.require_upload(tx, purpose="PHOTO")


def test_company_document_reader_can_read_other_upload_but_cannot_write():
    row = {"asset_id": uuid4(), "upload_purpose": "ALERT_RULE_IMPORT", "upload_state": "VERIFIED"}
    tx = Tx({"iot.alert_imports.read"}, row)
    assert media.asset_access(tx, row["asset_id"]) == row
    with pytest.raises(FarmError):
        media.require_upload(tx, asset=row)


def test_ordinary_document_or_photo_permission_cannot_bypass_import_gate():
    tx = Tx({"documents.read", "documents.create", "photos.read", "photos.submit"})
    row = {"asset_id": uuid4(), "uploaded_by": tx.actor, "upload_purpose": "ALERT_RULE_IMPORT"}
    tx.row = row
    with pytest.raises(FarmError):
        media.asset_access(tx, row["asset_id"])
    with pytest.raises(FarmError):
        media.ticket(tx, ticket(), None)


@pytest.mark.parametrize("stored,purpose", [(None, "ALERT_RULE_IMPORT"), ("ALERT_RULE_IMPORT", "DOCUMENT")])
def test_existing_client_asset_cannot_be_repurposed(stored, purpose):
    row = {
        "asset_id": uuid4(),
        "content_type": "application/pdf",
        "byte_size": 100,
        "sha256": None,
        "upload_purpose": stored,
        "upload_state": "VERIFIED",
    }
    tx = Tx({"iot.alert_imports.edit", "documents.create"}, row)
    with pytest.raises(FarmError) as error:
        media.ticket(tx, ticket(purpose), None)
    assert error.value.code == "COMMAND_PAYLOAD_CONFLICT"


def test_import_ticket_accepts_pdf_only():
    with pytest.raises(ValidationError):
        models.UploadTicket(
            client_asset_id=uuid4(), content_type="image/jpeg", byte_size=100, purpose="ALERT_RULE_IMPORT"
        )

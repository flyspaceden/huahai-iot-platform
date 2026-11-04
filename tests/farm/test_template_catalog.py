from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from huahai_iot_farm import models as m
from huahai_iot_farm import template_catalog as t
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import FarmError


def definition(**changes):
    return {
        "client_command_id": uuid4(),
        "expected_version": 0,
        "fields": [{"key": "ph", "label": "pH", "value_type": "NUMBER"}],
        **changes,
    }


def test_sections_keep_legacy_fields_and_reject_dangling_duplicate_groups():
    assert m.TemplateVersion(**definition()).fields[0].section is None
    field = {"key": "ph", "label": "pH", "value_type": "NUMBER", "section": "水质"}
    assert m.TemplateVersion(**definition(sections=["水质"], fields=[field])).fields[0].section == "水质"
    for sections in [[], ["水质", "水质"], [" "], ["x" * 101]]:
        with pytest.raises(ValidationError):
            m.TemplateVersion(**definition(sections=sections, fields=[field]))


class Tx:
    def __init__(self, allowed=True):
        self.allowed, self.actor, self.saved, self.commands = allowed, uuid4(), [], []

    def one(self, sql, params=()):
        if "current_setting" in sql:
            return {"allowed": self.allowed}
        if sql.startswith("UPDATE"):
            return {"current_version": 1}
        return None

    def insert(self, table, values):
        self.saved.append((table, values))
        return {"template_id": uuid4(), **values}

    def command(self, route, body, callback, identity=False):
        assert identity is True
        self.commands.append(route)
        return callback()


def test_shared_template_create_publish_use_null_scope_and_keep_immutable_groups():
    tx, template = Tx(), uuid4()
    created = t.create(tx, m.TemplateCreate(client_command_id=uuid4(), name="水产", category="AQUACULTURE"))
    assert created["organization_id"] is None
    body = m.TemplateVersion(
        **definition(
            sections=["水质"],
            fields=[{"key": "ph", "label": "pH", "value_type": "NUMBER", "section": "水质"}],
        )
    )
    result = t.publish(tx, template, body)
    assert result["organization_id"] is None and result["version"] == 1
    assert tx.saved[-1][1]["sections"].obj == ["水质"]
    assert tx.saved[-1][1]["fields"].obj[0]["section"] == "水质"
    with pytest.raises(FarmError, match="共享物种"):
        t.create(
            tx,
            m.TemplateCreate(
                client_command_id=uuid4(), name="bad", category="AQUACULTURE", species_id=uuid4()
            ),
        )


def test_company_and_app_identity_cannot_enter_platform_routes_or_publish():
    with pytest.raises(FarmError) as error:
        t.create(Tx(False), m.TemplateCreate(client_command_id=uuid4(), name="bad", category="AQUACULTURE"))
    assert error.value.status == 403
    for actor in [{"platform_super_admin": False, "admin_user_id": "admin"}, {"platform_super_admin": True}]:
        app = FastAPI()
        service = SimpleNamespace(
            context=lambda *args, _actor=actor, **kwargs: _actor,
            run=lambda *args: pytest.fail("未授权身份不能进入事务"),
        )
        routers = []
        app.include_router = lambda router, _routers=routers: _routers.append(router)
        install_farm_routes(app, service=service)
        route = next(
            route
            for route in routers[0].routes
            if route.path == PREFIX + "/platform/templates" and "POST" in route.methods
        )
        with pytest.raises(FarmError) as denied:
            route.endpoint(
                SimpleNamespace(headers={}),
                m.TemplateCreate(client_command_id=uuid4(), name="bad", category="AQUACULTURE"),
            )
        assert denied.value.status == 403


def test_candidate_rls_uses_existing_trusted_platform_context_only():
    sql = (Path(__file__).parents[2] / "sql/postgresql/farm/025_shared_templates.sql").read_text()
    assert "farm.platform_super_admin" in sql and "farm.admin_id" in sql
    assert "organization_id IS NULL" in sql and "FOR DELETE" not in sql
    assert "DROP POLICY" not in sql and "BYPASSRLS" not in sql

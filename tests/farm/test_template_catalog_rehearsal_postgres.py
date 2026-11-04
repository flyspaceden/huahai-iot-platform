"""仅root创建的一次性演练库；绝不回退到当前GUI或canonical库。"""

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from huahai_iot_farm import models as m
from huahai_iot_farm import template_catalog as templates
from huahai_iot_farm.repository import FarmError, Tx


def rehearsal_connections():
    values = []
    for name in ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]:
        filename = os.environ.get(name)
        if not filename:
            pytest.skip("未提供一次性演练库DSN文件")
        path = Path(filename)
        assert path.is_file() and path.stat().st_mode & 0o077 == 0, "演练DSN必须使用私有文件"
        dsn = path.read_text().strip()
        info = conninfo_to_dict(dsn)
        assert info.get("host") == "127.0.0.1" and info.get("port") == "55461"
        assert info.get("dbname", "").startswith("huahai_farm_audit_")
        values.append((dsn, info))
    assert values[0][1]["dbname"] == values[1][1]["dbname"]
    assert values[1][1].get("user") == "huahai_farm_runtime"
    return values[0][0], values[1][0]


def test_shared_template_candidate_real_rls_cas_and_idempotent_publish():
    owner_dsn, runtime_dsn = rehearsal_connections()
    actor, admin = uuid4(), uuid4()
    with psycopg.connect(owner_dsn) as owner:
        owner.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'共享模板隔离演练')", (actor,)
        )
    with psycopg.connect(runtime_dsn, row_factory=dict_row) as connection:
        try:
            connection.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id','',true),"
                "set_config('farm.admin_id',%s,true),set_config('farm.platform_super_admin','false',true)",
                (str(actor), str(admin)),
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
                connection.execute(
                    "INSERT INTO farm.form_templates(name,category) VALUES('禁止公司写共享','AQUACULTURE')"
                )
            connection.execute(
                "SELECT set_config('farm.platform_super_admin','true',true),"
                "set_config('farm.admin_id','',true)"
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
                connection.execute(
                    "INSERT INTO farm.form_templates(name,category) VALUES('禁止无后台身份','AQUACULTURE')"
                )
            connection.execute("SELECT set_config('farm.admin_id',%s,true)", (str(admin),))
            tx = Tx(connection, actor)
            body = m.TemplateCreate(client_command_id=uuid4(), name="演练共享模板", category="AQUACULTURE")
            created = templates.create(tx, body)
            assert created["organization_id"] is None
            assert templates.create(tx, body)["replayed"] is True
            version = m.TemplateVersion(
                client_command_id=uuid4(),
                expected_version=0,
                sections=["水质"],
                fields=[{"key": "ph", "label": "pH", "value_type": "NUMBER", "section": "水质"}],
            )
            published = templates.publish(tx, created["template_id"], version)
            assert published["version"] == 1 and published["organization_id"] is None
            assert templates.publish(tx, created["template_id"], version)["replayed"] is True
            row = connection.execute(
                "SELECT sections,fields FROM farm.form_template_versions WHERE template_id=%s",
                (created["template_id"],),
            ).fetchone()
            assert row["sections"] == ["水质"] and row["fields"][0]["section"] == "水质"
            with pytest.raises(FarmError) as conflict, connection.transaction():
                templates.publish(
                    tx, created["template_id"], version.model_copy(update={"client_command_id": uuid4()})
                )
            assert conflict.value.status == 409
            connection.execute("SELECT set_config('farm.platform_super_admin','false',true)")
            with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
                connection.execute(
                    "UPDATE farm.form_templates SET name='公司不能修改共享' WHERE template_id=%s",
                    (created["template_id"],),
                )
        finally:
            connection.rollback()

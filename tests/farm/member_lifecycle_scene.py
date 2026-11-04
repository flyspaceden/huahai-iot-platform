"""显式独立克隆库：授权生命周期的隔离身份和待加入场景（不代表重置已实现）。"""

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


@pytest.fixture
def rejoin_scene(request):
    if not all(
        os.environ.get(k)
        for k in ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    ):
        pytest.skip("只用显式独立克隆库")
    assert not any(key in os.environ for key in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"))
    assert os.environ.get("PGHOSTADDR", "127.0.0.1") == "127.0.0.1"
    files = [
        Path(os.environ[key])
        for key in ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    ]
    configs = [conninfo_to_dict(path.read_text().strip()) for path in files]
    for info in configs:
        assert not {"options", "hostaddr", "service"} & info.keys()
        assert info["host"] == "127.0.0.1" and info["dbname"].startswith("huahai_farm_audit_")
        assert info["port"] == os.environ.get("HUAI_FARM_REHEARSAL_PORT", "55461")
    assert configs[0]["dbname"] == configs[1]["dbname"]
    assert configs[1]["user"] == "huahai_farm_runtime"
    ids, owner_file, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    ids.update(boss_iam=str(uuid4()), other_org=str(uuid4()), request=str(uuid4()))
    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            (
                "INSERT INTO "
                "iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,'本地合成老板','$argon2id$test-only','ACTIVE','ENROLLED')"
            ),
            (ids["boss_iam"], "member-rejoin-" + ids["boss_iam"]),
        )
        c.execute(
            (
                "INSERT INTO "
                "iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'test-only',now())"
            ),
            (ids["boss_iam"], b"x" * 32),
        )
        c.execute(
            (
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code='VIEWER'"
            ),
            (ids["boss_iam"],),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (ids["boss_iam"], ids["org"]),
        )
        c.execute(
            (
                "INSERT INTO "
                "iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
                "VALUES(%s,%s,'ACTIVE',%s)"
            ),
            (ids["org"], ids["boss_iam"], ids["boss_iam"]),
        )
        c.execute(
            "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
            (ids["boss_iam"], ids["user"]),
        )
        member = c.execute(
            (
                "UPDATE farm.company_memberships SET status='LEFT' WHERE organization_id=%s AND "
                "user_id=%s RETURNING membership_id"
            ),
            (ids["org"], ids["peer"]),
        ).fetchone()[0]
        ids["member"] = str(member)
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'保留身份的另一公司')",
            (ids["other_org"],),
        )
        c.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["other_org"],)
        )
        ids["other_member"] = str(
            c.execute(
                (
                    "INSERT INTO "
                    "farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                    "VALUES(%s,%s,'FARMER','ALL_COMPANY') RETURNING membership_id"
                ),
                (ids["other_org"], ids["peer"]),
            ).fetchone()[0]
        )
        for org, membership in ((ids["org"], member), (ids["other_org"], ids["other_member"])):
            for code, allowed in (("production.feed", False), ("iot.alert_rules.read", True)):
                c.execute(
                    (
                        "INSERT INTO "
                        "farm.member_permission_overrides(organization_id,membership_id,permissio"
                        "n_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s)"
                    ),
                    (org, membership, code, allowed, ids["user"]),
                )
            c.execute(
                (
                    "INSERT INTO "
                    "farm.company_reviewers(organization_id,user_id,assigned_by,valid_from) "
                    "VALUES(%s,%s,%s,now()-interval '1 day')"
                ),
                (org, ids["peer"], ids["user"]),
            )
        c.execute(
            (
                "INSERT INTO "
                "farm.company_reviewers(organization_id,user_id,assigned_by,valid_from,valid_unti"
                "l) VALUES(%s,%s,%s,now()+interval '1 day',now()+interval '2 days')"
            ),
            (ids["org"], ids["peer"], ids["user"]),
        )
        c.execute(
            (
                "INSERT INTO "
                "farm.member_scopes(organization_id,membership_id,unit_id,granted_by,valid_from) "
                "VALUES(%s,%s,%s,%s,now()+interval '1 day')"
            ),
            (ids["org"], member, ids["ua"], ids["user"]),
        )
        c.execute(
            (
                "INSERT INTO "
                "farm.company_join_requests(request_id,organization_id,user_id,status) "
                "VALUES(%s,%s,%s,'PENDING')"
            ),
            (ids["request"], ids["org"], ids["peer"]),
        )
    return ids, owner_file, clients[0], base

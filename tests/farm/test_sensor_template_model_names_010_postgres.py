"""探头型号名（SQL 010）：模板目录是平台共享的，别的组织名下的模板也要能按 template_id 查到名字。
前提：本地测试库已执行 next/010；事务内执行、结束回滚。"""

import uuid
from pathlib import Path

import psycopg
from test_farm_postgres import I

ROOT = Path(__file__).resolve().parents[2]


def test_template_owned_by_another_org_still_resolves_latest_version():
    caller, owner_org = I["organization_id"], I["other_organization_id"]
    template = "tpl-010-" + uuid.uuid4().hex[:8]
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip()) as c:
        user = c.execute("SELECT user_id FROM iam.admin_users LIMIT 1").fetchone()[0]
        c.execute("SET LOCAL session_replication_role = replica")  # 只造目录行，不铺 FK 依赖
        draft = str(uuid.uuid4())
        c.execute(
            "INSERT INTO iot.sensor_template_drafts(draft_id,organization_id,template_id,manufacturer,model_name,"
            "protocol_type,source_ref,created_by) VALUES(%s,%s,%s,'m','m','MODBUS_RTU','s',%s)",
            (draft, owner_org, template, user),
        )
        for version, name in ((1, "旧名"), (2, "新名使用说明书")):
            c.execute(
                "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufacturer,model_name,"
                "protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
                "source_draft_id,published_by) VALUES(%s,%s,%s,'m',%s,'MODBUS_RTU','{}',%s,'[]','[]',%s,%s)",
                (owner_org, template, version, name, f"{version:064x}", draft, user),
            )
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        query = "SELECT template_id,model_name FROM farm.sensor_template_model_names(%s::text[])"
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (caller,))
        found = c.execute(query, ([template],)).fetchall()
        c.execute("SELECT set_config('farm.organization_id','',true)")
        nobody = c.execute(query, ([template],)).fetchall()
        c.rollback()
    assert found == [(template, "新名使用说明书")]  # 不同组织名下的模板可查，取最新版本（整理在 Python 侧）
    assert nobody == []  # 没有公司上下文不返回

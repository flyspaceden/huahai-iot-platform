"""干净首次安装的运行角色策略补充；纯检查，不连接数据库。"""

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "sql/postgresql/bootstrap/002_runtime_operations_policies.sql"
LEGACY = ROOT / "sql/postgresql/migrations/013_admin_operations_bounded.sql"


def test_only_original_013_policy_semantics_are_added():
    source = LEGACY.read_text()
    original = [
        "".join(re.findall(r"'((?:''|[^'])*)'", statement)).replace("''", "'")
        for statement in re.findall(r"EXECUTE ((?:'[^']*'\s*)+);", source)
        if "CREATE POLICY operations_bounded_" in statement
    ]
    actual = re.findall(r"'(CREATE POLICY operations_bounded_[^']+)'", BOOTSTRAP.read_text())
    assert len(original) == len(actual) == 2
    assert actual == original


def test_existing_policy_must_match_command_role_permissiveness_and_both_predicates():
    text = BOOTSTRAP.read_text()
    start = text.index("SELECT * INTO existing_policy")
    block = text[start:text.index("END LOOP;", start)]
    for field in ["polpermissive", "polcmd", "polroles", "polqual", "polwithcheck"]:
        assert "existing_policy." + field in block
    assert "IS DISTINCT FROM expected.using_expression" in block
    assert "IS DISTINCT FROM expected.check_expression" in block
    assert (block.index("已有运行策略与013不一致") < block.index("ELSE")
            < block.index("EXECUTE expected.create_sql"))
    assert "IF marker_exists THEN RAISE EXCEPTION" in block
    assert "runtime_oid=ANY(polroles)" in text and "已有其他运行策略，保留自定义限制并停止" in text


def test_no_role_acl_function_or_business_data_changes():
    text = BOOTSTRAP.read_text()
    assert not re.search(r"\b(GRANT|REVOKE|ALTER|DROP|TRUNCATE|DELETE|UPDATE)\b", text, re.IGNORECASE)
    assert not re.search(r"CREATE\s+(ROLE|FUNCTION|TABLE|SCHEMA)", text, re.IGNORECASE)
    assert re.findall(r"INSERT INTO ([\w.]+)", text) == ["iam.schema_migrations"]
    assert text.count("EXECUTE ") == 1 and "EXECUTE expected.create_sql;" in text
    assert "IF NOT marker_exists THEN\n  INSERT INTO iam.schema_migrations" in text
    assert text.count("\nBEGIN;") == text.count("\nCOMMIT;") == 1


def test_full_known_contract_bodies_and_safe_runtime_role_are_required():
    text = BOOTSTRAP.read_text()
    for path, name in [
        (LEGACY, "admin_rpc.operations_bounded_contract_status"),
        (ROOT / "sql/postgresql/migrations/014_admin_ingest_scope_projection.sql",
         "admin_rpc.ingest_scope_projection_contract_status"),
        (ROOT / "sql/postgresql/sensor_config/009_channel_public_read.sql",
         "service_rpc.sensor_channel_public_read"),
    ]:
        body = re.search(r"CREATE OR REPLACE FUNCTION " + re.escape(name) + r"\(.*?AS \$\$(.*?)\$\$;",
                         path.read_text(), re.DOTALL).group(1)
        assert hashlib.sha256(body.encode()).hexdigest() in text
    assert "sensor_channel_public_read_pre_collection_066" in text
    for flag in ["rolcanlogin", "rolinherit", "rolsuper", "rolbypassrls", "rolcreaterole",
                 "rolcreatedb", "rolreplication"]:
        assert flag in text
    assert "bounded-'runtime_policies_present' IS DISTINCT FROM" in text
    assert "admin_rpc.ingest_scope_projection_contract_status() IS DISTINCT FROM" in text
    assert "预警后台隔离或只读契约偏离已核基线" in text


def test_own_marker_checksum_is_fixed_and_old_migration_markers_are_never_written():
    text = BOOTSTRAP.read_text()
    digest = hashlib.sha256(b"bootstrap_002_runtime_operations_policies:v1:2026-10-27").hexdigest()
    assert text.count(digest) == 2
    assert "installed.status<>'APPLIED'" in text
    assert re.findall(r"VALUES\('([^']+)'", text) == ["bootstrap_002_runtime_operations_policies"]

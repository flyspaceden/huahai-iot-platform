"""Read-only plan benchmark under the existing RPC owner and real session scope.

No role grants, forged sessions, function replacement, or business table writes.
Session authorization is used only to establish the same IAM context as the
normal authenticated request, then the existing SECURITY DEFINER owner is used.
Only timing/node counts are printed; plan conditions and secrets are omitted.
"""

import json
import re
import sys
from pathlib import Path

import psycopg

profile = json.load(sys.stdin)
secret = Path("/opt/huahai-iot/container-secrets/postgres_superuser_password").read_text().strip()
target = "8a8f96a4-ca51-409a-8ac2-418db39b3785"
with psycopg.connect("host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner", password=secret) as c:
    definition = c.execute(
        "SELECT pg_get_functiondef('admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text)'::regprocedure)"
    ).fetchone()[0]
    source = definition[definition.index("WITH events AS") : definition.index(" RETURN result;")]
    source = source.replace(" INTO result FROM chosen r;", " FROM chosen r;")
    for index, name in enumerate(
        (
            "target",
            "selected_metric",
            "since_ms",
            "until_ms",
            "latest_only",
            "selected_gateway",
            "selected_channel",
        ),
        1,
    ):
        source = re.sub(r"\b" + name + r"\b", "$" + str(index), source)
    c.rollback()
    for name, sql in [
        ("current", source),
        ("materialized", source.replace("WITH events AS (", "WITH events AS MATERIALIZED (")),
    ]:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute(
            "SELECT iam.authorize_request(%s,'telemetry.read',%s,%s)",
            (profile["token_hash"], "00000000-0000-0000-0000-000000000001", target),
        )
        c.execute("RESET SESSION AUTHORIZATION")
        c.execute("SET LOCAL ROLE huahai_admin_data_rpc_owner")
        c.execute("SET LOCAL statement_timeout='15s'")
        c.execute("SET LOCAL plan_cache_mode=force_generic_plan")
        c.execute("PREPARE category_plan(uuid,integer,bigint,bigint,boolean,uuid,text) AS " + sql)
        try:
            plan = c.execute(
                "EXPLAIN (ANALYZE,FORMAT JSON) EXECUTE category_plan('"
                + target
                + "'::uuid,NULL,NULL,NULL,true,NULL,NULL)"
            ).fetchone()[0][0]
            print("BENCHMARK", name, plan.get("Execution Time"))

            def show(p):
                if p.get("Actual Rows", 0) > 50 or p.get("Actual Loops", 0) > 10:
                    print(
                        "PLAN_NODE",
                        p.get("Node Type"),
                        p.get("Relation Name"),
                        p.get("Actual Rows"),
                        p.get("Actual Loops"),
                    )
                for x in p.get("Plans", []):
                    show(x)

            show(plan["Plan"])
        except psycopg.Error as e:
            print("BENCHMARK_SQLSTATE", name, e.sqlstate)
        c.rollback()
        c.execute("DEALLOCATE ALL")
        c.commit()

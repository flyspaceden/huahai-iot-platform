"""新增动作SQL与Python保持同一兼容优先级，仅隔离审计库。"""

# ruff: noqa: F811 -- 受控fixture。

import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401


@pytest.mark.parametrize("kind", ["gateway", "sensor"])
@pytest.mark.parametrize(
    "create,update,expected",
    [(True, False, True), (False, True, False), (None, False, False), (None, True, True), (None, None, None)],
)
def test_sql_explicit_create_wins_and_legacy_denial_survives(request, kind, create, update, expected):
    guarded_connections()
    scene = request.getfixturevalue("collection_scene")
    with scene.s.owner() as c:
        try:
            actor = c.execute(
                "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
                (scene.gateways[0],),
            ).fetchone()[0]
            grants = [
                {"permission_code": kind + suffix, "allowed": allowed}
                for suffix, allowed in [(":create", create), (":update", update)]
                if allowed is not None
            ]
            c.execute(
                "INSERT INTO iam.function_permission_sets(user_id,organization_id,updated_by,grants) "
                "VALUES(%s,%s,%s,%s)",
                (actor, scene.s.ids["org"], actor, Jsonb(grants)),
            )
            result = c.execute(
                "SELECT iam.function_override(%s,%s,%s)", (actor, scene.s.ids["org"], kind + ":create")
            ).fetchone()[0]
            assert result is expected
            assert (
                c.execute(
                    "SELECT grants FROM iam.function_permission_sets WHERE user_id=%s AND organization_id=%s",
                    (actor, scene.s.ids["org"]),
                ).fetchone()[0]
                == grants
            )
        finally:
            c.rollback()

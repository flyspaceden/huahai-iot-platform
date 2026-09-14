import pytest
from test_mqtt_storage import database  # noqa: F401


def test_application_roles_cannot_mint_or_delete_admissions(database):  # noqa: F811
    with database() as connection:
        for role in ['huahai_mqtt', 'huahai_admin_login', 'huahai_mqtt_provisioner',
                     'huahai_admin_data_rpc_owner']:
            for privilege in ['INSERT', 'DELETE', 'TRUNCATE']:
                allowed = connection.execute(
                    "SELECT has_table_privilege(%s,'iot.mqtt_device_admissions',%s)",
                    (role, privilege)).fetchone()[0]
                assert not allowed


def test_existing_identity_remains_test_only(database):  # noqa: F811
    import psycopg
    with database() as connection:
        with pytest.raises(psycopg.errors.RaiseException, match='source policy is immutable'):
            connection.execute("UPDATE iot.mqtt_identities SET source_policy='DEVICE'")
        connection.rollback()
        assert connection.execute('SELECT count(*) FROM iot.mqtt_device_admissions').fetchone()[0] == 0


def test_fabricated_approval_uuid_does_not_grant_admission(database):  # noqa: F811
    import psycopg
    with database() as connection, pytest.raises(
        psycopg.errors.RaiseException, match='approval evidence mismatch'
    ):
        connection.execute("""INSERT INTO iot.mqtt_device_admissions
                (request_id,gateway_id,station_id,organization_id,node_id,credential_version,
                 approved_at,expires_at)
                SELECT gen_random_uuid(),i.gateway_id,g.station_id,s.organization_id,
                  i.node_id,i.credential_version,now(),now()+interval '1 day'
                FROM iot.mqtt_identities i JOIN iot.gateways g USING(gateway_id)
                JOIN iot.stations s USING(station_id)""")

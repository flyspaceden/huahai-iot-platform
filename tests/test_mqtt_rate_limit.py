# ruff: noqa: F811
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_mqtt_storage import TOPIC, database  # noqa: F401

from huahai_iot.mqtt_rate_limit import PostgresMQTTRateLimiter


def test_invalid_topics_never_connect():
    limiter = PostgresMQTTRateLimiter(lambda: pytest.fail("no DB for invalid topic"))
    for topic in [None, "", "#", TOPIC + "/extra", TOPIC.replace("mqtt-node", "../")]:
        assert limiter.check(topic).reason_code == "INVALID_TOPIC"


def test_persistent_concurrent_sliding_quota(database):
    def restricted():
        connection = database()
        connection.execute("SET ROLE huahai_mqtt")
        return connection

    def check(_):
        return PostgresMQTTRateLimiter(restricted).check(TOPIC)

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(check, range(75)))
    assert sum(r.allowed for r in results) == 60
    assert all(0 < r.retry_after <= 60 for r in results if not r.allowed)
    # New object/connection cannot reset the quota and no ingest rejection is written.
    assert check(None).reason_code == "RATE_LIMIT"
    with database() as c:
        assert c.execute("SELECT cardinality(accepted_at) FROM iot.mqtt_rate_buckets").fetchone()[0] == 60
        assert c.execute("SELECT count(*) FROM iot.mqtt_rejections").fetchone()[0] == 0
        c.execute(
            "UPDATE iot.mqtt_rate_buckets SET accepted_at=ARRAY[clock_timestamp()-interval '61 seconds']"
        )
    assert check(None).allowed


def test_unknown_and_expired_do_not_create_buckets(database):
    limiter = PostgresMQTTRateLimiter(database)
    for n in range(20):
        assert limiter.check(TOPIC.replace("mqtt-node", f"unknown-{n}")).reason_code == "IDENTITY_INVALID"
    with database() as c:
        c.execute("UPDATE iot.mqtt_identities SET expires_at=clock_timestamp()-interval '1 second'")
    assert limiter.check(TOPIC).reason_code == "IDENTITY_INVALID"
    with database() as c:
        assert c.execute("SELECT count(*) FROM iot.mqtt_rate_buckets").fetchone()[0] == 0


def test_revoked_identity_fails_with_existing_bucket(database):
    limiter = PostgresMQTTRateLimiter(database)
    assert limiter.check(TOPIC).allowed
    with database() as c:
        c.execute("UPDATE iot.mqtt_identities SET status='REVOKED'")
    assert limiter.check(TOPIC).reason_code == "IDENTITY_INVALID"


def test_bucket_cannot_be_reset_by_service_role(database):
    import psycopg

    with database() as c:
        c.execute("SET ROLE huahai_mqtt")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("DELETE FROM iot.mqtt_rate_buckets")


def test_other_device_not_blocked_by_saturated_device(database):
    with database() as c:
        gateway_id = c.execute("""INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status)
            SELECT station_id,'quota-other','quota-other','PENDING' FROM iot.gateways
            WHERE node_id='mqtt-node' RETURNING gateway_id""").fetchone()[0]
        c.execute(
            """INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,
            hash_key_version) VALUES(%s,1,repeat('a',64),'quota-test')""",
            (gateway_id,),
        )
        c.execute(
            "UPDATE iot.gateways SET auth_status='ACTIVE',serial_no='TEST-QUOTA-OTHER' WHERE gateway_id=%s",
            (gateway_id,),
        )
        c.execute(
            """INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,
            credential_version,status,sync_status,expires_at)
            VALUES(%s,'quota-other','quota-other','quota-other',1,'ACTIVE','SYNCED',
            clock_timestamp()+interval '1 day')""",
            (gateway_id,),
        )
    limiter = PostgresMQTTRateLimiter(database)
    for _ in range(60):
        assert limiter.check(TOPIC).allowed
    assert not limiter.check(TOPIC).allowed
    assert limiter.check(TOPIC.replace("mqtt-node", "quota-other")).allowed

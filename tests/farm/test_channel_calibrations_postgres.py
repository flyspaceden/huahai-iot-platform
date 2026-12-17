"""正常塘上下文中的新通道登记，无旧sensor档案且无需第二位审核人。"""

import base64
import io
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_collection_postgres import collection_scene, resolve  # noqa: F401
from test_pond_maps_postgres import maps_scene, isolated_scene  # noqa: F401
from test_postgres_calibration_adapter import _session

from huahai_iot.mqtt_v2_storage import ChannelMQTTStore
from huahai_iot_admin.api import SESSION_COOKIE, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import token_hash


@pytest.mark.parametrize("scoped", [False, True])
def test_new_channel_direct_calibration_history_permission_and_ingest(collection_scene, scoped):
    scene = collection_scene
    gateway, unit, company = scene.gateways[0], scene.s.ids["ua"], scene.s.ids["org"]
    now = datetime.now(UTC)
    scene.deploy(gateway, unit, now-timedelta(days=2))
    scene.register(now-timedelta(days=1))
    if scoped:
        unit=scene.s.ids["ua2"]
        scene.deploy(gateway,unit,now-timedelta(hours=1))
    proof = resolve(scene, now)
    channel = scene.payloads[gateway]["config"]["devices"][0]["channels"][0]["channel_id"]
    actor = uuid4()
    with scene.s.owner() as c:
        c.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status)"
                  " VALUES(%s,%s,'校准登记测试','$argon2id$unusable','ACTIVE','ENROLLED')", (actor,str(actor)))
        c.execute("INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                  "VALUES(%s,%s,'local-calibration',now())", (actor,b'x'*32))
        c.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s",(actor,'VIEWER' if scoped else 'PLATFORM_SUPER_ADMIN'))
        if scoped:
            from psycopg.types.json import Jsonb
            c.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",(actor,company))
            c.execute("INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",(actor,scene.s.ids["a"]))
            business=c.execute("INSERT INTO farm.business_users(display_name,linked_admin_user_id) VALUES('本塘校准人员',%s) RETURNING user_id",(actor,)).fetchone()[0]
            member=c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",(company,business)).fetchone()[0]
            c.execute("INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",(company,member,unit,scene.s.ids["user"]))
            c.execute("INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) VALUES(%s,%s,%s,%s)",
                (actor,company,Jsonb([{"permission_code":code,"allowed":True} for code in ["surface.backend.access","sensor:calibrate","sensor:read"]]),actor))
        actor_version=c.execute("SELECT version FROM iam.admin_users WHERE user_id=%s",(actor,)).fetchone()[0]
        assert c.execute("SELECT count(*) FROM iot.sensors WHERE gateway_id=%s",(gateway,)).fetchone()[0] == 0

    def connect():
        c = scene.s.owner()
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.commit()
        return c

    repo = PostgresAdminRepository(connect_factory=connect)
    token, csrf = uuid4().hex, uuid4().hex
    repo.create_session(replace(_session(str(actor),str(actor)), token_hash=token_hash(token),csrf_hash=token_hash(csrf),user_version=actor_version))
    app = create_admin_app(repository=repo, farm_service=scene.s.service,
                           function_permission_service=FunctionPermissionService(repo))
    client = TestClient(app, base_url="https://iot-admin.huahainongke.com")
    client.cookies.set(SESSION_COOKIE, token)
    client.headers.update({"Origin":"https://iot-admin.huahainongke.com","X-CSRF-Token":csrf})
    path = f"/api/iot/admin/v1/gateways/{gateway}/channel-calibrations/{channel}"
    def get():
        response = client.get(path,params={"unit_id":unit,"editing":"true"})
        assert response.status_code == 200, response.text
        return response.json()["data"]
    value=get()
    assert value["version"]==0 and value["state"]=="UNVERIFIED"
    body={"expected_version":0,"binding_revision":value["binding_revision"],"binding":value["binding"],
          "source_type":"FACTORY","outcome":"PASS","performed_by":"本地测试厂家",
          "performed_at":(now-timedelta(days=3)).isoformat(),"due_at":(now+timedelta(days=30)).isoformat(),
          "notes":"合成校准记录，用于接口验收"}
    if not scoped:
        from pypdf import PdfWriter
        output=io.BytesIO()
        writer=PdfWriter()
        writer.add_blank_page(200,200)
        writer.write(output)
        body["evidence_file"]={"filename":"合成出厂校准.pdf","content_base64":base64.b64encode(output.getvalue()).decode()}
    key=uuid4().hex
    def post(payload=body,command=key,selected_unit=unit):
        return client.post(path,params={"unit_id":selected_unit},json=payload,headers={"Idempotency-Key":command})
    saved=post()
    assert saved.status_code==201,saved.text
    record=saved.json()["data"]["record"]
    assert post().json()["data"]["record"]==record
    if not scoped:
        original=client.get(path + "/" + record["calibration_id"] + "/evidence",params={"unit_id":unit})
        assert original.status_code==200,original.text
        assert original.content==output.getvalue()
    assert get()["state"]=="VERIFIED"
    summary=client.get(path.rsplit("/",1)[0],params={"unit_id":unit})
    assert summary.status_code==200,summary.text
    assert next(item for item in summary.json()["data"] if item["channel_id"]==channel)["state"]=="VERIFIED"
    assert post(command=uuid4().hex).status_code==409
    assert post(selected_unit=scene.s.ids["ua"] if scoped else scene.s.ids["ua2"]).status_code==404
    with scene.s.owner() as c, c.cursor() as cursor:
        assert cursor.execute("SELECT count(*) FROM iam.change_requests WHERE organization_id=%s",(company,)).fetchone()[0]==0
        cursor.execute("SET LOCAL ROLE huahai_mqtt")
        reading={"metric_code":41206,"channel_id":channel,"binding_revision":1,"observed_at_ms":int(datetime.now(UTC).timestamp()*1000)+50}
        assert ChannelMQTTStore._channel_calibration(cursor,gateway,reading,proof)["id"]==record["calibration_id"]
        assert ChannelMQTTStore._channel_calibration(cursor,gateway,reading,{**proof,"installation_period_id":str(uuid4())}) is None
    failed=post({**body,"expected_version":1,"outcome":"FAIL","notes":"复测未通过"},uuid4().hex)
    assert failed.status_code==201,failed.text
    state=get()
    assert state["state"]=="REJECTED" and len(state["items"])==2
    with scene.s.owner() as c, c.cursor() as cursor:
        cursor.execute("SET LOCAL ROLE huahai_mqtt")
        reading["observed_at_ms"]=int(datetime.now(UTC).timestamp()*1000)+50
        assert ChannelMQTTStore._channel_calibration(cursor,gateway,reading,proof) == {"state": "REJECTED"}

    expired=post({**body,"expected_version":2,"due_at":(now-timedelta(days=1)).isoformat()},uuid4().hex)
    assert expired.status_code==201,expired.text
    assert get()["state"]=="EXPIRED"
    assert post({**body,"expected_version":3,"performed_at":(now+timedelta(days=1)).isoformat()},uuid4().hex).status_code==422
    before=post({**body,"expected_version":3,"binding":{}},uuid4().hex)
    assert before.status_code==409
    assert get()["version"]==3
    
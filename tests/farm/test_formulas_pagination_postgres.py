"""目录使用明确模板主键分页；species_id相同或为NULL不得丢行。"""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
from test_farm_postgres import ORG_PATH, I
from test_farm_postgres import clients as clients
from test_farm_postgres import database as database

from huahai_iot_farm.local_fixture import LOCAL_PROFILES


def test_templates_paginate_by_template_id_with_same_and_null_species(clients):
    expected = {str(uuid4()) for _ in range(104)}
    identities = sorted(expected)
    other_company = str(uuid4())
    root = Path(__file__).resolve().parents[2]
    with psycopg.connect((root / ".local/farm-dev/owner-dsn").read_text()) as connection:
        assert connection.info.host == "127.0.0.1"
        assert connection.info.port == 55461
        assert connection.info.dbname == "huahai_farm_local_20261015"
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO farm.form_templates(template_id,organization_id,species_id,"
                "category,name,current_version) VALUES(%s,%s,%s,%s,%s,1)",
                [
                    (
                        identifier,
                        I["organization_id"],
                        I["species_id"] if index < 52 else None,
                        "AQUACULTURE",
                        "本机模板分页-" + identifier,
                    )
                    for index, identifier in enumerate(identities)
                ],
            )
            cursor.executemany(
                "INSERT INTO farm.form_template_versions(template_id,organization_id,version,"
                "fields,created_by,content_hash) VALUES(%s,%s,1,'[]'::jsonb,%s,%s)",
                [
                    (identifier, I["organization_id"], LOCAL_PROFILES["admin"], sha256(b"[]").hexdigest())
                    for identifier in identities
                ],
            )
        connection.execute(
            "INSERT INTO farm.form_templates(template_id,organization_id,category,name) "
            "VALUES(%s,%s,'AQUACULTURE','其他公司不可读模板')",
            (other_company, I["other_organization_id"]),
        )
    cursor, seen, visited = None, set(), set()
    while True:
        params = {"limit": 17, **({"cursor": cursor} if cursor else {})}
        response = clients["farmer"].get(ORG_PATH + "/templates", params=params)
        assert response.status_code == 200, response.text
        page = response.json()["data"]
        current = [row["template_id"] for row in page["items"]]
        assert not set(current) & seen, "template cursor cannot repeat prior rows"
        seen.update(current)
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
        assert cursor and cursor not in visited, "cursor must advance even when species_id is NULL"
        visited.add(cursor)
    assert expected <= seen, "all 52 same-species and 52 general templates remain reachable"
    assert other_company not in seen

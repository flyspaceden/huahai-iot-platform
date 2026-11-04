"""独立识别出口的只读来源；不接受worker指定身份，不领取或发送任务。"""

from psycopg.rows import dict_row


def pending(connect_factory):
    with connect_factory() as connection:
        connection.row_factory = dict_row
        connection.execute("SET TRANSACTION READ ONLY")
        identity = connection.execute(
            "SELECT coalesce(pg_has_role(session_user,"
            "to_regrole('huahai_lab_egress_reader'),'MEMBER'),false) "
            "AS allowed,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=session_user"
        ).fetchone()
        if not identity or not identity["allowed"] or identity["rolsuper"] or identity["rolbypassrls"]:
            raise RuntimeError("识别出口须使用独立的受限读取身份")
        return connection.execute("SELECT * FROM farm.lab_dispatch_pending()").fetchall()

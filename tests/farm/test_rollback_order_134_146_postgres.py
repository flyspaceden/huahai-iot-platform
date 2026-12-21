"""迁移 134–147 的回退次序：后面的还要用前面的表、函数、授权时，前面的不许先退。

只在显式指定的本机审计库运行；全部在用例自己的事务里，最后撤销。"""
# ruff: noqa: F401,F811

import pytest
from psycopg.errors import ObjectNotInPrerequisiteState as Refused
from test_gateway_hardware_130_postgres import NEXT, roll_back_to, run_file, scene
from test_pond_maps_postgres import isolated_scene, maps_scene

# {迁移: 还在用它的}
LATER = {
    132: "147、141、138、134",
    134: "147、141、138",
    136: "144",
    138: "146、141",
    139: "145、143、141、140",
    141: "147、146",
}


def down(number):
    [path] = (NEXT / "rollback").glob(f"{number}_*_down.sql")
    return path


def everything(s):
    """函数、表列、约束、索引、触发器、策略、授权；以及历史合同。"""
    return s.conn.execute(
        "SELECT (SELECT md5(string_agg(pg_get_functiondef(p.oid)||p.proowner::regrole||coalesce(p.proacl::text,''),'' "
        "  ORDER BY p.oid::regprocedure::text)) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
        "  WHERE n.nspname IN('farm','iot','iam','admin_rpc','service_rpc') AND p.prokind='f'),"
        " (SELECT md5(string_agg(c.relname||a.attname||a.atttypid::regtype||coalesce(a.attacl::text,''),'' "
        "  ORDER BY c.oid::regclass::text,a.attname)) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid "
        "  JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN('farm','iot','iam') AND a.attnum>0 "
        "  AND NOT a.attisdropped AND c.relkind IN('r','v','p')),"
        " (SELECT md5(string_agg(conrelid::regclass||conname||pg_get_constraintdef(oid),'' ORDER BY "
        "  conrelid::regclass::text,conname)) FROM pg_constraint WHERE conrelid<>0),"
        " (SELECT md5(string_agg(indexdef,'' ORDER BY schemaname,indexname)) FROM pg_indexes "
        "  WHERE schemaname IN('farm','iot','iam')),"
        " (SELECT md5(string_agg(pg_get_triggerdef(oid),'' ORDER BY tgrelid::regclass::text,tgname)) "
        "  FROM pg_trigger WHERE NOT tgisinternal),"
        " (SELECT md5(string_agg(tablename||policyname||roles::text||cmd||coalesce(qual,'')||coalesce(with_check,''),'' "
        "  ORDER BY schemaname,tablename,policyname)) FROM pg_policies),"
        " farm._history_contract_ok(),farm._history_contract_hash()"
    ).fetchone()


@pytest.mark.parametrize("number", LATER)
def test_rollback_waits_for_the_later_ones_that_need_it(scene, number):
    before = everything(scene)
    with pytest.raises(Refused, match=f"{number} 回退被拒绝：{LATER[number]} 还在"):
        run_file(scene, down(number))
    assert everything(scene) == before


def test_all_the_way_down_and_up_again(scene):
    s = scene
    before = everything(s)

    def up():
        for path in sorted(NEXT.glob("1[3-5][0-9]_*.sql")):
            if int(path.name[:3]) >= 134:
                s.conn.execute(f"DROP TABLE IF EXISTS _m{path.name[:3]}_contract")
                run_file(s, path)

    up()
    assert everything(s) == before
    roll_back_to(s, 133)
    bare = everything(s)
    assert bare != before and bare[-2:] == before[-2:]
    for number in range(147, 133, -1):  # 再退一遍什么都不变
        s.conn.execute(f"DROP TABLE IF EXISTS _m{number}_contract")
        run_file(s, down(number))
    assert everything(s) == bare
    up()
    assert everything(s) == before

"""admin_rpc 里的函数名不能撞上后台启动核对的禁用词。

后台每次启动都查 admin_rpc 的 *_contract_status()：只要有函数名带 receipt、dispatch、oss 等字样，
就认为越界并拒绝启动，新旧代码都起不来。这里从那些函数的定义里取出禁用词，逐个比对迁移新建的函数名。"""

import fnmatch
import re
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[2] / "sql/baseline"
LIVE = (BASE / "live_schema_before_20261114.sql").read_text(encoding="utf-8")
# %phase5% 只用来圈出要核对权限的函数，不是禁用词。
RESERVED = sorted(set(re.findall(r"proname\s+LIKE\s+'([^']+)'", LIVE, re.I)) - {"%phase5%"})
CREATED = re.compile(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+admin_rpc\.\"?(\w+)", re.I | re.M)


def reserved(name):
    return [p for p in RESERVED if fnmatch.fnmatchcase(name, p.replace("%", "*"))]


def test_reserved_words_are_read_from_the_startup_checks():
    assert {"%receipt%", "%dispatch%", "%emergency%", "%oss%", "%tdengine%"} <= set(RESERVED)
    assert reserved("stock_receipt_create") == ["%receipt%"]


@pytest.mark.parametrize("path", sorted((BASE / "next").glob("*.sql")), ids=lambda p: p.name)
def test_migration_does_not_use_a_reserved_name(path):
    hits = {n: reserved(n) for n in CREATED.findall(path.read_text(encoding="utf-8")) if reserved(n)}
    assert not hits, f"这些函数名会让后台启动不了，换个名字：{hits}"

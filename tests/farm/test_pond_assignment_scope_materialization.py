"""SQL执行边界契约；混合公司真实数据仍由联合PG验收验证。"""

from pathlib import Path


def test_strict_assignment_only_reads_materialized_company_candidates():
    sql = (Path(__file__).resolve().parents[2] /
           'sql/postgresql/farm/087_pond_assignment_scope_materialization.sql').read_text()
    first, later = sql.split('), eligible AS MATERIALIZED (', 1)
    assert 'WITH source_eligible AS MATERIALIZED' in first
    assert 'farm.collection_pond_assignment(' not in first
    assert 'business.organization_id=farm.company()' in first
    assert 'FROM source_eligible e' in later
    assert 'farm.collection_pond_assignment(' in later
    assert 'candidates AS MATERIALIZED' in later

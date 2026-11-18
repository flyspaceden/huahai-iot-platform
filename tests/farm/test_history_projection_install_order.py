"""安装器必须先完成149已批准canonical，再安装固定合同150。零网络。"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def test_history_projection_is_installed_after_approved_latest_baseline():
    root = Path(__file__).resolve().parents[2]
    spec = spec_from_file_location("history150_local_install_plan", root / "scripts/farm/run_local.py")
    runner = module_from_spec(spec)
    spec.loader.exec_module(runner)
    base = root / "sql/postgresql"
    plan = runner.local_migration_plan(base)
    names = [str(path.relative_to(base)) for path in plan]
    previous = "farm/149_collection_latest_candidate_barrier.sql"
    current = "farm/150_history_projection.sql"
    assert names.count(current) == 1 and names.index(previous) < names.index(current)
    position = names.index(current)
    assert runner.local_migration_plan(base, set(names[:position]))[0] == base / current

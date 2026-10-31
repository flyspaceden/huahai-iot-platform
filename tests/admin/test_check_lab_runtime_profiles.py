import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / 'scripts' / 'check_lab_runtime_profiles.py'
spec = importlib.util.spec_from_file_location('check_lab_runtime_profiles', PATH)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

DISABLED = {'HUAI_FARM_LAB_VISION_ENABLED': 'false', 'HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED': 'false'}
ENABLED = {
    'HUAI_FARM_LAB_VISION_ENABLED': 'true', 'HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED': 'true',
    'HUAI_SENSOR_VISION_ENABLED': 'true', 'HUAI_SENSOR_VISION_API': 'bailian',
    'HUAI_SENSOR_VISION_ENDPOINT': 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions',
    'HUAI_SENSOR_VISION_ALLOWED_ORIGIN': 'https://dashscope.aliyuncs.com',
    'HUAI_SENSOR_VISION_MODEL': 'qwen3-vl-plus', 'HUAI_SENSOR_VISION_KEY_FILE': '/synthetic/not-read.key',
}


def worker(env, company='00000000-0000-0000-0000-000000000001'):
    return {**env, 'HUAI_FARM_TASK_COMPANY_ID': company}


def test_disabled_and_enabled_match_without_reading_secret():
    assert check.compare(DISABLED, [worker(DISABLED), worker(DISABLED, '00000000-0000-0000-0000-000000000002')]) == 2
    assert check.compare(ENABLED, [worker(ENABLED)]) == 1


@pytest.mark.parametrize('api,task', [
    ({}, DISABLED),
    ({**DISABLED, 'HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED': ''}, DISABLED),
    ({**DISABLED, 'HUAI_FARM_LAB_VISION_ENABLED': 'true'}, DISABLED),
    (ENABLED, {**ENABLED, 'HUAI_SENSOR_VISION_ENABLED': 'false'}),
    (ENABLED, {**ENABLED, 'HUAI_SENSOR_VISION_MODEL': ''}),
    (ENABLED, {**ENABLED, 'HUAI_SENSOR_VISION_API': 'other'}),
    (ENABLED, {**ENABLED, 'HUAI_SENSOR_VISION_MODEL': 'qwen3.8-flash'}),
    (DISABLED, ENABLED),
])
def test_missing_invalid_and_mismatched_configuration_fails(api, task):
    with pytest.raises(check.CheckError):
        check.compare(api, [worker(task)])


def test_each_company_required_and_unique():
    for workers in ([], [worker(DISABLED, '')], [worker(DISABLED), worker(DISABLED)]):
        with pytest.raises(check.CheckError):
            check.compare(DISABLED, workers)


def test_read_unit_checks_pid_and_does_not_return_unrelated_secrets(monkeypatch):
    monkeypatch.setattr(check, 'systemd_pid', lambda unit: 123)
    monkeypatch.setattr(check, 'start_time', lambda pid: b'100')
    original = Path.read_bytes
    def read(path):
        if str(path) == '/proc/123/cmdline':
            return b'python\0-m\0huahai_iot_farm.runtime_tasks\0--task\0lab-documents\0--interval-seconds\0' b'30\0--actor-id\0' b'00000000-0000-0000-0000-000000000003\0--execute\0--company-id\0' + b'00000000-0000-0000-0000-000000000001\0'
        if str(path) == '/proc/123/environ':
            return b'HUAI_FARM_LAB_VISION_ENABLED=false\0HUAI_FARM_TASK_COMPANY_ID=00000000-0000-0000-0000-000000000001\0UNRELATED_SECRET=do-not-print\0'
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', read)
    env, _, _ = check.read_unit('lab@one.service', 'worker')
    assert env == {'HUAI_FARM_LAB_VISION_ENABLED': 'false', 'HUAI_FARM_TASK_COMPANY_ID': '00000000-0000-0000-0000-000000000001'}


def test_read_unit_rejects_changed_process(monkeypatch):
    pids = iter([123, 124])
    monkeypatch.setattr(check, 'systemd_pid', lambda unit: next(pids))
    monkeypatch.setattr(check, 'start_time', lambda pid: b'100')
    monkeypatch.setattr(Path, 'read_bytes', lambda path: b'huahai_iot_admin.production:create_production_admin_app\0' if str(path).endswith('/cmdline') else b'')
    with pytest.raises(check.CheckError, match='进程已变化'):
        check.read_unit('api.service', 'api')


def test_worker_identity_must_match_startup_arguments(monkeypatch):
    monkeypatch.setattr(check, 'systemd_pid', lambda unit: 123)
    monkeypatch.setattr(check, 'start_time', lambda pid: b'100')
    def read(path):
        if str(path).endswith('/cmdline'):
            return (b'python\0-m\0huahai_iot_farm.runtime_tasks\0--task\0lab-documents\0--interval-seconds\0' b'30\0--actor-id\0' b'00000000-0000-0000-0000-000000000003\0--execute\0--company-id\0'
                    b'00000000-0000-0000-0000-000000000002\0')
        return b'HUAI_FARM_TASK_COMPANY_ID=00000000-0000-0000-0000-000000000001\0'
    monkeypatch.setattr(Path, 'read_bytes', read)
    with pytest.raises(check.CheckError, match='不一致'):
        check.read_unit('lab@one.service', 'worker')


def test_duplicate_company_uuid_normalized():
    a = 'abcdefab-cdef-abcd-efab-cdefabcdefab'
    with pytest.raises(check.CheckError, match='重复'):
        check.compare(DISABLED, [worker(DISABLED, a), worker(DISABLED, a.upper())])


@pytest.mark.parametrize('extra', [
    b'--task\0quality-reports\0',
    b'--company-id\0' b'00000000-0000-0000-0000-000000000002\0',
    b'--execute\0',
    b'--task=quality-reports\0',
    b'--company-id=00000000-0000-0000-0000-000000000002\0',
    b'--comp=00000000-0000-0000-0000-000000000002\0',
])
def test_reject_duplicate_argparse_options(monkeypatch, extra):
    monkeypatch.setattr(check, 'systemd_pid', lambda unit: 123)
    monkeypatch.setattr(check, 'start_time', lambda pid: b'100')
    command = (b'python\0-m\0huahai_iot_farm.runtime_tasks\0--task\0lab-documents\0--interval-seconds\0' b'30\0--actor-id\0' b'00000000-0000-0000-0000-000000000003\0--execute\0'
               b'--company-id\0' b'00000000-0000-0000-0000-000000000001\0' + extra)
    monkeypatch.setattr(Path, 'read_bytes', lambda path: command if str(path).endswith('/cmdline') else b'')
    with pytest.raises(check.CheckError, match='启动参数无法验证'):
        check.read_unit('lab@one.service', 'worker')

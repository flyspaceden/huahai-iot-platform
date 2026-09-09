import copy
import importlib.util
from pathlib import Path
from unittest.mock import Mock
import pytest
from types import SimpleNamespace
import signal
import time

path = Path(__file__).resolve().parents[1] / 'scripts/repair_mqtt_postrollback_runtime.py'
spec = importlib.util.spec_from_file_location('postrollback_repair', path)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
NEW = '20260909T020000Z-abcd1234'


def test_soft_deadline_is_cancelled_and_handler_restored():
    previous = signal.getsignal(signal.SIGALRM)
    with pytest.raises(r.IncidentError, match='TEST_SOFT_DEADLINE'):
        with r.soft_deadline(0.02, 'TEST_SOFT_DEADLINE'):
            time.sleep(1)
    assert signal.getsignal(signal.SIGALRM) == previous
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_failure_rollback_precedes_diagnostic_write():
    a = adapter()
    a.perform.side_effect = r.IncidentError('TEST_STEP_FAILURE')
    expected = r.sha(r.canonical(a.inspect_state.return_value))
    with pytest.raises(r.IncidentError, match='RESTORE_FAILED_ROLLED_BACK_CODE_ONLY'):
        r.execute(a, 'restore', NEW, expected)
    calls = a.mock_calls
    rollback = next(i for i, c in enumerate(calls) if c[0] == 'rollback')
    diagnostic = next(i for i, c in enumerate(calls) if c[0] == 'write' and c.args[0] == 'failure-stage.json')
    assert rollback < diagnostic
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def adapter():
    a = Mock()
    a.inspect_state.return_value = {'private': 'kept-in-memory', 'phase': 'rolled-back'}
    a.rollback.return_value = {'status': 'ROLLED_BACK_CODE_ONLY'}
    return a


def test_collect_is_readonly_and_does_not_expose_inventory():
    a = adapter()
    out = r.execute(a, 'collect', NEW)
    assert out['state_sha256'] == r.sha(r.canonical(a.inspect_state.return_value))
    assert 'private' not in out and 'kept-in-memory' not in str(out)
    a.adopt.assert_not_called(); a.perform.assert_not_called(); a.write.assert_not_called()


@pytest.mark.parametrize('phase', ['inspect', 'restore'])
def test_state_drift_blocks_mutation(phase):
    a = adapter()
    with pytest.raises(r.IncidentError, match='REVIEWED_STATE_DRIFT'):
        r.execute(a, phase, NEW, '0' * 64)
    a.adopt.assert_not_called(); a.perform.assert_not_called()


@pytest.mark.parametrize('attempt', [r.SOURCE, r.FAILED, '../escape', '', None])
def test_only_fresh_attempt_allowed(attempt):
    a = adapter()
    with pytest.raises(r.IncidentError):
        r.execute(a, 'restore', attempt, 'a' * 64)
    a.inspect_state.assert_not_called()


def test_restore_exact_order_and_no_bootstrap_or_migration():
    a = adapter()
    digest = r.sha(r.canonical(a.inspect_state.return_value))
    assert r.execute(a, 'restore', NEW, digest)['status'] == 'MQTT_POSTROLLBACK_RUNTIME_VERIFIED'
    assert [call.args[0] for call in a.perform.call_args_list] == list(r.STEPS)
    assert r.STEPS.index('verify_user_access') < r.STEPS.index('start_broker') < r.STEPS.index('start_workers')
    assert not any(x in ' '.join(r.STEPS) for x in ('bootstrap', 'migrat', 'useradd', 'pip'))
    a.rollback.assert_not_called()


@pytest.mark.parametrize('failed_step', list(r.STEPS))
def test_each_failure_stops_progress_and_rolls_back(failed_step):
    a = adapter()
    def perform(step):
        if step == failed_step:
            raise RuntimeError('private subprocess detail')
    a.perform.side_effect = perform
    with pytest.raises(r.IncidentError, match='RESTORE_FAILED_ROLLED_BACK_CODE_ONLY'):
        r.execute(a, 'restore', NEW, r.sha(r.canonical(a.inspect_state.return_value)))
    a.rollback.assert_called_once()
    assert [call.args[0] for call in a.perform.call_args_list] == list(r.STEPS[:r.STEPS.index(failed_step)+1])
    assert 'private subprocess detail' not in str(a.write.call_args_list)


def test_adoption_failure_never_starts_or_rolls_back_unowned_state():
    a = adapter(); a.adopt.side_effect = OSError('disk full')
    with pytest.raises(OSError):
        r.execute(a, 'restore', NEW, r.sha(r.canonical(a.inspect_state.return_value)))
    a.perform.assert_not_called(); a.rollback.assert_not_called()


def dynsec():
    names = ['huahai-mqtt-ingest', 'huahai-mqtt-provision', 'huahai-mqtt-expiry']
    clients = [{'username': 'huahai-mqtt-bootstrap', 'disabled': True}]
    roles = [{'rolename': 'admin'}]
    for name in names:
        clients.append({'username': name, 'clientid': name, 'roles': [{'rolename': name, 'priority': 0}]})
        pairs = [('subscribePattern', 'huahai/v1/devices/+/telemetry'), ('publishClientReceive', 'huahai/v1/devices/+/telemetry'), ('publishClientSend', 'huahai/v1/devices/+/receipts')] if name == names[0] else [('publishClientSend', '$CONTROL/dynamic-security/v1'), ('subscribeLiteral', '$CONTROL/dynamic-security/v1/response'), ('publishClientReceive', '$CONTROL/dynamic-security/v1/response')]
        roles.append({'rolename': name, 'acls': [{'acltype': k, 'topic': t, 'allow': True, 'priority': 0} for k,t in pairs]})
    return {'clients': clients, 'roles': roles, 'groups': [], 'defaultACLAccess': {k: False for k in ('publishClientSend', 'publishClientReceive', 'subscribe', 'unsubscribe')}}


def test_expected_dynsec_without_auth_connection():
    r.validate_dynsec(dynsec())


@pytest.mark.parametrize('kind', ['enabled_bootstrap', 'unknown_client', 'wrong_role', 'extra_acl', 'default_allow'])
def test_dynsec_drift_rejected(kind):
    data = dynsec()
    if kind == 'enabled_bootstrap': data['clients'][0]['disabled'] = False
    elif kind == 'unknown_client': data['clients'].append({'username': 'other'})
    elif kind == 'wrong_role': data['clients'][1]['roles'] = [{'rolename': 'admin'}]
    elif kind == 'extra_acl': data['roles'][1]['acls'].append({'acltype': 'publishClientSend', 'topic': '#', 'allow': True})
    else: data['defaultACLAccess']['publishClientSend'] = True
    with pytest.raises(r.IncidentError): r.validate_dynsec(data)


def test_env_shape_is_fixed_and_has_no_inline_password():
    envs = r.expected_envs()
    assert set(envs) == {'ingest.env', 'approval-provisioner.env', 'provisioner.env'}
    for raw in envs.values():
        assert b'HUAI_MQTT_PORT=18883\n' in raw and b'HUAI_ENV=test\n' in raw
        assert b'PASSWORD_FILE=' in raw and b'PASSWORD=' not in raw


def test_rollback_never_changes_os_accounts():
    a = object.__new__(r.RuntimeRepair)
    a.host = Mock(); a.verify_backup = Mock(); a.set_pg_login = Mock(); a.secret_modes = Mock()
    a.backup = {'backup': {'fixed': True}}
    a.host.pending_mqtt_count.return_value = 0
    assert a.rollback()['os_accounts_unchanged'] is True
    a.set_pg_login.assert_called_once_with(False)
    a.secret_modes.assert_called_once_with(rootize=True)
    a.host.disable_batch_owned_logins_and_os_accounts.assert_not_called()


def test_pending_blocks_downgrade_and_credential_rootization():
    a = object.__new__(r.RuntimeRepair)
    a.host = Mock(); a.verify_backup = Mock(); a.set_pg_login = Mock(); a.secret_modes = Mock()
    a.host.pending_mqtt_count.return_value = 1
    assert a.rollback()['status'] == 'BLOCKED_PENDING_MQTT_MESSAGES'
    a.host.restore_exact_old_code_env_units.assert_not_called()
    a.secret_modes.assert_not_called(); a.set_pg_login.assert_not_called()


class RoleConnection:
    def __init__(self, bad_role=None, enabled=False):
        self.bad_role = bad_role
        self.enabled = enabled
        self.statements = []

    def __enter__(self): return self
    def __exit__(self, *args): return False

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string()
        self.statements.append(text)
        if text.startswith('ALTER ROLE'):
            self.enabled = not text.endswith('NOLOGIN')
            return SimpleNamespace()
        if 'pg_auth_members' in text:
            name = next(n for n, (oid, _) in r.ROLES.items() if oid == params[0])
            return SimpleNamespace(fetchall=lambda: [(r.ROLES[name][1], name == self.bad_role)])
        name = params[0]
        oid = r.ROLES[name][0]
        prefix = (oid, 'huahai-mqtt-step1-' + r.SOURCE)
        if 'rolsuper' in text:
            value = prefix + (self.enabled, False, False, False, False, False, True)
        elif 'rolcanlogin' in text:
            value = prefix + (self.enabled,)
        else:
            value = prefix
        return SimpleNamespace(fetchone=lambda: value)


@pytest.mark.parametrize('bad_role', list(r.ROLES))
def test_admin_option_drift_never_executes_alter_login(bad_role):
    c = RoleConnection(bad_role)
    a = object.__new__(r.RuntimeRepair)
    a.host = SimpleNamespace(connection=lambda **_: c)
    with pytest.raises(r.IncidentError, match='PG_MEMBERSHIP_DRIFT'):
        a.set_pg_login(True)
    assert not any(s.startswith('ALTER ROLE') for s in c.statements)
    assert not c.enabled


def test_both_memberships_checked_before_any_login():
    c = RoleConnection()
    a = object.__new__(r.RuntimeRepair)
    a.host = SimpleNamespace(connection=lambda **_: c)
    a.set_pg_login(True)
    first_alter = next(i for i,s in enumerate(c.statements) if s.startswith('ALTER ROLE'))
    assert sum('pg_auth_members' in s for s in c.statements[:first_alter]) == 2
    assert c.enabled


def test_nologin_does_not_depend_on_admin_option():
    c = RoleConnection(next(iter(r.ROLES)), enabled=True)
    a = object.__new__(r.RuntimeRepair)
    a.host = SimpleNamespace(connection=lambda **_: c)
    a.set_pg_login(False)
    assert not c.enabled
    assert not any('pg_auth_members' in s for s in c.statements)
    assert sum(s.startswith('ALTER ROLE') and s.endswith('NOLOGIN') for s in c.statements) == 2


def test_not_found_exit_one_with_complete_properties_is_stopped():
    def run(argv, *, allowed):
        assert allowed == (0, 1)  # simulated systemctl exit1, not-found unit
        assert argv == ['systemctl', 'show', 'huahai-mqtt-ingest.service', '-p', 'LoadState',
                        '-p', 'ActiveState', '-p', 'MainPID']
        return b'LoadState=not-found\nActiveState=inactive\nMainPID=0\n'
    assert r.verify_stopped_unit(run, 'huahai-mqtt-ingest.service')['LoadState'] == 'not-found'


@pytest.mark.parametrize('raw', [b'', b'LoadState=not-found\nActiveState=inactive\n',
    b'LoadState=loaded\nActiveState=active\nMainPID=0\n',
    b'LoadState=loaded\nActiveState=failed\nMainPID=42\n',
    b'LoadState=error\nActiveState=inactive\nMainPID=0\n',
    b'LoadState=not-found\nActiveState=inactive\nMainPID=0\nMainPID=0\n',
    b'Failed to connect to bus\n', b'LoadState=loaded\nActiveState=inactive\nMainPID=\n'])
def test_bad_unit_query_is_never_treated_as_stopped(raw):
    with pytest.raises(r.IncidentError): r.stopped_unit_state(raw, 'huahai-mqtt-ingest.service')


@pytest.mark.parametrize('active', ['inactive', 'failed'])
def test_loaded_but_stopped_service_is_allowed(active):
    assert r.stopped_unit_state(f'LoadState=loaded\nActiveState={active}\nMainPID=0\n'.encode(), 'huahai-mqtt-ingest.service')['MainPID'] == '0'


@pytest.mark.parametrize('name', sorted(r.TIMER_UNITS))
def test_actual_timer_two_property_shape(name):
    def run(argv, *, allowed):
        assert 'MainPID' not in argv
        assert allowed == (0, 1)
        return b'LoadState=not-found\nActiveState=inactive\n'
    assert r.verify_stopped_unit(run, name) == {'LoadState': 'not-found', 'ActiveState': 'inactive'}


@pytest.mark.parametrize('name', sorted(r.TIMER_UNITS))
def test_active_timer_rejected(name):
    with pytest.raises(r.IncidentError, match='MQTT_UNIT_NOT_STOPPED'):
        r.stopped_unit_state(b'LoadState=loaded\nActiveState=active\n', name)


@pytest.mark.parametrize('name', sorted(r.SERVICE_UNITS))
def test_every_service_requires_pid(name):
    with pytest.raises(r.IncidentError, match='MQTT_UNIT_QUERY_INCOMPLETE'):
        r.stopped_unit_state(b'LoadState=not-found\nActiveState=inactive\n', name)
    assert r.stopped_unit_state(b'MainPID=0\nLoadState=not-found\nActiveState=inactive\n', name)['MainPID'] == '0'


@pytest.mark.parametrize('name', ['other.timer', 'other.service', '../huahai-mqtt-ingest.service'])
def test_unknown_unit_type_or_name_never_queried(name):
    run = Mock()
    with pytest.raises(r.IncidentError, match='UNAPPROVED_MQTT_UNIT'):
        r.verify_stopped_unit(run, name)
    run.assert_not_called()

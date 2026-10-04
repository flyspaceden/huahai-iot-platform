from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from huahai_iot_admin.gateway_onboarding import OnboardingRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


@pytest.mark.parametrize('state',['40001','40P01'])
def test_rolled_back_transaction_replays_exact_request(state):
    cause=RuntimeError('disposable rollback');cause.sqlstate=state
    failure=MetadataRepositoryError(409,'SERIALIZATION_CONFLICT','retry');failure.__cause__=cause
    call=Mock(side_effect=[failure,{'phase':'PROVISIONING'}])
    repository=OnboardingRepository(SimpleNamespace(_protected_rpc=call))
    assert repository.call('gateway.update','gateway_onboarding_mutate(%s)',('same-key',),write=True)=={'phase':'PROVISIONING'}
    assert call.call_args_list[0]==call.call_args_list[1]


def test_business_denial_is_not_retried():
    cause=RuntimeError('business denial');cause.sqlstate='P0001'
    failure=MetadataRepositoryError(403,'MQTT_SOURCE_POLICY_FORBIDDEN','denied');failure.__cause__=cause
    call=Mock(side_effect=failure)
    with pytest.raises(MetadataRepositoryError):OnboardingRepository(SimpleNamespace(_protected_rpc=call)).call('gateway.update','function()',write=True)
    assert call.call_count==1

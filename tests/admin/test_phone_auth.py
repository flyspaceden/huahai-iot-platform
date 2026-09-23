from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthError, PhoneAuthService, normalize_phone


class FakeSender:
    def send(self, **kwargs):
        self.code = kwargs["code"]


def fixture():
    sender = FakeSender()
    return PhoneAuthService(MemoryPhoneStore(), sender, b"x" * 32), sender


def test_atomic_one_time_browser_and_purpose():
    service, sender = fixture()
    args = dict(browser_binding="b" * 32, client_key="local", now=datetime.now(UTC))
    challenge = service.request(phone="13800138000", purpose="LOGIN", **args)
    verify = dict(challenge_id=challenge["challenge_id"], code=sender.code, **args)
    with pytest.raises(PhoneAuthError):
        service.verify(**dict(verify, browser_binding="c" * 32))
    with pytest.raises(PhoneAuthError):
        service.verify(**dict(verify, purpose="CHANGE_PHONE"))

    def attempt(_):
        try:
            return service.verify(**verify)
        except PhoneAuthError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(result is not None for result in pool.map(attempt, range(4))) == 1


def test_resend_does_not_reset_failure_budget():
    service, sender = fixture()
    args = dict(browser_binding="b" * 32, client_key="local", now=datetime.now(UTC))
    challenge = service.request(phone="13800138000", purpose="LOGIN", **args)
    for _ in range(10):
        with pytest.raises(PhoneAuthError):
            service.verify(challenge_id=challenge["challenge_id"], code="wrong", **args)
    args["now"] += timedelta(seconds=61)
    challenge = service.request(phone="+8613800138000", purpose="LOGIN", **args)
    with pytest.raises(PhoneAuthError, match="RATE_LIMITED"):
        service.verify(challenge_id=challenge["challenge_id"], code=sender.code, **args)


def test_normalization_and_delivery_failure():
    assert normalize_phone("138 0013 8000") == "+8613800138000"
    with pytest.raises(PhoneAuthError):
        normalize_phone("+11234567890")
    service, sender = fixture()

    def fail(**kwargs):
        raise TimeoutError()

    sender.send = fail
    with pytest.raises(PhoneAuthError, match="SMS_UNAVAILABLE"):
        service.request(
            phone="13800138000",
            purpose="LOGIN",
            browser_binding="b" * 32,
            client_key="local",
            now=datetime.now(UTC),
        )
    assert all(row["consumed"] for row in service.store.challenges.values())

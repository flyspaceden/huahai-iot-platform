"""失败提示里的“可以重新识别”只在这个人此刻真能重新识别时出现（与 caps.retry 一致）。"""
from huahai_iot_farm import kb_recognition_service as svc


def _row(state="UNKNOWN"):
    return {"job_id": "j", "species_key": "fish", "origin": "MINIAPP", "state": state, "created_by": "u"}


def _view(perms, *, enabled=True, view="COMPANY"):
    return svc.job_view(_row(), actor="u", view=view, perms=frozenset(perms), enabled=enabled, include_reasons=False)


def test_retry_hint_follows_caps_retry():
    can = _view({svc.CREATE})
    assert can["caps"]["retry"] is True and can["message"] == "识别结果未知，可以重新识别"
    for job in (_view({svc.CREATE}, enabled=False), _view({svc.REVIEW}), _view(set(), view="PLATFORM")):
        assert job["caps"]["retry"] is False and job["message"] == "识别结果未知"

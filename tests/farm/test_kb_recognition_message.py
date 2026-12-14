"""失败提示里的“可以重新识别”只在这个人此刻真能重新识别时出现（与 caps.retry 一致）。"""
from huahai_iot_farm import kb_recognition_service as svc


def _row(state="UNKNOWN", error_code=None):
    return {"job_id": "j", "species_key": "fish", "origin": "MINIAPP", "state": state, "created_by": "u",
            "error_code": error_code}


def _view(perms, *, enabled=True, view="COMPANY"):
    return svc.job_view(_row(), actor="u", view=view, perms=frozenset(perms), enabled=enabled, include_reasons=False)


def test_retry_hint_follows_caps_retry():
    can = _view({svc.CREATE})
    assert can["caps"]["retry"] is True and can["message"] == "识别结果未知，可以重新识别"
    for job in (_view({svc.CREATE}, enabled=False), _view({svc.REVIEW}), _view(set(), view="PLATFORM")):
        assert job["caps"]["retry"] is False and job["message"] == "识别结果未知"


def test_error_code_only_exposes_ai_membership_denials():
    def code(state, error_code):
        return svc.job_view(_row(state, error_code), actor="u", view="COMPANY", perms=frozenset({svc.CREATE}),
                            enabled=True, include_reasons=False)
    for denied in ("KB_RECOGNITION_AI_NOT_ENTITLED", "KB_RECOGNITION_AI_EXPIRED",
                   "KB_RECOGNITION_AI_QUOTA_EXHAUSTED"):
        job = code("FAILED_BEFORE_ATTEMPT", denied)
        assert job["error_code"] == denied and job["message"] == svc.CODE_MESSAGES[denied]
    # 普通失败和其他内部码不对外
    assert code("UNKNOWN", "KB_RECOGNITION_PROVIDER_FAILED")["error_code"] is None
    assert code("FAILED_BEFORE_ATTEMPT", "KB_RECOGNITION_PERMISSION_CHANGED")["error_code"] is None
    assert code("UNKNOWN", None)["error_code"] is None
    assert code("SUCCEEDED", None)["error_code"] is None

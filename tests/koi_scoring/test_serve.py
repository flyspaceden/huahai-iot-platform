"""锦鲤品相评分：模型子进程协议（用假的 Scorer 注入，不需要 torch 和模型文件）。"""

import io
import json

from huahai_koi_scoring import serve

OK = {"state": "SUCCEEDED", "score": 82, "band": "TOP25", "reference_count": 153, "raw_score": 0.91}


def REQ(rid):
    return json.dumps({"id": rid, "path": "/x.jpg", "variety": "KOHAKU", "length_cm": 45.0})


class FakeScorer:
    model_version = "koi-rank-20261205"

    def __init__(self, result=None, raises=None):
        self.result, self.raises = result, raises

    def supported(self):
        return {"KOHAKU": [[8, 95]]}

    def score_file(self, path, variety, length_cm):
        if self.raises:
            raise self.raises
        return dict(self.result)


def run_serve(fake, lines):
    stdin = io.StringIO("".join(line + "\n" for line in lines))
    stdout = io.StringIO()
    code = serve.main(["--model-dir", "/nonexistent"], scorer_factory=lambda _dir: fake,
                      stdin=stdin, stdout=stdout)
    assert code == 0
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def test_protocol_roundtrip():
    fake = FakeScorer(result=OK)
    out = run_serve(fake, ['{"id":"a","path":"/x.jpg","variety":"KOHAKU","length_cm":45.0}'])
    assert out[0] == {"ready": True, "model_version": "koi-rank-20261205", "supported": {"KOHAKU": [[8, 95]]}}
    assert out[1]["id"] == "a" and out[1]["state"] == "SUCCEEDED" and out[1]["elapsed_ms"] >= 0


def test_scorer_exception_becomes_failed_and_loop_continues():      # Review Focus 3 的子进程一侧
    out = run_serve(FakeScorer(raises=RuntimeError("boom")), [REQ("a"), REQ("b")])
    assert [r["state"] for r in out[1:]] == ["FAILED", "FAILED"] and out[1]["failure_code"] == "SCORER_ERROR"


def test_bad_request_line_is_failed_not_crash():
    out = run_serve(FakeScorer(result=OK), ["not json", REQ("c")])
    assert out[-1]["id"] == "c" and out[-1]["state"] == "SUCCEEDED"


def test_hostile_request_lines_are_failed_not_crash():
    huge = '{"id":"h","path":"/x.jpg","variety":"KOHAKU","length_cm":1' + "0" * 400 + "}"
    deep = "[" * 100000 + "]" * 100000
    out = run_serve(FakeScorer(result=OK), [huge, deep, REQ("d")])
    assert out[1]["id"] == "h" and out[1]["state"] == "FAILED" and out[1]["failure_code"] == "SCORER_ERROR"
    assert out[2]["state"] == "FAILED" and out[3]["id"] == "d" and out[3]["state"] == "SUCCEEDED"

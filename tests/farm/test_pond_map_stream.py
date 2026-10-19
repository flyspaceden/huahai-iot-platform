"""SSE纯字节与假文件测试，不使用HTTP、真实凭据或数据库。"""

import io
import json

import pytest

from huahai_iot_farm import pond_map_stream as stream


def event(content=None, *, role=None, finish=None, index=0, **extra):
    delta = {"content": content, **extra}
    if role is not None:
        delta["role"] = role
    return {"choices": [{"index": index, "delta": delta, "finish_reason": finish}]}


def frame(value, *, newline=b"\n", multiline=False):
    text = json.dumps(value, ensure_ascii=False, indent=2 if multiline else None)
    return newline.join(b"data: " + line.encode() for line in text.splitlines()) + newline * 2


def complete(content="原图24亩", *, newline=b"\n", multiline=False):
    return (frame(event(None, role="assistant"), newline=newline, multiline=multiline)
            + frame(event(content), newline=newline, multiline=multiline)
            + frame(event(None, finish="stop"), newline=newline, multiline=multiline)
            + b"data: [DONE]" + newline * 2)


class Fragments(io.BytesIO):
    def readline(self, size=-1):
        return super().readline(min(size, 3))


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize("multiline", [False, True])
def test_chinese_multiline_crlf_and_tcp_fragments_preserve_raw(newline, multiline):
    raw = b": heartbeat" + newline * 2 + complete(newline=newline, multiline=multiline)
    received = stream.read_bailian_sse(Fragments(raw), timeout=600, clock=lambda: 1)
    assert received == raw
    assert stream.decode_bailian_sse(received) == {"choices": [{
        "index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "原图24亩"},
    }]}


def test_reader_stops_at_complete_done_without_waiting_for_eof_or_reading_tail():
    raw = complete()
    response = io.BytesIO(raw + b"server keeps connection open")
    assert stream.read_bailian_sse(response, timeout=600, clock=lambda: 0) == raw
    assert response.tell() == len(raw)
    with pytest.raises(ValueError, match=stream.INVALID):
        stream.decode_bailian_sse(raw + b"data: another event\n\n")


def test_comments_retry_and_id_are_data_only_and_never_reconnect():
    raw = b": ping\n\nid: ignored\nretry: 0\n\n" + complete()
    assert stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0) == raw


@pytest.mark.parametrize("raw", [b"", b"data: [DONE]\n\n", complete()[:-1],
                                 complete().replace(b"data: [DONE]\n\n", b""),
                                 frame(event("text [DONE] inside", role="assistant", finish="stop")),
                                 frame(event("[DONE]", role="assistant")) + b"data: [DONE]\n\n"])
def test_eof_or_content_substring_cannot_claim_complete(raw):
    with pytest.raises(ValueError, match=stream.INCOMPLETE):
        stream.decode_bailian_sse(raw)


@pytest.mark.parametrize("payload", [
    event("x", role="user", finish="stop"), event("x", role="assistant", finish="length"),
    event("x", role="assistant", finish="tool_calls"), event("x", role="assistant", index=1),
    event("x", role="assistant", index=False), event(12, role="assistant"),
    event("x", role="assistant", tool_calls=[]), event("x", role="assistant", function_call={}),
    event("x", role="assistant", refusal="refused"), event("x", role="assistant", reasoning_content="think"),
    event("x", role="assistant", reasoning_details=["think"]),
    {"error": {"message": "untrusted details"}}, {"choices": []},
    {"choices": [event()["choices"][0], event()["choices"][0]]},
])
def test_non_text_non_assistant_errors_or_nonstop_results_are_rejected(payload):
    with pytest.raises(ValueError, match=stream.INVALID):
        stream.decode_bailian_sse(frame(payload) + b"data: [DONE]\n\n")


@pytest.mark.parametrize("raw", [
    b'data: {"choices":[],"choices":[]}\n\n',
    b'data: {"created":NaN,"choices":[]}\n\n',
    b'data: {"created":Infinity,"choices":[]}\n\n',
    b'data: {"created":1e999,"choices":[]}\n\n', b'data: \xff\n\n',
    b'event: error\ndata: {}\n\n', b'data: "[DONE]"\n\n',
])
def test_duplicate_keys_nonfinite_bad_utf8_and_error_event_are_fixed_safe_errors(raw):
    with pytest.raises(ValueError) as caught:
        stream.decode_bailian_sse(raw)
    assert str(caught.value) == stream.INVALID


def test_missing_role_and_empty_content_are_incomplete_even_with_stop_and_done():
    for value in (event("x", finish="stop"), event("", role="assistant", finish="stop")):
        with pytest.raises(ValueError, match=stream.INCOMPLETE):
            stream.decode_bailian_sse(frame(value) + b"data: [DONE]\n\n")


def test_none_content_and_empty_reasoning_are_allowed_but_postfinish_data_is_not():
    raw = frame(event(None, role="assistant", reasoning_content="", reasoning_details=[]))
    raw += frame(event("x", finish="stop"))
    assert stream.decode_bailian_sse(raw + b"data: [DONE]\n\n")["choices"][0]["message"]["content"] == "x"
    with pytest.raises(ValueError, match=stream.INVALID):
        stream.decode_bailian_sse(raw + frame(event("extra")) + b"data: [DONE]\n\n")


def test_model_content_is_joined_verbatim_without_parsing_inner_json():
    text = '{"items":[{"source_text":"[DONE] 原图"}],"uncertainties":[]}'
    raw = frame(event(text[:9], role="assistant")) + frame(event(text[9:], finish="stop"))
    result = stream.decode_bailian_sse(raw + b"data: [DONE]\n\n")
    assert result["choices"][0]["message"]["content"] == text
    incomplete_json = "{not valid JSON"
    incomplete = stream.decode_bailian_sse(complete(incomplete_json))
    assert incomplete["choices"][0]["message"]["content"] == incomplete_json


def test_usage_only_tail_is_preserved_without_changing_content_or_completion():
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    raw = complete().replace(b"data: [DONE]\n\n", frame({"choices": [], "usage": usage})
                             + b"data: [DONE]\n\n")
    assert stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0) == raw
    result = stream.decode_bailian_sse(raw)
    assert result["usage"] == usage
    assert result["choices"][0] == {"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": "原图24亩"}}


def test_stable_generation_metadata_can_be_missing_and_is_checked_on_usage_tail():
    usage = {"total_tokens": 120}
    raw = (frame(event(None, role="assistant") | {"id": "generation-A"})
           + frame(event("原图") | {"model": "model-A"})
           + frame(event("24亩", finish="stop") | {"id": "generation-A", "model": "model-A"})
           + frame({"choices": [], "usage": usage, "id": "generation-A", "model": "model-A"})
           + b"data: [DONE]\n\n")
    assert stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0) == raw
    result = stream.decode_bailian_sse(raw)
    assert result["choices"][0]["message"]["content"] == "原图24亩" and result["usage"] == usage
    assert "id" not in result and "model" not in result


@pytest.mark.parametrize("field", ["id", "model"])
@pytest.mark.parametrize("usage_tail", [False, True])
def test_mixed_generation_id_or_model_cannot_be_stitched(field, usage_tail):
    raw = frame(event("原图", role="assistant") | {field: "generation-A"})
    if usage_tail:
        raw += frame(event(None, finish="stop"))
        raw += frame({"choices": [], "usage": {}, field: "generation-B"})
    else:
        raw += frame(event("24亩", finish="stop") | {field: "generation-B"})
    raw += b"data: [DONE]\n\n"
    with pytest.raises(ValueError) as caught:
        stream.decode_bailian_sse(raw)
    assert str(caught.value) == stream.INVALID


@pytest.mark.parametrize("field", ["id", "model"])
@pytest.mark.parametrize("value", [None, "", "   ", 0, False, [], {}, "x" * 257])
def test_generation_metadata_must_be_a_bounded_nonempty_string(field, value):
    raw = frame(event("原图", role="assistant", finish="stop") | {field: value}) + b"data: [DONE]\n\n"
    with pytest.raises(ValueError) as caught:
        stream.decode_bailian_sse(raw)
    assert str(caught.value) == stream.INVALID


@pytest.mark.parametrize("field", ["id", "model"])
def test_generation_metadata_256_character_boundary_is_accepted(field):
    raw = frame(event("原图", role="assistant", finish="stop") | {field: "x" * 256}) + b"data: [DONE]\n\n"
    assert stream.decode_bailian_sse(raw)["choices"][0]["message"]["content"] == "原图"


@pytest.mark.parametrize("bad_tail", [
    {"choices": [], "usage": None}, {"choices": [], "usage": []},
    {"choices": [], "usage": {}, "delta": None}, {"choices": [], "usage": {}, "message": {}},
])
def test_usage_only_cannot_precede_stop_repeat_or_carry_delta(bad_tail):
    done = b"data: [DONE]\n\n"
    before_done = complete().removesuffix(done)
    for raw in (frame({"choices": [], "usage": {}}) + complete(),
                before_done + frame({"choices": [], "usage": {}}) * 2 + done,
                before_done + frame(bad_tail) + done):
        with pytest.raises(ValueError, match=stream.INVALID):
            stream.decode_bailian_sse(raw)


def test_usage_counts_toward_reassembled_envelope_limit(monkeypatch):
    raw = complete().replace(b"data: [DONE]\n\n", frame({"choices": [], "usage": {"note": "原图"}})
                             + b"data: [DONE]\n\n")
    result = stream.decode_bailian_sse(raw)
    bound = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
    monkeypatch.setattr(stream, "MAX_ENVELOPE_BYTES", bound)
    assert stream.decode_bailian_sse(raw)
    monkeypatch.setattr(stream, "MAX_ENVELOPE_BYTES", bound - 1)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw)


@pytest.mark.parametrize("reader", [False, True])
def test_usage_surrogate_is_a_fixed_safe_error(reader):
    tail = b"data: " + json.dumps({"choices": [], "usage": {"note": chr(0xD800)}}).encode("ascii") + b"\n\n"
    raw = complete().replace(b"data: [DONE]\n\n", tail + b"data: [DONE]\n\n")
    with pytest.raises(ValueError) as caught:
        if reader:
            stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0)
        else:
            stream.decode_bailian_sse(raw)
    assert str(caught.value) == stream.INVALID


def test_wire_limit_is_inclusive_and_reader_enforces_consumed_bytes(monkeypatch):
    raw = complete("x")
    monkeypatch.setattr(stream, "MAX_WIRE_BYTES", len(raw))
    assert stream.decode_bailian_sse(raw)
    assert stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0) == raw
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw + b"\n")
    monkeypatch.setattr(stream, "MAX_WIRE_BYTES", len(raw) - 1)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.read_bailian_sse(io.BytesIO(raw), timeout=1, clock=lambda: 0)


def test_physical_line_and_event_limits_are_separate(monkeypatch):
    raw = complete("x")
    longest = max(map(len, raw.splitlines(keepends=True)))
    monkeypatch.setattr(stream, "MAX_LINE_BYTES", longest)
    assert stream.decode_bailian_sse(raw)
    monkeypatch.setattr(stream, "MAX_LINE_BYTES", longest - 1)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw)
    monkeypatch.setattr(stream, "MAX_LINE_BYTES", 256 * 1024)
    monkeypatch.setattr(stream, "MAX_EVENT_BYTES", 64)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(b":" + b"x" * 40 + b"\n:" + b"x" * 40 + b"\n\n")


def test_content_and_reassembled_envelope_have_independent_utf8_limits(monkeypatch):
    raw = complete("中文")
    monkeypatch.setattr(stream, "MAX_CONTENT_BYTES", 6)
    result = stream.decode_bailian_sse(raw)
    envelope_bytes = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
    monkeypatch.setattr(stream, "MAX_ENVELOPE_BYTES", envelope_bytes)
    assert stream.decode_bailian_sse(raw)
    monkeypatch.setattr(stream, "MAX_ENVELOPE_BYTES", envelope_bytes - 1)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw)
    monkeypatch.setattr(stream, "MAX_ENVELOPE_BYTES", 1024 * 1024)
    monkeypatch.setattr(stream, "MAX_CONTENT_BYTES", 5)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw)


def test_content_limit_is_aggregate_across_events(monkeypatch):
    raw = frame(event("中", role="assistant")) + frame(event("文", finish="stop")) + b"data: [DONE]\n\n"
    monkeypatch.setattr(stream, "MAX_CONTENT_BYTES", 5)
    with pytest.raises(ValueError, match=stream.TOO_LARGE):
        stream.decode_bailian_sse(raw)


def test_heartbeats_do_not_extend_total_deadline():
    ticks = iter(range(100))
    with pytest.raises(TimeoutError, match=stream.TIMEOUT):
        stream.read_bailian_sse(io.BytesIO(b": ping\n\n" * 50), timeout=5, clock=lambda: next(ticks))


def test_timeout_is_checked_after_blocking_readline_returns():
    now = [0]
    class Response:
        def readline(self, size):
            now[0] = 100
            return b": returned after idle wait\n"
    with pytest.raises(TimeoutError, match=stream.TIMEOUT):
        stream.read_bailian_sse(Response(), timeout=5, clock=lambda: now[0])


@pytest.mark.parametrize("timeout", [None, True, 0, -1, 10 ** 1000, float("nan"), float("inf")])
def test_invalid_timeout_never_reads_response(timeout):
    class Response:
        def readline(self, size):
            pytest.fail("invalid timeout must fail before reading")
    with pytest.raises(ValueError, match=stream.INVALID):
        stream.read_bailian_sse(Response(), timeout=timeout)


@pytest.mark.parametrize("failure,expected_type,expected_code", [
    (OSError("untrusted URL and response metadata"), ValueError, stream.INVALID),
    (TimeoutError("untrusted socket metadata"), TimeoutError, stream.TIMEOUT),
])
def test_read_errors_do_not_expose_exception_metadata(failure, expected_type, expected_code):
    class Response:
        def readline(self, size):
            raise failure
    with pytest.raises(expected_type) as caught:
        stream.read_bailian_sse(Response(), timeout=1, clock=lambda: 0)
    assert str(caught.value) == expected_code

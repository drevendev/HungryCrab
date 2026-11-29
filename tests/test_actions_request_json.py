"""Model-free raw request metadata tests."""

import pytest

from hungry_crab.actions_request_json import MAX_REQUEST_BYTES, decode_request_metadata
from hungry_crab.errors import UsageError


def test_accepts_object_without_semantic_admission() -> None:
    assert decode_request_metadata(b'{"pair":{"prey":"owner/repo"},"limit":1}') == {
        "pair": {"prey": "owner/repo"},
        "limit": 1,
    }


def test_exact_utf8_byte_boundary() -> None:
    prefix = b'{"goal":"'
    suffix = b'"}'
    remaining = MAX_REQUEST_BYTES - len(prefix) - len(suffix)
    goal = "é" * (remaining // 2) + "x" * (remaining % 2)
    raw = prefix + goal.encode("utf-8") + suffix
    assert len(raw) == 32 * 1024
    assert decode_request_metadata(raw) == {"goal": goal}
    with pytest.raises(UsageError, match="exceeds 32 KiB"):
        decode_request_metadata(raw + b" ")


@pytest.mark.parametrize(
    "raw",
    [
        b'{"limit":1,"limit":2}',
        b'{"pair":{"prey":1,"prey":2}}',
        b'{"items":[{"x":1,"x":2}]}',
        rb'{"x":1,"\u0078":2}',
    ],
)
def test_rejects_duplicate_keys_at_any_depth(raw: bytes) -> None:
    with pytest.raises(UsageError, match="duplicate"):
        decode_request_metadata(raw)


@pytest.mark.parametrize(
    "raw", [b'{"n":NaN}', b'{"n":Infinity}', b'{"n":-Infinity}', b'{"n":1e999}']
)
def test_rejects_nonfinite_numbers(raw: bytes) -> None:
    with pytest.raises(UsageError, match="nonfinite"):
        decode_request_metadata(raw)


@pytest.mark.parametrize(
    "raw",
    [b"", b"{", b"{} {}", b'{"x":"\xff"}', b"\xef\xbb\xbf{}", b"\xff\xfe{\x00}\x00"],
)
def test_rejects_malformed_or_non_utf8_json(raw: bytes) -> None:
    with pytest.raises(UsageError, match="UTF-8 JSON"):
        decode_request_metadata(raw)


@pytest.mark.parametrize("raw", [b"[]", b"null", b"true", b"1", b'"text"'])
def test_rejects_non_object_root(raw: bytes) -> None:
    with pytest.raises(UsageError, match="JSON object"):
        decode_request_metadata(raw)


@pytest.mark.parametrize(
    "raw",
    [
        rb'{"\ud800":1}',
        rb'{"x":"\udfff"}',
        rb'{"outer":{"\udc00":"value"}}',
        rb'{"items":[{"x":"\ud800"}]}',
        rb'{"items":["\ud800x"]}',
    ],
)
def test_rejects_lone_surrogates(raw: bytes) -> None:
    with pytest.raises(UsageError, match="non-scalar Unicode"):
        decode_request_metadata(raw)


def test_accepts_valid_surrogate_pairs() -> None:
    assert decode_request_metadata(rb'{"\ud83d\ude00":["\ud83d\ude00"]}') == {
        "😀": ["😀"],
    }


def test_wraps_parser_recursion_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # The actual parser's recursion threshold varies across Python versions.
    def fail_loads(*args: object, **kwargs: object) -> object:
        raise RecursionError("simulated decoder recursion failure")

    monkeypatch.setattr("hungry_crab.actions_request_json.json.loads", fail_loads)
    with pytest.raises(UsageError, match="UTF-8 JSON") as exc:
        decode_request_metadata(b'{"x":0}')
    assert isinstance(exc.value.__cause__, RecursionError)


def test_valid_nested_lists_are_admitted_without_recursive_validation() -> None:
    raw = b'{"x":' + b"[" * 100 + b'"ok"' + b"]" * 100 + b"}"
    value: object = decode_request_metadata(raw)["x"]
    for _ in range(100):
        assert isinstance(value, list)
        assert len(value) == 1
        value = value[0]
    assert value == "ok"

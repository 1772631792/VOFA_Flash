import struct

import pytest

from vofa.format_cmd import is_format_command, parse_format_command
from vofa.protocol import JUSTFLOAT_TAIL, JustFloatParser, decode_raw


def _frame(*values: float) -> bytes:
    return struct.pack("<" + "f" * len(values), *values) + JUSTFLOAT_TAIL


def test_justfloat_single_and_multiple_frames():
    parser = JustFloatParser()
    assert parser.feed(_frame(1.0, 2.0, 3.0)) == [[1.0, 2.0, 3.0]]
    assert parser.feed(_frame(4.0) + _frame(5.0, 6.0)) == [[4.0], [5.0, 6.0]]
    assert parser.buffer == bytearray()


def test_justfloat_split_chunks():
    parser = JustFloatParser()
    raw = _frame(1.5, -2.5)
    assert parser.feed(raw[:3]) == []
    assert parser.feed(raw[3:]) == [[1.5, -2.5]]


def test_justfloat_skips_invalid_payloads():
    parser = JustFloatParser()
    raw = b"\x01\x02\x03" + JUSTFLOAT_TAIL  # 长度非 4 的倍数
    raw += struct.pack("<f", float("nan")) + JUSTFLOAT_TAIL
    raw += _frame(7.0)
    assert parser.feed(raw) == [[7.0]]


def test_decode_raw_replaces_bad_bytes():
    assert decode_raw(b"abc\xff", "utf-8") == "abc\ufffd"


def test_format_command_little_and_big_endian():
    assert is_format_command("S%fE,1.31")
    assert not is_format_command("S%fE")
    little = parse_format_command("S%fE,1.31")
    big = parse_format_command("S%fE,1.31", big_endian=True)
    assert little.startswith(b"S")
    assert little.endswith(b"E")
    assert struct.unpack("<f", little[1:5])[0] == pytest.approx(1.31, abs=1e-6)
    assert struct.unpack(">f", big[1:5])[0] == pytest.approx(1.31, abs=1e-6)


def test_format_command_rejects_missing_args():
    with pytest.raises(ValueError, match="参数不足"):
        parse_format_command("S%f%dE,1")

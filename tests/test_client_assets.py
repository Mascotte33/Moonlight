from moonlight.client_assets import _fields, _grouped, _ints, _text, _varint


def test_varint_reads_multi_byte_numbers() -> None:
    assert _varint(bytes([0xAC, 0x02]), 0) == (300, 2)


def test_message_fields_numbers_text_and_packed_ints() -> None:
    msg = bytes([0x08, 0x05, 0x22, 0x03]) + b"axe" + bytes([0x2A, 0x02, 0x01, 0x02])
    d = _grouped(msg)
    assert d[1] == [5]
    assert _text(d, 4) == "axe"
    assert _ints(d[5]) == [1, 2]
    assert [n for n, _, _ in _fields(msg)] == [1, 4, 5]

from moonlight.client_assets import Appearance, _fields, _grouped, _ints, _text, _varint


def test_varint_reads_multi_byte_numbers() -> None:
    assert _varint(bytes([0xAC, 0x02]), 0) == (300, 2)


def test_message_fields_numbers_text_and_packed_ints() -> None:
    msg = bytes([0x08, 0x05, 0x22, 0x03]) + b"axe" + bytes([0x2A, 0x02, 0x01, 0x02])
    d = _grouped(msg)
    assert d[1] == [5]
    assert _text(d, 4) == "axe"
    assert _ints(d[5]) == [1, 2]
    assert [n for n, _, _ in _fields(msg)] == [1, 4, 5]


def test_stackable_items_have_a_look_per_stack_size() -> None:
    coin = Appearance("object", 3031, "gold coin", ["stackable"], list(range(10, 18)))
    assert coin.stack_sprites()[1] == 10
    assert coin.stack_sprites()[50] == 17
    assert Appearance("object", 1, "sword", [], [5]).stack_sprites() == {}

from __future__ import annotations

import json

import pytest

from moonlight.control.commands import BadCommand, encode_reply, parse


def raw(**fields: object) -> bytes:
    return json.dumps({"schema_version": 1, "id": "a1", "cmd": "pause", **fields}).encode()


def test_a_valid_command_parses() -> None:
    command = parse(raw(args={"why": "test"}))
    assert (command.id, command.cmd, command.args) == ("a1", "pause", {"why": "test"})


@pytest.mark.parametrize(
    "message",
    [
        b"not json",
        b"[1]",
        raw(extra=1),
        raw(schema_version=99),
        raw(schema_version=True),
        raw(schema_version="1"),
        raw(id=""),
        raw(id="x" * 65),
        raw(id=5),
        raw(cmd="fly"),
        raw(cmd=None),
        raw(args=[]),
    ],
)
def test_off_contract_commands_are_rejected(message: bytes) -> None:
    with pytest.raises(BadCommand):
        parse(message)


def test_a_rejected_command_keeps_its_id() -> None:
    with pytest.raises(BadCommand) as caught:
        parse(raw(cmd="fly"))
    assert caught.value.command_id == "a1"


def test_reply_carries_only_given_fields() -> None:
    assert json.loads(encode_reply("a1", True)) == {"schema_version": 1, "id": "a1", "ok": True}
    reply = json.loads(encode_reply("a1", False, "no", {"seq": 1}))
    assert reply["error"] == "no"
    assert reply["snapshot"] == {"seq": 1}


def test_deep_nesting_is_a_bad_command_not_a_crash() -> None:
    with pytest.raises(BadCommand):
        parse(b"[" * 100000)

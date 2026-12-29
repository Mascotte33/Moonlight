"""Tells a cast spell from a message: the client writes both the same way.

A line is a spell only when the whole message is one. ``data/spells.txt`` lists
the words; a new spell made of known words ("exori gran ...") is caught too.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

__all__ = ["SPELLS_FILE", "SpellFilter", "load_spells", "same_name"]

SPELLS_FILE = Path("data/spells.txt")
#: Letters the reader mixes up in the client's font, folded to one of them.
_FOLD = str.maketrans({"0": "o", "1": "i", "l": "i", "|": "i", "!": "i", "v": "u", "5": "s"})
_QUOTES = "\"“”„''‘’`"
#: Misread letters forgiven, by the spell's length without spaces.
_SHORT, _LONG = 7, 12
#: How every spell starts: a sentence of short words that all happen to be spell words does not.
_STARTS = ("ad", "al", "ex", "ut")


def load_spells(path: Path = SPELLS_FILE) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


class SpellFilter:
    def __init__(self, spells: Iterable[str]) -> None:
        self._plain: set[str] = set()
        self._named: set[str] = set()
        self._words: set[str] = set()
        for spell in spells:
            words, quote, _ = spell.partition('"')
            (self._named if quote else self._plain).add(_squeeze(words))
            self._words |= {_squeeze(word) for word in words.split()}

    def is_spell(self, message: str) -> bool:
        text = message.strip()
        quote = re.search(f"[{_QUOTES}]", text)
        if quote and quote.start() > 0:
            # exiva "Name: what is typed after the quote is the parameter
            return self._matches(_squeeze(text[: quote.start()]), self._named)
        if re.search(r"[?,:;()]", text):
            return False  # no spell has them: someone asks or talks about one
        if self._matches(_squeeze(text), self._plain | self._named):
            return True
        words = [_squeeze(word) for word in text.split()]
        return len(words) > 1 and words[0].startswith(_STARTS) and self._words.issuperset(words)

    @staticmethod
    def _matches(text: str, spells: set[str]) -> bool:
        if text in spells:
            return True
        return any(
            abs(len(text) - len(spell)) <= allowed and _distance(text, spell) <= allowed
            for spell in spells
            if (allowed := (len(spell) >= _SHORT) + (len(spell) >= _LONG))
        )


def same_name(a: str, b: str) -> bool:
    """The same character's name, but for one misread letter."""
    x, y = _squeeze(a), _squeeze(b)
    return bool(x and y) and _distance(x, y) <= (min(len(x), len(y)) >= _SHORT)


def _squeeze(text: str) -> str:
    """Lower-case letters only, lookalikes folded: the reader also loses spaces."""
    return re.sub(r"[^a-z]", "", text.lower().translate(_FOLD))


def _distance(a: str, b: str) -> int:
    """Letters to change, add or drop to turn *a* into *b*."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]

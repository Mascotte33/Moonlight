"""Item, creature and corpse pictures from the Tibia client's own files.

The client keeps every sprite in its ``assets`` folder: ``catalog-content.json``
lists the files, ``appearances-*.dat`` (protobuf) names each object and its
sprites, ``staticdata-*.dat`` names each creature and its outfit, and the
``sprites-*.bmp.lzma`` sheets hold the pictures (384x384, a CipSoft header
then a raw LZMA stream). :func:`extract` copies them once into
``data/assets``: ``index.json`` plus one PNG per object and creature. The bot
then reads only that folder, never the client's.
"""

from __future__ import annotations

import io
import json
import lzma
import struct
import subprocess
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

__all__ = [
    "CLIENT_ASSETS",
    "Appearance",
    "Creature",
    "appearances",
    "creatures",
    "extract",
    "qt_resources",
    "read_sheet",
]

CLIENT_ASSETS = Path.home() / ".local/share/CipSoft GmbH/Tibia/packages/Tibia/assets"
#: The client's Qt resource file (fonts, icons, cursors), next to ``assets``.
RESOURCES = "bin/graphics_resources.rcc"
SHEET = 384  # px, every sprite sheet
SPRITE_SIZE = {0: (32, 32), 1: (32, 64), 2: (64, 32), 3: (64, 64)}  # spritetype -> (w, h)
_KINDS = {1: "object", 2: "outfit", 3: "effect", 4: "missile"}
#: AppearanceFlags field numbers the bot uses (the client's appearances.proto).
FLAGS = {
    5: "container",
    6: "stackable",
    7: "usable",
    9: "multiuse",
    12: "liquidpool",
    13: "unpassable",
    14: "unmovable",
    16: "avoid",
    18: "pickupable",
    19: "liquidcontainer",
    23: "light",
    29: "animated",
    36: "market",
    42: "corpse",
    43: "player_corpse",
}
SOUTH = 2  # outfit pattern column of a creature facing the player
#: Stack sizes of a stackable item's 8 looks, in sprite order.
STACK_COUNTS = (1, 2, 3, 4, 5, 10, 25, 50)


# -- protobuf wire format ------------------------------------------------------


def _varint(b: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = b[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


Field = tuple[int, int, "int | bytes"]


def _fields(b: bytes) -> Iterator[Field]:
    """(field number, wire type, value) of each field in message *b*."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        number, wire = key >> 3, key & 7
        value: int | bytes
        if wire == 0:
            value, i = _varint(b, i)
        elif wire == 2:
            size, i = _varint(b, i)
            value, i = b[i : i + size], i + size
        elif wire == 5:
            value, i = b[i : i + 4], i + 4
        elif wire == 1:
            value, i = b[i : i + 8], i + 8
        else:
            raise ValueError(f"wire type {wire} at byte {i}")
        yield number, wire, value


def _grouped(b: bytes) -> dict[int, list[int | bytes]]:
    out: dict[int, list[int | bytes]] = {}
    for number, _, value in _fields(b):
        out.setdefault(number, []).append(value)
    return out


def _ints(values: list[int | bytes]) -> list[int]:
    """Repeated varints, packed or not."""
    out: list[int] = []
    for value in values:
        if isinstance(value, int):
            out.append(value)
            continue
        i = 0
        while i < len(value):
            n, i = _varint(value, i)
            out.append(n)
    return out


def _int(d: dict[int, list[int | bytes]], n: int, default: int = 0) -> int:
    value = d.get(n, [default])[0]
    return value if isinstance(value, int) else default


def _text(d: dict[int, list[int | bytes]], n: int) -> str:
    value = d.get(n, [b""])[0]
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


# -- appearances ---------------------------------------------------------------


@dataclass
class Appearance:
    """One object, outfit, effect or missile: its sprites in client order."""

    kind: str
    id: int
    name: str
    flags: list[str]
    sprites: list[int]
    layers: int = 1
    pattern_width: int = 1
    size: tuple[int, int] = (32, 32)

    def first_sprite(self) -> int | None:
        """The sprite of its picture: a creature facing south, else frame 0."""
        if not self.sprites:
            return None
        index = SOUTH * self.layers if self.kind == "outfit" and self.pattern_width > SOUTH else 0
        return self.sprites[index] if index < len(self.sprites) else self.sprites[0]

    def stack_sprites(self) -> dict[int, int]:
        """Stack size -> sprite of each look of a stackable item, else empty."""
        if "stackable" not in self.flags or len(self.sprites) != len(STACK_COUNTS):
            return {}
        return dict(zip(STACK_COUNTS, self.sprites, strict=True))


@dataclass
class Creature:
    """A monster or boss from staticdata, with the outfit it wears."""

    name: str
    race: int
    looktype: int
    boss: bool = False
    head_body_legs_feet: tuple[int, int, int, int] = field(default=(0, 0, 0, 0))


def _client_file(folder: Path, prefix: str) -> Path:
    found = sorted(folder.glob(f"{prefix}-*"))
    if not found:
        raise FileNotFoundError(f"no {prefix} file in {folder}")
    return found[0]


def appearances(folder: Path = CLIENT_ASSETS) -> Iterator[Appearance]:
    """Every appearance in the client's ``appearances-*.dat``."""
    data = _client_file(folder, "appearances").read_bytes()
    for number, _, message in _fields(data):
        if number not in _KINDS or not isinstance(message, bytes):
            continue
        d = _grouped(message)
        flags: list[str] = []
        flag_message = d.get(3, [b""])[0]
        if isinstance(flag_message, bytes):
            flags = sorted({FLAGS[n] for n, _, _ in _fields(flag_message) if n in FLAGS})
        sprites: list[int] = []
        layers = width = 1
        for group in d.get(2, []):
            if not isinstance(group, bytes):
                continue
            info = _grouped(group).get(3, [b""])[0]
            if isinstance(info, bytes):
                sprite_info = _grouped(info)
                if not sprites:
                    width, layers = _int(sprite_info, 1, 1), _int(sprite_info, 4, 1)
                sprites += _ints(sprite_info.get(5, []))
        yield Appearance(_KINDS[number], _int(d, 1), _text(d, 4), flags, sprites, layers, width)


def creatures(folder: Path = CLIENT_ASSETS) -> list[Creature]:
    """Monsters (field 1) and bosses (field 5) of the client's ``staticdata-*.dat``."""
    data = _client_file(folder, "staticdata").read_bytes()
    out: list[Creature] = []
    for number, _, message in _fields(data):
        if number not in (1, 5) or not isinstance(message, bytes):
            continue
        d = _grouped(message)
        outfit = d.get(3, [b""])[0]
        looktype, colours = 0, (0, 0, 0, 0)
        if isinstance(outfit, bytes):
            o = _grouped(outfit)
            looktype = _int(o, 1)
            c = o.get(2, [b""])[0]
            if isinstance(c, bytes):
                cd = _grouped(c)
                colours = (_int(cd, 1), _int(cd, 2), _int(cd, 3), _int(cd, 4))
        out.append(Creature(_text(d, 2), _int(d, 1), looktype, number == 5, colours))
    return out


# -- sprite sheets -------------------------------------------------------------


def read_sheet(path: Path) -> np.ndarray:
    """One ``sprites-*.bmp.lzma`` sheet as RGBA."""
    b = path.read_bytes()
    i = 0
    while b[i] == 0:  # padding
        i += 1
    i += 5  # CipSoft's constant header
    while b[i] & 0x80:  # 7-bit size
        i += 1
    i += 1
    props, dict_size = b[i], int.from_bytes(b[i + 1 : i + 5], "little")
    i += 13  # LZMA properties and the 8-byte size
    lzma1 = {
        "id": lzma.FILTER_LZMA1,
        "dict_size": dict_size,
        "lc": props % 9,
        "lp": props // 9 % 5,
        "pb": props // 45,
    }
    raw = lzma.decompress(b[i:], format=lzma.FORMAT_RAW, filters=[lzma1])
    return np.array(Image.open(io.BytesIO(raw)).convert("RGBA"))


def _sheets(folder: Path) -> list[dict[str, object]]:
    catalog = json.loads((folder / "catalog-content.json").read_text(encoding="utf-8"))
    return [entry for entry in catalog if entry.get("type") == "sprite"]


def read_sprites(wanted: set[int], folder: Path = CLIENT_ASSETS) -> dict[int, np.ndarray]:
    """RGBA pictures of the sprite ids in *wanted*."""
    out: dict[int, np.ndarray] = {}
    for entry in _sheets(folder):
        first, last = int(str(entry["firstspriteid"])), int(str(entry["lastspriteid"]))
        if not any(first <= s <= last for s in wanted):
            continue
        w, h = SPRITE_SIZE[int(str(entry["spritetype"]))]
        sheet = read_sheet(folder / str(entry["file"]))
        per_row = SHEET // w
        for n, sprite in enumerate(range(first, last + 1)):
            if sprite in wanted:
                row, col = divmod(n, per_row)
                out[sprite] = sheet[row * h : (row + 1) * h, col * w : (col + 1) * w].copy()
    return out


# -- Qt resources --------------------------------------------------------------


def qt_resources(path: Path, prefix: str = "") -> dict[str, bytes]:
    """Files of a Qt ``.rcc`` resource file whose path starts with *prefix*."""
    b = path.read_bytes()
    if b[:4] != b"qres":
        raise ValueError(f"{path} is not a Qt resource file")
    version, tree, data, names = struct.unpack(">IIII", b[4:20])
    entry = 22 if version >= 2 else 14
    out: dict[str, bytes] = {}

    def name(offset: int) -> str:
        (n,) = struct.unpack(">H", b[names + offset : names + offset + 2])
        return b[names + offset + 6 : names + offset + 6 + 2 * n].decode("utf-16-be")

    def walk(i: int, parent: str) -> None:
        o = tree + i * entry
        name_offset, flags = struct.unpack(">IH", b[o : o + 6])
        here = f"{parent}/{name(name_offset)}" if i else ""
        if flags & 2:  # directory
            count, first = struct.unpack(">II", b[o + 6 : o + 14])
            for k in range(count):
                walk(first + k, here)
            return
        if not here.lstrip("/").startswith(prefix):
            return
        (offset,) = struct.unpack(">I", b[o + 10 : o + 14])
        (size,) = struct.unpack(">I", b[data + offset : data + offset + 4])
        blob = b[data + offset + 4 : data + offset + 4 + size]
        if flags & 1:
            blob = zlib.decompress(blob[4:])
        elif flags & 4:
            unzstd = ["zstd", "-dc"]
            blob = subprocess.run(unzstd, input=blob, capture_output=True, check=True).stdout
        out[here.lstrip("/")] = blob

    walk(0, "")
    return out


# -- the bot's copy ------------------------------------------------------------


def extract(out: Path, folder: Path = CLIENT_ASSETS) -> dict[str, int]:
    """Write ``index.json`` and the pictures of every object and creature into *out*."""
    apps = list(appearances(folder))
    objects = [a for a in apps if a.kind == "object"]
    outfits = {a.id: a for a in apps if a.kind == "outfit"}
    monsters = creatures(folder)
    wanted = {s for a in objects if (s := a.first_sprite()) is not None}
    wanted |= {s for a in objects for s in a.stack_sprites().values()}
    worn = [outfits[c.looktype] for c in monsters if c.looktype in outfits]
    wanted |= {s for a in worn if (s := a.first_sprite()) is not None}
    pictures = read_sprites(wanted, folder)
    (out / "objects").mkdir(parents=True, exist_ok=True)
    (out / "creatures").mkdir(parents=True, exist_ok=True)
    index: dict[str, object] = {"objects": {}, "creatures": {}}
    for a in objects:
        sprite = a.first_sprite()
        if sprite is None or sprite not in pictures:
            continue
        picture = f"objects/{a.id}.png"
        Image.fromarray(pictures[sprite]).save(out / picture)
        entry: dict[str, object] = {
            "name": a.name,
            "flags": a.flags,
            "picture": picture,
            "frames": len(a.sprites),
        }
        stack = {}
        for count, s in a.stack_sprites().items():
            if s in pictures:
                stack[str(count)] = f"objects/{a.id}_{count}.png"
                Image.fromarray(pictures[s]).save(out / stack[str(count)])
        if stack:
            entry["stack"] = stack
        index["objects"][str(a.id)] = entry  # type: ignore[index]
    for c in monsters:
        outfit = outfits.get(c.looktype)
        sprite = outfit.first_sprite() if outfit is not None else None
        picture = ""
        if sprite is not None and sprite in pictures:
            picture = f"creatures/{c.looktype}.png"
            Image.fromarray(pictures[sprite]).save(out / picture)
        creature = {"race": c.race, "looktype": c.looktype, "boss": c.boss, "picture": picture}
        index["creatures"][c.name] = creature  # type: ignore[index]
    for rel, blob in qt_resources(folder.parent / RESOURCES, "fonts/").items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(blob)
    (out / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    return {"objects": len(index["objects"]), "creatures": len(index["creatures"])}  # type: ignore[arg-type]

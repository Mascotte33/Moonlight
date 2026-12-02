import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from moonlight.perception import monster_names as mn

pytestmark = pytest.mark.skipif(
    not mn.FONT.exists() or not mn.INDEX.exists(), reason="no font/assets"
)


def _row(text: str) -> np.ndarray:
    image = Image.new("RGB", (140, 16), (60, 60, 60))
    ImageDraw.Draw(image).text(
        (2, 1), text, fill=(200, 200, 200), font=ImageFont.truetype(str(mn.FONT), 11)
    )
    return np.array(image)


def test_title() -> None:
    assert mn.title("demon of the deep") == "Demon of the Deep"


@pytest.mark.parametrize("name", ["Swamp Troll", "Swampling", "Dragon Lord"])
def test_reads_a_drawn_name(name: str) -> None:
    assert mn.MonsterNames().name_for(name, _row(name), _row(name)) == name


def test_unknown_text_is_empty() -> None:
    assert mn.MonsterNames().name_for("x", _row("Qqqzzx Wwwkk"), _row("")) == ""

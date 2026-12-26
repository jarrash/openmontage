"""Animated titles must not take text apart in ways that corrupt it.

HeroTitle, ProductReveal, and TitledVideo spring titles in letter by letter.
They used to do that with `title.split("")`, which cuts emoji into broken
halves (rendered as U+FFFD), and gave every letter its own inline-block, which
disconnects Arabic letters and lays them out left to right.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

COMPOSER = Path(__file__).resolve().parents[2] / "remotion-composer" / "src"
TITLES = ["components/HeroTitle.tsx", "components/ProductReveal.tsx", "TitledVideo.tsx"]


def _read(relative: str) -> str:
    return (COMPOSER / relative).read_text(encoding="utf-8")


def _split(text: str) -> list[dict]:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    major, minor = map(
        int, subprocess.check_output([node, "--version"], text=True).lstrip("v").split(".")[:2]
    )
    if (major, minor) < (22, 18):
        pytest.skip("Node.js cannot run TypeScript directly before 22.18")
    script = (
        f"import {{ splitTitle }} from {json.dumps((COMPOSER / 'lib/splitTitle.ts').as_uri())};"
        f"console.log(JSON.stringify(splitTitle({json.dumps(text)})));"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return json.loads(out.stdout)


def test_letters_are_grouped_into_words() -> None:
    assert _split("From  Code") == [
        {"start": 0, "letters": ["F", "r", "o", "m"]},
        {"start": 5, "letters": ["C", "o", "d", "e"]},
    ]


@pytest.mark.parametrize(
    "letter",
    ["🚀", "👩‍💻", "👍🏽", "🇸🇦", "e\u0301"],
    ids=["emoji", "joined-emoji", "skin-tone", "flag", "combining-accent"],
)
def test_multi_code_point_letters_stay_whole(letter: str) -> None:
    assert _split(f"Go {letter}")[1]["letters"] == [letter]


@pytest.mark.parametrize("component", TITLES)
def test_titles_share_the_safe_animation(component: str) -> None:
    source = _read(component)
    assert "<AnimatedTitle" in source
    assert not re.search(r"""\.split\((""|'')\)""", source)


def test_right_to_left_titles_keep_their_letters_joined() -> None:
    source = _read("components/AnimatedTitle.tsx")
    assert "RTL_CHAR.test(text)" in source
    assert "dir={" in source


def test_progress_bar_label_uses_the_theme_text_color() -> None:
    """The component default is dark, which vanishes on dark themes."""
    source = _read("Explainer.tsx")
    usage = source[source.index("<ProgressBar") :]
    assert "textColor={textColor}" in usage[: usage.index("/>")]

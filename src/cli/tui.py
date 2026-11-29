# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jason Huff
"""
Textual TUI for Regender

A polished terminal user interface with fixed header, scrollable content,
and input footer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, ScrollableContainer
from textual.reactive import reactive
from textual.screen import Screen
from textual.widgets import DirectoryTree, Input, Label, Static

from src import __version__
from src.exporters import FORMATS, export_book
from src.progress import ProgressContext, ProgressEvent, Stage, StageCompleteEvent

# =============================================================================
# Gradient Text Utilities
# =============================================================================


def gradient_text(text: str, colors: list[str]) -> str:
    """Create gradient text by applying different colors to each character."""
    if len(text) == 0:
        return ""
    if len(colors) < 2:
        return f"[{colors[0]}]{text}[/]"

    result = []
    steps = len(text)
    color_steps = len(colors) - 1

    for i, char in enumerate(text):
        # Determine which color to use based on position
        progress = i / max(1, steps - 1)
        color_index = progress * color_steps
        lower_idx = int(color_index)
        lower_idx = min(lower_idx, len(colors) - 1)
        color = colors[lower_idx]
        result.append(f"[{color}]{char}[/]")

    return "".join(result)


# Smooth 2-color gradient palettes
MAGENTA_PINK = [
    "#ffffff",
    "#ff0080",
    "#ff1a8c",
    "#ff3399",
    "#ff4da6",
    "#ff66b3",
    "#ff80c0",
    "#ff99cc",
]
CYAN_BLUE = ["#ffffff", "#00d4ff", "#00b3ff", "#0099ff", "#007fff", "#0066ff", "#004dff", "#0033ff"]
YELLOW_ORANGE = [
    "#ffffff",
    "#ffb00a",
    "#ffa209",
    "#ff9408",
    "#ff8607",
    "#ff7806",
    "#ff6a05",
    "#ff5c04",
]
VIOLET_MAGENTA = [
    "#ffffff",
    "#9033e8",
    "#9d2ee4",
    "#aa29e0",
    "#b724dc",
    "#c41fd8",
    "#d11ad4",
    "#de15d0",
]
PINK_VIOLET = [
    "#ffffff",
    "#f01a82",
    "#e13396",
    "#d24daa",
    "#c366be",
    "#b480d2",
    "#a599e6",
    "#96b3fa",
]
FIRE_GLOW = ["#ffffff", "#ff3355", "#ff5c3d", "#ff8526", "#ffae0f"]


# =============================================================================
# Book Analysis
# =============================================================================


# Cost per 1K tokens (input/output) by model
def _get_resolved_model() -> str:
    """
    Resolve the actual model used by the provider (mirrors unified_provider logic).
    Uses DEFAULT_MODEL if set, else OPENAI_MODEL/ANTHROPIC_MODEL based on DEFAULT_PROVIDER.
    """
    model = os.environ.get("DEFAULT_MODEL")
    if model:
        return model
    provider = os.environ.get("DEFAULT_PROVIDER", "openai")
    if provider == "anthropic":
        return os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    return os.environ.get("OPENAI_MODEL", "gpt-4o")


def _format_model_name(model: str) -> str:
    """Shorten model IDs for display: claude-opus-4-5-20251101 → claude opus 4.5"""
    import re

    m = re.match(r"claude-(opus|sonnet|haiku)-(\d+)-(\d+)", model)
    if m:
        return f"claude {m.group(1)} {m.group(2)}.{m.group(3)}"
    return model


# (input, output) cost per 1M tokens — updated Sept 2026.
# Anthropic first-party API rates. When a model ships, add it here: an unlisted
# model shows "pricing unknown" in the menu and silently drops the cost hint.
MODEL_COSTS = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (3.00, 12.00),
    "gpt-4-turbo": (10.00, 30.00),
    "gpt-4": (30.00, 60.00),
    "gpt-3.5-turbo": (1.00, 2.00),
    "claude-fable-5-2": (8.00, 40.00),
    "claude-mythos-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-mythos-5-1": (10.00, 50.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-3-opus": (15.00, 75.00),
    "claude-3-sonnet": (3.00, 15.00),
    "claude-3-haiku": (0.25, 1.25),
}


# Shown when a model is not in MODEL_COSTS. Compared against, so it lives in
# one place rather than being retyped at each call site.
_UNPRICED = "pricing unknown"


# What may follow a listed name and still be that model: the date of a
# snapshot, in any of the three shapes the two vendors have used.
_SNAPSHOT_SUFFIX = re.compile(r"^-(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{4})$")


def _lookup_model_cost(model: str) -> tuple[float, float] | None:
    """Match model string to cost table. Returns None if model is unrecognized.

    A listed name prices itself and its dated snapshots, nothing else. Any
    longer id used to take the price of whatever it began with, so a model
    released after this table was written was shown a price that belonged to
    another: `gpt-4.1-mini` at the `gpt-4.1` rate, `claude-opus-5-5` at the
    `claude-opus-5` rate. A wrong price is worse than "pricing unknown".
    """
    if model in MODEL_COSTS:
        return MODEL_COSTS[model]
    for key in sorted(MODEL_COSTS, key=len, reverse=True):
        if model.startswith(key) and _SNAPSHOT_SUFFIX.match(model[len(key) :]):
            return MODEL_COSTS[key]
    return None


# Recommended model IDs — best quality/cost balance for literary transforms.
# Every entry here was a generation behind, so the ★ never appeared beside any
# model actually on offer. Sonnet 5 is the current balance: cheaper than
# Sonnet 4.6 it replaces ($2/$10 against $3/$15) and considerably stronger.
_RECOMMENDED_MODELS = ("claude-sonnet-5", "claude-sonnet-4-6", "gpt-4o")


def _is_recommended_model(model_id: str) -> bool:
    """Return True if this model is our recommended choice for transforms."""
    return any(model_id.startswith(prefix) for prefix in _RECOMMENDED_MODELS)


# Rough throughput per model family. An unlisted model falls through to
# _DEFAULT_SECS_PER_1K, which is the Haiku rate — so a missing entry makes a slow
# model advertise itself as the fastest on the menu. Add new families here.
_MODEL_SECS_PER_1K_TOKENS: dict[str, float] = {
    "claude-haiku": 6.0,
    "claude-sonnet": 12.0,
    "claude-opus": 28.0,
    # Fable and Mythos think on every request and take longer turns, so they sit
    # above Opus. Estimated from the tier progression, not measured on a book.
    "claude-fable": 45.0,
    "claude-mythos": 45.0,
    "gpt-4o-mini": 7.0,
    "gpt-4o": 13.0,
    "gpt-4-turbo": 20.0,
    "gpt-4": 22.0,
    "gpt-3.5-turbo": 5.0,
}

_DEFAULT_SECS_PER_1K = 6.0


def _estimate_transform_time(model_id: str, tokens: int) -> str:
    """Return a human-readable time estimate for transforming `tokens` book tokens."""
    if tokens <= 0:
        return ""
    secs_per_1k = _DEFAULT_SECS_PER_1K
    # Longest prefix wins, so a more specific family entry beats a shorter one
    # regardless of dict order — same rule as _lookup_model_cost.
    for prefix in sorted(_MODEL_SECS_PER_1K_TOKENS, key=len, reverse=True):
        if model_id.startswith(prefix):
            secs_per_1k = _MODEL_SECS_PER_1K_TOKENS[prefix]
            break
    total_secs = tokens / 1000 * secs_per_1k
    if total_secs < 90:
        return f"~{int(total_secs)}s"
    minutes = total_secs / 60
    return "~1 min" if minutes < 2 else f"~{int(minutes)} min"


def _price_label(model_id: str) -> str:
    """Human-readable per-1M-token pricing, or a plain note when unlisted."""
    costs = _lookup_model_cost(model_id)
    if not costs:
        # The same constant the drift warning compares against, so the two
        # cannot fall out of step and quietly stop reporting.
        return _UNPRICED
    return f"${costs[0]:.2f} / ${costs[1]:.2f} per 1M tokens"


def _estimate_book_cost(model_id: str, tokens: int, token_fraction: float = 1.0) -> str:
    """What this book actually costs on this model, e.g. "~$0.64".

    A transform writes back about as much as it reads, so the estimate bills the
    book's tokens once as input and once as output. Returns "" when there is no
    book yet or the model carries no price, letting callers fall back to the
    per-1M rate card — the only useful thing to show before a book is chosen.
    """
    costs = _lookup_model_cost(model_id)
    if not costs or tokens <= 0:
        return ""
    cost = tokens * token_fraction / 1_000_000 * (costs[0] + costs[1])
    # Rounding a real charge to "~$0.00" reads as free, which it is not.
    return "<$0.01" if cost < 0.01 else f"~${cost:.2f}"


# Shown when the provider's model list cannot be fetched. Prices come from
# MODEL_COSTS so this list cannot drift out of step with the table.
_FALLBACK_MODELS: dict[str, list[tuple[str, str, str]]] = {
    "anthropic": [
        (mid, name, _price_label(mid))
        for mid, name in (
            ("claude-opus-5-5", "Claude Opus 5.5"),
            ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
            ("claude-haiku-5-5", "Claude Haiku 5.5"),
        )
    ],
    "openai": [
        (mid, name, _price_label(mid))
        for mid, name in (
            ("gpt-4o", "GPT-4o"),
            ("gpt-4o-mini", "GPT-4o Mini"),
        )
    ],
}

# A family, not a list of generations. The list read ("gpt-4", "gpt-3.5-turbo",
# "o1", "o3", "o4"), so an account offering GPT-5 and GPT-6 was shown GPT-4.1,
# GPT-4o and o3 and nothing newer: the menu fell a generation behind every
# time a generation shipped.
_OPENAI_FAMILY = re.compile(r"^(?:gpt-|o\d)")
_OPENAI_SKIP_PATTERNS = (
    "instruct",
    "realtime",
    "audio",
    "tts",
    "whisper",
    "dall-e",
    "embedding",
    "search",
    "image",
    "transcribe",
    "moderation",
    "codex",
    "live",
    "healthcare",
    # Served by a different endpoint from the one this app calls.
    "-pro",
)
_DATED_SNAPSHOT = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def _should_show_openai_model(model_id: str) -> bool:
    """Return True if this OpenAI model is suitable for text generation."""
    if any(s in model_id for s in _OPENAI_SKIP_PATTERNS):
        return False
    return bool(_OPENAI_FAMILY.match(model_id))


def _openai_models_to_offer(listed: list) -> list[str]:
    """The ids worth showing, newest first, from what the account lists.

    A dated snapshot is dropped when its undated name is also listed: they are
    the same model, and thirty rows of dates bury the nine choices among them.
    """
    ids = {m.id for m in listed}
    keep = [
        m
        for m in listed
        if _should_show_openai_model(m.id)
        and not (_DATED_SNAPSHOT.search(m.id) and _DATED_SNAPSHOT.sub("", m.id) in ids)
    ]
    keep.sort(key=lambda m: (-(getattr(m, "created", 0) or 0), m.id))
    seen: set[str] = set()
    ordered = [m.id for m in keep if not (m.id in seen or seen.add(m.id))]
    # The recommended model leads, so Enter on a fresh install lands on a
    # model this app has been run against rather than on whatever is newest.
    return sorted(ordered, key=lambda mid: not _is_recommended_model(mid))


def _provider_for_model(model_id: str, pricing: str = "") -> str:
    """Which provider serves a model offered in the menu.

    The menu lists every provider with a key side by side. Choosing a model
    only recorded the model, so with both keys set and Anthropic the default,
    picking GPT-4o sent "gpt-4o" to Anthropic.
    """
    if pricing == "local":
        return "ollama"
    return "anthropic" if model_id.startswith("claude-") else "openai"


def _openai_display_name(model_id: str) -> str:
    """Convert an OpenAI model ID to a short display name."""
    for mid, name, _ in _FALLBACK_MODELS.get("openai", []):
        if mid == model_id:
            return name
    name = model_id
    for prefix, replacement in (("gpt-", "GPT-"), ("o1", "O1"), ("o3", "O3"), ("o4", "O4")):
        if name.startswith(prefix):
            name = replacement + name[len(prefix) :]
            break
    return name.replace("-", " ")


def _version_from_model_id(model_id: str) -> str:
    """Extract semantic version string from a model ID, e.g. 'claude-sonnet-4-6' → '4.6'."""
    m = re.search(r"-(\d+)-(\d+)(?:-\d+)?$", model_id)
    return f"{m.group(1)}.{m.group(2)}" if m else ""


#: Titles that stand in front of a name without being part of it.
_ADDRESS_TITLES = frozenset(
    {"mr", "mrs", "ms", "mx", "miss", "madam", "lady", "lord", "sir", "dame", "noble"}
)


def _surviving_name(first: str, second: str) -> str:
    """Which of two names for one person to keep.

    A name is more use than a form of address: "Miss King" and "Mary King" are
    one woman, and she is Mary King. With nothing to choose between them the
    first stands, so the answer does not depend on which order they were found.
    """

    def is_full_name(name: str) -> bool:
        parts = [p for p in name.split() if p]
        return len(parts) > 1 and parts[0].rstrip(".").lower() not in _ADDRESS_TITLES

    if is_full_name(first) != is_full_name(second):
        return first if is_full_name(first) else second

    def is_titled(name: str) -> bool:
        parts = [p for p in name.split() if p]
        return bool(parts) and parts[0].rstrip(".").lower() in _ADDRESS_TITLES

    # Neither is a full name: prefer the bare one. The Netherfield housekeeper
    # appears as "Mrs. Nichols" and as "Nicholls", and Austen spells her Nicholls.
    if is_titled(first) != is_titled(second):
        return second if is_titled(first) else first
    return first


#: The colour the review stepper already uses for the term under discussion.
_CHANGED = "#e5c07b"

#: The marker an excerpt carries where it was cut, at either end.
_TRUNCATED = re.compile(r"^(?:\.\.\.|…)|(?:\.\.\.|…)$")


def _mark_changes(before: str, after: str, width: int = 66) -> tuple[str, str]:
    """The was/now pair with the word that changed picked out, and in view.

    Two problems with printing the excerpts plainly. The reader had to find the
    difference themselves, in two nearly identical lines of Regency prose. And
    both lines were cut at the width from their start, so a change past that
    column was simply not on screen -- the one word the question is about.

    So: diff by word, window around the first difference rather than the start,
    and emphasise what moved. When the two lines have little in common there is
    no single changed word to point at, and highlighting most of the sentence
    tells the reader nothing, so the emphasis is dropped and the text stands.
    """
    import difflib

    b_words, a_words = before.split(), after.split()

    # The excerpts arrive cut to length, mid-word, with "..." on the cut end.
    # Those markers are not content, and treating them as words made a line
    # look more changed than it was: "...ry becoming" against "...becoming"
    # counts two differences where there are none, the tail does the same at
    # the other end, and four real changes in eleven words came to six -- over
    # the threshold, so the emphasis was dropped on the William lines, which
    # are the ones being asked about. Compare without the markers, and never
    # point at a word that is only half itself.
    b_plain = [_TRUNCATED.sub("", w) for w in b_words]
    a_plain = [_TRUNCATED.sub("", w) for w in a_words]

    def cut_ends(words: list) -> tuple[bool, bool]:
        if not words:
            return False, False
        return bool(_TRUNCATED.match(words[0])), bool(_TRUNCATED.search(words[-1]))

    b_head, b_tail = cut_ends(b_words)
    a_head, a_tail = cut_ends(a_words)
    # A cut on either side makes that end unreliable on both.
    head_cut, tail_cut = b_head or a_head, b_tail or a_tail

    def unreliable(words: list) -> set:
        edges = set()
        if words and head_cut:
            edges.add(0)
        if words and tail_cut:
            edges.add(len(words) - 1)
        return edges

    b_skip, a_skip = unreliable(b_words), unreliable(a_words)

    b_changed = [False] * len(b_words)
    a_changed = [False] * len(a_words)
    anchored = False
    matcher = difflib.SequenceMatcher(a=b_plain, b=a_plain, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            anchored = True
            continue
        for i in range(i1, i2):
            b_changed[i] = i not in b_skip
        for j in range(j1, j2):
            a_changed[j] = j not in a_skip

    # With no word in common there is nothing to point at, and lighting the
    # whole line tells the reader less than leaving it alone.
    if not anchored:
        b_changed = [False] * len(b_words)
        a_changed = [False] * len(a_words)

    return (
        _render_excerpt(b_words, b_changed, "#666666", width),
        _render_excerpt(a_words, a_changed, "#aaaaaa", width),
    )


def _render_excerpt(words: list, changed: list, base: str, width: int) -> str:
    """One excerpt, windowed on its change and marked up word by word."""
    if not words:
        return ""

    focus = next((i for i, flag in enumerate(changed) if flag), 0)
    low = high = focus
    total = len(words[focus])
    while True:
        grew = False
        if high + 1 < len(words) and total + 1 + len(words[high + 1]) <= width:
            high += 1
            total += 1 + len(words[high])
            grew = True
        if low - 1 >= 0 and total + 1 + len(words[low - 1]) <= width:
            low -= 1
            total += 1 + len(words[low])
            grew = True
        if not grew:
            break

    # Each word carries its own colour: nesting a highlight inside an outer tag
    # relies on the renderer restoring the outer one, and this does not.
    parts = [
        f"[bold {_CHANGED}]{word}[/]" if flag else f"[{base}]{word}[/]"
        for word, flag in zip(words[low : high + 1], changed[low : high + 1])
    ]
    body = " ".join(parts)
    if low > 0:
        body = f"[{base}]…[/] " + body
    if high < len(words) - 1:
        body = body + f" [{base}]…[/]"
    return body


def _friendly_model_name(model: str) -> str:
    """Convert API model ID to a short display name."""
    all_models = [m for models in _FALLBACK_MODELS.values() for m in models]
    for model_id, display_name, _ in all_models:
        if model == model_id:
            return display_name
    for model_id, display_name, _ in sorted(all_models, key=lambda m: -len(m[0])):
        if model.startswith(model_id):
            return display_name
    return _format_model_name(model)


def _versioned_display_name(model_id: str, api_display: str) -> str:
    """Ensure the display name includes the version number from the model ID."""
    version = _version_from_model_id(model_id)
    if version and version not in api_display:
        return f"{api_display} {version}"
    return api_display


def analyze_book_file(path: Path) -> dict:
    """
    Quick analysis of a book file to estimate processing stats.

    Returns dict with: chapters, characters, words, pages, tokens, estimated_cost
    """
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except Exception:
        return {}

    # Count chapters (look for common patterns).
    #
    # Case-insensitively, and allowing an indent, because the first matching
    # pattern used to win outright: Pride and Prejudice spells two of its
    # sixty-one headings "Chapter" and the rest "CHAPTER", so the strict pattern
    # matched fifty-nine, stopped, and the header said 59 for a book with 61.
    # The number is shown before a run and feeds the cost estimate, so being
    # quietly two short is worse than being obviously unknown.
    chapter_patterns = [
        r"(?im)^[ \t]*chapter\s+[IVXLCDM\d]+",  # CHAPTER I, Chapter 1
        r"(?m)^\d+\.\s+[A-Z]",  # 1. Title
    ]
    chapters = 0
    for pattern in chapter_patterns:
        matches = re.findall(pattern, text)
        if matches:
            chapters = len(matches)
            break

    if chapters == 0:
        # Estimate from double newlines (paragraphs) - roughly 20 paragraphs per chapter
        paragraphs = len(re.split(r"\n\s*\n", text))
        chapters = max(1, paragraphs // 20)

    # Basic stats
    char_count = len(text)
    words = len(text.split())
    pages = max(1, words // 250)  # ~250 words per page

    # Estimate tokens (roughly 4 chars per token)
    tokens = char_count // 4

    model = _get_resolved_model()
    costs = _lookup_model_cost(model)

    # Input = book text + prompts, output ~ same size as book
    estimated_cost = (
        (tokens / 1_000_000 * costs[0]) + (tokens / 1_000_000 * costs[1]) if costs else None
    )

    return {
        "chapters": chapters,
        "characters": char_count,
        "words": words,
        "pages": pages,
        "tokens": tokens,
        "estimated_cost": estimated_cost,
        "model": model,
    }


# =============================================================================
# Theme: Bold Saturated Colors
# =============================================================================

THEME_CSS = """
$primary: #ffffff;        /* Hot magenta */
$secondary: #ffffff;      /* Electric cyan */
$accent: #ffffff;         /* Bold yellow */
$violet: #ffffff;         /* Deep violet */
$background: #000000;     /* Black */
$surface: #000000;        /* Black */
$text: #ffffff;           /* Green */
$text-dim: #aaaaaa;       /* Lavender dim */
$success: #ffffff;        /* Cyan */
$error: #ffffff;          /* Magenta */
"""


# =============================================================================
# Widgets
# =============================================================================


# Green gradient palette for header
GREEN_GRADIENT = ["#ffffff", "#dddddd", "#bbbbbb", "#aaaaaa", "#888888"]

# Logo - green gradient on black
LOGO_ART = gradient_text("regender", GREEN_GRADIENT) + gradient_text(".xyz", ["#aaaaaa", "#ffffff"])


class SineWaveLoader(Static):
    """Animated sine wave loader - shows activity during processing."""

    DEFAULT_CSS = """
    SineWaveLoader {
        height: 3;
        padding: 0;
        margin: 0;
    }
    """

    def __init__(self, message: str = "Processing", **kwargs):
        super().__init__("", **kwargs)
        self._message = message
        self._frame = 0
        self._running = False

    def on_mount(self) -> None:
        """Start the animation."""
        self._running = True
        self.set_interval(0.05, self._update_frame)

    def _update_frame(self) -> None:
        """Update animation frame."""
        if self._running:
            self._frame += 1
            self._render_wave()

    def _render_wave(self) -> None:
        """Render the sine wave at current frame."""
        try:
            width = 60
            height_chars = "▁▂▃▄▅▆▇█"
            # Green gradient for the wave
            wave_colors = ["#ffffff", "#dddddd", "#bbbbbb", "#999999", "#777777", "#555555"]

            # Generate sine wave
            wave = []
            for x in range(width):
                # Two sine waves offset for more complex pattern
                y1 = math.sin((x + self._frame) * 0.2) * 3
                y2 = math.sin((x - self._frame) * 0.15) * 2
                y = (y1 + y2) / 2

                # Map to character
                char_idx = int((y + 3) / 6 * len(height_chars))
                char_idx = max(0, min(len(height_chars) - 1, char_idx))

                # Color based on position (smooth gradient across wave)
                color_idx = int((x / width) * (len(wave_colors) - 1))
                color = wave_colors[color_idx]

                wave.append(f"[{color}]{height_chars[char_idx]}[/]")

            # Message with green
            msg = gradient_text(self._message, ["#ffffff", "#aaaaaa"])

            # Compose output
            wave_str = "".join(wave)
            output = f"{msg}\n{wave_str}"

            self.update(Text.from_markup(output))
        except Exception:
            pass  # Gracefully handle rendering errors

    def stop(self) -> None:
        """Stop the animation."""
        self._running = False


class HeaderBar(Container):
    """Clean structured header using Grid for automatic alignment."""

    DEFAULT_CSS = """
    HeaderBar {
        dock: top;
        height: 6;
        background: #000000;
        border-bottom: heavy #ffffff;
        padding: 0;
    }

    HeaderBar #top-bar {
        width: 100vw;
        height: 1;
        background: #000000;
    }

    HeaderBar #top-bar-content {
        width: 100%;
        height: auto;
        padding: 0 1;
    }

    HeaderBar #stats-row1,
    HeaderBar #stats-row2 {
        width: 100%;
        height: 1;
        padding: 0 1;
    }

    HeaderBar #version {
        dock: right;
        width: auto;
    }

    HeaderBar #border1, HeaderBar #border2 {
        width: 100%;
        height: 1;
        color: #ffffff;
    }

    HeaderBar #stats-row1 > Label, HeaderBar #stats-row2 > Label {
        width: 1fr;
    }

    HeaderBar #stats-row1 > Label:first-child,
    HeaderBar #stats-row2 > Label:first-child {
        width: 2fr;
    }

    HeaderBar #stats-row2 > Label#model-label {
        width: 2fr;
    }
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._book = "—"
        self._transform = "—"
        self._pages = "—"
        self._chapters = "—"
        self._characters = "—"
        self._model = "—"
        self._cost = "—"

    def compose(self) -> ComposeResult:
        # Top bar: black background, green gradient text
        with Horizontal(id="top-bar"), Horizontal(id="top-bar-content"):
            tagline = gradient_text("transform characters' gender in books", GREEN_GRADIENT)
            yield Label(f"{LOGO_ART}  {tagline}")
            # One number, the release's. This said "v1.0" through two releases
            # while the package said 2.0.0 and the Mac app said 1.1.0.
            yield Label(gradient_text(f"v{__version__}", ["#aaaaaa", "#ffffff"]), id="version")

        # Border (wide enough for large terminals)
        yield Label("─" * 200, id="border1")

        # Row 1: book stats
        with Horizontal(id="stats-row1"):
            yield Label(f"[#aaaaaa]book:[/] [#ffffff]{self._book}[/]")
            yield Label(f"[#aaaaaa]pages:[/] [#ffffff]{self._pages}[/]")
            yield Label(f"[#aaaaaa]chapters:[/] [#ffffff]{self._chapters}[/]")
            yield Label(f"[#aaaaaa]characters:[/] [#ffffff]{self._characters}[/]")

        # Border (wide enough for large terminals)
        yield Label("─" * 200, id="border2")

        # Row 2: processing info
        with Horizontal(id="stats-row2"):
            yield Label(f"[#aaaaaa]transformation:[/] [#ffffff]{self._transform}[/]")
            yield Label(f"[#aaaaaa]model:[/] [#ffffff]{self._model}[/]", id="model-label")
            yield Label(f"[#aaaaaa]cost:[/] [#ffffff]{self._cost}[/]")

    def set_actual_cost(self, spend: float) -> None:
        """Replace the estimate with what the run actually spent.

        The estimate is prefixed "~"; this is not, so the two read differently
        at a glance and nobody mistakes a guess for a receipt.
        """
        self._cost = f"${spend:.2f}"
        self._refresh()

    def update_status(self, book: str = None, transform: str = None, status: str = None) -> None:
        """Update book and transform fields."""
        if book is not None:
            self._book = book
        if transform is not None:
            self._transform = transform
        self._refresh()

    def update_meta(self, stats: dict | None, char_count: int | None = None) -> None:
        """Update all metadata fields."""
        if stats:
            self._pages = str(stats.get("pages", "—"))
            self._chapters = str(stats.get("chapters", "—"))
            # None means the model has no price, not zero. Formatting it
            # raised, and the caller suppresses that, so an unpriced model
            # silently stopped the whole row from updating.
            estimate = stats.get("estimated_cost")
            self._cost = f"~${estimate:.2f}" if estimate is not None else "—"
            self._model = _format_model_name(stats.get("model", "—"))

        if char_count is not None:
            self._characters = str(char_count)

        self._refresh()

    def _refresh(self) -> None:
        """Update all labels with current values."""
        try:
            labels = self.query("#stats-row1 > Label")
            if len(labels) >= 4:
                labels[0].update(Text.from_markup(f"[#aaaaaa]book:[/] [#ffffff]{self._book}[/]"))
                labels[1].update(Text.from_markup(f"[#aaaaaa]pages:[/] [#ffffff]{self._pages}[/]"))
                labels[2].update(
                    Text.from_markup(f"[#aaaaaa]chapters:[/] [#ffffff]{self._chapters}[/]")
                )
                labels[3].update(
                    Text.from_markup(f"[#aaaaaa]characters:[/] [#ffffff]{self._characters}[/]")
                )

            labels = self.query("#stats-row2 > Label")
            if len(labels) >= 3:
                labels[0].update(
                    Text.from_markup(f"[#aaaaaa]transformation:[/] [#ffffff]{self._transform}[/]")
                )
                labels[1].update(Text.from_markup(f"[#aaaaaa]model:[/] [#ffffff]{self._model}[/]"))
                labels[2].update(Text.from_markup(f"[#aaaaaa]cost:[/] [#ffffff]{self._cost}[/]"))
        except Exception:
            pass


class ContentArea(ScrollableContainer):
    """Scrollable content area with artistic scrollbar."""

    DEFAULT_CSS = """
    ContentArea {
        height: 1fr;
        padding: 1 1;
        background: #000000;
        overflow-x: hidden;
        scrollbar-background: #000000;
        scrollbar-background-hover: #000000;
        scrollbar-background-active: #000000;
        scrollbar-color: #333333;
        scrollbar-color-hover: #ffffff;
        scrollbar-color-active: #ffffff;
        scrollbar-size: 1 1;
    }

    ContentArea .log-line {
        /* Labels size to their content by default, and the container hides
           overflow-x, so a line longer than the terminal was clipped rather
           than wrapped -- the end of the sentence simply vanished. Taking the
           full width lets it wrap. */
        width: 1fr;
        height: auto;
        margin: 0;
        padding: 0;
        color: #ffffff;
    }

    ContentArea .progress-line {
        height: auto;
        margin: 0;
        padding: 0;
        color: #ffffff;
    }
    """

    _progress_label: Label | None = None

    def add_line(self, content: str) -> None:
        """Add a line to the content area."""
        label = Label(Text.from_markup(content), classes="log-line")
        self.mount(label)
        self.scroll_end(animate=False)

    def add_widget(self, widget: Static) -> None:
        """Add a widget (like SineWaveLoader) to the content area."""
        self.mount(widget)
        self.scroll_end(animate=False)

    def update_progress(self, content: str) -> None:
        """Update the progress line in place (or create if needed)."""
        if self._progress_label is None:
            self._progress_label = Label(Text.from_markup(content), classes="progress-line")
            self.mount(self._progress_label)
        else:
            self._progress_label.update(Text.from_markup(content))
        self.scroll_end(animate=False)

    def clear_progress(self) -> None:
        """Clear the progress line (convert to regular line or remove)."""
        self._progress_label = None


# Braille 6-dot loading animation (clockwise rotation)
BRAILLE_LOADING_FRAMES = ["⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇"]


#: The heading of a live decision is dim until the sweep reaches it.
# -----------------------------------------------------------------------------
# The question grammar
# -----------------------------------------------------------------------------
# Every question is built from these four pieces. The marker IS the question
# mark, so a heading never carries its own; choices are always numbered and
# vertical; the one answer Enter gives you wears the return glyph in the cursor
# column; and the verbs that are not answers -- back, skip, type your own --
# live in a dim footer under them, keyed by the same letters everywhere.

_ASK = "[#ffffff]?[/]"
_ENTER = "\u21b5"
_KEY = "[bold #ffffff]{}[/]"
_PLAIN = re.compile(r"\[/?[^\]]*\]")


def _wrap(text: str, width: int) -> list[str]:
    """Plain word-wrap, for the lines that are sentences and not labels."""
    import textwrap

    return textwrap.wrap(text, width) or [""]


def question_line(question: str, where: str = "") -> tuple[str, str]:
    """A heading and its dim location. `? Same person`, never `? Same person?`.

    Returned in two pieces because the heading sweeps while the question is
    live and the location -- "2 of 9", "ch10 p0" -- should not.
    """
    return question.strip().rstrip("?").rstrip(), where.strip()


def choice_lines(options: list, default: int = 1) -> list[str]:
    """The answers, numbered from 1, with the return glyph on the default.

    `options` are labels, or (label, hint) pairs. One and only one row is
    cursored: whichever number Enter stands for, which is not always the first
    -- the model list defaults to the model already configured.
    """
    rows = []
    for option in options:
        parts = list(option) if isinstance(option, tuple) else [option]
        rows.append(tuple((parts + ["", ""])[:3]))

    # One column for the hints, measured on the labels as they will be seen.
    width = max((len(_PLAIN.sub("", label)) for label, hint, _ in rows if hint), default=0)

    lines = []
    for i, (label, hint, note) in enumerate(rows, 1):
        cursor = f"[#98c379]{_ENTER}[/]" if i == default else " "
        row = f"{cursor} {_KEY.format(i)}  {label}"
        if hint:
            row += " " * (width - len(_PLAIN.sub("", label)) + 3) + f"[#aaaaaa]{hint}[/]"
        lines.append(row)
        if note:
            lines.append(f"     [#666666]{note}[/]")
    return lines


# The verbs that are not answers. Same key, same words, every time they appear:
# a reader who learns "s" once on the cast review knows it on the editorial one.
_VERBS = {
    "back": ("b", "back"),
    "rest": ("s", "keep the rest"),
    "more": ("m", "more"),
    "mapping": ("m", "add a mapping"),
    "again": ("r", "ask again"),
    "accept": ("a", "accept all"),
    "keep": ("k", "keep the originals"),
}


def footer_line(*verbs: str, free: str = "", default: str = "") -> str:
    """The dim line of verbs under the answers.

    `free` names what typing something does, for the questions that take prose
    as well as a choice. `default` cursors a verb instead of a number, for the
    one question whose numbers are already spoken for by its list.
    """
    parts = []
    for verb in verbs:
        key, label = _VERBS[verb]
        lit = f"[#98c379]{_ENTER}[/] " if key == default else ""
        parts.append(f"{lit}[#aaaaaa]{key}[/] [#666666]{label}[/]")
    if free:
        parts.append(f"[#666666]{free}[/]")
    return "  " + " [#444444]\u00b7[/] ".join(parts)


def reject_line(count: int, *verbs: str) -> str:
    """What to say when the answer was not one of the above. Said one way."""
    keys = [f"1-{count}" if count > 1 else "1"]
    keys += [_VERBS[verb][0] for verb in verbs]
    return f"[#666666]Enter {', '.join(keys)}[/]"


_SHIMMER_DIM = (0x7A, 0x7A, 0x7A)
_SHIMMER_LIT = (0xFF, 0xFF, 0xFF)

#: How many characters either side of the sweep's centre catch some light.
_SHIMMER_SPREAD = 7.0


def shimmer_markup(text: str, phase: float) -> str:
    """`text` with a band of light centred on `phase`, as Rich markup.

    Each character is coloured by its distance from the centre, eased so the
    band has soft edges rather than a hard front. Markup characters would be
    read as tags, so a heading containing one is returned plain rather than
    mangled.
    """
    if "[" in text or "]" in text:
        return text

    pieces = []
    for index, character in enumerate(text):
        if character == " ":
            pieces.append(character)
            continue
        distance = abs(index - phase)
        weight = max(0.0, 1.0 - distance / _SHIMMER_SPREAD)
        weight = weight * weight * (3.0 - 2.0 * weight)  # smoothstep
        red, green, blue = (
            int(dim + (lit - dim) * weight) for dim, lit in zip(_SHIMMER_DIM, _SHIMMER_LIT)
        )
        pieces.append(f"[#{red:02x}{green:02x}{blue:02x}]{character}[/]")
    return "".join(pieces)


class ShimmerLine(Static):
    """A heading that sweeps while the question under it is unanswered."""

    DEFAULT_CSS = """
    ShimmerLine {
        height: 1;
        padding: 0;
        margin: 0;
    }
    """

    def __init__(self, text: str, suffix: str = "", **kwargs):
        # Built with its first frame rather than an empty string: Textual may
        # render a widget before on_mount has run, and a bare "" is not a
        # renderable it can draw.
        self._text = text
        self._suffix = suffix
        self._phase = -_SHIMMER_SPREAD
        super().__init__(Text.from_markup(self._frame_markup()), **kwargs)
        # _suffix is held back from the sweep: where a finding is, or how many
        # are left, is context rather than the question itself.
        self._running = False

    def on_mount(self) -> None:
        self._running = True
        self.update(Text.from_markup(self._frame_markup()))
        self.set_interval(0.06, self._advance)

    def _advance(self) -> None:
        if not self._running:
            return
        # Off the right-hand end, then round again after a beat, so the eye is
        # drawn back to the question rather than nagged continuously.
        limit = len(self._text) + _SHIMMER_SPREAD * 4
        self._phase += 0.9
        if self._phase > limit:
            self._phase = -_SHIMMER_SPREAD
        self.update(Text.from_markup(self._frame_markup()))

    def _frame_markup(self) -> str:
        """This frame as markup.

        Not named _render: Widget._render is Textual's own method, and
        overriding it handed the framework a string where it expected a
        renderable -- reported from deep in the compositor as "'str' object has
        no attribute 'render_strips'", which names neither this class nor that
        collision.
        """
        lit = shimmer_markup(self._text, self._phase)
        return f"{lit}   [#666666]{self._suffix}[/]" if self._suffix else lit

    def stop(self) -> None:
        """Settle on the plain heading: answered questions do not move."""
        self._running = False
        settled = f"[bold #ffffff]{self._text}[/]"
        if self._suffix:
            settled += f"   [#666666]{self._suffix}[/]"
        self.update(Text.from_markup(settled))


class BrailleLoader(Static):
    """Braille loading animation with elapsed time for LLM activities."""

    DEFAULT_CSS = """
    BrailleLoader {
        height: 1;
        padding: 0;
        margin: 0;
    }
    """

    def __init__(self, activity: str, start_time: float, **kwargs):
        super().__init__("", **kwargs)
        self._activity = activity
        self._start_time = start_time
        self._frame = 0
        self._running = False

    def on_mount(self) -> None:
        """Start the animation."""
        self._running = True
        self.set_interval(0.12, self._update_frame)

    def _update_frame(self) -> None:
        """Update animation frame and elapsed time."""
        if self._running:
            self._frame += 1
            elapsed = int(time.time() - self._start_time)
            mins = elapsed // 60
            secs = elapsed % 60
            time_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"

            frame_char = BRAILLE_LOADING_FRAMES[self._frame % len(BRAILLE_LOADING_FRAMES)]
            msg = f"[#ffffff]{frame_char}[/] [#aaaaaa]{self._activity}[/] [#ffffff]({time_str})[/]"
            self.update(Text.from_markup(msg))

    def stop(self) -> None:
        """Stop the animation."""
        self._running = False


class InputBar(Static):
    """Clean input bar matching the layout design."""

    DEFAULT_CSS = """
    InputBar {
        dock: bottom;
        height: 2;
        background: #000000;
        border-top: heavy #ffffff;
        padding: 0 1;
    }

    InputBar > Horizontal {
        height: 100%;
        align: left middle;
    }

    InputBar #prompt {
        width: auto;
        color: #ffffff;
    }

    InputBar #input {
        width: 1fr;
        border: none;
        background: #000000;
        color: #ffffff;
        padding: 0;
    }

    InputBar #input:focus {
        border: none;
        color: #ffffff;
    }

    InputBar #input.-disabled {
        color: #aaaaaa;
    }
    """

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Label(">  ", id="prompt")
            yield Input(placeholder="", id="input")

    def set_prompt(self, prompt: str) -> None:
        """Set the prompt text."""
        with contextlib.suppress(Exception):
            self.query_one("#prompt", Label).update(prompt)

    def set_placeholder(self, text: str) -> None:
        """Set input placeholder."""
        with contextlib.suppress(Exception):
            self.query_one("#input", Input).placeholder = text

    def disable(self) -> None:
        """Disable input."""
        try:
            inp = self.query_one("#input", Input)
            inp.disabled = True
        except Exception:
            pass

    def enable(self) -> None:
        """Enable input."""
        try:
            inp = self.query_one("#input", Input)
            inp.disabled = False
            inp.focus()
        except Exception:
            pass

    def start_loading_animation(self) -> None:
        """Start animated braille loading indicator in the prompt."""
        self._loading_frame = 0

        def tick() -> None:
            frame = BRAILLE_LOADING_FRAMES[self._loading_frame % len(BRAILLE_LOADING_FRAMES)]
            self.set_prompt(f"[#ffffff]{frame}[/] ")
            self._loading_frame += 1

        self._loading_interval = self.set_interval(0.12, tick)

    def stop_loading_animation(self, restore: str = ">  ") -> None:
        """Stop loading animation and restore prompt."""
        if hasattr(self, "_loading_interval") and self._loading_interval:
            self._loading_interval.stop()
            self._loading_interval = None
        self.set_prompt(restore)


class StatusBar(Static):
    """Simple status bar for processing mode."""

    DEFAULT_CSS = """
    StatusBar {
        dock: bottom;
        height: 1;
        background: #000000;
        border-top: solid #ffffff;
        padding: 0 2;
        color: #ffffff;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("Ready", id="message")

    def update(self, message: str) -> None:
        """Update status message."""
        with contextlib.suppress(Exception):
            self.query_one("#message", Label).update(message)


# =============================================================================
# Main Application
# =============================================================================


class _TxtDirectoryTree(DirectoryTree):
    """DirectoryTree that shows only directories and .txt files."""

    def filter_paths(self, paths):
        return [p for p in paths if p.is_dir() or p.suffix == ".txt"]


class FileBrowserScreen(Screen):
    """Full-screen file browser for selecting a book file."""

    DEFAULT_CSS = """
    FileBrowserScreen {
        background: #000000;
        padding: 0;
    }
    FileBrowserScreen Label {
        color: #aaaaaa;
        padding: 0 1;
    }
    FileBrowserScreen _TxtDirectoryTree {
        background: #000000;
        color: #ffffff;
        height: 1fr;
        border: solid #aaaaaa;
    }
    FileBrowserScreen _TxtDirectoryTree > .tree--cursor {
        background: #333333;
        color: #ffffff;
    }
    FileBrowserScreen _TxtDirectoryTree:focus > .tree--cursor {
        background: #555555;
        color: #ffffff;
    }
    """

    BINDINGS = [
        ("escape", "dismiss(None)", "Cancel"),
        ("enter", "select", "Select"),
    ]

    def __init__(self, start_path: Path, **kwargs):
        super().__init__(**kwargs)
        self._start_path = start_path

    def compose(self) -> ComposeResult:
        yield Label(
            "Browse — arrows to navigate, Enter to select, Esc to cancel  (.txt files only)"
        )
        yield _TxtDirectoryTree(str(self._start_path))

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        self.dismiss(Path(event.path))

    def action_select(self) -> None:
        tree = self.query_one(_TxtDirectoryTree)
        node = tree.cursor_node
        if node and node.data and node.data.path:
            path = Path(node.data.path)
            if path.is_file():
                self.dismiss(path)


class RegenderTUI(App):
    """
    Unified TUI for Regender.

    Handles both selection and processing in a single app instance,
    maintaining the UI throughout the entire flow.
    """

    CSS = """
    Screen {
        background: #000000;
        padding: 0;
    }
    """

    BINDINGS = [
        ("ctrl+c", "quit", "Cancel"),
    ]

    TRANSFORM_TYPES = [
        ("gender_swap", "Swap all genders"),
        ("all_male", "All characters → male"),
        ("all_female", "All characters → female"),
        ("nonbinary", "All characters → nonbinary"),
        ("parse_only", "Parse to JSON only"),
        ("character_analysis", "Analyze characters only"),
    ]

    # State
    book_title: reactive[str] = reactive("—")
    transform_type: reactive[str] = reactive("—")
    status_text: reactive[str] = reactive("Ready")

    #: State that outlives a run: how the interface was wired, what the reader
    #: prefers, and what the session has spent so far. Everything else belongs
    #: to one book and is declared in _reset_run_state.
    SESSION_STATE = frozenset(
        {
            "_process_callback",
            "_session_usage",
            "_friendly_mode",
            "_setup_provider",
        }
    )

    def __init__(self, process_callback: Callable | None = None, **kwargs):
        super().__init__(**kwargs)
        self._process_callback = process_callback
        # What this session has spent, gathered before each application is shut
        # down. Reading it afterwards returned nothing: shutdown clears the
        # container, so the completion report asked a closed service and
        # silently showed no cost at all.
        self._session_usage = {"tokens_in": 0, "tokens_out": 0, "calls": 0}
        self._friendly_mode: bool = False
        self._setup_provider: str = ""
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        """Everything that belongs to one book, cleared between books.

        A run must be self-contained. When this list was maintained separately
        from the restart path, the cast, the renames, the title and the review
        queue all survived into the next book -- so the reader reviewed one
        book's characters and transformed another's.
        """
        self._stage = "book"  # book, transform, options, name_map, processing, done
        self._selected_book: Path | None = None
        self._selected_transform: str | None = None
        self._result: dict | None = None
        self._ran_application = None

        # The cast, and every decision taken about it. This is the one that bit:
        # a cast reviewed for the previous book is not this book's cast.
        self._pending_characters = None
        self._name_map: dict[str, str] | None = None
        # "Keep the originals" is a decision, not the absence of one. No map
        # on its own asks the engine to choose names, so the answer has to be
        # carried separately or it is undone a moment later.
        self._keep_names = False
        self._name_suggestions: list[dict] = []
        self._name_review_idx: int = 0
        self._name_edit_mode: bool = False
        self._name_custom_mode: bool = False
        self._name_regen_mode: bool = False
        self._name_steer: str = ""

        # Everything decided about names before the run, as the run will apply
        # it, and what a person ruled on the way.
        self._name_plan: dict | None = None
        self._title_items: list = []
        self._title_idx: int = 0
        self._title_rulings: dict = {}
        self._title_chapter_mode: bool = False
        self._titles_settled: bool = False
        self._plan_fix_mode: bool = False

        # The editorial review queue, which is about this book's findings.
        self._review_items: list = []
        self._review_idx: int = 0

        # Cast entries that may be one person, which only a reader can settle.
        self._cast_candidates: list = []
        self._cast_idx: int = 0
        self._cast_merges: list = []
        # The sweeping heading of whichever question is currently live.
        self._heading = None

        # The book's own text, read once when a question needs a line from it.
        self._source_text: str | None = None

        # Titles are per book, by definition.
        self._custom_title: str = ""
        self._suggested_title: str = ""

        self._model_choices: list = []
        self._model_showing_all: bool = False
        self._model_default: int = 1
        self._export_format_list: list = []

        self._process_start: float | None = None
        self._analysis_start_time: float | None = None
        self._json_output_path: str | None = None
        self._output_path: Path | None = None
        self._stage_start: float | None = None
        self._current_stage: str | None = None
        self._last_progress_line_id: str | None = None
        self._book_stats: dict | None = None
        self._analysis_running: bool = False
        self._transform_loader = None
        self._stage_loader = None
        self._analysis_loader = None

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header")
        yield ContentArea(id="content")
        yield InputBar()

    def on_mount(self) -> None:
        """Initialize the app."""
        self._update_header()

        self.print("[#ffffff]◆[/] [#aaaaaa]Welcome to regender.xyz[/]")
        self.print("")

        # Show setup wizard for first-time users, book menu for returning users
        if self._check_llm_setup():
            self._show_friendly_mode_question()
        else:
            self._show_book_menu()
        self.query_one("#input", Input).focus()

    def _check_llm_setup(self) -> bool:
        """Check if LLM provider is configured. Returns True if setup wizard is needed."""
        from dotenv import load_dotenv

        load_dotenv()

        openai_key = os.environ.get("OPENAI_API_KEY", "")
        anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
        provider = os.environ.get("DEFAULT_PROVIDER", "")

        has_openai = bool(openai_key and not openai_key.startswith("your-"))
        has_anthropic = bool(anthropic_key and not anthropic_key.startswith("your-"))

        # A local model needs no key. Without this the wizard ran again on
        # every launch for anyone who had chosen one.
        if provider == "ollama":
            return False

        if not has_openai and not has_anthropic:
            return True  # Needs setup

        if not provider:
            # Has keys but no provider set — auto-fix silently
            auto = "anthropic" if has_anthropic else "openai"
            os.environ["DEFAULT_PROVIDER"] = auto
            from dotenv import set_key

            set_key(".env", "DEFAULT_PROVIDER", auto)

        return False  # All good

    def _show_friendly_mode_question(self) -> None:
        """Ask whether the user wants guided (friendly) or standard setup."""
        self._stage = "setup_mode"
        self._ask(
            "Guided setup",
            context=("First time here? We can walk you through it step by step.",),
            options=("Yes, guide me through it", "I know what I'm doing"),
        )

    def _handle_friendly_mode_input(self, value: str) -> None:
        """Route to friendly setup or standard wizard."""
        if value in ("1", ""):
            self._friendly_mode = True
            self.print("")
            self._show_friendly_setup()
        elif value == "2":
            self._friendly_mode = False
            self.print("")
            self._show_setup_wizard()
        else:
            self._reject(2)

    def _show_friendly_setup(self) -> None:
        """Guided Anthropic setup for first-time non-technical users."""
        self._stage = "setup_key"
        self._setup_provider = "anthropic"
        self.print("[#aaaaaa]Regender uses Claude AI to rewrite your book.[/]")
        self.print("[#aaaaaa]You'll need a free Anthropic account and an API key.[/]")
        self.print("")
        self.print("[#ffffff]Opening the Anthropic website in your browser...[/]")
        self.print("")
        webbrowser.open("https://console.anthropic.com/settings/keys")
        self.print("[#aaaaaa]1. Sign up for a free account (or log in)[/]")
        self.print("[#aaaaaa]2. Click[/] [bold #ffffff]Create Key[/]")
        self.print("[#aaaaaa]3. Copy the key — it starts with[/] [bold #ffffff]sk-ant-[/]")
        self.print("[#aaaaaa]4. Paste it here and press Enter[/]")
        self.print("")
        self.set_prompt(">  ")

    def _show_setup_wizard(self) -> None:
        """Interactive first-run setup wizard."""
        self._stage = "setup_provider"
        self._ask(
            "Choose a provider",
            context=("To transform books you'll need access to an AI model.",),
            options=(
                (
                    "Anthropic [bold #ffffff](Claude)[/]",
                    "nuanced, literary — excellent for complex prose",
                    "console.anthropic.com/settings/keys",
                ),
                (
                    "OpenAI [bold #ffffff](ChatGPT)[/]",
                    "fast and affordable — good for most books",
                    "platform.openai.com/api-keys",
                ),
                (
                    "Local model [bold #ffffff](Ollama)[/]",
                    "free, runs on your computer — no API key needed",
                    "ollama.com",
                ),
                ("Skip for now", "parse_only still works without a key"),
            ),
        )

    def _handle_setup_provider_input(self, value: str) -> None:
        """Handle provider selection in setup wizard."""
        if value in ("1", ""):
            self._setup_provider = "anthropic"
            self.print("[#ffffff]✓[/] Anthropic selected")
            self.print("")
            self._show_setup_key_prompt()
        elif value == "2":
            self._setup_provider = "openai"
            self.print("[#ffffff]✓[/] OpenAI selected")
            self.print("")
            self._show_setup_key_prompt()
        elif value == "3":
            self._setup_provider = "ollama"
            self.print("[#ffffff]✓[/] Local model selected")
            self.print("")
            self._show_setup_ollama_prompt()
        elif value == "4":
            self.print("[#aaaaaa]Skipping setup — you can add keys to .env any time.[/]")
            self.print("")
            self._show_book_menu()
        else:
            self._reject(4)

    def _show_setup_key_prompt(self) -> None:
        """Prompt user to paste their API key."""
        self._stage = "setup_key"
        if self._setup_provider == "anthropic":
            self.print(
                "  [#aaaaaa]Get your key at →[/] [bold #ffffff]https://console.anthropic.com/settings/keys[/]"
            )
            self.print('  [#aaaaaa]Sign in, click "Create Key", and paste it below.[/]')
            self.print("  [#aaaaaa]It starts with[/] [bold #ffffff]sk-ant-[/]")
        else:
            self.print(
                "  [#aaaaaa]Get your key at →[/] [bold #ffffff]https://platform.openai.com/api-keys[/]"
            )
            self.print('  [#aaaaaa]Sign in, click "Create new secret key", and paste it below.[/]')
            self.print("  [#aaaaaa]It starts with[/] [bold #ffffff]sk-[/]")
        self.print("")
        self.set_prompt(">  ")

    def _handle_setup_key_input(self, value: str) -> None:
        """Handle API key paste in setup wizard."""
        key = value.strip()

        if not key:
            self.print("[#aaaaaa]Skipping — you can add your key to .env any time.[/]")
            self.print("")
            self._show_book_menu()
            return

        # Validate format — warn but don't block
        if self._setup_provider == "anthropic" and not key.startswith("sk-ant-"):
            self.print(
                "[bold #ffffff]⚠ That doesn't look like an Anthropic key (expected sk-ant-...)[/]"
            )
            self.print("[#aaaaaa]Press Enter to skip, or paste your key again[/]")
            return
        if self._setup_provider == "openai" and not key.startswith("sk-"):
            self.print("[bold #ffffff]⚠ That doesn't look like an OpenAI key (expected sk-...)[/]")
            self.print("[#aaaaaa]Press Enter to skip, or paste your key again[/]")
            return

        self._save_api_key(self._setup_provider, key)
        self.print("[#ffffff]✓[/] Key saved to [bold #ffffff].env[/]")
        self.print("")
        self.print("[#aaaaaa]You're all set — let's pick a book.[/]")
        self.print("")
        self._show_book_menu()

    def _show_setup_ollama_prompt(self) -> None:
        """Prompt for Ollama model name."""
        self._stage = "setup_model"
        self.print("  [#aaaaaa]You'll need Ollama installed on your computer.[/]")
        self.print("  [#aaaaaa]Download it free at →[/] [bold #ffffff]https://ollama.com[/]")
        self.print("")
        self.print("  [#aaaaaa]Once installed, pull a model in your terminal:[/]")
        self.print("    [bold #ffffff]ollama pull llama3[/]")
        self.print("")
        self.print("  [#aaaaaa]Popular models: llama3, mistral, phi3, mixtral[/]")
        self.print("  Press [bold #ffffff]Enter[/] to use llama3, or type a model name")
        self.print("")
        self.set_prompt(">  ")

    def _handle_setup_model_input(self, value: str) -> None:
        """Handle Ollama model name input, then test connection."""
        model = value.strip() or "llama3"
        self.print(f"[#ffffff]✓[/] Using model [bold #ffffff]{model}[/]")
        self.print("")
        self._test_ollama_connection(model)

    @work(exclusive=True)
    async def _test_ollama_connection(self, model: str) -> None:
        """Test connection to local Ollama, then proceed."""
        self.print("[#aaaaaa]Testing connection to Ollama...[/]")
        try:
            from openai import AsyncOpenAI

            base_url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
            client = AsyncOpenAI(api_key="ollama", base_url=base_url)
            # Minimal test call
            await asyncio.wait_for(
                client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "hi"}],
                    max_tokens=1,
                ),
                timeout=10.0,
            )
            self._save_ollama_config(model)
            self.print(
                "[#ffffff]✓[/] Connected — using [bold #ffffff]{model}[/]".replace("{model}", model)
            )
            self.print("")
            self.print("[#aaaaaa]You're all set — let's pick a book.[/]")
            self.print("")
        except Exception:
            self.print("[bold #ffffff]⚠ Can't connect to Ollama at localhost:11434[/]")
            self.print("[#aaaaaa]  Make sure Ollama is running:[/]")
            self.print(
                "    [bold #ffffff]open the Ollama app[/] [#aaaaaa]or run[/] [bold #ffffff]ollama serve[/]"
            )
            self.print("")
            self.print("[#aaaaaa]Saving config anyway — restart the app once Ollama is running.[/]")
            self._save_ollama_config(model)
            self.print("")
        self._show_book_menu()

    def _save_ollama_config(self, model: str) -> None:
        """Write Ollama config to .env and apply to current process."""
        from dotenv import set_key

        set_key(".env", "DEFAULT_PROVIDER", "ollama")
        set_key(".env", "OLLAMA_MODEL", model)
        os.environ["DEFAULT_PROVIDER"] = "ollama"
        os.environ["OLLAMA_MODEL"] = model

    def _save_api_key(self, provider: str, key: str) -> None:
        """Write API key to .env and apply to current process immediately."""
        from dotenv import set_key

        env_var = "ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY"
        set_key(".env", env_var, key)
        set_key(".env", "DEFAULT_PROVIDER", provider)
        os.environ[env_var] = key
        os.environ["DEFAULT_PROVIDER"] = provider

    # -------------------------------------------------------------------------
    # Header Updates
    # -------------------------------------------------------------------------

    def watch_book_title(self, value: str) -> None:
        self._update_header()

    def watch_transform_type(self, value: str) -> None:
        self._update_header()

    def watch_status_text(self, value: str) -> None:
        self._update_header()

    def _update_header(self) -> None:
        """Update all header columns."""
        try:
            header = self.query_one(HeaderBar)
            header.update_status(self.book_title, self.transform_type, self.status_text)
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # Logging
    # -------------------------------------------------------------------------

    def print(self, message: str) -> None:
        """Add a log line to the content area."""
        with contextlib.suppress(Exception):
            self.query_one("#content", ContentArea).add_line(message)

    def set_prompt(self, prompt: str) -> None:
        """Set the input prompt."""
        with contextlib.suppress(Exception):
            self.query_one(InputBar).set_prompt(prompt)

    # -------------------------------------------------------------------------
    # Selection Flow
    # -------------------------------------------------------------------------

    def _show_book_menu(self) -> None:
        """Show book selection with colorful styling."""
        self._stage = "book"
        self._ask(
            "Select a book",
            context=("Add plain-text (.txt) books to books/texts/ in this folder.",),
            options=(
                "Browse files in [bold]books/texts/[/]...",
                "Type or drag a file path...",
                ("Pride and Prejudice", "sample"),
            ),
        )

    def _show_transform_menu(self) -> None:
        """Show transform selection with colorful styling."""
        self._stage = "transform"
        self._ask(
            "Select a transformation",
            options=tuple((f"{name:<18}", desc) for name, desc in self.TRANSFORM_TYPES),
            verbs=("back",),
        )

    def _show_options_menu(self) -> None:
        """Show options with colorful styling."""
        # Calculate and show output path
        self._calculate_output_path()
        self.print("")
        self.print("[#aaaaaa]Output will be saved to:[/]")
        self.print(f"  [#ffffff]{self._output_path}[/]")
        self.print("")
        self._show_retitle_prompt()

    # Gendered words likely to appear in book titles, by transform type
    _TITLE_WORD_SWAPS: dict[str, dict[str, str]] = {
        "all_male": {
            "women": "men",
            "woman": "man",
            "girl": "boy",
            "girls": "boys",
            "lady": "lord",
            "ladies": "lords",
            "queen": "king",
            "queens": "kings",
            "mother": "father",
            "mothers": "fathers",
            "sister": "brother",
            "sisters": "brothers",
            "daughter": "son",
            "daughters": "sons",
            "wife": "husband",
            "wives": "husbands",
            "widow": "widower",
            "widows": "widowers",
            "nun": "monk",
            "nuns": "monks",
            "princess": "prince",
            "duchess": "duke",
            "empress": "emperor",
        },
        "all_female": {
            "men": "women",
            "man": "woman",
            "boy": "girl",
            "boys": "girls",
            "lord": "lady",
            "lords": "ladies",
            "king": "queen",
            "kings": "queens",
            "father": "mother",
            "fathers": "mothers",
            "brother": "sister",
            "brothers": "sisters",
            "son": "daughter",
            "sons": "daughters",
            "husband": "wife",
            "husbands": "wives",
            "widower": "widow",
            "widowers": "widows",
            "monk": "nun",
            "monks": "nuns",
            "prince": "princess",
            "duke": "duchess",
            "emperor": "empress",
        },
        "gender_swap": {
            "women": "men",
            "men": "women",
            "woman": "man",
            "man": "woman",
            "girl": "boy",
            "boy": "girl",
            "girls": "boys",
            "boys": "girls",
            "lady": "lord",
            "lord": "lady",
            "queen": "king",
            "king": "queen",
            "sister": "brother",
            "brother": "sister",
            "daughter": "son",
            "son": "daughter",
            "wife": "husband",
            "husband": "wife",
            "princess": "prince",
            "prince": "princess",
        },
        "nonbinary": {
            "women": "people",
            "woman": "person",
            "men": "people",
            "man": "person",
            "girl": "youth",
            "girls": "youth",
            "boy": "youth",
            "boys": "youth",
            "sister": "sibling",
            "brother": "sibling",
            "queen": "monarch",
            "king": "monarch",
            "lady": "noble",
            "lord": "noble",
        },
    }

    def _suggest_title(self, title: str, transform_type: str) -> str:
        """Return a gendered-word-swapped version of title, or the original if nothing changes."""
        swaps = self._TITLE_WORD_SWAPS.get(transform_type, {})
        result = title
        for old, new in swaps.items():
            pattern = re.compile(r"\b" + re.escape(old) + r"\b", re.IGNORECASE)

            def _replace(m, _new=new):
                w = m.group(0)
                if w.isupper():
                    return _new.upper()
                if w[0].isupper():
                    return _new.capitalize()
                return _new

            result = pattern.sub(_replace, result)
        return result

    def _show_retitle_prompt(self) -> None:
        """Ask if user wants a custom title for the output."""
        self._stage = "retitle"
        current = self._custom_title or self.book_title
        suggested = self._suggest_title(current, self._selected_transform or "")
        self._suggested_title = suggested if suggested != current else ""

        options = [(f"Keep [bold #ffffff]{current}[/]",)]
        if self._suggested_title:
            options.append(
                (f"Use [bold #ffffff]{self._suggested_title}[/]", "suggested for this transform")
            )
        self._ask(
            "Title for the output book",
            options=tuple(options),
            free="or type a title of your own",
        )

    def _handle_retitle_input(self, value: str) -> None:
        """Handle retitle prompt input."""
        suggested = getattr(self, "_suggested_title", "")
        if value.strip().lower() in ("2", "s") and suggested:
            self._custom_title = suggested
            self.print(f"[#ffffff]✓[/] Title set to: [bold #ffffff]{self._custom_title}[/]")
        elif value.strip() and value.strip() != "1":
            self._custom_title = value.strip()
            self.print(f"[#ffffff]✓[/] Title set to: [bold #ffffff]{self._custom_title}[/]")
        else:
            self.print(
                f"[#ffffff]✓[/] Keeping: [bold #ffffff]{self._custom_title or self.book_title}[/]"
            )
        self.print("")
        self._show_character_analysis_prompt()

    def _get_book_title(self, path: Path) -> str:
        """Extract book title from path."""
        name = path.stem
        if name.startswith("pg") and "-" in name:
            name = name.split("-", 1)[1]
        return name.replace("_", " ").replace("-", " ").title()

    def _calculate_output_path(self) -> None:
        """Calculate and store the output path based on current selections."""
        if not self._selected_book or not self._selected_transform:
            return

        from src.utils.paths import keep_source, run_directory

        input_file = self._selected_book

        if self._selected_transform == "parse_only":
            # Parsing is not a run: it produces the canonical JSON runs read.
            if "texts" in str(input_file.parent):
                output_dir = Path(str(input_file.parent).replace("texts", "json"))
            else:
                output_dir = input_file.parent
            output_dir.mkdir(parents=True, exist_ok=True)
            self._output_path = output_dir / f"{input_file.stem}.json"
            return

        # One folder per run, with the source copied in beside its output. The
        # TUI used to share a folder per book while the CLI used its own
        # scheme, so two runs overwrote each other's name map and neither
        # folder described the book sitting in it.
        output_dir = run_directory(input_file, self._selected_transform)
        keep_source(input_file, output_dir)
        if self._selected_transform == "character_analysis":
            self._output_path = output_dir / "characters.json"
        else:
            self._output_path = output_dir / f"{self._selected_transform}.json"

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle input."""
        value = event.value.strip()
        event.input.value = ""

        if self._stage == "setup_mode":
            self._handle_friendly_mode_input(value)
        elif self._stage == "setup_provider":
            self._handle_setup_provider_input(value)
        elif self._stage == "setup_key":
            self._handle_setup_key_input(value)
        elif self._stage == "setup_model":
            self._handle_setup_model_input(value)
        elif self._stage == "book":
            self._handle_book_input(value)
        elif self._stage == "analyze_prompt":
            self._handle_analyze_prompt_input(value)
        elif self._stage == "transform":
            self._handle_transform_input(value)
        elif self._stage == "editorial_notice":
            self._handle_editorial_notice_input(value)
        elif self._stage == "model":
            self._handle_model_input(value)
        elif self._stage == "retitle":
            self._handle_retitle_input(value)
        elif self._stage == "cast_review":
            self._handle_cast_review_input(value)
        elif self._stage == "name_review":
            self._handle_name_review_input(value)
        elif self._stage == "title_review":
            self._handle_title_review_input(value)
        elif self._stage == "plan_problems":
            self._handle_plan_problems_input(value)
        elif self._stage == "qc_review":
            self._handle_review_input(value)
        elif self._stage == "export":
            self._handle_export_input(value)
        elif self._stage == "done":
            self._handle_done_input(value)

    def _handle_book_input(self, value: str) -> None:
        """Handle book selection."""
        sample = Path("books/texts/pride-prejudice-sample.txt")

        if value in ("1", ""):
            start = Path("books/texts") if Path("books/texts").exists() else Path.home()
            self.push_screen(FileBrowserScreen(start), self._on_file_browser_result)
        elif value == "2":
            self.print("[#aaaaaa]  Drag a .txt file into this window, or paste the full path[/]")
            self.set_prompt("path>  ")
        elif value == "3":
            if sample.exists():
                self._select_book(sample)
            else:
                self.print(
                    "[#ffffff]Sample not found — add pride-prejudice-sample.txt to books/texts/[/]"
                )
        elif value.lower() == "regender me":
            self._easter_egg()
        elif value.lower() in ("q", "quit"):
            self.exit()
        else:
            # A dropped file arrives written the way a shell would need it --
            # escaped spaces, or wrapped in quotes -- so a path with a space in
            # it never opened, and the prompt invites you to drop one.
            from src.utils.paths import normalize_dropped_path

            path = Path(normalize_dropped_path(value)).expanduser()
            if path.exists() and path.is_file():
                self._select_book(path)
            elif path.exists():
                self.print("[#ffffff]That's a directory[/]")
            else:
                self.print(f"[#ffffff]File not found:[/] [#aaaaaa]{path}[/]")

    def _easter_egg(self) -> None:
        """Regender the regendering tool."""
        lines = [
            "",
            gradient_text("regendering the regendering tool...", GREEN_GRADIENT),
            "",
            "  [#aaaaaa]Original:[/]  [#ffffff]She transforms gender representation in literature using AI.[/]",
            "  [#aaaaaa]Regendered:[/] [#ffffff]He transforms gender representation in literature using AI.[/]",
            "  [#aaaaaa]Regendered:[/] [#ffffff]They transform gender representation in literature using AI.[/]",
            "  [#aaaaaa]Regendered:[/] [#ffffff]It transforms gender representation in literature using AI.[/]",
            "",
            "  [#aaaaaa]✓ regendered in 0.000s · quality score 100%[/]",
            "",
        ]
        for line in lines:
            self.print(line)

    def _on_file_browser_result(self, path: Path | None) -> None:
        """Called when the file browser screen is dismissed."""
        if path is None:
            return  # user pressed Esc
        if path.is_file():
            self._select_book(path)
        else:
            self.print("[#ffffff]No file selected[/]")

    def _select_book(self, path: Path) -> None:
        """Select a book and show analysis."""
        self._selected_book = path
        self.book_title = self._get_book_title(path)
        self.print(f"[#ffffff]✓[/] {self.book_title}")

        # Analyze the book and update header
        stats = analyze_book_file(path)
        if stats:
            self._book_stats = stats
            # Update header metadata row
            with contextlib.suppress(Exception):
                self.query_one(HeaderBar).update_meta(stats)

        self.print("")
        self._show_model_menu()

    def _estimate_cost_str(self, token_fraction: float = 1.0) -> str:
        """Return a formatted cost estimate string for a fraction of the book's tokens."""
        if not self._book_stats:
            return ""
        return _estimate_book_cost(
            os.environ.get("DEFAULT_MODEL", ""),
            self._book_stats.get("tokens", 0),
            token_fraction,
        )

    def _show_character_analysis_prompt(self) -> None:
        """Ask whether to read the cast.

        It used to run first and say so. It now comes after the transform and
        the title, and what it decides is whether anyone can be renamed -- the
        name review has nothing to offer without it -- so it says that instead.
        """
        self._stage = "analyze_prompt"
        cost = self._estimate_cost_str(0.2)
        cost_hint = f", costs {cost}" if cost else ""
        self._ask(
            "Analyze characters?",
            options=(
                ("Yes", f"find the cast, so you can rename them{cost_hint}"),
                ("No", "transform without renaming anyone"),
            ),
        )

    def _handle_analyze_prompt_input(self, value: str) -> None:
        """Handle character analysis prompt."""
        # The stage stays on this prompt for the whole run, so a second Enter
        # would start another analysis: the worker is exclusive, so the first
        # run is cancelled mid-flight — already paid for, result thrown away —
        # and its loader is orphaned and keeps ticking.
        if self._analysis_running:
            return
        answer = value.strip().lower()
        if answer not in ("", "1", "y", "yes", "2", "n", "no"):
            self._reject(2)
            return
        if answer in ("", "1", "y", "yes"):
            self._analysis_running = True
            self._analysis_start_time = time.time()
            self.status_text = "Analyzing..."

            # Add braille loader with elapsed time
            self._analysis_loader = BrailleLoader("Analyzing characters", self._analysis_start_time)
            with contextlib.suppress(Exception):
                self.query_one("#content", ContentArea).add_widget(self._analysis_loader)

            self._run_character_analysis()
        else:
            self.print("[#ffffff]✓[/] Skipped")
            self.print("")
            self._start_cast_review()

    @work(exclusive=True)
    async def _run_character_analysis(self) -> None:
        """Run character analysis as async worker on Textual's event loop."""
        import logging
        import sys
        import traceback

        from dotenv import load_dotenv

        # Set up file-based debug logging (TUI owns the terminal)
        debug_log = logging.getLogger("tui_debug")
        debug_log.setLevel(logging.DEBUG)
        debug_log.handlers.clear()

        Path("logs").mkdir(exist_ok=True)
        _fh = logging.FileHandler("logs/tui_debug.log", mode="a")
        _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        debug_log.addHandler(_fh)

        # Undo global logging.disable(CRITICAL) set by _launch_tui()
        logging.disable(logging.NOTSET)

        debug_log.info("=" * 60)
        debug_log.info("CHARACTER ANALYSIS START")
        debug_log.info(f"Python {sys.version}")
        debug_log.info(f"Platform: {sys.platform}")
        debug_log.info(f"Book: {self._selected_book}")

        # Load environment
        load_dotenv()
        debug_log.info("dotenv loaded")

        # Patch tqdm: its multiprocessing lock triggers fds_to_keep
        # on macOS Python 3.9 inside Textual. Replace with threading lock.
        import threading

        import tqdm.std

        tqdm.std.TqdmDefaultWriteLock.create_mp_lock = classmethod(
            lambda cls: setattr(cls, "mp_lock", threading.RLock())
        )
        debug_log.info("tqdm mp_lock patched to threading.RLock")

        # Suppress noisy library logs but keep our debug logger
        logging.getLogger("anthropic").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

        try:
            debug_log.info("Creating Application...")
            from src.app import Application

            app = Application("src/config.json")
            debug_log.info("Application created OK")

            # --- Inline the steps so we get full tracebacks ---
            debug_log.info("Step 1: Getting parser service...")
            parser = app.get_service("parser")
            debug_log.info(f"  parser = {type(parser).__name__}")

            debug_log.info("Step 2: Parsing book...")
            book = await parser.process(str(self._selected_book))
            debug_log.info(f"  book parsed: {book.title}, {len(book.chapters)} chapters")

            debug_log.info("Step 3: Getting character service...")
            character_service = app.get_service("character")
            debug_log.info(f"  character_service = {type(character_service).__name__}")

            debug_log.info("Step 4: Analyzing characters (LLM call)...")
            characters = await character_service.process(book)
            debug_log.info(f"  found {len(characters.characters)} characters")
            self._pending_characters = characters

            stats = characters.get_statistics()
            result = {
                "success": True,
                "book_title": book.title,
                "total_characters": stats["total"],
                "by_gender": stats["by_gender"],
                "by_importance": stats["by_importance"],
                "main_characters": stats["main_characters"],
            }
            debug_log.info(f"Analysis complete: {result}")

            self._capture_usage(app)
            app.shutdown()
            debug_log.info("App shutdown OK")

            if result.get("success"):
                by_gender = result.get("by_gender", {})
                char_count = result.get("total_characters", 0)
                main_chars = result.get("main_characters", [])

                def show_results():
                    # Stop braille loader
                    self._analysis_running = False
                    if hasattr(self, "_analysis_loader"):
                        try:
                            self._analysis_loader.stop()
                            self._analysis_loader.remove()
                        except Exception:
                            pass
                    self.status_text = "Ready"

                    # Calculate elapsed time
                    elapsed = (
                        time.time() - self._analysis_start_time
                        if hasattr(self, "_analysis_start_time")
                        else 0
                    )

                    # Update header with character count
                    with contextlib.suppress(Exception):
                        self.query_one(HeaderBar).update_meta(self._book_stats, char_count)

                    self.print(
                        f"[#ffffff]✓[/] Found [bold #ffffff]{char_count}[/] characters [#aaaaaa]({elapsed:.1f}s)[/]"
                    )

                    # Show gender breakdown
                    gender_parts = []
                    for gender, count in by_gender.items():
                        gender_parts.append(f"{count} {gender}")
                    if gender_parts:
                        self.print(f"  [#aaaaaa]Genders:[/] {', '.join(gender_parts)}")

                    # Show top characters
                    if main_chars:
                        self.print("")
                        self.print("  [#aaaaaa]Main characters:[/]")
                        for name in main_chars[:5]:
                            self.print(f"    [#ffffff]•[/] {name}")
                        if len(main_chars) > 5:
                            self.print(f"    [#aaaaaa]... and {len(main_chars) - 5} more[/]")

                    self.print("")
                    self._start_cast_review()

                show_results()
            else:
                error_msg = result.get("error", "Unknown error")
                debug_log.error(f"Analysis returned failure: {error_msg}")
                # Stop braille loader
                self._analysis_running = False
                if hasattr(self, "_analysis_loader"):
                    try:
                        self._analysis_loader.stop()
                        self._analysis_loader.remove()
                    except Exception:
                        pass
                self.status_text = "Ready"

                self.print(f"\n[#ffffff]Analysis failed:[/] {error_msg}")
                self.print("[#aaaaaa]  See logs/tui_debug.log for details[/]")
                self._show_api_key_help(error_msg)
                self.print("")
                self._start_cast_review()

        except Exception as e:
            error_msg = str(e)
            tb = traceback.format_exc()
            debug_log.error(f"Analysis EXCEPTION: {error_msg}")
            debug_log.error(f"Full traceback:\n{tb}")
            # Stop braille loader (exception case)
            self._analysis_running = False
            if hasattr(self, "_analysis_loader"):
                try:
                    self._analysis_loader.stop()
                    self._analysis_loader.remove()
                except Exception:
                    pass
            self.status_text = "Ready"

            self.print(f"\n[#ffffff]Error:[/] {error_msg}")
            self.print("[#aaaaaa]  See logs/tui_debug.log for full traceback[/]")
            self._show_api_key_help(error_msg)
            self.print("")
            self._start_cast_review()

    def _show_api_key_help(self, error_msg: str) -> None:
        """Show helpful message if error is about missing API keys."""
        if (
            "llm_provider" in error_msg.lower()
            or "not registered" in error_msg.lower()
            or "api" in error_msg.lower()
        ):
            self.print("")
            self.print(
                "[#aaaaaa]Add your API keys to[/] [bold #ffffff].env[/] [#aaaaaa]in the project folder:[/]"
            )
            self.print("[#aaaaaa]  OPENAI_API_KEY=sk-...[/]")
            self.print("[#aaaaaa]  DEFAULT_PROVIDER=openai[/]")
            self.print("[#aaaaaa]Then restart the app.[/]")

    def _handle_transform_input(self, value: str) -> None:
        """Handle transform selection."""
        if value.lower() in ("back", "b"):
            self._show_model_menu()
            return

        try:
            idx = int(value or 1) - 1
            if 0 <= idx < len(self.TRANSFORM_TYPES):
                self._selected_transform = self.TRANSFORM_TYPES[idx][0]
                self.transform_type = self._selected_transform
                self.print(f"[#ffffff]✓[/] {self._selected_transform}")
                self._after_transform_chosen()
                return
        except ValueError:
            for name, _ in self.TRANSFORM_TYPES:
                if value.lower() == name.lower():
                    self._selected_transform = name
                    self.transform_type = name
                    self.print(f"[#ffffff]✓[/] {name}")
                    self._after_transform_chosen()
                    return

        self._reject(len(self.TRANSFORM_TYPES), "back")

    def _after_transform_chosen(self) -> None:
        """Nonbinary asks the reader for rulings. Say so before they commit."""
        if self._selected_transform != "nonbinary":
            self._show_options_menu()
            return
        self._show_editorial_notice()

    def _read_input_text(self) -> str:
        """Raw text of the chosen book, for the pre-flight count."""
        import json as _json

        path = self._selected_book
        if not path or not path.exists():
            return ""
        try:
            raw = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""
        if path.suffix.lower() != ".json":
            return raw
        try:
            book = _json.loads(raw)
        except ValueError:
            return raw
        return "\n".join(
            " ".join(p.get("sentences", []))
            for c in book.get("chapters", [])
            for p in c.get("paragraphs", [])
        )

    def _show_editorial_notice(self) -> None:
        """What nonbinary cannot decide by rule, counted up front."""
        from src.services.decision_service import DecisionService

        counts = DecisionService("nonbinary").estimate(self._read_input_text())
        total = sum(counts.values())

        self.print("")
        self.print("[bold #ffffff]Nonbinary needs your judgement in places[/]")
        self.print("")
        self.print("[#aaaaaa]Most of this transform is mechanical. A few words are not:[/]")
        self.print(
            "[#aaaaaa]English has no neutral form of[/] [#ffffff]sir[/][#aaaaaa],[/] "
            "[#ffffff]madam[/][#aaaaaa] or[/] [#ffffff]ma'am[/][#aaaaaa], and[/] "
            "[#ffffff]master[/][#aaaaaa] means four different things.[/]"
        )
        self.print("")
        if total:
            self.print(
                f"[#aaaaaa]In this book, up to[/] [bold #ffffff]{total}[/] "
                "[#aaaaaa]places may need a ruling:[/]"
            )
            self.print("")
            for word, n in counts.items():
                self.print(f"     [bold #ffffff]{n:>4}[/]  [#ffffff]{word}[/]")
            self.print("")
            self.print(
                "[#aaaaaa]An upper bound — rules and the model settle many of them in passing.[/]"
            )
        else:
            self.print("[#aaaaaa]No such words found in this book. Nothing to rule on.[/]")
        self.print("")
        self.print("[#aaaaaa]When the transform finishes you get a decision sheet listing[/]")
        self.print("[#aaaaaa]whatever is genuinely left, each one with its options. Fill in[/]")
        self.print("[#aaaaaa]a ruling per line and re-run to apply them.[/]")
        self.print("")
        self._stage = "editorial_notice"
        self._ask(
            "Continue with nonbinary?",
            options=(
                "Yes, transform the book",
                "No, pick another transform",
            ),
        )

    def _handle_editorial_notice_input(self, value: str) -> None:
        answer = value.strip().lower()
        if answer in ("2", "back", "b", "n", "no"):
            self._show_transform_menu()
            return
        if answer in ("", "1", "y", "yes"):
            self._show_options_menu()
            return
        self._reject(2)

    def _show_model_menu(self) -> None:
        """Kick off async model detection then render the selection menu."""
        from dotenv import load_dotenv

        load_dotenv()
        provider = os.environ.get("DEFAULT_PROVIDER", "")
        openai_key = os.environ.get("OPENAI_API_KEY", "")
        anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
        has_openai = bool(openai_key and not openai_key.startswith("your-"))
        has_anthropic = bool(anthropic_key and not anthropic_key.startswith("your-"))
        has_ollama = provider == "ollama"

        if not has_openai and not has_anthropic and not has_ollama:
            self.print("[#aaaaaa]No API keys configured — skipping model selection[/]")
            self._model_choices = []
            self._show_transform_menu()
            return

        self.print("[#aaaaaa]Detecting available models...[/]")
        self._fetch_and_show_models(has_openai, has_anthropic, has_ollama)

    @work(exclusive=True)
    async def _fetch_and_show_models(
        self, has_openai: bool, has_anthropic: bool, has_ollama: bool = False
    ) -> None:
        """Fetch live model lists from APIs, fall back to hardcoded list on error."""
        choices: list[tuple[str, str, str]] = []

        if has_ollama:
            try:
                import httpx

                # The same variable the provider reads, which ends in /v1 for
                # its OpenAI-style endpoint. The model list lives beside that,
                # not under it, so the documented value always missed and the
                # menu showed four models that may not be installed.
                base_url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
                base_url = base_url.rstrip("/").removesuffix("/v1")
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.get(f"{base_url}/api/tags")
                    models = resp.json().get("models", [])
                for m in models:
                    name = m.get("name", "")
                    if name:
                        choices.append((name, name, "local"))
            except Exception:
                # Fallback to common Ollama models
                for m in ["llama3", "mistral", "phi3", "mixtral"]:
                    choices.append((m, m, "local"))
            self._model_choices = choices
            self._render_model_menu()
            return

        if has_anthropic:
            try:
                from anthropic import AsyncAnthropic

                client = AsyncAnthropic()
                page = await client.models.list(limit=50)
                for m in page.data:
                    if m.id.startswith("claude-"):
                        display = _versioned_display_name(m.id, getattr(m, "display_name", m.id))
                        choices.append((m.id, display, _price_label(m.id)))
            except Exception:
                choices.extend(_FALLBACK_MODELS.get("anthropic", []))

        if has_openai:
            try:
                from openai import AsyncOpenAI

                client = AsyncOpenAI()
                models_page = await client.models.list()
                openai_models: list[tuple[str, str, str]] = [
                    (mid, _openai_display_name(mid), _price_label(mid))
                    for mid in _openai_models_to_offer(list(models_page.data))
                ]
                choices.extend(
                    openai_models if openai_models else _FALLBACK_MODELS.get("openai", [])
                )
            except Exception:
                choices.extend(_FALLBACK_MODELS.get("openai", []))

        self._model_choices = choices
        self._render_model_menu()

    def _render_model_menu(self) -> None:
        """Display model selection menu after model list has been fetched."""
        if not self._model_choices:
            self._show_transform_menu()
            return

        if len(self._model_choices) == 1:
            model_id, display_name, pricing = self._model_choices[0]
            self._choose_model(model_id, pricing)
            self.print(f"[#ffffff]✓[/] Using [bold #ffffff]{display_name}[/]")
            self._recalculate_cost(model_id)
            self.print("")
            self._show_transform_menu()
            return

        self._stage = "model"
        self._model_showing_all = False
        self._render_model_list(show_all=False)

    def _render_model_list(self, show_all: bool = False) -> None:
        """Print the numbered model list."""
        choices = self._model_choices
        current = _get_resolved_model()
        visible = choices if show_all else choices[:5]
        tokens = self._book_stats.get("tokens", 0) if self._book_stats else 0

        # The return glyph sits on the model already configured, wherever it
        # falls in the list -- it used to carry a "default" tag of its own
        # while Enter, confusingly, did nothing at all.
        options = []
        self._model_default = 1
        recommended_at = 0
        for i, (model_id, display_name, pricing) in enumerate(visible, 1):
            if model_id == current or current.startswith(model_id):
                self._model_default = i
            rec = " [bold #ffffff]★ recommended[/]" if _is_recommended_model(model_id) else ""
            if rec and not recommended_at:
                recommended_at = i
            # What this book costs beats a rate card the reader has to do
            # arithmetic on. Falls back to the rate when no book is loaded yet.
            cost = _estimate_book_cost(model_id, tokens) or pricing
            time_est = _estimate_transform_time(model_id, tokens)
            time_tag = f"  [#666666]{time_est}[/]" if time_est else ""
            options.append((f"{display_name:<26}", f"{cost:<10}{time_tag}{rec}"))
        # Enter takes the star. Pointing it at whichever model was already
        # configured meant that on a fresh install it pointed at row one,
        # recommending nothing while a row below it said "recommended".
        self._model_default = recommended_at or self._model_default
        verbs = ("more",) if not show_all and len(choices) > 5 else ()
        self._ask(
            "Select a model", options=tuple(options), default=self._model_default, verbs=verbs
        )
        self._warn_about_unpriced_models()

    def _capture_usage(self, app) -> None:
        """Add one application's token usage to the session total.

        Called before shutdown, and for every application the run creates --
        character analysis builds its own, and its tokens are as real as the
        transform's.
        """
        for service in ("transform", "character"):
            with contextlib.suppress(Exception):
                provider = app.get_service(service).provider
                if provider is None or getattr(provider, "_counted", False):
                    continue
                # One provider instance is shared by both services; counting it
                # once per service would double the bill.
                provider._counted = True
                self._session_usage["tokens_in"] += getattr(provider, "tokens_in", 0) or 0
                self._session_usage["tokens_out"] += getattr(provider, "tokens_out", 0) or 0
                self._session_usage["calls"] += getattr(provider, "calls", 0) or 0

    def _actual_cost(self):
        """What the run really spent, from the tokens the API reported.

        The header could only ever show an estimate made before the run from a
        token guess. The provider now counts what each call actually used, so
        this is the real number -- and it stays None rather than guessing when
        the model has no price or nothing was recorded.
        """
        usage = self._session_usage
        tokens_in = usage.get("tokens_in", 0)
        tokens_out = usage.get("tokens_out", 0)
        if not (tokens_in or tokens_out):
            return None
        # An unpriced model still used tokens. Reporting nothing there hides
        # real usage behind a missing price, so spend stays None and the
        # counts are reported on their own.
        costs = _lookup_model_cost(_get_resolved_model())
        spend = (
            tokens_in / 1_000_000 * costs[0] + tokens_out / 1_000_000 * costs[1] if costs else None
        )
        return {
            "spend": spend,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "calls": usage.get("calls", 0),
        }

    def _show_run_report(self, result: dict, elapsed: float) -> None:
        """A short account of what the run did, not just that it finished.

        "Complete" and a path is the least a finished run can say. What a
        reader needs before opening the book is what it cost, whether every
        chapter made it, what QC found, and how much is waiting on them.
        """

        def row(label, value, colour="#ffffff"):
            self.print(f"  [#aaaaaa]{label:<13}[/] [{colour}]{value}[/]")

        self.print("")
        row("Time", f"{elapsed:.1f}s")

        cost = self._actual_cost()
        if cost:
            used = (
                f"[#666666]{cost['tokens_in']:,} in / {cost['tokens_out']:,} out, "
                f"{cost['calls']} calls[/]"
            )
            if cost["spend"] is None:
                row("Usage", used)
            else:
                row("Cost", f"${cost['spend']:.2f}   {used}")
                with contextlib.suppress(Exception):
                    self.query_one(HeaderBar).set_actual_cost(cost["spend"])

        # What the run was for. Everything else here is bookkeeping about a
        # process; these two lines are the transformation itself.
        cast = result.get("cast") or {}
        if cast.get("regendered"):
            row("Regendered", f"{cast['regendered']} of {cast['total']} characters")
            for change in cast.get("changes", []):
                self.print(
                    f"  {'':<13} [#666666]{change['count']} "
                    f"{change['from']} \u2192 {change['to']}[/]"
                )

        qc = result.get("quality_control") or {}
        changed, gendered = qc.get("transformed_words"), qc.get("gendered_words")
        if gendered:
            row(
                "Gender words",
                f"{changed:,} of {gendered:,} changed  [#666666]({changed / gendered:.1%})[/]",
            )

        stats = self._book_stats or {}
        if stats.get("chapters"):
            row("Chapters", stats["chapters"])
        if result.get("changes") is not None:
            row("Changes", f"{result['changes']:,} paragraphs rewritten")

        # A chapter that failed kept its source text, so the book is whole and
        # silently partial. That has to be the loudest line here.
        partial = result.get("untransformed_chapters") or []
        if partial:
            row(
                "Untransformed",
                f"chapters {', '.join(str(n) for n in partial)} kept their original text",
                colour="#e5c07b",
            )

        # Naming gets its own line. It is the failure that reads as success:
        # every gendered word can be right while the book calls one character
        # by two different names, and buried in a QC tally nobody sees it.
        naming = qc.get("naming_problems")
        if naming:
            row(
                "Naming",
                f"{naming} character(s) called a name the map never chose",
                colour="#e5c07b",
            )

        if not qc or qc.get("did_not_run"):
            # Silence here read as a clean report. A run whose QC crashed, or
            # never started, has to say that nothing was checked.
            row("QC", "did not run: this book is unchecked", colour="#e5c07b")
        else:
            note = (
                f"{qc.get('structural', 0)} structural, "
                f"{qc.get('auto_fixable', 0)} auto-fixable, "
                f"{qc.get('needs_review', 0)} to review"
            )
            row("QC", note, colour="#e5c07b" if qc.get("structural") else "#ffffff")

        # Known when the run ended, written to a file beside the book, and
        # until now shown nowhere: two people sharing one name, or a given
        # name dropped with nothing in its place.
        name_problems = result.get("name_map_problems") or []
        if name_problems:
            count = len(name_problems)
            row(
                "Name map",
                f"{count} problem{'' if count == 1 else 's'} \u2014 see name_map_problems.json",
                colour="#e5c07b",
            )

        flagged = result.get("substitutions_to_review")
        if flagged:
            row("To review", f"{flagged} substitution pair{'' if flagged == 1 else 's'}")

        # The path on its own line, relative where possible: the run folder is
        # long enough to wrap mid-word beside a label.
        path = Path(self._json_output_path)
        with contextlib.suppress(ValueError):
            path = path.relative_to(Path.cwd())
        self.print("")
        self.print("  [#aaaaaa]Saved to[/]")
        self.print(f"    [#ffffff]{path.parent}/[/]")
        self.print(f"      [#aaaaaa]{path.name}[/]")

    def _write_decision_sheet(self) -> None:
        """List whatever the transform could not settle by rule, beside the book.

        The notice shown before a nonbinary run promises this sheet. It was
        only ever written by the command-line path, so in the TUI -- the way
        the tool is actually used -- the promise went unkept and the sites were
        left to be found by reading the finished book.
        """
        from src.services.decision_service import DecisionService

        service = DecisionService(self._selected_transform or "")
        if self._selected_transform not in service.APPLIES_TO or not self._json_output_path:
            return

        book_path = Path(self._json_output_path)
        try:
            book = json.loads(book_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return

        report = service.scan(book)
        title = book.get("metadata", {}).get("title", "")

        # The note goes out either way. Someone can end up holding the export
        # without having seen this screen, and the file should say what was
        # decided for them and what is still open.
        note_path = book_path.with_name(book_path.stem + "_TRANSFORM_NOTES.txt")
        try:
            note_path.write_text(report.as_note(title), encoding="utf-8")
        except OSError:
            note_path = None

        if not report.total:
            self.print("")
            self.print("  [#aaaaaa]No editorial rulings needed — nothing was left undecided.[/]")
            if note_path:
                self.print(f"  [#aaaaaa]Notes:[/] [#666666]{note_path}[/]")
            return

        sheet_path = book_path.with_name(book_path.stem + "_decisions.json")
        try:
            sheet_path.write_text(
                json.dumps(report.to_dict(title), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        except OSError:
            return

        self.print("")
        self.print(
            f"  [bold #ffffff]{report.total}[/] [#aaaaaa]place(s) need a ruling from you:[/]"
        )
        for word, number in report.by_word().items():
            self.print(f"     [bold #ffffff]{number:>4}[/]  [#ffffff]{word}[/]")
        self.print("")
        self.print(f"  [#aaaaaa]Decision sheet:[/] [#ffffff]{sheet_path}[/]")
        if note_path:
            self.print(f"  [#aaaaaa]Notes for readers:[/] [#666666]{note_path}[/]")
        self.print("  [#aaaaaa]Set a ruling on each entry, then apply them with:[/]")
        self.print(
            f"  [#666666]python regender_cli.py {book_path} "
            f"{self._selected_transform} --decisions {sheet_path.name}[/]"
        )

    def _warn_about_unpriced_models(self) -> None:
        """Say when the cost table has fallen behind the models on offer.

        There is no pricing endpoint — the Models API returns ids, context
        windows and capabilities, never a price — so the table is maintained by
        hand and drifts silently every time a model ships. The list is already
        fetched to build this menu, so comparing the two costs nothing and
        turns a bland "pricing unknown" into something actionable.
        """
        unpriced = [
            model_id
            for model_id, _display, pricing in self._model_choices
            if pricing == _UNPRICED and _lookup_model_cost(model_id) is None
        ]
        if not unpriced:
            return
        shown = ", ".join(unpriced[:3]) + ("…" if len(unpriced) > 3 else "")
        self.print(f"  [#666666]{len(unpriced)} model(s) have no price in the table ({shown}).[/]")
        self.print(
            "  [#666666]Costs shown elsewhere will be wrong for them — "
            "update MODEL_COSTS in src/cli/tui.py.[/]"
        )

    @staticmethod
    def _choose_model(model_id: str, pricing: str = "") -> None:
        """Record the model, and the provider that serves it, for this run."""
        os.environ["DEFAULT_MODEL"] = model_id
        os.environ["DEFAULT_PROVIDER"] = _provider_for_model(model_id, pricing)

    def _handle_model_input(self, value: str) -> None:
        """Handle model selection."""
        choices = self._model_choices
        if not choices:
            self._show_transform_menu()
            return

        if value.lower() == "m":
            self._model_showing_all = True
            self._render_model_list(show_all=True)
            return

        visible = choices if self._model_showing_all else choices[:5]
        try:
            idx = int(value or getattr(self, "_model_default", 1)) - 1
            if 0 <= idx < len(visible):
                model_id, display_name, pricing = visible[idx]
                self._choose_model(model_id, pricing)
                self.print(f"[#ffffff]✓[/] {display_name}")
                self._recalculate_cost(model_id)
                self.print("")
                self._show_transform_menu()
                return
        except ValueError:
            pass

        for model_id, display_name, pricing in choices:
            if value.lower() in (model_id.lower(), display_name.lower()):
                self._choose_model(model_id, pricing)
                self.print(f"[#ffffff]✓[/] {display_name}")
                self._recalculate_cost(model_id)
                self.print("")
                self._show_transform_menu()
                return

        limit = len(choices) if self._model_showing_all else min(5, len(choices))
        self._reject(limit, *(() if self._model_showing_all else ("more",)))

    def _recalculate_cost(self, model: str) -> None:
        """Recalculate cost estimate for the selected model and update header."""
        if not self._book_stats:
            return
        tokens = self._book_stats.get("tokens", 0)
        costs = _lookup_model_cost(model)
        estimated_cost = (
            (tokens / 1_000_000 * costs[0]) + (tokens / 1_000_000 * costs[1]) if costs else None
        )
        self._book_stats["estimated_cost"] = estimated_cost
        display = next(
            (name for mid, name, _ in self._model_choices if mid == model),
            _friendly_model_name(model),
        )
        self._book_stats["model"] = display
        with contextlib.suppress(Exception):
            self.query_one(HeaderBar).update_meta(self._book_stats)

    @work(exclusive=True)
    async def _run_name_review(self) -> None:
        """Fetch AI name suggestions and show review menu."""
        if not self._pending_characters:
            # No character analysis was run — skip straight to processing
            self._start_processing()
            return

        # Show loader while fetching suggestions
        loader_start = time.time()
        loader = BrailleLoader("Suggesting names", loader_start)
        with contextlib.suppress(Exception):
            self.query_one("#content", ContentArea).add_widget(loader)

        suggestions: list[dict] = []
        try:
            from dotenv import load_dotenv

            from src.app import Application

            load_dotenv()
            app = Application("src/config.json")
            character_service = app.get_service("character")
            suggestions = await character_service.suggest_name_alternatives(
                self._pending_characters,
                self._selected_transform or "",
                steer=self._name_steer,
            )
            self._capture_usage(app)
            app.shutdown()
        except Exception:
            suggestions = []
        finally:
            with contextlib.suppress(Exception):
                loader.stop()
                loader.remove()

        self._name_suggestions = suggestions
        self._show_name_review_menu()

    # ---------------------------------------------------------- cast review

    def _start_cast_review(self) -> None:
        """Ask about cast entries that may be one person, then choose names.

        The deterministic merge folds only what it is certain of, because a wrong
        merge makes two people one and says nothing, while a missed one shows up
        as a character with two names. In Pride and Prejudice five pairs survived
        every check -- Mrs. Collins and Charlotte Collins, Miss King and Mary
        King, Mrs. Nichols and Nicholls, Kitty and Catherine Bennet, Jane Bennet
        and Jane Bingley -- and nothing asked about any of them. Only one was
        ever noticed, afterwards, and then only because the two names it produced
        happened to collide.

        This runs before naming, because the answer decides how many names there
        are to choose.
        """
        self._cast_candidates = []
        self._cast_idx = 0
        self._cast_merges = []

        characters = getattr(self._pending_characters, "characters", None)
        if characters:
            try:
                from src.services.character_service import CharacterService

                self._cast_candidates = CharacterService.possible_duplicates(list(characters))
            except Exception:
                self._cast_candidates = []

        if not self._cast_candidates:
            self._run_name_review()
            return

        self.print("")
        self.print(
            f"[#ffffff]◆[/] [bold #ffffff]{len(self._cast_candidates)} "
            f"possible duplicate{'s' if len(self._cast_candidates) > 1 else ''} in the cast[/]"
        )
        self.print(
            "  [#aaaaaa]One entry per person, or one person is renamed twice. "
            "These could not be settled automatically.[/]"
        )
        self._show_cast_candidate()

    def _book_line_for(self, name: str) -> str:
        """A line of the book that names this character, if one does.

        Many cast entries are reconstructions the book never spells out --
        "Mary Bennet" appears nowhere in Pride and Prejudice, though Mary and
        the Bennets both do -- so this is evidence when it exists and silence
        when it does not, never a guess.
        """
        source = getattr(self, "_source_text", None)
        if source is None:
            source = ""
            try:
                if self._selected_book:
                    source = re.sub(r"\s+", " ", Path(self._selected_book).read_text())
            except Exception:
                source = ""
            self._source_text = source
        if not source:
            return ""

        found = re.search(
            r".{0,40}(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z]).{0,40}", source
        )
        if not found:
            return ""
        line = " ".join(found.group(0).split())
        return f"...{line}..." if len(line) >= 70 else line

    def _ask(
        self,
        question: str,
        *,
        where: str = "",
        context: tuple = (),
        options: tuple = (),
        default: int = 1,
        verbs: tuple = (),
        free: str = "",
        default_verb: str = "",
        live: bool = False,
    ) -> None:
        """Ask one question, in the shape all of them share.

        Heading, an optional dim line or two of context, the numbered answers
        with the return glyph on the one Enter gives you, then the verbs that
        are not answers. Every question on screen goes through here, which is
        the only reason they stay alike.
        """
        self._ask_heading(question, where=where, context=context, live=live)
        self._ask_answers(
            options=options,
            default=default,
            verbs=verbs,
            free=free,
            default_verb=default_verb,
        )

    def _ask_heading(
        self, question: str, *, where: str = "", context: tuple = (), live: bool = False
    ) -> None:
        """The heading half, so a review can put its evidence under it."""
        text, location = question_line(question, where)
        if live:
            self._live_heading(f"? {text}", location)
        else:
            head = f"{_ASK} [bold #ffffff]{text}[/]"
            self.print(f"{head}   [#666666]{location}[/]" if location else head)
        for line in context:
            self.print(f"  [#aaaaaa]{line}[/]")

    def _ask_answers(
        self,
        *,
        options: tuple = (),
        default: int = 1,
        verbs: tuple = (),
        free: str = "",
        default_verb: str = "",
    ) -> None:
        """The answers half: the numbered list and the verbs under it."""
        if options:
            self.print("")
            for line in choice_lines(list(options), default):
                self.print(line)
        if verbs:
            self.print("")
            self.print(footer_line(*verbs, default=default_verb))
        if free:
            if not verbs:
                self.print("")
            self.print(f"  [#666666]{free}[/]")
        self.print("")
        self.set_prompt(">  ")

    def _reject(self, count: int, *verbs: str) -> None:
        """Say the answer was not one of the above. Said one way everywhere."""
        self.print(reject_line(count, *verbs))

    def _live_heading(self, text: str, suffix: str = "") -> None:
        """A heading that sweeps while the question under it is unanswered.

        Every other line here is still, so motion is the whole signal: this one
        wants an answer. It settles the moment one is given, which makes a still
        heading mean "already dealt with" without a word being spent on it.
        """
        self._settle_heading()
        try:
            heading = ShimmerLine(text, suffix)
            self.query_one("#content", ContentArea).add_widget(heading)
            self._heading = heading
        except Exception:
            # No live screen -- a test, or a terminal that cannot mount widgets.
            # The heading still has to appear.
            line = f"[bold #ffffff]{text}[/]"
            self.print(f"{line}   [#666666]{suffix}[/]" if suffix else line)

    def _settle_heading(self) -> None:
        """Stop the sweep on whatever question was last asked."""
        heading = getattr(self, "_heading", None)
        if heading is None:
            return
        self._heading = None
        with contextlib.suppress(Exception):
            heading.stop()

    def _show_cast_candidate(self) -> None:
        """Ask about one pair."""
        self._stage = "cast_review"
        if self._cast_idx >= len(self._cast_candidates):
            self._finish_cast_review()
            return

        item = self._cast_candidates[self._cast_idx]
        position = f"{self._cast_idx + 1} of {len(self._cast_candidates)}"

        self.print("")
        self._ask_heading("Same person?", where=position, live=True)
        self.print("")
        # Each name with what the analysis knows about them, and a line of the
        # book if it names them outright. Two names alone are unanswerable by
        # anyone who has not read it -- "Mary Bennet" beside "Mary King" gives
        # nothing to decide on, and a guess here merges two people permanently.
        for side in ("a", "b"):
            self.print(f"  [#e5c07b]{item[side]}[/]")
            description = item.get(f"{side}_description")
            if description:
                self.print(f"    [#aaaaaa]{description[:70]}[/]")
            quotation = self._book_line_for(item[side])
            if quotation:
                self.print(f'    [#666666]"{quotation}"[/]')
            self.print("")
        self.print(f"  [#aaaaaa]{item['reason']}[/]")
        # Enter is the answer that changes nothing. A merge cannot be undone by
        # a later pass, so it is never what a tired reader gets by default.
        self._ask_answers(
            options=(
                ("Two different people", "leave them as they are"),
                ("One person", "merge them into one"),
            ),
            verbs=("back", "rest"),
        )
        self.status_text = f"Cast {position}"
        self._accept_input()

    def _handle_cast_review_input(self, value: str) -> None:
        """2 merges, Enter keeps them apart, b goes back, s ends the review."""
        answer = value.strip().lower()

        if answer in ("b", "back"):
            self._cast_idx = max(0, self._cast_idx - 1)
            if self._cast_merges and self._cast_merges[-1][2] >= self._cast_idx:
                self._cast_merges.pop()
            self._show_cast_candidate()
            return

        if answer in ("s", "skip"):
            remaining = len(self._cast_candidates) - self._cast_idx
            self.print(f"  [#aaaaaa]Left {remaining} as separate people[/]")
            self._cast_idx = len(self._cast_candidates)
            self._show_cast_candidate()
            return

        if answer not in ("", "1", "2", "y", "yes", "n", "no"):
            self._reject(2, "back", "rest")
            return

        item = self._cast_candidates[self._cast_idx]
        if answer in ("2", "y", "yes"):
            self._cast_merges.append((item["a"], item["b"], self._cast_idx))
            # Say which name survives, which is not always the one listed first:
            # "Miss King" and "Mary King" are one woman and she is Mary King.
            keeps = _surviving_name(item["a"], item["b"])
            self.print(f"  [#98c379]✓[/] [#aaaaaa]one person, kept as {keeps}[/]")

        self._cast_idx += 1
        self._show_cast_candidate()

    def _finish_cast_review(self) -> None:
        """Apply what was decided, write it down, and go on to the names."""
        self._settle_heading()
        if self._cast_merges:
            self._apply_cast_merges()
        self.print("")
        kept = len(self._cast_candidates) - len(self._cast_merges)
        self.print(
            f"[#ffffff]✓[/] [#aaaaaa]{len(self._cast_merges)} merged, "
            f"{kept} left as separate people[/]"
        )
        self._write_cast_decisions()
        self._run_name_review()

    def _apply_cast_merges(self) -> None:
        """Fold each accepted pair into one entry of the cast.

        The entry with a given name is kept, because a name is more use than a
        form of address; the other's name and aliases join it so nothing the book
        calls them is lost.
        """
        characters = getattr(self._pending_characters, "characters", None)
        if not characters:
            return

        by_name = {c.name: c for c in characters}
        drop: set = set()
        for first, second, _index in self._cast_merges:
            a, b = by_name.get(first), by_name.get(second)
            if a is None or b is None or a is b:
                continue

            keeper = _surviving_name(a.name, b.name)
            keep, fold = (a, b) if a.name == keeper else (b, a)
            aliases = list(keep.aliases or [])
            for extra in [fold.name, *(fold.aliases or [])]:
                if extra != keep.name and extra not in aliases:
                    aliases.append(extra)
            keep.aliases = aliases
            if keep.gender.value in ("unknown", "neutral") and fold.gender.value in (
                "male",
                "female",
            ):
                keep.gender = fold.gender
            drop.add(fold.name)

        if drop:
            self._pending_characters.characters = [c for c in characters if c.name not in drop]

    def _write_cast_decisions(self) -> None:
        """Record the rulings beside the book they are about."""
        if not self._cast_candidates:
            return
        try:
            import json

            path = self._output_path or self._json_output_path
            if not path:
                return
            folder = Path(path).parent
            folder.mkdir(parents=True, exist_ok=True)
            merged = {(a, b) for a, b, _ in self._cast_merges}
            (folder / "cast_decisions.json").write_text(
                json.dumps(
                    [
                        {
                            "a": item["a"],
                            "b": item["b"],
                            "reason": item["reason"],
                            "same_person": (item["a"], item["b"]) in merged,
                        }
                        for item in self._cast_candidates
                    ],
                    indent=2,
                )
            )
        except Exception:
            pass

    # ------------------------------------------------------------ QC review

    def _show_review_menu(self) -> None:
        """Ask about one finding at a time.

        The whole list used to be printed, with a number to pick. Sixteen
        findings at three lines each overflow the screen, the list redrew after
        every decision, and there was nothing to tell you which numbers you had
        already done. One at a time needs no bookkeeping: answer, and the next
        one arrives.
        """
        self._stage = "qc_review"
        items = self._review_items
        if self._review_idx >= len(items):
            self._finish_review()
            return

        item = items[self._review_idx]
        position = f"{self._review_idx + 1} of {len(items)}"
        where = f"ch{item.get('chapter')} p{item.get('paragraph')}"

        self.print("")
        self._ask_heading("Editorial call", where=f"{position} \u00b7 {where}", live=True)
        self.print("")
        # Source first. The transformed line alone cannot be judged: "talked of
        # Mr. Darcy" is right where the source said "Mrs. Darcy" and wrong
        # where it said "Mr. Darcy", and the two look identical on the page.
        before = (item.get("source_excerpt") or "").strip().replace("\n", " ")
        after = (item.get("excerpt") or "").strip().replace("\n", " ")
        was_line, now_line = _mark_changes(before, after)
        if before:
            self.print(f"  [#666666]was[/]  {was_line}")
        if after:
            self.print(f"  [#aaaaaa]now[/]  {now_line}")
        self.print("")
        self.print(f"  [#e5c07b]{item.get('term', '')}[/]")
        suggestion = item.get("suggestion")
        if suggestion:
            self.print(f"  [#98c379]suggested  {suggestion}[/]")
        decision = item.get("decision")
        if decision:
            self.print(f"  [#98c379]already changed to {decision}[/]")
        options = [("Keep it", "as the transform left it")]
        if suggestion:
            options.append((f'Use "{suggestion}"', "the suggestion above"))
        self._ask_answers(
            options=tuple(options),
            verbs=("back", "rest"),
            free="or type what it should say",
        )
        self.status_text = f"Review {position}"
        self._accept_input()

    def _finish_review(self) -> None:
        """Say what was decided, write it down, and move on."""
        self._settle_heading()
        changed = sum(1 for i in self._review_items if i.get("decision"))
        kept = len(self._review_items) - changed
        if changed:
            self.print(f"[#ffffff]✓[/] {changed} changed, {kept} left as they are")
        else:
            self.print(f"[#555555]All {kept} left as they are[/]")
        self._write_review_sheet()
        self.print("")
        self._show_export_menu()

    def _handle_review_input(self, value: str) -> None:
        """Keep it, go back, keep the rest, or say what it should say."""
        raw = value.strip()
        items = self._review_items

        # Accepting the suggested wording. Twenty-eight of thirty-one findings
        # on a real book had one, and typing each out by hand is both slower
        # and a chance to mistype.
        item = items[self._review_idx]
        if raw == "1":
            raw = ""  # keep it, which is what an empty answer means below
        elif raw.lower() in ("2", "a"):
            # A bare "2" or "a" is always the accept key, never replacement
            # text. Taking it as text turned "his uncle and uncle" into "a".
            if not item.get("suggestion"):
                self.print("[#555555]Nothing suggested here — Enter keeps it as it is[/]")
                self.set_prompt(">  ")
                return
            raw = item["suggestion"]

        if raw.lower() == "b":
            self._review_idx = max(0, self._review_idx - 1)
            self._show_review_menu()
            return

        if raw.lower() == "s":
            remaining = len(items) - self._review_idx
            if remaining > 0:
                self.print(f"[#555555]Kept the remaining {remaining}[/]")
            self._review_idx = len(items)
            self._finish_review()
            return

        if raw:
            item["decision"] = raw
            self._apply_review_decision(item)
            self.print(
                f"[#ffffff]✓[/] {item.get('term')} → {raw} "
                f"[#666666](ch{item.get('chapter')} p{item.get('paragraph')})[/]"
            )
        else:
            # Enter on an item already changed leaves that change in place;
            # going back and pressing Enter should not silently undo the work.
            if not item.get("decision"):
                item["decision"] = None

        self._review_idx += 1
        self._show_review_menu()

    def _apply_review_decision(self, item: dict) -> None:
        """Write one decision into the saved book, JSON and text alike.

        The edit is made where the finding is, not everywhere the word appears:
        "pages" is wrong in one sentence and right in another, which is the
        whole reason a person is being asked.
        """
        import json as _json

        path = self._json_output_path
        if not path:
            return
        term, replacement = item.get("term"), item.get("decision")
        chapter_number, position = item.get("chapter"), item.get("paragraph")
        if not term or not replacement:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                book = _json.load(handle)
            pattern = re.compile(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])")
            for chapter in book.get("chapters", []):
                if chapter.get("number") != chapter_number:
                    continue
                paragraphs = chapter.get("paragraphs", [])
                if not 0 <= position < len(paragraphs):
                    continue
                sentences = paragraphs[position].get("sentences", [])
                paragraphs[position]["sentences"] = self._replace_once(
                    sentences, pattern, replacement, item.get("offset", -1)
                )
            with open(path, "w", encoding="utf-8") as handle:
                _json.dump(book, handle, indent=2, ensure_ascii=False)
            self._rewrite_text_export(book)
        except Exception as error:  # a failed edit must not lose the run
            self.print(f"[#e06c75]Could not apply that change: {error}[/]")

    @staticmethod
    def _replace_once(sentences: list, pattern, replacement: str, offset: int) -> list:
        """Change the occurrence that was reported, and leave the rest alone.

        Chapter 61 says "his aunt" of Lady Catherine and, much later in the
        same paragraph, "her uncle and aunt" of the Gardiners. Both arrive as
        "his uncle". Correcting the second to "his uncles" rewrote the first as
        well, and turned one aunt into two uncles.

        Without an offset -- an older finding, or one that never had a position
        -- every occurrence is changed, which is what it always did.
        """
        if offset < 0:
            return [pattern.sub(replacement, sentence) for sentence in sentences]

        out = list(sentences)
        cursor = 0
        for index, sentence in enumerate(sentences):
            # Sentences are joined with one space to make the text QC measured,
            # so the running total has to allow for the space.
            end = cursor + len(sentence)
            if cursor <= offset <= end:
                local = offset - cursor
                best = min(
                    pattern.finditer(sentence),
                    key=lambda m: abs(m.start() - local),
                    default=None,
                )
                if best:
                    out[index] = sentence[: best.start()] + replacement + sentence[best.end() :]
                return out
            cursor = end + 1

        for index, sentence in enumerate(sentences):
            if pattern.search(sentence):
                out[index] = pattern.sub(replacement, sentence, count=1)
                return out
        return out

    def _rewrite_text_export(self, book: dict) -> None:
        """Keep the .txt beside the JSON in step with an accepted decision."""
        path = Path(self._json_output_path).with_suffix(".txt")
        if not path.exists():
            return
        lines = [book.get("title", ""), ""]
        for chapter in book.get("chapters", []):
            lines.append("")
            lines.append(f"CHAPTER {chapter.get('number')}")
            lines.append("")
            for paragraph in chapter.get("paragraphs", []):
                lines.append(" ".join(paragraph.get("sentences", [])))
                lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")

    def _write_review_sheet(self) -> None:
        """Record what was decided, beside the book it was decided about."""
        import json as _json

        if not self._json_output_path or not self._review_items:
            return
        path = Path(self._json_output_path).with_name("review_decisions.json")
        with contextlib.suppress(Exception):
            path.write_text(
                _json.dumps(
                    {
                        "decided": [i for i in self._review_items if i.get("decision")],
                        "kept": [i for i in self._review_items if not i.get("decision")],
                    },
                    indent=1,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    def _show_name_review_menu(self) -> None:
        """Show numbered list of suggested name changes."""
        self._stage = "name_review"
        self._name_edit_mode = False
        self._name_custom_mode = False

        if not self._name_suggestions:
            self._ask_heading(
                "Rename anyone?",
                context=("Nothing was suggested for this cast.",),
            )
            self._ask_answers(verbs=("mapping", "keep"), default_verb="k")
            return

        n = len(self._name_suggestions)
        # The numbers here are the cast, not the answers -- so the answers are
        # the verbs underneath, and the glyph sits on one of those instead.
        self._ask_heading("Name changes", where=f"{n} suggested")
        self.print("")
        for i, suggestion in enumerate(self._name_suggestions, 1):
            orig = suggestion["original"]
            sugg = suggestion["suggested"]
            self.print(
                f"  [bold #ffffff]{i}[/]  [#ffffff]{orig:<18}[/] [#aaaaaa]→[/]  [#ffffff]{sugg}[/]"
            )
            # A suggestion that only avoids a merge is not a matter of taste,
            # and reads as one unless it says so.
            reason = suggestion.get("reason")
            if reason:
                self.print(f"      [#e5c07b]{reason}[/]")
        self._ask_answers(
            verbs=("accept", "keep", "mapping", "again"),
            default_verb="a",
            free=f"or 1-{n} to change one",
        )

    def _handle_name_review_input(self, value: str) -> None:
        """Handle A/K/M/R/number input on the name review menu."""
        if getattr(self, "_name_regen_mode", False):
            # Regenerating. Their note is kept for any later attempt, so a
            # second "R" does not quietly forget what they already asked for.
            self._name_regen_mode = False
            note = value.strip()
            if note:
                self._name_steer = (
                    f"{self._name_steer} {note}".strip() if self._name_steer else note
                )
            self.print(f"[#aaaaaa]Asking again{': ' + note if note else ''}[/]")
            self.print("")
            self._start_cast_review()
            return

        if self._name_custom_mode:
            # User is entering a custom "Original=Target" mapping
            raw = value.strip()
            if raw and "=" in raw:
                parts = raw.split("=", 1)
                orig, target = parts[0].strip(), parts[1].strip()
                if orig and target:
                    self._name_suggestions.append({"original": orig, "suggested": target})
                    self.print(f"[#ffffff]✓[/] Added: {orig} → {target}")
                    self.print("")
                    self._show_name_review_menu()
                    return
            self.print("[#555555]Skipped (use Original=Target format, e.g. Lizzy=Eddie)[/]")
            self.print("")
            self._name_custom_mode = False
            self._show_name_review_menu()
            return

        if self._name_edit_mode:
            # User typed a replacement name for the current entry
            idx = self._name_review_idx
            if value.strip():
                self._name_suggestions[idx]["suggested"] = value.strip()
                sugg = self._name_suggestions[idx]
                self.print(f"[#ffffff]✓[/] Updated: {sugg['original']} → {sugg['suggested']}")
            else:
                self.print("[#555555]No change[/]")
            self._name_edit_mode = False
            self.print("")
            self._show_name_review_menu()
            return

        v = value.strip().lower()
        # With nothing suggested the screen cursors "keep the originals", so
        # that is what Enter has to do. It accepted an empty list instead,
        # which hands the engine no names and no instruction to keep any, and
        # the engine then chose names nobody was shown.
        if v == "" and not self._name_suggestions:
            v = "k"
        if v in ("a", ""):  # Accept all (A or Enter)
            self._name_map = {s["original"]: s["suggested"] for s in self._name_suggestions}
            self._keep_names = False
            n = len(self._name_map)
            label = "character" if n == 1 else "characters"
            self.print(f"[#ffffff]✓[/] {n} {label} renamed")
            self.print("")
            self._plan_run()
        elif v == "k":  # Keep originals
            self._name_map = None
            self._keep_names = True
            self.print("[#555555]Keeping original names[/]")
            self._plan_run()
        elif v == "r":  # Ask for a different set
            self._name_regen_mode = True
            self.print("")
            self.print("[#aaaaaa]What should be different? (Enter to just try again)[/]")
            self.print("[#666666]e.g. less masculine, more neutral, plainer[/]")
            self.set_prompt(">  ")
        elif v == "m":  # Add custom mapping
            self._name_custom_mode = True
            self.print("[#aaaaaa]Enter mapping as Original=Target (e.g. Lizzy=Eddie):[/]")
            self.set_prompt(">  ")
        else:
            # Try to parse as a number for inline editing
            try:
                n = int(value.strip())
                if 1 <= n <= len(self._name_suggestions):
                    idx = n - 1
                    self._name_review_idx = idx
                    self._name_edit_mode = True
                    orig = self._name_suggestions[idx]["original"]
                    curr = self._name_suggestions[idx]["suggested"]
                    self.print(
                        f"[#aaaaaa]New name for [#ffffff]{orig}[/]"
                        f" [#aaaaaa](currently [#ffffff]{curr}[/]):[/]"
                    )
                    self.set_prompt(f"  {orig} → ")
                else:
                    self.print(f"[#666666]Enter a, k, m, r, or 1-{len(self._name_suggestions)}[/]")
            except ValueError:
                self.print(f"[#666666]Enter a, k, m, r, or 1-{len(self._name_suggestions)}[/]")

    # ------------------------------------------------- settled before the run

    def _plan_run(self) -> None:
        """Settle the names before anything is spent, and ask what only a person can say.

        The run used to do this itself, behind the progress bar. A name given
        to two characters, or a bachelor titled "Mrs." because his mother
        shares his surname, was known in the first seconds and reported at the
        end, in the finished book. Planning here puts those in front of the
        reader while they cost nothing to put right.

        Nothing can be answered while it works. The keyboard stayed live and
        the last question stayed current, so a second Enter checked the names
        twice, and a "2" typed while a fixed name was being checked started the
        run on the plan from before the fix.
        """
        self._stage = "planning"
        self._name_plan = None
        with contextlib.suppress(Exception):
            self.query_one(InputBar).disable()
        self._check_the_names()

    @work(exclusive=True)
    async def _check_the_names(self) -> None:
        """The part of _plan_run that waits on the model."""
        loader = BrailleLoader("Checking the names", time.time())
        with contextlib.suppress(Exception):
            self.query_one("#content", ContentArea).add_widget(loader)

        plan = None
        try:
            from dotenv import load_dotenv

            from src.app import Application

            load_dotenv()
            app = Application("src/config.json")
            plan = await app.plan_names(
                transform_type=self._selected_transform or "",
                characters=self._pending_characters,
                file_path=str(self._selected_book),
                name_map=self._name_map,
                keep_names=self._keep_names,
                marital_rulings=self._title_rulings or None,
            )
            self._capture_usage(app)
            app.shutdown()
        except Exception as error:
            # The run plans for itself when it is handed nothing, so a failure
            # here costs the reader the questions, not the book. It is still
            # said: silence here looked exactly like having nothing to ask.
            plan = None
            self.print(
                "  [#e5c07b]The names could not be checked beforehand[/] "
                f"[#666666]({str(error)[:60] or type(error).__name__})[/]"
            )
            self.print("  [#aaaaaa]The run will check them itself.[/]")
        finally:
            with contextlib.suppress(Exception):
                loader.stop()
                loader.remove()

        self._name_plan = plan
        self._say_what_was_refused()
        self._start_title_review()

    def _say_what_was_refused(self) -> None:
        """Name every supplied rename the engine would not use, and why.

        The engine holds a name a person typed to the same bar as one it chose
        itself, and drops the ones that fail. Dropped in silence, a fix typed
        a moment ago simply does not happen and the same problem comes back.
        """
        refused = ((self._name_plan or {}).get("report") or {}).get("refused") or {}
        for original, why in refused.items():
            self.print(f"  [#e5c07b]\u2717[/] [#aaaaaa]{original} was left as it is:[/]")
            for line in _wrap(str(why), 70):
                self.print(f"    [#666666]{line}[/]")

    #: A man the book titles fewer times than this is not asked about.
    _TITLE_FLOOR = 5

    def _start_title_review(self) -> None:
        """Ask who is married, where the book leaves room to be wrong."""
        states = (self._name_plan or {}).get("marital_states") or {}
        self._title_items = (
            []
            if self._titles_settled
            else sorted(
                (
                    state
                    for state in states.values()
                    if state.worth_a_look and state.mentions >= self._TITLE_FLOOR
                ),
                key=lambda state: -state.mentions,
            )
        )
        self._title_idx = 0
        self._title_chapter_mode = False

        if not self._title_items:
            self._show_plan_problems()
            return

        count = len(self._title_items)
        self.print("")
        self.print(
            f"[#ffffff]◆[/] [bold #ffffff]{count} title{'s' if count > 1 else ''} to settle[/]"
        )
        self.print(
            '  [#aaaaaa]A swap turns "Mr." into "Miss" or "Mrs.", so it has to know who is[/]'
        )
        self.print("  [#aaaaaa]married, and from when. This is what the book appears to say.[/]")
        self._show_title_item()

    @staticmethod
    def _title_summary(name: str, opens: str, wedding, ends=None) -> str:
        """One man's titles across the book, in a line."""
        surname = name.split(" ", 1)[1] if " " in name else name
        if opens == "married" and ends:
            return f"Mrs. {surname} until chapter {ends[0]}, then Miss {surname}"
        if opens == "married":
            return f"Mrs. {surname} throughout"
        if wedding:
            return f"Miss {surname} until chapter {wedding[0]}, then Mrs. {surname}"
        return f"Miss {surname} throughout"

    def _show_title_item(self) -> None:
        """Ask about one man."""
        self._stage = "title_review"
        self._title_chapter_mode = False
        if self._title_idx >= len(self._title_items):
            self._finish_title_review()
            return

        state = self._title_items[self._title_idx]
        position = f"{self._title_idx + 1} of {len(self._title_items)}"
        surname = state.name.split(" ", 1)[1]

        self.print("")
        self._ask_heading("Is this right?", where=position, live=True)
        self.print("")
        self.print(
            f"  [#e5c07b]{state.name}[/]   "
            f"[#ffffff]{self._title_summary(state.name, state.opens, state.wedding)}[/]"
        )
        # Everything a person needs to judge the reading, not only the
        # reading: what was counted and concluded, who the other person is,
        # the way this kind of reading goes wrong, and the line of the book it
        # rests on. Wrapped, never cut: half a reason is no reason.
        self.print("")
        self._say_labelled("Why", state.why)
        who = self._who_she_is(state)
        if who:
            self._say_labelled("Who", who)
        if state.unless:
            self._say_labelled("Unless", state.unless)
        if state.evidence:
            where = f"chapter {state.first_mrs[0]}: " if state.first_mrs else ""
            self._say_labelled("Where", f'{where}"\u2026{state.evidence}\u2026"', "#666666")
        # Enter keeps what the book appears to say. The others are every way
        # it can stand instead, named by what the book will print, with the
        # cause beside it. A title can go either way: a marriage made during
        # the book, or one ended.
        self._ask_answers(
            options=(
                ("Yes", "keep it"),
                (f"Mrs. {surname} throughout", "married when the book opens"),
                (f"Miss {surname} throughout", "never marries"),
                (f"Miss, then Mrs. {surname}", "marries during the book"),
                (f"Mrs., then Miss {surname}", "a marriage ends during the book"),
            ),
            verbs=("back", "rest"),
        )
        self.status_text = f"Titles {position}"
        self._accept_input()

    def _say_labelled(self, label: str, text: str, colour: str = "#aaaaaa") -> None:
        """One labelled, wrapped block under a title question."""
        from rich.markup import escape

        # Escaped: this is the book's text and the cast's, and a "[sic]" or a
        # stage direction in square brackets is not a colour.
        for i, line in enumerate(_wrap(text, 62)):
            head = f"{label:<8}" if i == 0 else " " * 8
            self.print(f"    [#666666]{head}[/][{colour}]{escape(line)}[/]")

    def _who_she_is(self, state) -> str:
        """The woman the verdict turns on: who the cast says she is, and her new name.

        A swap gives him her title and her his, so the two names can cross.
        Saying so is what lets a person tell a wife from a mother.
        """
        surname = state.surname
        if not state.mrs_in_cast:
            if state.mrs_mentions:
                return f"No Mrs. {surname} in the cast; only the book says so."
            return ""
        she = state.mrs_in_cast
        said = (state.mrs_described or "").rstrip(". ")
        if len(said) > 120:
            said = said[:117].rsplit(" ", 1)[0] + "\u2026"
        # Under her own name when the cast has her as "Mrs. S", and under the
        # name it files her by when it does not: "which Mrs. Darcy" is
        # answered by "Elizabeth Bennet", not by "Mrs. Darcy" again.
        lead = f"{she} is in the cast" if she == f"Mrs. {surname}" else f"In the cast she is {she}"
        parts = [lead + (f": {said}." if said else ".")]
        finished = (self._name_plan or {}).get("finished_map") or {}
        becomes = finished.get(she)
        if not becomes and she.startswith("Mrs. "):
            # No entry of her own: the swap's own rule turns every Mrs. to Mr.
            becomes = "Mr. " + she[len("Mrs. ") :]
        if becomes:
            crossed = " He takes her title and she takes his." if becomes == state.name else ""
            parts.append(f"In the swap she becomes {becomes}.{crossed}")
        return " ".join(parts)

    def _handle_title_review_input(self, value: str) -> None:
        """Enter keeps it, 2-5 rule otherwise, b goes back, s keeps the rest."""
        answer = value.strip().lower()
        if self._title_idx >= len(self._title_items):
            return  # the last one was answered; a stray keystroke rules on nobody
        state = self._title_items[self._title_idx]

        if self._title_chapter_mode:
            kind, self._title_chapter_mode = self._title_chapter_mode, False
            if answer in ("", "b", "back"):
                # Changed their mind. Any other answer re-asked for a chapter,
                # so the only way out of this prompt was to make one up.
                self._show_title_item()
                return
            last = self._last_chapter()
            if not answer.isdigit() or not 1 <= int(answer) <= last:
                self.print(f"  [#666666]Enter a chapter from 1 to {last}[/]")
                self._title_chapter_mode = kind
                return
            if kind == "ends":
                self._rule_title(state, "married", None, ends=[int(answer), 0])
            else:
                self._rule_title(state, "unmarried", [int(answer), 0])
            return

        if answer in ("b", "back"):
            self._title_idx = max(0, self._title_idx - 1)
            self._title_rulings.pop(self._title_items[self._title_idx].name, None)
            self._show_title_item()
            return

        if answer in ("s", "skip"):
            self._title_idx = len(self._title_items)
            self._show_title_item()
            return

        if answer in ("", "1", "y", "yes"):
            self._title_rulings.pop(state.name, None)
            self._title_idx += 1
            self._show_title_item()
        elif answer == "2":
            self._rule_title(state, "married", None)
        elif answer == "3":
            self._rule_title(state, "unmarried", None)
        elif answer in ("4", "5"):
            # Which of the two it is, carried to the answer: the chapter means
            # a wedding for one and the end of a marriage for the other.
            self._title_chapter_mode = "wedding" if answer == "4" else "ends"
            title = "Mrs." if answer == "4" else "Miss"
            self.print(
                f"  [#aaaaaa]From which chapter is it {title} {state.surname}? "
                "(Enter to go back)[/]"
            )
            self.set_prompt(">  ")
        else:
            self._reject(5, "back", "rest")

    def _rule_title(self, state, opens: str, wedding, ends=None) -> None:
        """Record one ruling, say what it means, and move on."""
        ruling = {"opens": opens, "wedding": wedding}
        if ends:
            ruling["ends"] = ends
        self._title_rulings[state.name] = ruling
        summary = self._title_summary(state.name, opens, wedding, ends)
        self.print(f"  [#98c379]✓[/] [#aaaaaa]{state.name}: {summary}[/]")
        self._title_idx += 1
        self._show_title_item()

    def _last_chapter(self) -> int:
        chapters = ((self._name_plan or {}).get("book") or {}).get("chapters") or []
        numbers = [c.get("number") for c in chapters if c.get("number")]
        return max(numbers) if numbers else len(chapters) or 1

    def _finish_title_review(self) -> None:
        """Lay the rulings over the plan. No model is needed for this part."""
        self._settle_heading()
        self._titles_settled = True
        if self._title_rulings and self._name_plan:
            try:
                from src.app import Application

                app = Application("src/config.json")
                self._name_plan = app.finish_name_plan(
                    self._name_plan, self._pending_characters, self._title_rulings
                )
                app.shutdown()
            except Exception:
                # The plan as it stood is still a whole plan; the rulings are
                # the only thing lost, and the reader is told.
                self.print("  [#e5c07b]Could not apply those rulings; using the book's reading[/]")
        self._show_plan_problems()

    def _show_plan_problems(self) -> None:
        """Say what is wrong with the finished name map, before it is used."""
        problems = (self._name_plan or {}).get("problems") or []
        if not problems:
            self.print("")
            self._start_processing()
            return

        self._stage = "plan_problems"
        self._plan_fix_mode = False
        count = len(problems)
        self.print("")
        self._ask_heading(f"The name map has {count} problem{'s' if count > 1 else ''}", live=True)
        self.print("")
        for problem in problems[:8]:
            for i, line in enumerate(_wrap(problem, 72)):
                bullet = "\u2022" if i == 0 else " "
                self.print(f"  [#e5c07b]{bullet}[/] [#aaaaaa]{line}[/]")
        if count > 8:
            self.print(f"    [#666666]and {count - 8} more[/]")
        # Enter is the answer that costs nothing. Starting anyway writes these
        # into every chapter and is paid for before anyone reads a page.
        self._ask_answers(
            options=(
                ("Fix a name", "say who should be called what"),
                ("Start anyway", "the book will carry these"),
            ),
        )
        self.status_text = "Names"
        self._accept_input()

    def _handle_plan_problems_input(self, value: str) -> None:
        """1 fixes a name and checks again, 2 starts the run as it stands."""
        raw = value.strip()

        if self._plan_fix_mode:
            self._plan_fix_mode = False
            if "=" in raw:
                original, new = (part.strip() for part in raw.split("=", 1))
                if original and new:
                    self._name_map = {**(self._name_map or {}), original: new}
                    self.print(f"  [#98c379]✓[/] [#aaaaaa]{original} \u2192 {new}[/]")
                    self._settle_heading()
                    self._plan_run()
                    return
            self.print("  [#666666]Nothing changed[/]")
            self._show_plan_problems()
            return

        answer = raw.lower()
        if answer in ("", "1"):
            self._plan_fix_mode = True
            self.print("  [#aaaaaa]Enter it as Original=Target (e.g. Lizzy=Eddie):[/]")
            self.set_prompt(">  ")
        elif answer == "2":
            self._settle_heading()
            self.print("")
            self._start_processing()
        else:
            self._reject(2)

    # -------------------------------------------------------------------------
    # Processing
    # -------------------------------------------------------------------------

    def _show_stage_loader(self, stage_name: str, start_time: float) -> None:
        """Show braille loader for a stage."""

        def show_loader():
            # Stop any existing loader
            if hasattr(self, "_stage_loader") and self._stage_loader:
                try:
                    self._stage_loader.stop()
                    self._stage_loader.remove()
                except Exception:
                    pass

            # Show new braille loader
            self._stage_loader = BrailleLoader(stage_name, start_time)
            with contextlib.suppress(Exception):
                self.query_one("#content", ContentArea).add_widget(self._stage_loader)

        # Delay slightly so if progress bars appear quickly, we don't show the loader
        self.call_later(0.3, show_loader)

    def _start_processing(self) -> None:
        """Start the transformation process."""
        self._stage = "processing"
        self._process_start = time.time()
        self.status_text = "Starting..."

        # Disable input during processing
        try:
            input_bar = self.query_one(InputBar)
            input_bar.disable()
        except Exception:
            pass

        self.print(f"{gradient_text('Starting transformation', ['#ffffff', '#aaaaaa'])}...")

        # Show braille loader with elapsed timer
        self._transform_loader = BrailleLoader("Transforming", self._process_start)
        with contextlib.suppress(Exception):
            self.query_one("#content", ContentArea).add_widget(self._transform_loader)

        # Build result for callback
        self._result = {
            "input": str(self._selected_book),
            "transform_type": self._selected_transform,
            "output_path": str(self._output_path) if self._output_path else None,
            "name_map": self._name_map,
            "keep_names": self._keep_names,
            "name_plan": self._name_plan,
            "marital_rulings": self._title_rulings or None,
        }

        # Run processing in background worker
        self._run_processing()

    @work(exclusive=True)
    async def _run_processing(self) -> None:
        """Run processing as async worker on Textual's event loop."""
        import logging
        import traceback

        # Set up file-based debug logging
        debug_log = logging.getLogger("tui_debug")
        debug_log.setLevel(logging.DEBUG)
        if not debug_log.handlers:
            Path("logs").mkdir(exist_ok=True)
            _fh = logging.FileHandler("logs/tui_debug.log", mode="a")
            _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            debug_log.addHandler(_fh)

        # Undo global logging.disable(CRITICAL) set by _launch_tui()
        logging.disable(logging.NOTSET)

        debug_log.info("=" * 60)
        debug_log.info("TRANSFORMATION START")
        debug_log.info(f"Input: {self._result.get('input')}")
        debug_log.info(f"Transform: {self._result.get('transform_type')}")
        debug_log.info(f"Output: {self._result.get('output_path')}")

        # Patch tqdm: its multiprocessing lock triggers fds_to_keep
        # on macOS Python 3.9 inside Textual. Replace with threading lock.
        import threading

        import tqdm.std

        tqdm.std.TqdmDefaultWriteLock.create_mp_lock = classmethod(
            lambda cls: setattr(cls, "mp_lock", threading.RLock())
        )

        # Suppress noisy library logs but keep our debug logger
        logging.getLogger("anthropic").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

        try:
            debug_log.info("Creating Application...")
            from src.app import Application

            app = Application("src/config.json")
            # Held so the completion report can read what the run actually
            # spent, rather than the estimate made before it started.
            self._ran_application = app
            debug_log.info("Application created OK")

            debug_log.info("Calling process_book (await)...")

            def on_chapter_complete(done: int, total: int, _title: str) -> None:
                if self._transform_loader:
                    self._transform_loader._activity = f"Transforming · Ch {done}/{total}"

            # The cast analysed a few screens ago, whose count the reader saw and
            # whose names they just approved. Without this the run would analyse
            # again -- or worse, load some other run's cast -- and the book would
            # not be the book that was reviewed.
            result = await app.process_book(
                file_path=self._result["input"],
                transform_type=self._result["transform_type"],
                output_path=self._result.get("output_path"),
                name_map=self._result.get("name_map"),
                custom_title=self._custom_title or None,
                on_chapter_complete=on_chapter_complete,
                characters=self._pending_characters,
                keep_names=bool(self._result.get("keep_names")),
                # What was just read and ruled on. Without it the run would
                # choose the names again, and they would not be the names seen.
                name_plan=self._result.get("name_plan"),
                # And the rulings on their own, for a run that has to plan for
                # itself because the plan could not be made.
                marital_rulings=self._result.get("marital_rulings"),
            )
            debug_log.info(f"process_book returned: success={result.get('success')}")

            self._capture_usage(app)
            app.shutdown()
            debug_log.info("App shutdown OK")
            self._show_complete(result)

        except Exception as e:
            tb = traceback.format_exc()
            debug_log.error(f"Transformation EXCEPTION: {e}")
            debug_log.error(f"Full traceback:\n{tb}")
            self._show_error(f"{e}\n  See logs/tui_debug.log for full traceback")

    def _on_progress(self, event: ProgressEvent) -> None:
        """Handle progress update with gradient progress bars."""
        # Stop any active stage loader when we get progress
        if hasattr(self, "_stage_loader") and self._stage_loader:
            try:
                self._stage_loader.stop()
                self._stage_loader.remove()
                self._stage_loader = None
            except Exception:
                pass

        stage_names = {
            Stage.PARSING: "Parsing",
            Stage.ANALYZING: "Analyzing",
            Stage.TRANSFORMING: "Transforming",
            Stage.QUALITY_CONTROL: "QC",
        }
        stage_name = stage_names.get(event.stage, event.stage.value)
        pct = (event.current / event.total) if event.total > 0 else 0
        pct_int = int(pct * 100)

        # Track stage timing for ETA
        now = time.time()
        if self._current_stage != stage_name:
            self._current_stage = stage_name
            self._stage_start = now
            # Show braille loader for this stage (will be replaced by progress bar)
            self._show_stage_loader(stage_name, now)

        # Calculate ETA
        eta_str = ""
        if self._stage_start and event.current > 0:
            elapsed = now - self._stage_start
            rate = event.current / elapsed
            if rate > 0:
                remaining = (event.total - event.current) / rate
                if remaining < 60:
                    eta_str = f" [#aaaaaa]~{int(remaining)}s left[/]"
                else:
                    mins = int(remaining // 60)
                    secs = int(remaining % 60)
                    eta_str = f" [#aaaaaa]~{mins}m {secs}s left[/]"

        # Build gradient progress bar (green)
        bar_width = 50
        filled = int(bar_width * pct)
        empty = bar_width - filled

        # Gradient colors for filled portion
        gradient_colors = [
            "#ffffff",
            "#dddddd",
            "#bbbbbb",
            "#999999",
            "#777777",
            "#555555",
        ]
        filled_chars = []
        for i in range(filled):
            progress_in_fill = i / max(1, filled - 1) if filled > 1 else 0
            color_idx = int(progress_in_fill * (len(gradient_colors) - 1))
            color = gradient_colors[color_idx]
            filled_chars.append(f"[{color}]━[/]")

        filled_str = "".join(filled_chars)
        empty_str = f"[#ffffff]{'━' * empty}[/]"
        bar = filled_str + empty_str

        # Percentage color
        pct_color = "#ffffff"

        # Stage name with green gradient
        stage_gradient = gradient_text(stage_name, ["#ffffff", "#aaaaaa"])

        def update():
            self.status_text = f"{stage_name} {pct_int}%"
            # Update progress line in place
            progress_line = f"  {stage_gradient:<25} {bar} [{pct_color}]{pct_int:>3}%[/]{eta_str}"
            with contextlib.suppress(Exception):
                self.query_one("#content", ContentArea).update_progress(progress_line)

        self.call_from_thread(update)

    def _on_stage_complete(self, event: StageCompleteEvent) -> None:
        """Handle stage complete with colorful styling."""
        stage_names = {
            Stage.PARSING: "Parsing",
            Stage.ANALYZING: "Analyzing",
            Stage.TRANSFORMING: "Transforming",
            Stage.QUALITY_CONTROL: "Quality Check",
        }
        stage_name = stage_names.get(event.stage, event.stage.value)
        stats = ", ".join(f"{k}: {v}" for k, v in event.stats.items()) if event.stats else ""

        def update():
            # Stop any active stage loader
            if hasattr(self, "_stage_loader") and self._stage_loader:
                try:
                    self._stage_loader.stop()
                    self._stage_loader.remove()
                    self._stage_loader = None
                except Exception:
                    pass

            # Clear the in-place progress line
            with contextlib.suppress(Exception):
                self.query_one("#content", ContentArea).clear_progress()

            # Add completion message with gradient
            stage_gradient = gradient_text(stage_name, ["#ffffff", "#aaaaaa"])
            msg = f"[#ffffff]✓[/] {stage_gradient} [#aaaaaa]({event.elapsed_seconds:.1f}s)[/]"
            if stats:
                msg += f" [#aaaaaa]— {stats}[/]"
            self.print(msg)
            self.status_text = f"{stage_name} ✓"

        self.call_from_thread(update)

    def _show_complete(self, result: dict) -> None:
        """Show completion and export options (called on main thread)."""
        elapsed = time.time() - self._process_start if self._process_start else 0

        # Check if transformation actually succeeded
        if not result.get("success", False):
            error_msg = result.get("error", "Transformation failed")
            self._show_error(error_msg)
            return

        # Check if output file exists
        output_path = result.get("output_path")
        if output_path and Path(output_path).exists():
            self._json_output_path = output_path
        else:
            # Transformation said it succeeded but no file exists
            self.print("")
            self.print("[#ffffff]⚠ Transformation completed but output file not found[/]")
            self.print(f"  [#aaaaaa]Expected:[/] {output_path}")
            self.print(f"  [#aaaaaa]Time:[/] {elapsed:.1f}s (suspicious if < 5s)")
            self.print("")
            self._json_output_path = None
            self._show_final()
            return

        # Stop transform loader
        if hasattr(self, "_transform_loader") and self._transform_loader:
            try:
                self._transform_loader.stop()
                self._transform_loader.remove()
                self._transform_loader = None
            except Exception:
                pass

        self.print("")
        self.print(
            f"[#ffffff]✓[/] {gradient_text('Transformation complete!', ['#ffffff', '#aaaaaa'])}"
        )
        self._show_run_report(result, elapsed)

        self._write_decision_sheet()

        # A count of things to review, with no way to review them, leaves the
        # last fraction of a percent to whoever happens to read the book. These
        # are the calls a person makes better than any rule: "read three pages"
        # is a book's pages, and no amount of context tells the safety net that.
        self._review_items = list((result.get("quality_control") or {}).get("reviewable") or [])
        self._review_idx = 0
        if self._review_items:
            self._show_review_menu()
            return

        self._show_export_menu()

    def _show_export_menu(self) -> None:
        """Ask for an export format."""
        # Show export options from FORMATS
        self._stage = "export"
        self._export_format_list = list(FORMATS.keys())
        self.print("")
        options = [(f"{key:<15}", FORMATS[key]["description"]) for key in self._export_format_list]
        skip_num = len(self._export_format_list) + 1
        options.append(("Skip", "keep the JSON only"))
        # The glyph sits on Skip, which is what Enter has always done here --
        # an export writes a file, and Enter should not write one by surprise.
        self._ask("Export format", options=tuple(options), default=skip_num)

        self.status_text = "Export?"
        self._accept_input()

    def _accept_input(self) -> None:
        """Hand the keyboard back after a run.

        The transform leaves the input bar disabled and spinning. Only the
        export menu used to turn it back on, so the review menu -- which comes
        first and asks a question -- put a prompt on screen that could not be
        typed into.
        """
        try:
            input_bar = self.query_one(InputBar)
            input_bar.stop_loading_animation()
            input_bar.enable()
        except Exception:
            pass

    def _handle_export_input(self, value: str) -> None:
        """Handle export format selection."""
        value = (value or "").strip()
        format_list = getattr(self, "_export_format_list", None) or list(FORMATS.keys())
        skip_num = len(format_list) + 1
        if value in (str(skip_num), "skip", "s", ""):
            self.print("[#ffffff]✓[/] Skipped export")
            self._show_final()
            return

        format_map = {str(i): k for i, k in enumerate(format_list, 1)}
        format_map.update({k: k for k in format_list})
        format_map["text"] = "txt"
        format_key = format_map.get(value.lower() if value else "")
        if not format_key:
            self._reject(skip_num)
            return

        if not self._json_output_path:
            self.print(
                "[#ffffff]⚠[/] [#aaaaaa]No JSON output path available. Transformation may have saved to a different location.[/]"
            )
            self._show_final()
            return

        # Do the export
        try:
            from pathlib import Path

            json_path = Path(self._json_output_path)
            output_path = export_book(str(json_path), format_key)
            self.print(f"[#ffffff]✓[/] Exported to [#ffffff]{output_path}[/]")
        except Exception as e:
            self.print(f"[#ffffff]Export error:[/] {e}")

        self._show_final()

    def _show_final(self) -> None:
        """Offer to transform another book or quit."""
        self._stage = "done"
        self.print("")
        if self._selected_book:
            again = (f"Transform {self._selected_book.stem} again", "a different type")
        else:
            again = ("Transform the same book again", "a different type")
        # Enter used to quit, while Enter everywhere else in the run means
        # "keep what you have". Quitting now takes saying so.
        self._ask(
            "What next?",
            options=(again, "Transform a different book", "Quit"),
        )
        self.status_text = "Complete ✓"

        try:
            input_bar = self.query_one(InputBar)
            input_bar.stop_loading_animation(restore="[#ffffff]✓[/]  ")
            input_bar.enable()
        except Exception:
            pass

    def _handle_done_input(self, value: str) -> None:
        """Handle post-completion menu: restart or quit."""
        if value in ("", "1", "again", "a", "y", "yes"):
            self._restart_same_book()
        elif value in ("2", "b", "book"):
            self._restart_flow()
        elif value in ("3", "q", "quit", "exit"):
            self.exit()
        else:
            self._reject(3)

    def _restart_same_book(self) -> None:
        """Reset transform state only, keeping the selected book, and jump to transform menu."""
        saved_book = self._selected_book
        saved_stats = self._book_stats
        self._restart_flow()
        # Restore book so user skips file selection
        self._selected_book = saved_book
        self._book_stats = saved_stats
        if saved_book:
            self.book_title = saved_book.stem
        # Jump straight to model selection
        self.print("")
        self._show_model_menu()

    def _restart_flow(self) -> None:
        """Reset state and start a new transformation."""
        self._reset_run_state()
        os.environ.pop("DEFAULT_MODEL", None)

        self.book_title = "—"
        self.transform_type = "—"
        self.status_text = "Ready"

        self.print("")
        self.print("[#ffffff]─[/]" * 50)
        self.print("")
        self._show_book_menu()

    def _show_error(self, error: str) -> None:
        """Show error and offer to try again or quit."""
        # Stop any active loaders
        for attr in ("_transform_loader", "_stage_loader", "_analysis_loader"):
            loader = getattr(self, attr, None)
            if loader:
                try:
                    loader.stop()
                    loader.remove()
                except Exception:
                    pass
                setattr(self, attr, None)

        self.print("")
        self.print(f"[bold #ffffff]✗ Error:[/bold #ffffff] {error}")
        self.print("")
        self.status_text = "Error"

        self._stage = "done"
        # The same three answers the finished run offers, because they are
        # routed to the same handler -- these used to be two of their own, so
        # "2 Quit" started another book and nothing on screen quit.
        if self._selected_book:
            again = (f"Try {self._selected_book.stem} again", "same book, same settings")
        else:
            again = ("Try the same book again", "same settings")
        self._ask("What next?", options=(again, "Try a different book", "Quit"))
        try:
            input_bar = self.query_one(InputBar)
            input_bar.stop_loading_animation(restore="[#ffffff]✗[/]  ")
            input_bar.enable()
        except Exception:
            pass

    def create_progress_context(self) -> ProgressContext:
        """Create progress context for external use."""
        return ProgressContext(
            on_progress=self._on_progress,
            on_stage_complete=self._on_stage_complete,
        )

    def get_result(self) -> dict | None:
        """Get the selection result."""
        return self._result


# =============================================================================
# Entry Points
# =============================================================================


def run_tui(process_callback: Callable | None = None) -> dict | None:
    """
    Run the full TUI experience.

    Args:
        process_callback: Function to call for processing. Should accept:
            - input_path: str
            - transform_type: str
            - progress_callback: Callable
            - stage_callback: Callable

    Returns:
        Result dict or None if cancelled.
    """
    app = RegenderTUI(process_callback=process_callback)
    app.run()
    return app.get_result()


def run_selection() -> dict | None:
    """Run selection only (no processing), return result for external processing."""
    app = RegenderTUI(process_callback=None)
    app.run()
    return app.get_result()

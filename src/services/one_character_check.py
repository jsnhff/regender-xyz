"""Checking a book in which one character changed gender.

The whole-cast check asks what share of the gendered words changed. Here that
number means nothing: one person changed, and nearly every "she" in the book is
somebody else's. The question turns inside out. Every paragraph should be the
author's, word for word, except where it concerns this one character -- so the
check reads every difference between the source and the result and asks what
kind of difference it is.

    asked for        her name, her pronouns, her title, the words for what she
                     is to other people (daughter, sister), and a name put in
                     where two people have become "he" and the sentence no
                     longer says which
    to restore       punctuation the model changed in passing
    to read          a group rewritten around her ("five daughters" -> "four
                     daughters and a son"): probably right, worth a look
                     a word nobody asked to change ("pretty" -> "handsome")
                     a word turned the other way ("slighted by other men" ->
                     "by the ladies"): somebody else regendered to make room
                     a group word left standing that may include her
    wrong            her old name still printed, or a new name nobody chose

Found by measuring a whole Pride and Prejudice in which a model was asked to
change Elizabeth Bennet alone. Of 2,053 paragraphs it returned 1,087 exactly
as written and changed 966; among those were about thirty group words missed,
and eighty-nine changes nobody had asked for. It returned all of them with the
same confidence. This is the part that tells them apart.

One thing it cannot tell: whose pronoun a pronoun is. "Miss Lucas defied her
friend" -> "his friend" is the right kind of change made to the wrong person,
and nothing but reading finds it. The report says so, every time.
"""

from __future__ import annotations

import copy
import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from src.services.qc_service import (
    AUTO_FIXABLE,
    NEEDS_REVIEW,
    STRUCTURAL,
    ChapterReport,
    Finding,
    QCReport,
    _excerpt,
    _text_of,
)

FEMALE, MALE = "female", "male"

# Kinds of difference that are what was asked for.
NAME = "name"
PRONOUN = "pronoun"
TITLE = "title"
KIN = "kin"
CLARIFYING_NAME = "clarifying_name"
ASKED_FOR = frozenset({NAME, PRONOUN, TITLE, KIN, CLARIFYING_NAME})

# And the kinds that are findings.
PUNCTUATION = "punctuation_changed"
GROUP = "group_rewritten"
UNASKED = "changed_unasked"
REVERSED = "changed_the_other_way"
WRONG_NAME = "named_what_nobody_chose"
OLD_NAME_LEFT = "old_name_left"
GROUP_WORD_LEFT = "group_word_left"
SHAPE = "shape_differs"

_PRONOUNS = {
    (FEMALE, MALE): {
        ("she", "he"),
        ("her", "his"),
        ("her", "him"),
        ("hers", "his"),
        ("herself", "himself"),
    },
    (MALE, FEMALE): {
        ("he", "she"),
        ("his", "her"),
        ("him", "her"),
        ("his", "hers"),
        ("himself", "herself"),
    },
}
_ANY_PRONOUN = frozenset(
    [
        "he",
        "him",
        "his",
        "himself",
        "she",
        "her",
        "hers",
        "herself",
        "they",
        "them",
        "their",
        "theirs",
        "themselves",
    ]
)
_TITLES = {
    FEMALE: frozenset({"miss", "mrs", "ms", "madam", "ma’am", "ma'am", "lady"}),
    MALE: frozenset({"mr", "sir", "master", "lord"}),
}
# Collectives that may count her among them. Plural on purpose: "her sister" is
# one person and either is her or is not; "her sisters" is where the arithmetic
# goes wrong.
_GROUPS = {
    FEMALE: frozenset(
        [
            "daughters",
            "sisters",
            "girls",
            "ladies",
            "women",
            "nieces",
            "females",
            "misses",
            "granddaughters",
        ]
    ),
    MALE: frozenset(
        ["sons", "brothers", "boys", "gentlemen", "men", "nephews", "males", "grandsons"]
    ),
}
_CURLY = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "—": "--", "–": "-", "…": "..."})
_EDGE = re.compile(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$")
_POSSESSIVE = re.compile(r"['’]s$")
# A written word. A dash joins two of them without a space -- "window--she
# looked--she saw" -- and read as one word that is a change to "window--she",
# which is no word anyone was asked about. So a dash is a token of its own.
_TOKEN = re.compile(r"--+|\u2014|(?:(?!--)[^\s\u2014])+")
_DASH = re.compile(r"^(?:--+|\u2014)$")


def _tokens(text: str) -> list[tuple[str, tuple[int, int]]]:
    return [(m.group(), m.span()) for m in _TOKEN.finditer(text)]


def _words(text: str) -> list[str]:
    return [token for token, _span in _tokens(text) if not _DASH.match(token)]


@dataclass(frozen=True)
class OneCharacter:
    """Who changes, and into whom.

    ``forms`` maps every form of her own name the book prints to what replaces
    it: ``{"Elizabeth": "Elijah", "Lizzy": "Eli", "Eliza": "Eli"}``.

    A form of more than one word is a title with the family's surname, for the
    times it means her: ``{"Miss Bennet": "Mr. Elijah"}``. That exchange is
    accepted wherever it is made, and the phrase left standing is never
    reported, because "Miss Bennet" is her elder sister far more often than it
    is her and nothing here can tell which. Given names are hers alone, so one
    of those left standing is always a miss.
    """

    name: str
    forms: dict[str, str]
    was: str = FEMALE
    becomes: str = MALE

    def new_form(self, word: str) -> str | None:
        """What one written word of hers becomes, as bare lower-case words."""
        for old, new in self.forms.items():
            if _phrase(old) == word:
                return _phrase(new)
        return None

    @property
    def given_forms(self) -> dict[str, str]:
        return {old: new for old, new in self.forms.items() if " " not in old.strip()}


@dataclass
class OneCharacterReport(QCReport):
    """A QC report, with the numbers that mean something for one character."""

    paragraphs: int = 0
    untouched: int = 0
    changes: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = super().to_dict()
        out.pop("coverage", None)  # the share of gendered words changed: no meaning here
        out["one_character"] = {
            "paragraphs": self.paragraphs,
            "returned_exactly_as_written": self.untouched,
            "changed": self.paragraphs - self.untouched,
            "changes_by_kind": dict(self.changes),
        }
        return out


def _gendered_words() -> dict[str, frozenset]:
    """Words that say what someone is, by gender, from the transform's own maps.

    Membership, not pairing: the map turns "lady" into "lord" and a model
    writing "gentleman" is not wrong, so a change counts as one of these when
    the word it left was of the old gender and the word it arrived at is of
    the new.
    """
    from src.services.transform_service import TransformService

    to_male = TransformService._TERM_MAPS.get("all_male", {})
    to_female = TransformService._TERM_MAPS.get("all_female", {})
    plain = lambda words: frozenset(w.rstrip(".").lower() for w in words if " " not in w)  # noqa: E731
    return {
        FEMALE: plain(to_male) | plain(to_female.values()) | {"gentlewoman"},
        MALE: plain(to_female) | plain(to_male.values()) | {"gentleman", "gentlemen"},
    }


def _core(token: str) -> str:
    """A written word as the thing it is: no quotes, no comma, no possessive."""
    word = _EDGE.sub("", token.replace("_", ""))
    return _POSSESSIVE.sub("", word).lower()


def _is_a_name(token: str) -> bool:
    word = _EDGE.sub("", token.replace("_", ""))
    return bool(word) and word[0].isupper() and _core(token) not in _ANY_PRONOUN


def _phrase(text: str) -> str:
    """Words as bare lower-case words: "“Miss Bennet," and "Miss Bennet" agree."""
    return " ".join(core for core in (_core(t) for t in _words(text)) if core)


def classify(before: str, after: str, who: OneCharacter, gendered: dict | None = None) -> str:
    """What kind of difference turning ``before`` into ``after`` is."""
    gendered = gendered or _gendered_words()
    if before.translate(_CURLY) == after.translate(_CURLY):
        return PUNCTUATION
    old, new = _words(before), _words(after)
    # The whole stretch as one of her names: "Miss Bennet," -> "Mr. Elijah,".
    whole = who.new_form(_phrase(before))
    if whole is not None and " " in _phrase(before):
        return NAME if _phrase(after) == whole else WRONG_NAME
    pronouns = _PRONOUNS[(who.was, who.becomes)]
    back = _PRONOUNS[(who.becomes, who.was)]
    kinds: set[str] = set()
    clean = len(old) == len(new) and bool(old)
    if clean:
        for b, a in zip(old, new):
            cb, ca = _core(b), _core(a)
            if cb == ca:
                continue
            expected = who.new_form(cb)
            if expected is not None:
                kinds.add(NAME if ca == expected else WRONG_NAME)
            elif (cb, ca) in pronouns:
                kinds.add(PRONOUN)
            elif cb in _TITLES[who.was] and ca in _TITLES[who.becomes]:
                kinds.add(TITLE)
            elif cb in gendered[who.was] and ca in gendered[who.becomes]:
                kinds.add(KIN)
            elif cb in _ANY_PRONOUN and _is_a_name(a):
                kinds.add(CLARIFYING_NAME)
            elif (cb, ca) in back or (cb in gendered[who.becomes] and ca in gendered[who.was]):
                # A man made a woman in a book where one woman became a man:
                # someone else has been regendered to make room for her.
                return REVERSED
            else:
                clean = False
                break
    if WRONG_NAME in kinds:
        return WRONG_NAME
    if clean and kinds:
        for kind in (NAME, CLARIFYING_NAME, TITLE, KIN, PRONOUN):
            if kind in kinds:
                return kind
    if clean and not kinds:
        return PUNCTUATION  # words agree once quotes, commas and case are set aside

    # Not a word-for-word exchange. Her name dropped or replaced by something
    # nobody chose is the serious case; a rewrite that turns on a word for what
    # people are is a group being recounted around her; anything else is the
    # model editing.
    cores_old, cores_new = [_core(t) for t in old], [_core(t) for t in new]
    for word in cores_old:
        expected = who.new_form(word)
        if expected is not None and expected not in cores_new:
            return WRONG_NAME
    # Words of the new gender taken out and words of the old put in, with none
    # of hers among them: "other men" -> "the ladies".
    hers = gendered[who.was] | _GROUPS[who.was] | _TITLES[who.was]
    theirs = gendered[who.becomes] | _GROUPS[who.becomes] | _TITLES[who.becomes]
    if (
        any(w in theirs for w in cores_old)
        and any(w in hers for w in cores_new)
        and not any(w in hers for w in cores_old)
    ):
        return REVERSED
    turning_on = (
        gendered[FEMALE]
        | gendered[MALE]
        | _TITLES[FEMALE]
        | _TITLES[MALE]
        | {"children", "child"}
        | {new.lower() for new in who.forms.values()}
    )
    if any(word in turning_on for word in cores_old + cores_new):
        return GROUP
    return UNASKED


def _differences(source: str, output: str) -> list[tuple]:
    """Each stretch that differs: (before, after, token index in output, span in output).

    ``before`` and ``after`` are cut from the two texts exactly as they stand,
    so what is reported, and what a repair puts back, is what was written.
    """
    old, new = _tokens(source), _tokens(output)
    out = []
    matcher = difflib.SequenceMatcher(a=[t for t, _ in old], b=[t for t, _ in new], autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        before = source[old[i1][1][0] : old[i2 - 1][1][1]] if i2 > i1 else ""
        if j2 > j1:
            span = (new[j1][1][0], new[j2 - 1][1][1])
        else:  # something removed: point at where it was
            at = new[j1][1][0] if j1 < len(new) else len(output)
            span = (at, at)
        out.append((before, output[span[0] : span[1]], j1, span))
    return out


def _judge(source: str, output: str, who: OneCharacter, gendered: dict) -> list[tuple]:
    """Every difference in one paragraph with its kind: (kind, before, after, span)."""
    judged = [
        [classify(before, after, who, gendered), before, after, at, span]
        for before, after, at, span in _differences(source, output)
    ]
    # A rewrite of a group comes back as several stretches: "one of her
    # sisters" -> "her brother" is "one of" removed and "sisters" exchanged.
    # A stray edit beside a group or kin change is part of that rewrite.
    for i, item in enumerate(judged):
        if item[0] != UNASKED:
            continue
        for j in (i - 1, i + 1):
            if (
                0 <= j < len(judged)
                and judged[j][0] in (GROUP, KIN)
                and abs(judged[j][3] - item[3]) <= 3
            ):
                item[0] = GROUP
    return [(kind, before, after, span) for kind, before, after, _at, span in judged]


def check_one_character(source: dict, output: dict, who: OneCharacter) -> OneCharacterReport:
    """Compare a one-character result with its source, paragraph by paragraph."""
    gendered = _gendered_words()
    report = OneCharacterReport(transform_type="one_character")
    report.not_checked["whose pronoun"] = (
        "A pronoun given to the wrong person is the right kind of change made to the "
        "wrong word, and reads no differently here. Only a reader can tell."
    )
    counts: Counter = Counter()
    old_forms = re.compile(
        r"(?<![A-Za-z])("
        + "|".join(re.escape(f) for f in sorted(who.given_forms, key=len, reverse=True))
        + r")(?![A-Za-z])"
    )
    group_left = re.compile(
        r"(?<![A-Za-z])(" + "|".join(sorted(_GROUPS[who.was])) + r")(?![A-Za-z])", re.IGNORECASE
    )
    new_names = re.compile(
        r"(?<![A-Za-z])("
        + "|".join(re.escape(n) for n in sorted(set(who.forms.values()), key=len, reverse=True))
        + r")(?![A-Za-z])"
    )

    chapters_in, chapters_out = source.get("chapters", []), output.get("chapters", [])
    if len(chapters_in) != len(chapters_out):
        report.findings.append(
            Finding(
                STRUCTURAL,
                SHAPE,
                0,
                -1,
                f"the source has {len(chapters_in)} chapters and the result {len(chapters_out)}",
            )
        )
    for index, (chapter_in, chapter_out) in enumerate(zip(chapters_in, chapters_out)):
        number = chapter_in.get("number") or index + 1
        paragraphs_in = chapter_in.get("paragraphs", [])
        paragraphs_out = chapter_out.get("paragraphs", [])
        chapter = ChapterReport(
            number=number, title=chapter_in.get("title", ""), paragraphs=len(paragraphs_in)
        )
        report.chapters.append(chapter)
        if len(paragraphs_in) != len(paragraphs_out):
            chapter.findings.append(
                Finding(
                    STRUCTURAL,
                    SHAPE,
                    number,
                    -1,
                    f"{len(paragraphs_in)} paragraphs in the source, "
                    f"{len(paragraphs_out)} in the result; not compared",
                )
            )
            continue

        for at, (para_in, para_out) in enumerate(zip(paragraphs_in, paragraphs_out)):
            src, out = _text_of(para_in), _text_of(para_out)
            report.paragraphs += 1
            rewritten: list[tuple[int, int]] = []
            if src == out:
                report.untouched += 1
            else:
                for kind, before, after, span in _judge(src, out, who, gendered):
                    counts[kind] += 1
                    if kind in ASKED_FOR:
                        continue
                    said = f'"{before}" became "{after}"' if before and after else ""
                    said = said or (f'"{after}" was added' if after else f'"{before}" was removed')
                    common = {
                        "chapter": number,
                        "paragraph": at,
                        "excerpt": _excerpt(out, span[0]),
                        "term": after,
                        "offset": span[0],
                    }
                    if kind == PUNCTUATION:
                        chapter.findings.append(
                            Finding(
                                AUTO_FIXABLE,
                                kind,
                                detail=f"{said}: punctuation only, the author's can be restored",
                                suggestion=before,
                                **common,
                            )
                        )
                    elif kind == WRONG_NAME:
                        chapter.findings.append(
                            Finding(
                                STRUCTURAL,
                                kind,
                                detail=f"{said}, which is not the name that was chosen",
                                **common,
                            )
                        )
                    elif kind == REVERSED:
                        chapter.findings.append(
                            Finding(
                                NEEDS_REVIEW,
                                kind,
                                detail=(
                                    f"{said}: that is someone else changed, the other way; "
                                    "the author's words are the suggestion"
                                ),
                                suggestion=before,
                                **common,
                            )
                        )
                    elif kind == GROUP:
                        rewritten.append(span)
                        chapter.findings.append(
                            Finding(
                                NEEDS_REVIEW,
                                kind,
                                detail=f"{said}: a group recounted; check it is still true",
                                **common,
                            )
                        )
                    else:
                        chapter.findings.append(
                            Finding(
                                NEEDS_REVIEW,
                                kind,
                                detail=f"{said}; nobody asked for that word to change",
                                suggestion=before,
                                **common,
                            )
                        )

            for match in old_forms.finditer(out):
                chapter.findings.append(
                    Finding(
                        STRUCTURAL,
                        OLD_NAME_LEFT,
                        number,
                        at,
                        f'"{match.group(1)}" is still printed',
                        excerpt=_excerpt(out, match.start()),
                        term=match.group(1),
                        offset=match.start(),
                        suggestion=who.forms[match.group(1)],
                    )
                )
            there = bool(new_names.search(out))
            for match in group_left.finditer(out):
                # Inside a rewrite already reported, or right beside one, it is
                # that rewrite: "The girls and their brother" is one recount,
                # and "girls" in it is not a word that was missed.
                if any(start - 40 <= match.start() < end + 40 for start, end in rewritten):
                    continue
                where = "and names this character" if there else "and does not name this character"
                chapter.findings.append(
                    Finding(
                        NEEDS_REVIEW,
                        GROUP_WORD_LEFT,
                        number,
                        at,
                        f'"{match.group(1)}" stands as written, {where}: does it count them?',
                        excerpt=_excerpt(out, match.start()),
                        term=match.group(1),
                        offset=match.start(),
                    )
                )
    report.changes = dict(counts)
    return report


def restore_punctuation(source: dict, output: dict, who: OneCharacter) -> tuple[dict, int]:
    """Put the author's punctuation back wherever only punctuation was changed.

    Deterministic, and never touches a word: a curly apostrophe the model
    straightened is restored and nothing else in the paragraph moves. Returns
    the repaired book and how many places were restored.
    """
    gendered = _gendered_words()
    repaired = copy.deepcopy(output)
    restored = 0
    pairs = zip(source.get("chapters", []), repaired.get("chapters", []))
    for chapter_in, chapter_out in pairs:
        paragraphs_in = chapter_in.get("paragraphs", [])
        paragraphs_out = chapter_out.get("paragraphs", [])
        if len(paragraphs_in) != len(paragraphs_out):
            continue
        for at, (para_in, para_out) in enumerate(zip(paragraphs_in, paragraphs_out)):
            src, out = _text_of(para_in), _text_of(para_out)
            if src == out:
                continue
            fixes = [
                (span, before)
                for kind, before, _after, span in _judge(src, out, who, gendered)
                if kind == PUNCTUATION and span[1] > span[0]
            ]
            if not fixes:
                continue
            for (start, end), before in sorted(fixes, reverse=True):
                out = out[:start] + before + out[end:]
                restored += 1
            paragraphs_out[at] = (
                out if isinstance(para_out, str) else {**para_out, "sentences": [out]}
            )
    return repaired, restored

"""Checking a book in which one character changed gender.

Every case here is a line from a real run: a whole Pride and Prejudice in
which a model was asked to change Elizabeth Bennet alone, and nothing was run
after it. It returned 1,087 of 2,053 paragraphs exactly as written and changed
966, right and wrong with the same confidence. These are the differences the
check has to tell apart.
"""

import pytest

from src.services.one_character_check import (
    CLARIFYING_NAME,
    GROUP,
    GROUP_WORD_LEFT,
    KIN,
    NAME,
    OLD_NAME_LEFT,
    PRONOUN,
    PUNCTUATION,
    REVERSED,
    SHAPE,
    TITLE,
    UNASKED,
    WRONG_NAME,
    OneCharacter,
    check_one_character,
    classify,
    restore_punctuation,
)
from src.services.qc_service import AUTO_FIXABLE, NEEDS_REVIEW, STRUCTURAL

ELIJAH = OneCharacter(
    "Elizabeth Bennet",
    {
        "Elizabeth": "Elijah",
        "Lizzy": "Eli",
        "Eliza": "Eli",
        "Miss Bennet": "Mr. Elijah",
    },
)


def book(*chapters):
    return {
        "chapters": [
            {
                "number": n,
                "title": f"Chapter {n}",
                "paragraphs": [{"sentences": [p]} for p in paras],
            }
            for n, paras in enumerate(chapters, 1)
        ]
    }


def check(source, output, who=ELIJAH):
    return check_one_character(book([source]), book([output]), who)


def kinds(report):
    return [f.kind for f in report.all_findings]


class TestWhatWasAskedFor:
    """None of these is a finding. They are the transform doing its job."""

    @pytest.mark.parametrize(
        "before, after, kind",
        [
            ("Elizabeth", "Elijah", NAME),
            ("Elizabeth,", "Elijah,", NAME),
            ("Elizabeth’s", "Elijah’s", NAME),
            ("“Lizzy,”", "“Eli,”", NAME),
            ("Eliza!", "Eli!", NAME),
            ("she", "he", PRONOUN),
            ("“She", "“He", PRONOUN),
            ("her", "his", PRONOUN),
            ("her;", "him;", PRONOUN),
            ("_her_", "_him_", PRONOUN),
            ("hers.", "his.", PRONOUN),
            ("herself, she", "himself, he", PRONOUN),
            ("sister", "brother", KIN),
            ("daughter", "son", KIN),
            ("lady", "gentleman", KIN),
            ("Miss Eliza", "Mr. Eli", NAME),
            ("sister Elizabeth,", "brother Elijah,", NAME),
        ],
    )
    def test_her_names_pronouns_and_kin(self, before, after, kind):
        assert classify(before, after, ELIJAH) == kind

    def test_a_title_on_its_own(self):
        assert classify("Miss", "Mr.", ELIJAH) == TITLE

    def test_the_family_title_when_it_means_her(self):
        """Lady Catherine's "Miss Bennet" is Elizabeth. The plan says what that becomes."""
        assert classify("“Miss Bennet,", "“Mr. Elijah,", ELIJAH) == NAME

    def test_a_name_put_in_where_two_people_became_he(self):
        """ "He repeated the question": Darcy or Elijah? Jason's ruling: name them."""
        assert classify("He", "Darcy", ELIJAH) == CLARIFYING_NAME
        assert classify("her", "Elijah", ELIJAH) == CLARIFYING_NAME
        assert classify("her he", "Elijah, Darcy", ELIJAH) == CLARIFYING_NAME
        assert classify("his", "Bingley’s", ELIJAH) == CLARIFYING_NAME

    def test_words_joined_by_a_dash_are_read_apart(self):
        """ "window--she looked--she saw" is two pronouns, not a word nobody knows."""
        report = check(
            "She went to the window--she looked--she saw Mr. Darcy.",
            "He went to the window--he looked--he saw Mr. Darcy.",
        )
        assert kinds(report) == [] and report.changes == {PRONOUN: 3}

    def test_a_whole_paragraph_of_them_is_clean(self):
        report = check(
            "Elizabeth listened in silence; with less pliancy of temper than her sister, "
            "and a judgment unassailed by any attention to herself, she was not convinced.",
            "Elijah listened in silence; with less pliancy of temper than his sister, "
            "and a judgment unassailed by any attention to himself, he was not convinced.",
        )
        assert kinds(report) == []
        # Counted by stretch: "herself, she" is one change of two words.
        assert report.changes == {NAME: 1, PRONOUN: 2}


class TestWhatIsAFinding:
    def test_a_paragraph_untouched_is_counted_and_nothing_more(self):
        report = check("Mr. Bennet made no answer.", "Mr. Bennet made no answer.")
        assert (report.paragraphs, report.untouched, kinds(report)) == (1, 1, [])

    def test_her_old_name_left_standing_is_wrong(self):
        report = check("Jane and Elizabeth were alone.", "Jane and Elizabeth were alone.")
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind) == (STRUCTURAL, OLD_NAME_LEFT)
        assert (finding.term, finding.suggestion) == ("Elizabeth", "Elijah")

    def test_the_family_title_left_standing_is_not(self):
        """ "Miss Bennet" is Jane far more often than it is her."""
        report = check("Miss Bennet was admired.", "Miss Bennet was admired.")
        assert kinds(report) == []

    def test_a_name_nobody_chose_is_wrong(self):
        report = check("Elizabeth smiled.", "Edward smiled.")
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind) == (STRUCTURAL, WRONG_NAME)

    def test_a_word_nobody_asked_to_change(self):
        """Jason's ruling: descriptions stay as the author wrote them."""
        report = check(
            "Mr. Darcy had scarcely allowed her to be pretty.",
            "Mr. Darcy had scarcely allowed him to be handsome.",
        )
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind) == (NEEDS_REVIEW, UNASKED)
        assert (finding.term, finding.suggestion) == ("handsome.", "pretty.")

    def test_a_word_removed_is_a_word_changed(self):
        report = check(
            "your fair partner does not disgrace you", "your partner does not disgrace you"
        )
        (finding,) = report.all_findings
        assert finding.kind == UNASKED and finding.suggestion == "fair"
        assert '"fair" was removed' in finding.detail

    @pytest.mark.parametrize(
        "source, output",
        [
            (
                "If there were but such another man for you!",
                "If there were but such another woman for you!",
            ),
            ("you will never get a husband at all", "you will never get a wife at all"),
            (
                "young ladies who are slighted by other men.",
                "young men who are slighted by the ladies.",
            ),
            ("she would have been his only choice", "he would have been her only choice"),
        ],
    )
    def test_someone_else_changed_the_other_way(self, source, output):
        """Jason's ruling: the romance stays as written. These undo it."""
        report = check(source, output)
        reversed_ = [f for f in report.all_findings if f.kind == REVERSED]
        assert len(reversed_) == 1, kinds(report)
        assert reversed_[0].severity == NEEDS_REVIEW
        assert reversed_[0].suggestion in source

    @pytest.mark.parametrize(
        "source, output",
        [
            (
                "with the assistance of her five daughters, could ask",
                "with the assistance of her four daughters and son, could ask",
            ),
            (
                "The girls stared at their father.",
                "The girls and their brother stared at their father.",
            ),
            (
                "When a woman has five grown-up daughters,",
                "When a woman has five grown-up children,",
            ),
            ("there is one of her sisters sitting down", "there is her brother sitting down"),
            ("the Miss Bennets should meet", "the young Bennets should meet"),
        ],
    )
    def test_a_group_recounted_around_her_is_to_be_read(self, source, output):
        report = check(source, output)
        assert set(kinds(report)) == {GROUP}, kinds(report)
        assert all(f.severity == NEEDS_REVIEW for f in report.all_findings)

    def test_a_group_word_left_standing_may_count_her(self):
        """The commonest miss: about thirty in the book."""
        report = check(
            "Not a word passed between the sisters concerning Bingley; but Elizabeth went to bed.",
            "Not a word passed between the sisters concerning Bingley; but Elijah went to bed.",
        )
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind, finding.term) == (
            NEEDS_REVIEW,
            GROUP_WORD_LEFT,
            "sisters",
        )
        assert "names this character" in finding.detail

    def test_a_group_word_inside_a_rewrite_is_not_reported_twice(self):
        report = check("her five daughters,", "her four daughters and son,")
        assert kinds(report) == [GROUP]

    def test_one_sister_is_not_a_group(self):
        report = check("Jane wrote to her sister.", "Jane wrote to her sister.")
        assert kinds(report) == []


class TestPunctuation:
    SOURCE = "“It is Mr. Darcy’s,” said Elizabeth--and Jane agreed."
    OUTPUT = "“It is Mr. Darcy's,” said Elijah--and Jane agreed."

    def test_a_straightened_apostrophe_can_be_put_back(self):
        report = check(self.SOURCE, self.OUTPUT)
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind) == (AUTO_FIXABLE, PUNCTUATION)
        assert (finding.term, finding.suggestion) == ("Darcy's,”", "Darcy’s,”")

    def test_restoring_it_moves_nothing_else(self):
        source, output = book([self.SOURCE]), book([self.OUTPUT])
        repaired, restored = restore_punctuation(source, output, ELIJAH)
        assert restored == 1
        assert repaired["chapters"][0]["paragraphs"][0]["sentences"] == [
            "“It is Mr. Darcy’s,” said Elijah--and Jane agreed."
        ]
        assert output["chapters"][0]["paragraphs"][0]["sentences"] == [self.OUTPUT], (
            "edited in place"
        )
        assert kinds(check_one_character(source, repaired, ELIJAH)) == []

    def test_a_paragraph_with_nothing_to_restore_is_left_exactly(self):
        source = book(["She   smiled,  and Elizabeth spoke."])
        output = book(["He   smiled,  and Elijah spoke."])
        repaired, restored = restore_punctuation(source, output, ELIJAH)
        assert restored == 0 and repaired == output


class TestTheShapeOfTheBook:
    def test_a_missing_chapter_is_said(self):
        report = check_one_character(book(["One."], ["Two."]), book(["One."]), ELIJAH)
        assert [(f.severity, f.kind) for f in report.findings] == [(STRUCTURAL, SHAPE)]

    def test_a_chapter_of_another_length_is_said_and_not_compared(self):
        report = check_one_character(book(["One.", "Elizabeth."]), book(["One."]), ELIJAH)
        (finding,) = report.all_findings
        assert (finding.severity, finding.kind) == (STRUCTURAL, SHAPE)
        assert "not compared" in finding.detail


class TestWhatItSaysAboutItself:
    def test_it_always_says_what_it_cannot_tell(self):
        """ "Miss Lucas defied her friend" -> "his friend": right kind, wrong person."""
        report = check("Miss Lucas defied her friend.", "Miss Lucas defied his friend.")
        assert kinds(report) == [], "it has no way to know, and must not pretend to"
        assert "whose pronoun" in report.not_checked
        assert report.complete is False

    def test_the_report_counts_what_means_something_here(self):
        report = check_one_character(
            book(["Mr. Bennet read.", "Elizabeth smiled at her sister."]),
            book(["Mr. Bennet read.", "Elijah smiled at his sister."]),
            ELIJAH,
        )
        summary = report.to_dict()
        assert summary["one_character"] == {
            "paragraphs": 2,
            "returned_exactly_as_written": 1,
            "changed": 1,
            "changes_by_kind": {NAME: 1, PRONOUN: 1},
        }
        assert "coverage" not in summary, "a share of gendered words changed means nothing here"
        assert summary["transform_type"] == "one_character"


class TestTheOtherDirection:
    """A man becoming a woman is the same check with the pairs turned round."""

    DARCY = OneCharacter(
        "Fitzwilliam Darcy", {"Fitzwilliam": "Frances"}, was="male", becomes="female"
    )

    @pytest.mark.parametrize(
        "before, after, kind",
        [
            ("he", "she", PRONOUN),
            ("him", "her", PRONOUN),
            ("his", "her", PRONOUN),
            ("his.", "hers.", PRONOUN),
            ("himself", "herself", PRONOUN),
            ("Fitzwilliam", "Frances", NAME),
            ("Mr.", "Miss", TITLE),
            ("brother", "sister", KIN),
            ("nephew", "niece", KIN),
        ],
    )
    def test_his_names_pronouns_and_kin(self, before, after, kind):
        assert classify(before, after, self.DARCY) == kind

    def test_a_woman_made_a_man_is_the_other_way_now(self):
        assert classify("she", "he", self.DARCY) == REVERSED

    def test_his_group_words_are_the_ones_watched(self):
        report = check(
            "The gentlemen rose with Fitzwilliam.", "The gentlemen rose with Frances.", self.DARCY
        )
        assert kinds(report) == [GROUP_WORD_LEFT]

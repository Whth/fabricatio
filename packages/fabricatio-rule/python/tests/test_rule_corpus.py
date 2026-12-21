"""Tests for the article-to-pairs corpus builder (masked-tail continuation pairs)."""

from collections.abc import Generator
from dataclasses import dataclass, field

import pytest
from fabricatio_core.rust import TEMPLATE_MANAGER
from fabricatio_mock.models.mock_role import LLMTestRole
from fabricatio_mock.utils import setup_dummy_responses
from fabricatio_rule import corpus as corpus_module
from fabricatio_rule.capabilities import corpus as capability_module
from fabricatio_rule.capabilities.corpus import ArticleCorpus
from fabricatio_rule.corpus import pairs_from_article, split_paragraphs


@dataclass
class _RecordingTemplates:
    """Captures the template render calls made through the corpus modules."""

    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def render_template(self, name: str, data: dict[str, str]) -> str:
        """Record one render call and return a marker question exposing the prefix."""
        self.calls.append((name, data))
        return f"PROMPT[{data.get('prefix', '')}]"


class CorpusRole(LLMTestRole, ArticleCorpus):
    """A test role carrying the article corpus capability against the dummy LLM group."""

    llm_no_cache: bool | None = True
    llm_no_store: bool | None = True


@pytest.fixture
def corpus_role() -> CorpusRole:
    """Build an article-corpus role isolated from the shared cache."""
    return CorpusRole(name="writer", description="test")


@pytest.fixture
def recording_templates() -> Generator[_RecordingTemplates, None, None]:
    """Swap the corpus module's template manager for a recorder, then restore it."""
    recorder = _RecordingTemplates()
    original = corpus_module.TEMPLATE_MANAGER
    corpus_module.TEMPLATE_MANAGER = recorder
    try:
        yield recorder
    finally:
        corpus_module.TEMPLATE_MANAGER = original


def test_split_paragraphs_handles_blank_lines_and_crlf() -> None:
    """Paragraphs are stripped blocks separated by one or more blank lines."""
    article = "  First para.\r\n\r\nSecond para.\n  \nThird para.  "
    assert split_paragraphs(article) == ["First para.", "Second para.", "Third para."]


def test_split_paragraphs_keeps_single_newlines_inside_a_block() -> None:
    """A text without blank lines is a single paragraph, not split."""
    assert split_paragraphs("Line one\nline two") == ["Line one\nline two"]


def test_pairs_from_article_slides_every_boundary(recording_templates: _RecordingTemplates) -> None:
    """Each boundary yields a question over the whole exposed prefix and the next paragraph as answer."""
    article = "P1.\n\nP2.\n\nP3."

    pairs = pairs_from_article(article)

    assert [pair.good_answer for pair in pairs] == ["P2.", "P3."]
    assert [pair.question for pair in pairs] == ["PROMPT[P1.]", "PROMPT[P1.\n\nP2.]"]
    assert all(pair.bad_answer is None for pair in pairs)
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "P1.", "brief": ""}),
        ("built-in/continue_writing", {"prefix": "P1.\n\nP2.", "brief": ""}),
    ]


def test_pairs_from_article_limits_context_to_trailing_paragraphs(
    recording_templates: _RecordingTemplates,
) -> None:
    """`context_paragraphs` exposes only the trailing paragraphs of the prefix."""
    pairs = pairs_from_article("P1.\n\nP2.\n\nP3.\n\nP4.", context_paragraphs=2)

    assert [pair.question for pair in pairs] == ["PROMPT[P1.]", "PROMPT[P1.\n\nP2.]", "PROMPT[P2.\n\nP3.]"]
    assert [pair.good_answer for pair in pairs] == ["P2.", "P3.", "P4."]


def test_pairs_from_article_skips_short_next_paragraphs(recording_templates: _RecordingTemplates) -> None:
    """Boundaries whose next paragraph is shorter than `min_answer_chars` are skipped."""
    article = "Intro sentence long enough.\n\n# Heading\n\nBody paragraph that is longer."

    pairs = pairs_from_article(article, min_answer_chars=20)

    assert [pair.good_answer for pair in pairs] == ["Body paragraph that is longer."]
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "Intro sentence long enough.\n\n# Heading", "brief": ""})
    ]


def test_pairs_from_article_samples_evenly_when_capped(recording_templates: _RecordingTemplates) -> None:
    """`max_pairs` keeps both ends and spreads the picked boundaries evenly."""
    article = "\n\n".join(f"P{index}." for index in range(1, 7))

    pairs = pairs_from_article(article, max_pairs=3)

    assert [pair.good_answer for pair in pairs] == ["P2.", "P4.", "P6."]


def test_pairs_from_article_rejects_nonpositive_context(recording_templates: _RecordingTemplates) -> None:
    """context_paragraphs must be at least 1 when given."""
    with pytest.raises(ValueError, match="context_paragraphs"):
        pairs_from_article("P1.\n\nP2.", context_paragraphs=0)


def test_pairs_from_article_needs_two_paragraphs(recording_templates: _RecordingTemplates) -> None:
    """A text with a single paragraph yields no pairs and renders nothing."""
    assert pairs_from_article("Only one paragraph, no newline in sight.") == []
    assert recording_templates.calls == []


def test_pairs_from_article_accepts_explicit_template(recording_templates: _RecordingTemplates) -> None:
    """An explicit template name overrides the configured default."""
    pairs = pairs_from_article("P1.\n\nP2.", template="custom/continuation")

    assert pairs[0].question == "PROMPT[P1.]"
    assert recording_templates.calls == [("custom/continuation", {"prefix": "P1.", "brief": ""})]


@pytest.fixture
def capability_templates() -> Generator[_RecordingTemplates, None, None]:
    """Swap the capability module's template manager for a recorder, then restore it."""
    recorder = _RecordingTemplates()
    original = capability_module.TEMPLATE_MANAGER
    capability_module.TEMPLATE_MANAGER = recorder
    try:
        yield recorder
    finally:
        capability_module.TEMPLATE_MANAGER = original


def test_pairs_from_article_places_brief_at_the_head(recording_templates: _RecordingTemplates) -> None:
    """With a brief, the prefix-less opening pair comes first, then every boundary pair."""
    pairs_from_article("P1.\n\nP2.\n\nP3.", brief="Write an essay about X.")

    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "", "brief": "Write an essay about X."}),
        ("built-in/continue_writing", {"prefix": "P1.", "brief": "Write an essay about X."}),
        ("built-in/continue_writing", {"prefix": "P1.\n\nP2.", "brief": "Write an essay about X."}),
    ]


def test_pairs_from_article_opening_pair_answers_the_bare_brief(recording_templates: _RecordingTemplates) -> None:
    """The opening pair exposes only the bare brief and takes paragraph 1 as the answer."""
    pairs = pairs_from_article("P1.\n\nP2.", brief="Write an essay about X.")

    assert [pair.good_answer for pair in pairs] == ["P1.", "P2."]
    assert recording_templates.calls[0] == (
        "built-in/continue_writing",
        {"prefix": "", "brief": "Write an essay about X."},
    )


def test_pairs_from_article_opening_skipped_when_disabled(recording_templates: _RecordingTemplates) -> None:
    """`include_opening=False` drops the prefix-less opening pair."""
    pairs = pairs_from_article("P1.\n\nP2.", brief="Write an essay about X.", include_opening=False)

    assert [pair.good_answer for pair in pairs] == ["P2."]
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "P1.", "brief": "Write an essay about X."})
    ]


def test_pairs_from_article_opening_respects_min_answer_chars(recording_templates: _RecordingTemplates) -> None:
    """A too-short first paragraph skips the opening pair like any other boundary."""
    pairs = pairs_from_article("Hi.\n\nBody paragraph that is long enough.", brief="Brief.", min_answer_chars=10)

    assert [pair.good_answer for pair in pairs] == ["Body paragraph that is long enough."]
    assert recording_templates.calls == [("built-in/continue_writing", {"prefix": "Hi.", "brief": "Brief."})]


def test_pairs_from_article_single_paragraph_still_opens_with_brief(
    recording_templates: _RecordingTemplates,
) -> None:
    """A single-paragraph article yields only the opening pair when a brief is given."""
    pairs = pairs_from_article("Only one paragraph.", brief="Write an essay about X.")

    assert [pair.good_answer for pair in pairs] == ["Only one paragraph."]
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "", "brief": "Write an essay about X."})
    ]


def test_pairs_from_article_sampling_counts_the_opening_pair(recording_templates: _RecordingTemplates) -> None:
    """When capped, candidate positions include the opening pair."""
    article = "\n\n".join(f"P{index}." for index in range(1, 7))

    pairs = pairs_from_article(article, brief="Brief.", max_pairs=2)

    assert [pair.good_answer for pair in pairs] == ["P1.", "P6."]


def test_pairs_from_article_treats_whitespace_brief_as_empty(recording_templates: _RecordingTemplates) -> None:
    """A whitespace-only brief counts as no brief: no head and no opening pair."""
    pairs = pairs_from_article("P1.\n\nP2.", brief="   ")
    assert [pair.good_answer for pair in pairs] == ["P2."]
    assert recording_templates.calls == [("built-in/continue_writing", {"prefix": "P1.", "brief": ""})]


def test_pairs_from_article_strips_surrounding_brief_whitespace(recording_templates: _RecordingTemplates) -> None:
    """Surrounding whitespace around a brief is removed before it heads every question."""
    pairs_from_article("P1.\n\nP2.", brief="  Head.  ")
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "", "brief": "Head."}),
        ("built-in/continue_writing", {"prefix": "P1.", "brief": "Head."}),
    ]


def test_continue_writing_template_without_prefix_or_brief() -> None:
    """The built-in template stays coherent when neither prefix nor brief is given."""
    text = TEMPLATE_MANAGER.render_template("built-in/continue_writing", {"prefix": "", "brief": ""})
    assert "Writing Prompt" not in text
    assert "Preceding Text" not in text
    assert "preceding text" not in text
    assert "topic of your choice" in text


async def test_distill_article_prompt_returns_the_compressed_prompt(
    corpus_role: CorpusRole, capability_templates: _RecordingTemplates
) -> None:
    """The whole article goes through the distill template and the JSON `prompt` is returned."""
    setup_dummy_responses('{"prompt": "Write an essay about X."}')

    brief = await corpus_role.distill_article_prompt("The article body.")

    assert brief == "Write an essay about X."
    assert capability_templates.calls == [("built-in/distill_article_prompt", {"article": "The article body."})]


async def test_examples_from_article_uses_the_distilled_prompt_as_head(
    corpus_role: CorpusRole,
    capability_templates: _RecordingTemplates,
    recording_templates: _RecordingTemplates,
) -> None:
    """The distilled prompt becomes the head (brief) of every continuation question."""
    setup_dummy_responses('{"prompt": "Write an essay about X."}')

    pairs = await corpus_role.examples_from_article("P1.\n\nP2.")

    assert [pair.good_answer for pair in pairs] == ["P1.", "P2."]
    assert capability_templates.calls == [("built-in/distill_article_prompt", {"article": "P1.\n\nP2."})]
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "", "brief": "Write an essay about X."}),
        ("built-in/continue_writing", {"prefix": "P1.", "brief": "Write an essay about X."}),
    ]


async def test_examples_from_article_skips_distillation_when_brief_given(
    corpus_role: CorpusRole,
    capability_templates: _RecordingTemplates,
    recording_templates: _RecordingTemplates,
) -> None:
    """A provided brief is used as-is: no distillation call is made."""
    pairs = await corpus_role.examples_from_article("P1.\n\nP2.", brief="Head.")

    assert [pair.good_answer for pair in pairs] == ["P1.", "P2."]
    assert capability_templates.calls == []
    assert recording_templates.calls == [
        ("built-in/continue_writing", {"prefix": "", "brief": "Head."}),
        ("built-in/continue_writing", {"prefix": "P1.", "brief": "Head."}),
    ]


async def test_examples_from_article_falls_back_without_head_when_distillation_fails(
    corpus_role: CorpusRole,
    capability_templates: _RecordingTemplates,
    recording_templates: _RecordingTemplates,
) -> None:
    """When the distillation response never validates, the pairs are built without a head."""
    setup_dummy_responses('{"prompt": " "}', '{"prompt": " "}', '{"prompt": " "}')

    pairs = await corpus_role.examples_from_article("P1.\n\nP2.")

    assert [pair.good_answer for pair in pairs] == ["P2."]
    assert len(capability_templates.calls) >= 1
    assert recording_templates.calls == [("built-in/continue_writing", {"prefix": "P1.", "brief": ""})]


async def test_examples_from_article_empty_article_makes_no_llm_call(
    corpus_role: CorpusRole,
    capability_templates: _RecordingTemplates,
    recording_templates: _RecordingTemplates,
) -> None:
    """An article without paragraphs yields no pairs without any render or LLM call."""
    pairs = await corpus_role.examples_from_article("   \n\n  ")
    assert pairs == []
    assert capability_templates.calls == []
    assert recording_templates.calls == []


async def test_distill_article_prompt_empty_article_returns_none(
    corpus_role: CorpusRole, capability_templates: _RecordingTemplates
) -> None:
    """Distilling an article without paragraphs returns None without rendering or asking."""
    assert await corpus_role.distill_article_prompt("") is None
    assert capability_templates.calls == []

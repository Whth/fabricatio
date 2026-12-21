"""Construct rubric extraction pairs from a bare article by masking its tail.

An article that has no question/answer pairs still yields a corpus: every paragraph
boundary is a masking point. The text before the boundary stays exposed as the
prefix, the rest is masked, the prompt asks to continue the text, and the paragraph
right after the boundary is the ground-truth good answer. Each boundary therefore
becomes one `RubricExample(question, good_answer)` that the existing rubric
extraction pipeline consumes directly — the rules it extracts are the author's
writing experience.
"""

import re

from fabricatio_core.rust import TEMPLATE_MANAGER

from fabricatio_rule.config import rule_config
from fabricatio_rule.models.rule import RubricExample

__all__ = ["pairs_from_article", "split_paragraphs"]

_BLANK_LINE = re.compile(r"\n\s*\n")


def split_paragraphs(article: str) -> list[str]:
    """Splits an article into paragraphs: stripped blocks separated by blank lines."""
    blocks = (block.strip() for block in _BLANK_LINE.split(article))
    return [block for block in blocks if block]


def _evenly_spaced(boundaries: list[int], count: int) -> list[int]:
    """Picks `count` boundaries spread evenly across the list; `count >= 2` keeps both ends."""
    if count <= 1:
        return boundaries[:count]
    last = len(boundaries) - 1
    return [boundaries[round(step * last / (count - 1))] for step in range(count)]


def pairs_from_article(
    article: str,
    *,
    brief: str = "",
    include_opening: bool = True,
    context_paragraphs: int | None = None,
    min_answer_chars: int = 0,
    max_pairs: int | None = None,
    template: str | None = None,
) -> list[RubricExample]:
    """Turns a bare article into continuation pairs by masking everything after each boundary.

    For every boundary between paragraph `i` and paragraph `i + 1`, the exposed prefix
    (the paragraphs up to `i`, or only the last `context_paragraphs` of them) is
    rendered into a "continue from here, write the next paragraph" question using
    `template` (default `rule_config.continue_writing_template`), and paragraph
    `i + 1` becomes the ground-truth `good_answer`. `bad_answer` stays `None`.

    `brief`, when given, is the compressed writing prompt the whole article answers
    (e.g. from `ArticleCorpus.distill_article_prompt`); it is placed at the head of
    every question so each pair carries the article-level task context. With a `brief`
    and `include_opening`, the text before paragraph 1 is masked too: no prefix exists
    there, so the question is the bare writing prompt and paragraph 1 is the answer —
    the opening pair comes first, followed by the boundary pairs.

    Args:
        article: The raw article text.
        brief: The article's writing prompt, prepended as the head of every question;
            empty or whitespace-only leaves the question without a head (and skips the opening pair).
        include_opening: Add the prefix-less opening pair (brief -> paragraph 1);
            only applies when `brief` is non-empty.
        context_paragraphs: How many trailing paragraphs of the prefix to expose;
            `None` exposes the whole prefix.
        min_answer_chars: Boundaries whose next paragraph is shorter than this are
            skipped (e.g. headings or stray fragments).
        max_pairs: Optional cap over all positions (the opening pair included); when
            there are more eligible positions than this, they are sampled evenly across
            the article.
        template: Template name; defaults to `rule_config.continue_writing_template`.

    Returns:
        The constructed pairs, in article order.
    """
    paragraphs = split_paragraphs(article)
    if not paragraphs:
        return []
    if context_paragraphs is not None and context_paragraphs < 1:
        raise ValueError("context_paragraphs must be at least 1 or None")
    # A blank brief carries no task context: whitespace-only counts as no brief.
    brief = brief.strip()

    template_name = template or rule_config.continue_writing_template
    positions = list(range(len(paragraphs) - 1))
    if include_opening and brief:
        positions.insert(0, -1)
    positions = [position for position in positions if len(paragraphs[position + 1]) >= min_answer_chars]
    if max_pairs is not None:
        if max_pairs <= 0:
            return []
        if len(positions) > max_pairs:
            positions = _evenly_spaced(positions, max_pairs)

    pairs: list[RubricExample] = []
    for position in positions:
        if position < 0:
            prefix = ""
        else:
            start = 0 if context_paragraphs is None else max(0, position + 1 - context_paragraphs)
            prefix = "\n\n".join(paragraphs[start : position + 1])
        question = TEMPLATE_MANAGER.render_template(template_name, {"prefix": prefix, "brief": brief})
        pairs.append(RubricExample(question=question, good_answer=paragraphs[position + 1]))
    return pairs

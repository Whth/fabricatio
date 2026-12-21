"""Derive rubric extraction corpora from bare articles (masked-tail continuation pairs).

An article without question/answer pairs still yields a corpus: the LLM compresses the
whole article into the writing prompt that could have generated it, and that prompt
becomes the "head" of every continuation question, followed by the unmasked prefix and
the "continue from here, write the next paragraph" instruction. The paragraph right
after the boundary is the ground-truth good answer; text before the first paragraph is
masked as well, so the opening pair is the bare prompt answered by paragraph 1 (see
`fabricatio_rule.corpus`).
"""

from abc import ABC
from typing import Unpack

from fabricatio_core.capabilities.propose import Propose
from fabricatio_core.models.kwargs_types import LLMKwargs
from fabricatio_core.rust import TEMPLATE_MANAGER

from fabricatio_rule.config import rule_config
from fabricatio_rule.corpus import pairs_from_article, split_paragraphs
from fabricatio_rule.models.rule import ArticlePrompt, RubricExample

__all__ = ["ArticleCorpus"]


def _validate_article_prompt(text: str) -> ArticlePrompt | None:
    """Parses an article-prompt response; an empty prompt makes `aask_validate` retry."""
    parsed = ArticlePrompt.instantiate_from_string(text)
    if parsed is None or not parsed.prompt.strip():
        return None
    return parsed


class ArticleCorpus(Propose, ABC):
    """Turns a bare article into continuation `RubricExample` pairs for rubric extraction."""

    async def distill_article_prompt(
        self, article: str, *, send_to: str | None = None, **kwargs: Unpack[LLMKwargs]
    ) -> str | None:
        """Compresses the whole article into the writing prompt that could have generated it.

        An article without paragraphs has nothing to compress: returns None without any LLM call.
        """
        if not split_paragraphs(article):
            return None
        prompt = TEMPLATE_MANAGER.render_template(rule_config.distill_article_prompt_template, {"article": article})
        parsed = await self.aask_validate(
            question=ArticlePrompt.create_json_prompt(prompt),
            validator=_validate_article_prompt,
            send_to=send_to,
            **kwargs,
        )
        return parsed.prompt if parsed else None

    async def examples_from_article(
        self,
        article: str,
        *,
        brief: str | None = None,
        include_opening: bool = True,
        context_paragraphs: int | None = None,
        min_answer_chars: int = 0,
        max_pairs: int | None = None,
        template: str | None = None,
        send_to: str | None = None,
        **kwargs: Unpack[LLMKwargs],
    ) -> list[RubricExample]:
        """Builds continuation pairs from an article, with the article's writing prompt as the head.

        When `brief` is not given the LLM derives it with `distill_article_prompt`; when
        that call fails the pairs are built without a head. With a brief, the opening
        pair (brief -> paragraph 1) is included unless `include_opening` is False. An article
        without paragraphs yields no pairs and makes no LLM call.
        """
        if not split_paragraphs(article):
            return []
        if brief is None:
            brief = await self.distill_article_prompt(article, send_to=send_to, **kwargs) or ""
        return pairs_from_article(
            article,
            brief=brief,
            include_opening=include_opening,
            context_paragraphs=context_paragraphs,
            min_answer_chars=min_answer_chars,
            max_pairs=max_pairs,
            template=template,
        )

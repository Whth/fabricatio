"""Module containing configuration classes for fabricatio-rule."""

from dataclasses import dataclass
from typing import Literal

from fabricatio_core import CONFIG

JudgeBackend = Literal["auto", "evaluation", "llm"]
"""Which route answers a rubric verdict.

- `"evaluation"` — only the evaluation route (`UseEvaluation.evaluate_verdict`, e.g. Jev);
- `"llm"` — only an ordinary LLM completion (`UseLLM.ajudge`);
- `"auto"` — the evaluation route when an evaluation group is configured, otherwise (or when
  the evaluation call fails) the LLM judge.
"""


@dataclass
class RuleConfig:
    """Configuration for fabricatio-rule."""

    # Extraction templates
    rubric_baseline_answer_template: str = "built-in/rubric_baseline_answer"
    """Template that draws the ordinary baseline answer the criteria are diffed against."""

    rubric_criteria_from_diff_template: str = "built-in/rubric_criteria_from_diff"
    """Template that proposes atomic criteria from the diff against the Ground Truth Answer."""

    rubric_answer_with_criteria_template: str = "built-in/rubric_answer_with_criteria"
    """Template that regenerates an answer written to satisfy the current criteria."""

    rubric_criteria_update_template: str = "built-in/rubric_criteria_update"
    """Template that revises the criteria after an answer written under them falls short."""

    child_rubric_template: str = "built-in/child_rubric"
    """Template that proposes sub-scope child criteria under an existing node."""

    group_rubric_template: str = "built-in/group_rubric"
    """Template that names the common scope of children regrouped during a split."""

    dedupe_rubric_template: str = "built-in/dedupe_rubric"
    """Template that decides whether a candidate criterion restates an existing one."""

    partition_rubric_template: str = "built-in/partition_rubric"
    """Template that partitions an overflowing node's children into scope groups."""

    scope_routing_template: str = "built-in/scope_routing"
    """Template that picks which existing scope child a candidate criterion belongs to."""

    censor_correction_template: str = "built-in/censor_correction"
    """Template that asks the LLM to correct a text the rule tree rejected."""

    continue_writing_template: str = "built-in/continue_writing"
    """Template that turns an article prefix into a 'write the next paragraph' question."""

    distill_article_prompt_template: str = "built-in/distill_article_prompt"
    """Template that compresses an article into the writing prompt that could have generated it."""

    # Tree shape and extraction budget
    node_size: int = 4
    """Maximum number of children a rule node may hold before it splits."""

    max_extraction_rounds: int = 3
    """Maximum refine rounds (regenerate answer → judge convergence → update criteria) spent per example pair."""

    judge_backend: JudgeBackend = "auto"
    """Route that answers rubric verdicts: `"auto"`, `"evaluation"` (e.g. Jev), or `"llm"`."""


rule_config = CONFIG.load("rule", RuleConfig)
__all__ = ["rule_config"]

"""Module containing configuration classes for fabricatio-rule."""

from dataclasses import dataclass

from fabricatio_core import CONFIG


@dataclass
class RuleConfig:
    """Configuration for fabricatio-rule."""

    # Extraction and revision templates
    rubric_extraction_template: str = "built-in/rubric_extraction"
    """Template that proposes atomic rubric criteria from a question and its good/bad answers."""

    rubric_revision_template: str = "built-in/rubric_revision"
    """Template that re-prompts the extractor after the Jev gate rejected every candidate."""

    child_rubric_template: str = "built-in/child_rubric"
    """Template that proposes sub-scope child criteria under an existing node."""

    group_rubric_template: str = "built-in/group_rubric"
    """Template that names the common scope of children regrouped during a split."""

    censor_correction_template: str = "built-in/censor_correction"
    """Template that asks the LLM to correct a text the rule tree rejected."""

    # Tree shape and extraction budget
    node_size: int = 4
    """Maximum number of children a rule node may hold before it splits downward."""

    max_extraction_rounds: int = 3
    """Maximum propose-evaluate-revise rounds spent per example pair."""


rule_config = CONFIG.load("rule", RuleConfig)
__all__ = ["rule_config"]

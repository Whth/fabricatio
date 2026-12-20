"""A module containing the BuildRuleTree and CheckRuleTree actions."""

from collections.abc import Mapping
from typing import Self

from fabricatio_actions.models.generic import FromMapping
from fabricatio_core.journal import logger
from fabricatio_core.models.action import Action
from fabricatio_core.utils import ok
from pydantic import Field

from fabricatio_rule.capabilities.check import RuleCheck
from fabricatio_rule.capabilities.extract import RubricExtraction
from fabricatio_rule.models.rule import CheckResult, RubricExample, RuleTree


class BuildRuleTree(Action, RubricExtraction, FromMapping):
    """Action to build a weighted rule tree from question and answer examples."""

    output_key: str = "built_rule_tree"
    """The key used to store the built rule tree in the context dictionary."""

    tree_name: str | None = None
    """The name of the tree to build; falls back to the execution context's `tree_name`."""

    tree_description: str = ""
    """The description of the tree to build."""

    examples: list[RubricExample] = Field(default_factory=list)
    """The question/answer example pairs the tree is extracted from."""

    node_size: int | None = None
    """Maximum children per node before a split; defaults to the configured node size."""

    async def _execute(self, examples: list[RubricExample] | None = None, **cxt) -> RuleTree:
        """Build the rule tree from the provided or configured examples.

        Args:
            examples: Example pairs overriding the configured ones when given.
            **cxt: Execution context; `tree_name` supplies the name when unset.

        Returns:
            The built `RuleTree`.
        """
        pairs = ok(examples or self.examples, "No rubric examples provided")
        name = ok(self.tree_name or cxt.get("tree_name"), "No tree name provided")
        tree = await self.build_tree(pairs, name=name, description=self.tree_description, node_size=self.node_size)
        logger.info(f"Built rule tree `{tree.name}` with {len(tree.nodes())} nodes.")
        return tree

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, tuple[str, list[RubricExample]]], **kwargs) -> list[Self]:
        """Create BuildRuleTree actions from a mapping of output keys to tree names and examples."""
        return [
            cls(tree_name=name, examples=examples, output_key=key, **kwargs)
            for key, (name, examples) in mapping.items()
        ]


class CheckRuleTree(Action, RuleCheck, FromMapping):
    """Action to check an answer text against a rule tree."""

    output_key: str = "checked_rule_result"
    """The key used to store the check result in the context dictionary."""

    tree: RuleTree | None = None
    """The rule tree to check against."""

    tree_key: str | None = None
    """Context key holding a RuleTree when `tree` is not set on the action."""

    answer: str | None = None
    """The answer text to check."""

    answer_key: str | None = None
    """Context key holding the answer text when `answer` is not set on the action."""

    async def _execute(self, tree: RuleTree | None = None, answer: str | None = None, **cxt) -> CheckResult:
        """Check the provided or configured answer against the provided or configured tree.

        Args:
            tree: A rule tree overriding the configured one when given.
            answer: An answer overriding the configured one when given.
            **cxt: Execution context; `tree_key`/`answer_key` name context entries to read.

        Returns:
            The `CheckResult` of the check.
        """
        from_tree = tree or self.tree or (cxt.get(self.tree_key) if self.tree_key else None)
        from_answer = answer or self.answer or (cxt.get(self.answer_key) if self.answer_key else None)
        result = await self.check_tree(ok(from_tree, "No rule tree provided"), ok(from_answer, "No answer provided"))
        logger.info(f"Check against the rule tree found {len(result.violated)} violated criteria.")
        return result

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, tuple[str | None, str]], **kwargs) -> list[Self]:
        """Create CheckRuleTree actions from a mapping of output keys to context keys."""
        return [
            cls(tree_key=tree_key, answer_key=answer_key, output_key=key, **kwargs)
            for key, (tree_key, answer_key) in mapping.items()
        ]

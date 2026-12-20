"""BFS checking of an answer against a weighted rule tree through the configured judge backend."""

import asyncio
from abc import ABC
from typing import Unpack

from fabricatio_core.models.generic import Display, WithBriefing
from fabricatio_core.models.kwargs_types import EvaluationKwargs

from fabricatio_rule.capabilities.judge import RuleJudge
from fabricatio_rule.models.rule import CheckResult, RuleNode, RuleTree

_NO_VIOLATION_INSTRUCTION = "The answer satisfies every rubric criterion of the tree; no correction is required."
"""Instruction text returned when a check found no violated criterion."""

_INSTRUCTION_HEADER = (
    "A draft answer was checked against a weighted rubric tree and violated the following "
    "criteria. Guide the answer to the question so that it satisfies every criterion below:"
)
"""Header prefixed to the concatenated violated rubrics."""


def _bfs_levels(tree: RuleTree) -> list[list[RuleNode]]:
    """Groups the tree's nodes into breadth-first levels."""
    levels = [[tree.root]]
    while any(node.children for node in levels[-1]):
        levels.append([child for node in levels[-1] for child in node.children])
    return levels


def _instruction(violated: list[RuleNode]) -> str:
    """Concatenates the violated rubrics into one instruction usable as LLM guidance."""
    if not violated:
        return _NO_VIOLATION_INSTRUCTION
    bullets = "\n".join(f"- {node.title}: {node.description}" for node in violated)
    return f"{_INSTRUCTION_HEADER}\n{bullets}"


class RuleCheck(RuleJudge, ABC):
    """Checks a text against a rule tree by asking the judge every node's criterion.

    The judge is the configured verdict backend (see `RuleJudge`): the evaluation route
    (e.g. Jev) when one is configured, or an ordinary LLM judge.
    """

    async def check_tree(self, tree: RuleTree, answer: str, **kwargs: Unpack[EvaluationKwargs]) -> CheckResult:
        """Checks an answer against every node of the tree, breadth-first.

        Within each level the verdicts are asked concurrently (`asyncio.gather`), while
        results keep the BFS order; the violated list is then ordered by weight
        descending (stable), so equal weights keep their BFS order. All violated nodes
        are collected — checking never stops at the first violation.

        Args:
            tree: The rule tree to check against.
            answer: The answer text to check.
            **kwargs: Routing and cache parameters for the verdict calls.

        Returns:
            A `CheckResult` holding the violated nodes, one concatenated instruction,
            and the summed weight of the violations.
        """
        violated: list[RuleNode] = []
        for level in _bfs_levels(tree):
            verdicts = await asyncio.gather(*(self._verdict(node, answer, **kwargs) for node in level))
            violated.extend(node for node, verdict in zip(level, verdicts, strict=True) if not verdict)
        violated.sort(key=lambda node: -node.weight)
        return CheckResult(
            violated=violated,
            instruction=_instruction(violated),
            total_weight=sum(node.weight for node in violated),
        )

    async def check_obj[M: Display | WithBriefing](
        self, tree: RuleTree, obj: M, **kwargs: Unpack[EvaluationKwargs]
    ) -> CheckResult:
        """Checks an object against the tree through its display or briefing text."""
        if isinstance(obj, Display):
            text = obj.display()
        elif isinstance(obj, WithBriefing):
            text = obj.briefing
        else:
            raise TypeError("obj must be either Display or WithBriefing")
        return await self.check_tree(tree, text, **kwargs)

    async def _verdict(self, node: RuleNode, answer: str, **kwargs: Unpack[EvaluationKwargs]) -> bool:
        """Asks the judge whether the answer satisfies one node's criterion."""
        return await self.judge_verdict(
            state=answer,
            field=f"Does the given answer satisfy the criterion?\nCriterion: {node.description}",
            affirm_case=f"An answer that satisfies: {node.description}",
            deny_case=f"An answer that fails: {node.description}",
            **kwargs,
        )

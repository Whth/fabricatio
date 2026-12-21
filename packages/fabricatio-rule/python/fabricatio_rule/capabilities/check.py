"""Batched recursive checking of an answer against a weighted rule tree through the LLM route."""

import asyncio
from abc import ABC
from typing import Unpack

from fabricatio_core.journal import logger
from fabricatio_core.models.generic import Display, SketchedAble, WithBriefing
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

_VERDICT_ASK = 'Reply with JSON only: {"node_satisfied": <bool>, "violated_children": [<0-based indices of the violated children>]}'
"""The JSON contract every node verdict call asks for."""


class NodeVerdict(SketchedAble):
    """The structured verdict one node's batched check call returns."""

    node_satisfied: bool
    """Whether the answer satisfies this node's own criterion."""

    violated_children: list[int]
    """0-based indices of the children whose criteria the answer violates."""


def _validate_verdict(text: str, child_count: int) -> NodeVerdict | None:
    """Parses and range-checks a node verdict; None makes `aask_validate` retry."""
    parsed = NodeVerdict.instantiate_from_string(text)
    if parsed is None:
        return None
    if any(index < 0 or index >= child_count for index in parsed.violated_children):
        return None
    return parsed


def _instruction(violated: list[RuleNode]) -> str:
    """Concatenates the violated rubrics into one instruction usable as LLM guidance."""
    if not violated:
        return _NO_VIOLATION_INSTRUCTION
    bullets = "\n".join(f"- {node.title}: {node.description}" for node in violated)
    return f"{_INSTRUCTION_HEADER}\n{bullets}"


class RuleCheck(RuleJudge, ABC):
    """Checks a text against a rule tree by visiting every violated node's criterion.

    Each visited node is asked once, in one batched call, whether the answer satisfies
    its own criterion and which of its children are violated too; a satisfied node
    prunes its whole subtree, and the violated children are visited concurrently.
    """

    async def check_tree(self, tree: RuleTree, answer: str, **kwargs: Unpack[EvaluationKwargs]) -> CheckResult:
        """Checks an answer against the tree, visiting only the violated branches.

        The root is visited first; a violated node's children are visited concurrently
        (`asyncio.gather`) while a satisfied node's children are never visited. The
        violated list is then ordered by weight descending (stable), so equal weights
        keep their visit order.

        Args:
            tree: The rule tree to check against.
            answer: The answer text to check.
            **kwargs: Routing and cache parameters for the verdict calls.

        Returns:
            A `CheckResult` holding the violated nodes, one concatenated instruction,
            and the summed weight of the violations.
        """
        violated = await self._visit(tree.root, answer, **kwargs)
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

    async def _visit(self, node: RuleNode, answer: str, **kwargs: Unpack[EvaluationKwargs]) -> list[RuleNode]:
        """Visits one node and returns the violated nodes of its subtree, node first.

        A node whose verdict cannot be parsed counts as violated together with every
        one of its children, and every child is still visited (never silently skip).
        """
        verdict = await self.aask_validate(
            question=self._node_prompt(node, answer),
            validator=lambda text: _validate_verdict(text, len(node.children)),
            **kwargs,
        )
        if verdict is None:
            logger.warn(
                f"Node verdict for `{node.title}` was unparsable; treating the node and all its children as violated."
            )
            subtrees = await asyncio.gather(*(self._visit(child, answer, **kwargs) for child in node.children))
            deeper = [entry for subtree in subtrees for entry in subtree[1:]]
            return [node, *node.children, *deeper]
        if verdict.node_satisfied:
            return []
        subtrees = await asyncio.gather(
            *(self._visit(node.children[index], answer, **kwargs) for index in verdict.violated_children)
        )
        return [node, *(entry for subtree in subtrees for entry in subtree)]

    def _node_prompt(self, node: RuleNode, answer: str) -> str:
        """Builds the sectioned prompt of one node's batched verdict call."""
        sections = (
            f"----- Start of Answer -----\n{answer}\n----- End of Answer -----\n"
            f"----- Start of Criterion -----\n{node.title}: {node.description}\n----- End of Criterion -----\n"
        )
        if node.children:
            listing = "\n".join(
                f"{index}. {child.title}: {child.description}" for index, child in enumerate(node.children)
            )
            sections += f"----- Start of Children -----\n{listing}\n----- End of Children -----\n"
        return f"Check the draft answer against the criterion below and list the violated children.\n{sections}{_VERDICT_ASK}"

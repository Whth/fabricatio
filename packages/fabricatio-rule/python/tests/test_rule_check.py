"""Tests for the RuleCheck and Censor capabilities."""

import json
from collections.abc import Callable
from typing import Self, Unpack

import pytest
from fabricatio_capabilities.models.generic import ProposedUpdateAble
from fabricatio_core.models.generic import Display, SketchedAble
from fabricatio_core.models.kwargs_types import EvaluationKwargs
from fabricatio_mock.constants import DUMMY_LLM_GROUP
from fabricatio_mock.models.mock_role import LLMTestRole
from fabricatio_mock.utils import generic_block, setup_dummy_responses
from fabricatio_rule.capabilities.censor import Censor
from fabricatio_rule.capabilities.check import NodeVerdict, RuleCheck
from fabricatio_rule.models.rule import RuleNode, RuleTree
from pydantic import PrivateAttr


def _verdict_role() -> RuleCheck:
    """A rule-check instance routed to the dummy LLM group without cache."""
    return RuleCheck(
        llm_send_to=DUMMY_LLM_GROUP,
        llm_no_cache=True,
        llm_no_store=True,
    )


def _verdict(satisfied: bool, violated_children: list[int] | None = None) -> str:
    """A seeded JSON verdict for one node's batched check call."""
    return json.dumps({"node_satisfied": satisfied, "violated_children": violated_children or []})


def _sample_tree() -> RuleTree:
    """Build root(1.0) with children a(0.6)[a1(0.3), a2(0.3)] and b(0.4)."""
    root = RuleNode(
        title="root",
        description="Root criterion.",
        weight=1.0,
        children=[
            RuleNode(
                title="a",
                description="Criterion A.",
                weight=0.6,
                children=[
                    RuleNode(title="a1", description="Criterion A1.", weight=0.3),
                    RuleNode(title="a2", description="Criterion A2.", weight=0.3),
                ],
            ),
            RuleNode(title="b", description="Criterion B.", weight=0.4),
        ],
    )
    return RuleTree(name="sample", root=root)


def _single_node_tree() -> RuleTree:
    """Build a tree with only a weight-1.0 root."""
    return RuleTree(name="single", root=RuleNode(title="root", description="Root criterion.", weight=1.0))


class CensorRole(LLMTestRole, Censor):
    """A test role carrying check-and-correct against the dummy LLM group."""


class _SampleDisplay(Display):
    """A minimal display object for check_obj tests."""

    content: str = ""


class _RecordingRuleCheck(RuleCheck):
    """A rule check that records the prompt of every visited node and reports satisfaction."""

    _recorded: list[str] = PrivateAttr(default_factory=list)

    async def aask_validate(
        self,
        question: str,
        validator: Callable[[str], NodeVerdict | None],
        default: NodeVerdict | None = None,
        max_validations: int = 3,
        send_to: str | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> NodeVerdict | None:
        """Record the asked prompt and report the visited node satisfied."""
        self._recorded.append(question)
        return validator(_verdict(True))


class Draft(SketchedAble):
    """A minimal sketched object for censor_obj tests."""

    content: str = ""


class PatchableDraft(ProposedUpdateAble):
    """An object that can be updated in place from a proposed correction."""

    content: str = ""

    def update_from_inner(self, other: "PatchableDraft") -> Self:
        """Copy the proposed content onto this object."""
        self.content = other.content
        return self


async def test_check_visits_only_the_root_of_a_single_node_tree() -> None:
    """A root-only tree is visited once; a violated root is the only violation."""
    setup_dummy_responses(_verdict(False))

    result = await _verdict_role().check_tree(_single_node_tree(), "some answer")

    assert [node.title for node in result.violated] == ["root"]
    assert result.total_weight == 1.0


async def test_check_recurses_down_violated_branches_and_orders_by_weight() -> None:
    """Only violated branches are visited; violations are collected and ordered by weight descending.

    Visit order: root, then a+b concurrently, then a1+a2 concurrently; b is satisfied so
    its (empty) subtree adds nothing.
    """
    setup_dummy_responses(
        _verdict(False, [0, 1]),  # root violated, both children violated
        _verdict(False, [0, 1]),  # a violated, both children violated
        _verdict(True),  # b satisfied
        _verdict(False),  # a1 violated
        _verdict(False),  # a2 violated
    )

    result = await _verdict_role().check_tree(_sample_tree(), "some answer")

    assert [node.title for node in result.violated] == ["root", "a", "a1", "a2"]
    assert result.total_weight == pytest.approx(2.2)
    assert "Criterion A." in result.instruction
    assert "Criterion A2." in result.instruction


async def test_satisfied_root_prunes_the_whole_tree() -> None:
    """A satisfied root is visited alone: its children are never asked."""
    setup_dummy_responses(_verdict(True))

    result = await _verdict_role().check_tree(_sample_tree(), "a fine answer")

    assert result.violated == []
    assert result.total_weight == 0.0
    assert result.instruction


async def test_satisfied_child_prunes_its_subtree() -> None:
    """A satisfied child stops its own subtree; the sibling branch is never visited."""
    setup_dummy_responses(
        _verdict(False, [0]),  # root violated, only child a visited
        _verdict(True),  # a satisfied, a1 and a2 never asked
    )

    result = await _verdict_role().check_tree(_sample_tree(), "some answer")

    assert [node.title for node in result.violated] == ["root"]


async def test_equal_weight_violations_keep_visit_order() -> None:
    """The weight-descending sort is stable, so equal-weight violations keep their visit order.

    The violated root weighs 1.0 and leads; the equal-weight children keep visit order.
    """
    tree = RuleTree(
        name="stable",
        root=RuleNode(
            title="root",
            description="Root criterion.",
            weight=1.0,
            children=[
                RuleNode(title="first", description="First criterion.", weight=0.5),
                RuleNode(title="second", description="Second criterion.", weight=0.5),
            ],
        ),
    )
    setup_dummy_responses(
        _verdict(False, [0, 1]),
        _verdict(False),
        _verdict(False),
    )

    result = await _verdict_role().check_tree(tree, "some answer")

    assert [node.title for node in result.violated] == ["root", "first", "second"]


async def test_parse_failure_marks_node_and_all_children_violated() -> None:
    """An unparsable verdict conservatively violates the node and every child, and visits them all.

    The dummy validator retries three times, so the bad response is seeded three times.
    """
    setup_dummy_responses(
        "not json",
        "not json",
        "not json",
        _verdict(True),  # a visited after the fallback
        _verdict(True),  # b visited after the fallback
    )

    result = await _verdict_role().check_tree(_sample_tree(), "some answer")

    assert [node.title for node in result.violated] == ["root", "a", "b"]
    assert result.total_weight == pytest.approx(2.0)


async def test_check_obj_uses_the_display_text() -> None:
    """check_obj converts the object through its display text before checking."""
    setup_dummy_responses(_verdict(False))

    result = await _verdict_role().check_obj(_single_node_tree(), _SampleDisplay(content="hello"))

    assert len(result.violated) == 1


async def test_check_obj_prompts_with_the_display_text() -> None:
    """check_obj converts the object through display() and asks that exact text."""
    role = _RecordingRuleCheck(
        llm_send_to=DUMMY_LLM_GROUP,
        llm_no_cache=True,
        llm_no_store=True,
    )
    display = _SampleDisplay(content="hello")

    result = await role.check_obj(_single_node_tree(), display)

    assert role._recorded
    assert all(display.display() in p for p in role._recorded)
    assert result.violated == []


async def test_censor_string_passes_a_satisfied_input_through() -> None:
    """When no criterion is violated, the original string is returned untouched."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_responses(_verdict(True))

    result = await role.censor_string("a fine text", _single_node_tree())

    assert result == "a fine text"


async def test_censor_string_corrects_a_violated_input() -> None:
    """A violated string is rewritten by the LLM guided by the check instruction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_responses(_verdict(False), generic_block("corrected text"))

    result = await role.censor_string("a bad text", _single_node_tree(), reference="ref")

    assert result == "corrected text"


async def test_censor_obj_proposes_a_correction_when_violated() -> None:
    """A violated object is replaced by the LLM-proposed correction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_responses(_verdict(False), '{"content": "corrected"}')

    result = await role.censor_obj(Draft(content="bad"), _single_node_tree())

    assert result is not None
    assert result.content == "corrected"


async def test_censor_obj_returns_the_original_when_satisfied() -> None:
    """A satisfied object passes through unchanged and no correction call is made."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_responses(_verdict(True))

    draft = Draft(content="fine")
    result = await role.censor_obj(draft, _single_node_tree())

    assert result is draft


async def test_censor_obj_inplace_updates_the_object() -> None:
    """The in-place variant updates the object from the proposed correction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_responses(_verdict(False), '{"content": "corrected"}')

    draft = PatchableDraft(content="bad")
    result = await role.censor_obj_inplace(draft, _single_node_tree())

    assert result is draft
    assert draft.content == "corrected"

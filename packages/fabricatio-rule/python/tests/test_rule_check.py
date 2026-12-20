"""Tests for the RuleCheck and Censor capabilities."""

from typing import Self

import pytest
from fabricatio_capabilities.models.generic import ProposedUpdateAble
from fabricatio_core.models.generic import Display, SketchedAble
from fabricatio_mock.constants import DUMMY_EVALUATION_GROUP
from fabricatio_mock.models.evaluation import EvaluationResponse
from fabricatio_mock.models.mock_role import LLMTestRole
from fabricatio_mock.utils import generic_block, setup_dummy_evaluations, setup_dummy_responses
from fabricatio_rule.capabilities.censor import Censor
from fabricatio_rule.capabilities.check import RuleCheck
from fabricatio_rule.models.rule import RuleNode, RuleTree
from pydantic import PrivateAttr


def _verdict_role() -> RuleCheck:
    """A rule-check instance routed to the dummy evaluation group without cache."""
    return RuleCheck(
        evaluation_send_to=DUMMY_EVALUATION_GROUP,
        evaluation_no_cache=True,
        evaluation_no_store=True,
    )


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
    """A test role carrying check-and-correct against the dummy groups."""

    evaluation_send_to: str | None = DUMMY_EVALUATION_GROUP
    evaluation_no_cache: bool | None = True
    evaluation_no_store: bool | None = True


class _SampleDisplay(Display):
    """A minimal display object for check_obj tests."""

    content: str = ""


class _RecordingRuleCheck(RuleCheck):
    """A rule check that records the state text of every judged node."""

    _recorded: list[str] = PrivateAttr(default_factory=list)

    async def evaluate_verdict(
        self, state: str, field: str, *, affirm_case: str | None = None, deny_case: str | None = None, **kwargs
    ) -> bool:
        """Record the judged state and report satisfaction."""
        self._recorded.append(state)
        return True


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


async def test_check_collects_all_violations_and_orders_by_weight() -> None:
    """Every node is asked; all violated nodes are collected and ordered by weight descending.

    Both nodes of a level share the same seeded verdict, so the result stays invariant
    when the concurrent gather races the FIFO dummy queue.
    """
    # BFS order: root (satisfied), then a+b violated, then a1+a2 violated.
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.9),  # root satisfied
        EvaluationResponse.judged(0.1),  # a violated
        EvaluationResponse.judged(0.1),  # b violated
        EvaluationResponse.judged(0.1),  # a1 violated
        EvaluationResponse.judged(0.1),  # a2 violated
    )

    result = await _verdict_role().check_tree(_sample_tree(), "some answer")

    assert [node.title for node in result.violated] == ["a", "b", "a1", "a2"]
    assert result.total_weight == pytest.approx(1.6)
    assert "Criterion A." in result.instruction
    assert "Criterion A2." in result.instruction


async def test_equal_weight_violations_keep_bfs_order() -> None:
    """The weight-descending sort is stable, so equal-weight violations keep their BFS order."""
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
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.9),
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.1),
    )

    result = await _verdict_role().check_tree(tree, "some answer")

    assert [node.title for node in result.violated] == ["first", "second"]


async def test_satisfied_answer_yields_no_violation() -> None:
    """A fully satisfied answer reports empty violations, zero weight, and a non-empty instruction."""
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))

    result = await _verdict_role().check_tree(_single_node_tree(), "a fine answer")

    assert result.violated == []
    assert result.total_weight == 0.0
    assert result.instruction


async def test_check_obj_uses_the_display_text() -> None:
    """check_obj converts the object through its display text before checking."""
    setup_dummy_evaluations(EvaluationResponse.judged(0.1))

    result = await _verdict_role().check_obj(_single_node_tree(), _SampleDisplay(content="hello"))

    assert len(result.violated) == 1


async def test_check_obj_judges_the_display_text_as_the_state() -> None:
    """check_obj converts the object through display() and judges that exact text."""
    role = _RecordingRuleCheck(
        evaluation_send_to=DUMMY_EVALUATION_GROUP,
        evaluation_no_cache=True,
        evaluation_no_store=True,
    )
    display = _SampleDisplay(content="hello")

    result = await role.check_obj(_single_node_tree(), display)

    assert role._recorded == [display.display()]
    assert result.violated == []


async def test_censor_string_passes_a_satisfied_input_through() -> None:
    """When no criterion is violated, the original string is returned untouched."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))

    result = await role.censor_string("a fine text", _single_node_tree())

    assert result == "a fine text"


async def test_censor_string_corrects_a_violated_input() -> None:
    """A violated string is rewritten by the LLM guided by the check instruction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_evaluations(EvaluationResponse.judged(0.1))
    setup_dummy_responses(generic_block("corrected text"))

    result = await role.censor_string("a bad text", _single_node_tree(), reference="ref")

    assert result == "corrected text"


async def test_censor_obj_proposes_a_correction_when_violated() -> None:
    """A violated object is replaced by the LLM-proposed correction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_evaluations(EvaluationResponse.judged(0.1))
    setup_dummy_responses('{"content": "corrected"}')

    result = await role.censor_obj(Draft(content="bad"), _single_node_tree())

    assert result is not None
    assert result.content == "corrected"


async def test_censor_obj_returns_the_original_when_satisfied() -> None:
    """A satisfied object passes through unchanged and no correction call is made."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))

    draft = Draft(content="fine")
    result = await role.censor_obj(draft, _single_node_tree())

    assert result is draft


async def test_censor_obj_inplace_updates_the_object() -> None:
    """The in-place variant updates the object from the proposed correction."""
    role = CensorRole(name="censor", description="test")
    setup_dummy_evaluations(EvaluationResponse.judged(0.1))
    setup_dummy_responses('{"content": "corrected"}')

    draft = PatchableDraft(content="bad")
    result = await role.censor_obj_inplace(draft, _single_node_tree())

    assert result is draft
    assert draft.content == "corrected"

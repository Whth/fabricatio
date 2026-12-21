"""Tests for the BuildRuleTree and CheckRuleTree actions."""

from fabricatio_mock.constants import DUMMY_EVALUATION_GROUP, DUMMY_LLM_GROUP
from fabricatio_mock.models.evaluation import EvaluationResponse
from fabricatio_mock.utils import setup_dummy_evaluations, setup_dummy_responses
from fabricatio_rule.actions.rules import BuildRuleTree, CheckRuleTree
from fabricatio_rule.models.rule import CheckResult, RubricExample, RuleNode, RuleTree


async def test_build_rule_tree_action_builds_from_examples() -> None:
    """The action extracts a tree from its configured examples."""
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "Claim", "description": "States the claim."}]',
        "regenerated answer",
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    action = BuildRuleTree(
        tree_name="built",
        examples=[RubricExample(question="Q", good_answer="g", bad_answer="b")],
        llm_send_to=DUMMY_LLM_GROUP,
        llm_no_cache=True,
        llm_no_store=True,
        evaluation_send_to=DUMMY_EVALUATION_GROUP,
        evaluation_no_cache=True,
        evaluation_no_store=True,
    )

    tree = await action._execute()

    assert isinstance(tree, RuleTree)
    assert tree.name == "built"
    assert len(tree.root.children) == 1


async def test_check_rule_tree_action_checks_configured_answer() -> None:
    """The action checks its configured answer against its configured tree."""
    setup_dummy_responses('{"node_satisfied": false, "violated_children": []}')
    action = CheckRuleTree(
        tree=RuleTree(name="t", root=RuleNode(title="r", description="d", weight=1.0)),
        answer="text",
        llm_send_to=DUMMY_LLM_GROUP,
        llm_no_cache=True,
        llm_no_store=True,
    )

    result = await action._execute()

    assert isinstance(result, CheckResult)
    assert len(result.violated) == 1


async def test_check_rule_tree_action_reads_context_keys() -> None:
    """The action reads the tree and the answer from the context keys it was configured with."""
    setup_dummy_responses('{"node_satisfied": true, "violated_children": []}')
    tree = RuleTree(name="t", root=RuleNode(title="r", description="d", weight=1.0))
    action = CheckRuleTree(
        tree_key="tree_in_cxt",
        answer_key="answer_in_cxt",
        llm_send_to=DUMMY_LLM_GROUP,
        llm_no_cache=True,
        llm_no_store=True,
    )

    result = await action._execute(tree_in_cxt=tree, answer_in_cxt="answer")

    assert result.violated == []


def test_build_rule_tree_from_mapping() -> None:
    """from_mapping builds one action per mapping entry with the right fields."""
    examples = [RubricExample(question="Q", good_answer="g")]
    actions = BuildRuleTree.from_mapping({"k1": ("tree-one", examples), "k2": ("tree-two", examples)})

    assert [action.output_key for action in actions] == ["k1", "k2"]
    assert [action.tree_name for action in actions] == ["tree-one", "tree-two"]
    assert all(action.examples == examples for action in actions)


def test_check_rule_tree_from_mapping() -> None:
    """from_mapping builds one action per mapping entry with the right context keys."""
    actions = CheckRuleTree.from_mapping({"k1": ("tree_key", "answer_key")})

    assert actions[0].output_key == "k1"
    assert actions[0].tree_key == "tree_key"
    assert actions[0].answer_key == "answer_key"

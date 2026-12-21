"""Tests for rubric extraction, criteria refinement, and tree maintenance."""

import math
from collections.abc import Generator
from dataclasses import dataclass, field

import pytest
from fabricatio_mock.constants import DUMMY_EVALUATION_GROUP
from fabricatio_mock.models.evaluation import EvaluationResponse
from fabricatio_mock.models.mock_role import LLMTestRole
from fabricatio_mock.utils import setup_dummy_evaluations, setup_dummy_responses
from fabricatio_rule.capabilities import extract as extract_module
from fabricatio_rule.capabilities.extract import RubricExtraction
from fabricatio_rule.models.rule import RubricExample, RuleNode, RuleTree


class ExtractionRole(LLMTestRole, RubricExtraction):
    """A test role carrying the extraction capability against the dummy groups."""

    evaluation_send_to: str | None = DUMMY_EVALUATION_GROUP
    evaluation_no_cache: bool | None = True
    evaluation_no_store: bool | None = True


@dataclass
class _RecordingTemplates:
    """Captures the template render calls made through the extraction module."""

    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def render_template(self, name: str, data: dict[str, str]) -> str:
        """Record one render call and return a stub prompt."""
        self.calls.append((name, data))
        return f"{name}|{data.get('question', '')}"


def _depths(tree: RuleTree) -> dict[str, int]:
    """Map each node title to its depth in the tree."""
    depths: dict[str, int] = {tree.root.title: 0}
    frontier: list[tuple[RuleNode, int]] = [(child, 1) for child in tree.root.children]
    while frontier:
        next_frontier: list[tuple[RuleNode, int]] = []
        for node, depth in frontier:
            depths[node.title] = depth
            next_frontier.extend((child, depth + 1) for child in node.children)
        frontier = next_frontier
    return depths


def _setup_scope_route_example(*tail: str) -> None:
    """Scripts two examples: five candidates split into two scopes, then `tail` answers the routed sixth.

    The dummy LLM queue is FIFO and shared by every call; the prefix scripts the first
    example's baseline answer, its criteria proposal, and its regenerated answer, four
    equivalence checks, the partition, and both group namings, plus the second
    example's baseline answer, criteria proposal, and regenerated answer. `tail`
    scripts the sixth candidate's scope routing and whatever the insert then asks
    (e.g. the equivalence check inside a scope).
    """
    setup_dummy_responses(
        "Ordinary answer one.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."},'
        ' {"title": "Cand 4", "description": "Alpha criterion four."},'
        ' {"title": "Cand 5", "description": "Alpha criterion five."}]',
        "Regenerated answer one.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}, {"indices": [3, 4, 5]}]',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
        '{"title": "Beta scope", "description": "Criteria about beta."}',
        "Ordinary answer two.",
        '[{"title": "New claim", "description": "States a new claim."}]',
        "Regenerated answer two.",
        *tail,
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.9))


@pytest.fixture
def role() -> ExtractionRole:
    """Build an extraction role isolated from the shared cache."""
    return ExtractionRole(name="extractor", description="test")


@pytest.fixture
def example() -> RubricExample:
    """A question with a good and a bad answer."""
    return RubricExample(
        question="Does the summary state the article's main claim?",
        good_answer="The summary states that the study found a correlation between X and Y.",
        bad_answer="The summary only mentions the authors' affiliation.",
    )


@pytest.fixture
def recording_templates() -> Generator[_RecordingTemplates, None, None]:
    """Swap the extraction module's template manager for a recorder, then restore it."""
    recorder = _RecordingTemplates()
    original = extract_module.TEMPLATE_MANAGER
    extract_module.TEMPLATE_MANAGER = recorder
    try:
        yield recorder
    finally:
        extract_module.TEMPLATE_MANAGER = original


async def test_convergence_on_the_first_round_returns_the_criteria(
    role: ExtractionRole, example: RubricExample
) -> None:
    """An answer regenerated under the proposed criteria that matches the ground truth ends extraction."""
    setup_dummy_responses(
        "The summary only mentions the authors' affiliation.",
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
        "The summary states that the study found a correlation between X and Y.",
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert [node.description for node in nodes] == ["States the correlation between X and Y."]
    assert all(node.weight == 1.0 for node in nodes)


async def test_trace_records_the_full_process(role: ExtractionRole, example: RubricExample) -> None:
    """A trace list collects baseline, criteria, regenerate, judge and decision events."""
    setup_dummy_responses(
        "The summary only mentions the authors' affiliation.",
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
        "The summary states that the study found a correlation between X and Y.",
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    trace: list[dict] = []

    nodes = await role.extract_rubrics(example, trace=trace)

    assert nodes is not None
    assert [event["stage"] for event in trace] == ["baseline", "criteria", "regenerate", "judge", "decision"]
    assert trace[0]["response"] == "The summary only mentions the authors' affiliation."
    assert trace[1]["response"] == ["States the claim: States the correlation between X and Y."]
    assert trace[3]["verdict"] is True
    assert trace[4] == {"stage": "decision", "accepted": True, "rounds": 1}


async def test_a_failed_round_updates_the_criteria(
    role: ExtractionRole, example: RubricExample, recording_templates: _RecordingTemplates
) -> None:
    """A non-converging answer triggers a criteria update, and the updated criteria are what converge returns."""
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "Vague", "description": "The summary is well written."}]',
        "regenerated under vague criteria",
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
        "regenerated under the updated criteria",
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.1),  # round 1: the answer is far from the ground truth
        EvaluationResponse.judged(0.9),  # round 2: the answer is close enough
    )

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert nodes[0].title == "States the claim"
    assert recording_templates.calls[0][1] == {"question": example.question}
    from_diff = recording_templates.calls[1][1]
    assert from_diff["ordinary_answer"] == "ordinary answer"
    assert from_diff["good_answer"] == example.good_answer
    assert from_diff["parent_title"] == ""
    assert recording_templates.calls[2][1] == {
        "question": example.question,
        "criteria": "1. Vague: The summary is well written.",
    }
    assert [name for name, _ in recording_templates.calls] == [
        "built-in/rubric_baseline_answer",
        "built-in/rubric_criteria_from_diff",
        "built-in/rubric_answer_with_criteria",
        "built-in/rubric_criteria_update",
        "built-in/rubric_answer_with_criteria",
    ]
    update = recording_templates.calls[3][1]
    assert "well written" in update["criteria"]
    assert update["generated_answer"] == "regenerated under vague criteria"
    assert update["good_answer"] == example.good_answer


async def test_parent_subscope_reaches_the_criteria_prompts(
    role: ExtractionRole, example: RubricExample, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a parent, both criteria prompts carry the parent's title and description."""
    recorder = _RecordingTemplates()
    monkeypatch.setattr(extract_module, "TEMPLATE_MANAGER", recorder)
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "Vague", "description": "The summary is well written."}]',
        "regenerated answer",
        '[{"title": "Sub claim", "description": "States the sub claim."}]',
        "regenerated again",
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.1), EvaluationResponse.judged(0.9))
    parent = RuleNode(title="Parent", description="Parent criterion.", weight=1.0)

    nodes = await role.extract_rubrics(example, parent=parent)

    assert nodes is not None
    assert recorder.calls[0][1] == {"question": example.question}
    assert recorder.calls[1][0] == "built-in/rubric_criteria_from_diff"
    assert recorder.calls[1][1]["parent_title"] == "Parent"
    assert recorder.calls[1][1]["parent_description"] == "Parent criterion."
    assert recorder.calls[3][0] == "built-in/rubric_criteria_update"
    assert recorder.calls[3][1]["parent_title"] == "Parent"
    assert recorder.calls[3][1]["parent_description"] == "Parent criterion."
    assert recorder.calls[2][1] == {"question": example.question, "criteria": "1. Vague: The summary is well written."}


async def test_a_missing_good_answer_stops_extraction_before_any_call(
    role: ExtractionRole, recording_templates: _RecordingTemplates
) -> None:
    """The loop is ground-truth anchored: an example without a good answer yields None and no LLM call."""
    setup_dummy_responses("never consumed")

    nodes = await role.extract_rubrics(RubricExample(question="Q", bad_answer="b"))

    assert nodes is None
    assert recording_templates.calls == []


async def test_an_unparsable_criteria_update_keeps_the_previous_criteria(
    role: ExtractionRole, example: RubricExample
) -> None:
    """A criteria update that cannot be parsed keeps the previous criteria; the loop continues with them."""
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
        "regenerated one",
        "the update could not be parsed",
        "still unparsable",
        "unparsable again",
        "regenerated two",
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.1), EvaluationResponse.judged(0.9))

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert [node.title for node in nodes] == ["States the claim"]


async def test_duplicate_criteria_merge_instead_of_duplicating(role: ExtractionRole) -> None:
    """Two examples proposing the same criterion yield one node, not two."""
    setup_dummy_responses(
        "ordinary one.",
        '[{"title": "First", "description": "States the claim."}]',
        "regenerated one.",
        "ordinary two.",
        '[{"title": "Second", "description": "States the claim."}]',
        "regenerated two.",
        '{"duplicate_of": 1}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.9))
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="merge-test")

    assert len(tree.root.children) == 1
    assert tree.root.children[0].title == "First"
    assert tree.root.weight == 1.0
    assert tree.root.children[0].weight == pytest.approx(1.0)


async def test_children_weights_are_rebalanced_after_attach(role: ExtractionRole) -> None:
    """Attaching two distinct criteria splits the root weight equally between them."""
    setup_dummy_responses(
        "ordinary one.",
        '[{"title": "First", "description": "States the claim."}]',
        "regenerated one.",
        "ordinary two.",
        '[{"title": "Second", "description": "Mentions the affiliation."}]',
        "regenerated two.",
        '{"duplicate_of": 0}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.9))
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="rebalance-test")

    children = tree.root.children
    assert len(children) == 2
    assert children[0].weight == pytest.approx(0.5)
    assert children[1].weight == pytest.approx(0.5)
    assert math.isclose(sum(child.weight for child in children), tree.root.weight)


async def test_node_size_overflow_splits_downward(role: ExtractionRole) -> None:
    """An overflowing root partitions its children into scope groups; multi-member groups become intermediates."""
    setup_dummy_responses(
        "ordinary answer.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."}]',
        "regenerated answer.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}, {"indices": [3]}]',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="split-test", node_size=2)

    root_children = tree.root.children
    assert len(root_children) == 2
    first, second = root_children
    assert first.title == "Alpha scope"
    assert [child.title for child in first.children] == ["Cand 1", "Cand 2"]
    assert first.weight == pytest.approx(2 / 3)
    assert second.title == "Cand 3"
    assert second.weight == pytest.approx(1 / 3)
    assert all(math.isclose(child.weight, 1 / 3) for child in first.children)
    assert math.isclose(sum(child.weight for child in first.children), first.weight)
    assert tree.root.weight == 1.0
    assert math.isclose(sum(child.weight for child in root_children), tree.root.weight)
    depths = _depths(tree)
    assert depths["Cand 1"] == 2
    assert depths["Cand 2"] == 2
    assert depths["Cand 3"] == 1


async def test_invalid_partition_is_retried_until_valid(role: ExtractionRole) -> None:
    """An invalid partition reply is retried; the next valid reply splits the node."""
    setup_dummy_responses(
        "ordinary answer.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."}]',
        "regenerated answer.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}]',
        '[{"indices": [1, 2]}, {"indices": [3]}]',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="retry-partition-test", node_size=2)

    root_children = tree.root.children
    assert len(root_children) == 2
    assert root_children[0].title == "Alpha scope"
    assert [child.title for child in root_children[0].children] == ["Cand 1", "Cand 2"]
    assert root_children[1].title == "Cand 3"


async def test_unpartitionable_overflow_keeps_its_children(role: ExtractionRole) -> None:
    """When every partition attempt is invalid, the node keeps its overflowing children."""
    setup_dummy_responses(
        "ordinary answer.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."}]',
        "regenerated answer.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}]',
        '[{"indices": [1, 2]}]',
        '[{"indices": [1, 2]}]',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="unpartitioned-test", node_size=2)

    assert [child.title for child in tree.root.children] == ["Cand 1", "Cand 2", "Cand 3"]
    assert math.isclose(sum(child.weight for child in tree.root.children), tree.root.weight)


async def test_overflow_split_propagates_upward(role: ExtractionRole) -> None:
    """A split of an overflowing child replaces it in its parent and propagates upward when the parent overflows."""
    setup_dummy_responses(
        "ordinary answer.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."},'
        ' {"title": "Cand 4", "description": "Alpha criterion four."}]',
        "regenerated answer.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}, {"indices": [3]}]',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
        '{"scope": 1}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}, {"indices": [3]}]',
        '{"title": "Beta scope", "description": "Criteria about beta."}',
        '[{"indices": [1, 2]}, {"indices": [3]}]',
        '{"title": "Gamma scope", "description": "Criteria about gamma."}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="propagation-test", node_size=2)

    root_children = tree.root.children
    assert [child.title for child in root_children] == ["Gamma scope", "Cand 3"]
    gamma, third = root_children
    assert gamma.weight == pytest.approx(2 / 3)
    assert third.weight == pytest.approx(1 / 3)
    assert [child.title for child in gamma.children] == ["Beta scope", "Cand 4"]
    beta, fourth = gamma.children
    assert beta.weight == pytest.approx(4 / 9)
    assert fourth.weight == pytest.approx(2 / 9)
    assert all(math.isclose(child.weight, 2 / 9) for child in beta.children)
    depths = _depths(tree)
    assert depths["Cand 1"] == 3
    assert depths["Cand 2"] == 3
    assert depths["Cand 3"] == 1
    assert depths["Cand 4"] == 2
    assert math.isclose(sum(child.weight for child in tree.root.children), tree.root.weight)
    assert math.isclose(sum(child.weight for child in gamma.children), gamma.weight)
    assert math.isclose(sum(child.weight for child in beta.children), beta.weight)


async def test_non_root_split_leaves_the_parent_within_node_size(role: ExtractionRole) -> None:
    """A split of a non-root node that leaves the parent within `node_size` does not split the parent."""
    setup_dummy_responses(
        "ordinary one.",
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."},'
        ' {"title": "Cand 4", "description": "Alpha criterion four."}]',
        "regenerated one.",
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2, 3]}, {"indices": [4]}]',
        '{"title": "Group one", "description": "The first three criteria."}',
        "ordinary two.",
        '[{"title": "Cand 5", "description": "Alpha criterion five."}]',
        "regenerated two.",
        '{"scope": 1}',
        '{"duplicate_of": 0}',
        '[{"indices": [1, 2]}, {"indices": [3, 4]}]',
        '{"title": "Group A", "description": "Criteria one and two."}',
        '{"title": "Group B", "description": "Criteria three and five."}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.9))
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="parent-kept-test", node_size=3)

    root_children = tree.root.children
    assert [child.title for child in root_children] == ["Group A", "Group B", "Cand 4"]
    first, second, fourth = root_children
    assert [child.title for child in first.children] == ["Cand 1", "Cand 2"]
    assert [child.title for child in second.children] == ["Cand 3", "Cand 5"]
    assert first.weight == pytest.approx(3 / 8)
    assert second.weight == pytest.approx(3 / 8)
    assert fourth.weight == pytest.approx(1 / 4)
    assert math.isclose(sum(child.weight for child in root_children), tree.root.weight)
    assert math.isclose(sum(child.weight for child in first.children), first.weight)
    assert math.isclose(sum(child.weight for child in second.children), second.weight)
    depths = _depths(tree)
    assert depths["Cand 1"] == 2
    assert depths["Cand 5"] == 2
    assert depths["Cand 4"] == 1


async def test_scope_routing_attaches_candidate_inside_the_scope(role: ExtractionRole) -> None:
    """A candidate the LLM routes into a scope lands inside that scope, not at the root."""
    _setup_scope_route_example('{"scope": 1}', '{"duplicate_of": 0}')
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="scope-route-test")

    alpha, beta = tree.root.children
    assert alpha.title == "Alpha scope"
    assert beta.title == "Beta scope"
    assert [child.title for child in alpha.children] == ["Cand 1", "Cand 2", "New claim"]
    assert "New claim" not in {child.title for child in tree.root.children}
    assert _depths(tree)["New claim"] == 2


async def test_scope_zero_attaches_at_the_current_node(role: ExtractionRole) -> None:
    """A candidate the LLM routes to no scope attaches at the current node."""
    _setup_scope_route_example('{"scope": 0}', '{"duplicate_of": 0}')
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="scope-zero-test")

    assert [child.title for child in tree.root.children] == ["Alpha scope", "Beta scope", "New claim"]
    assert _depths(tree)["New claim"] == 1
    assert all(math.isclose(child.weight, 1 / 3) for child in tree.root.children)
    assert math.isclose(sum(child.weight for child in tree.root.children), tree.root.weight)


async def test_out_of_range_scope_index_is_retried(role: ExtractionRole) -> None:
    """A scope choice pointing past the offered scopes is retried; the next valid choice attaches."""
    _setup_scope_route_example('{"scope": 9}', '{"scope": 0}', '{"duplicate_of": 0}')
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="scope-retry-test")

    assert [child.title for child in tree.root.children] == ["Alpha scope", "Beta scope", "New claim"]
    assert _depths(tree)["New claim"] == 1


async def test_routed_candidate_preserves_weight_invariants(role: ExtractionRole) -> None:
    """Scope-routed insertion keeps every node's children summing to it and splits weights equally."""
    _setup_scope_route_example('{"scope": 1}', '{"duplicate_of": 0}')
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="scope-weights-test")

    alpha, beta = tree.root.children
    assert math.isclose(sum(child.weight for child in tree.root.children), tree.root.weight)
    assert math.isclose(sum(child.weight for child in alpha.children), alpha.weight)
    assert math.isclose(sum(child.weight for child in beta.children), beta.weight)
    assert all(math.isclose(child.weight, alpha.weight / 3) for child in alpha.children)
    assert all(math.isclose(child.weight, beta.weight / 3) for child in beta.children)


async def test_equivalent_candidates_in_one_batch_merge(role: ExtractionRole) -> None:
    """A candidate restating an earlier candidate of the same batch is dropped."""
    setup_dummy_responses(
        "ordinary answer.",
        '[{"title": "First", "description": "States the claim."},'
        ' {"title": "Second", "description": "States the claim."}]',
        "regenerated answer.",
        '{"duplicate_of": 1}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="in-batch-test")

    assert len(tree.root.children) == 1
    assert tree.root.children[0].title == "First"
    assert tree.root.children[0].weight == pytest.approx(1.0)


async def test_out_of_range_equivalence_index_is_retried(role: ExtractionRole) -> None:
    """An equivalence verdict pointing past the existing children is retried."""
    setup_dummy_responses(
        "ordinary one.",
        '[{"title": "First", "description": "States the claim."}]',
        "regenerated one.",
        "ordinary two.",
        '[{"title": "Second", "description": "Mentions the affiliation."}]',
        "regenerated two.",
        '{"duplicate_of": 9}',
        '{"duplicate_of": 0}',
    )
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.9))
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="equivalence-retry-test")

    assert [child.title for child in tree.root.children] == ["First", "Second"]
    assert math.isclose(sum(child.weight for child in tree.root.children), tree.root.weight)


async def test_decompose_node_attaches_subscope_children(role: ExtractionRole, example: RubricExample) -> None:
    """Child criteria proposed under a node are gated, attached, and rebalanced under it."""
    setup_dummy_responses('[{"title": "Sub one", "description": "States the claim precisely."}]')
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.1))
    parent = RuleNode(title="Parent", description="Parent criterion.", weight=1.0)

    children = await role.decompose_node(parent, [example])

    assert children is not None
    assert [child.title for child in children] == ["Sub one"]
    assert parent.children[0].title == "Sub one"
    assert parent.children[0].weight == pytest.approx(1.0)


async def test_exhausted_rounds_return_none(
    role: ExtractionRole, example: RubricExample, recording_templates: _RecordingTemplates
) -> None:
    """When the regenerated answers never converge, extraction gives up; the final round skips the update call."""
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "Vague one", "description": "The summary is clear."}]',
        "regenerated one",
        '[{"title": "Vague two", "description": "The summary reads nicely."}]',
        "regenerated two",
        '[{"title": "Vague three", "description": "The summary is well written."}]',
        "regenerated three",
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.1),
    )

    nodes = await role.extract_rubrics(example)

    assert nodes is None
    names = [name for name, _ in recording_templates.calls]
    assert names.count("built-in/rubric_criteria_update") == 2
    assert names.count("built-in/rubric_answer_with_criteria") == 3
    assert recording_templates.calls[6][1]["criteria"] == "1. Vague three: The summary is well written."

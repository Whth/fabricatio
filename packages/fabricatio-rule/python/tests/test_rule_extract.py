"""Tests for rubric extraction, critic gating, and tree maintenance."""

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

_GROUP_ANGLES: dict[str, float] = {"one": 0.0, "two": 25.0, "three": 50.0}
"""Directions (degrees) the grouping test embeds its alpha criteria at.

Adjacent directions are 25 degrees apart: their cosine (~0.906) sits above the group
threshold (0.8) but below the duplicate threshold (0.95), so the criteria group
without merging.
"""


class ExtractionRole(LLMTestRole, RubricExtraction):
    """A test role carrying the extraction capability against the dummy groups."""

    evaluation_send_to: str | None = DUMMY_EVALUATION_GROUP
    evaluation_no_cache: bool | None = True
    evaluation_no_store: bool | None = True


class _DuplicateRole(ExtractionRole):
    """An extraction role whose embeddings make every criterion identical."""

    async def vectorize(self, input_text: str | list[str], **kwargs) -> list[list[float]]:
        """Embed every text to the same unit vector."""
        texts = [input_text] if isinstance(input_text, str) else list(input_text)
        return [[1.0, 0.0] for _ in texts]


class _DistinctRole(ExtractionRole):
    """An extraction role whose embeddings keep distinct criteria apart."""

    async def vectorize(self, input_text: str | list[str], **kwargs) -> list[list[float]]:
        """Embed claim texts to one axis and everything else to the other."""
        texts = [input_text] if isinstance(input_text, str) else list(input_text)
        return [[1.0, 0.0] if "claim" in text else [0.0, 1.0] for text in texts]


class _GroupingRole(ExtractionRole):
    """An extraction role embedding alpha criteria at distinct directions."""

    async def vectorize(self, input_text: str | list[str], **kwargs) -> list[list[float]]:
        """Embed each alpha criterion at the direction its text names."""
        texts = [input_text] if isinstance(input_text, str) else list(input_text)
        vectors: list[list[float]] = []
        for text in texts:
            degrees = next((angle for key, angle in _GROUP_ANGLES.items() if key in text), 0.0)
            vectors.append([math.cos(math.radians(degrees)), math.sin(math.radians(degrees))])
        return vectors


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


async def test_good_and_bad_verdicts_gate_candidates(role: ExtractionRole, example: RubricExample) -> None:
    """A candidate the good answer satisfies and the bad answer fails is accepted."""
    setup_dummy_responses('[{"title": "States the claim", "description": "States the correlation between X and Y."}]')
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.1))

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert [node.description for node in nodes] == ["States the correlation between X and Y."]
    assert all(node.weight == 1.0 for node in nodes)


async def test_revision_loop_replaces_rejected_candidates(
    role: ExtractionRole, example: RubricExample, recording_templates: _RecordingTemplates
) -> None:
    """When every candidate fails the gate, the revision template re-prompts and the next round can pass."""
    setup_dummy_responses(
        '[{"title": "Vague", "description": "The summary is well written."}]',
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.1),  # round 1: the good answer fails the vague criterion
        EvaluationResponse.judged(0.9),  # round 2: the good answer satisfies the claim criterion
        EvaluationResponse.judged(0.1),  # round 2: the bad answer fails it
    )

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert nodes[0].title == "States the claim"
    assert recording_templates.calls[0][0] == "built-in/rubric_extraction"
    assert recording_templates.calls[1][0] == "built-in/rubric_revision"
    assert "well written" in recording_templates.calls[1][1]["feedback"]


async def test_parent_subscope_reaches_the_prompt(
    role: ExtractionRole, example: RubricExample, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a parent, the extraction prompt carries the parent's title and description."""
    recorder = _RecordingTemplates()
    monkeypatch.setattr(extract_module, "TEMPLATE_MANAGER", recorder)
    setup_dummy_responses('[{"title": "Sub claim", "description": "States the sub claim."}]')
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.1))
    parent = RuleNode(title="Parent", description="Parent criterion.", weight=1.0)

    nodes = await role.extract_rubrics(example, parent=parent)

    assert nodes is not None
    assert recorder.calls[0][0] == "built-in/rubric_extraction"
    data = recorder.calls[0][1]
    assert data["parent_title"] == "Parent"
    assert data["parent_description"] == "Parent criterion."
    assert data["question"] == example.question


async def test_duplicate_criteria_merge_instead_of_duplicating() -> None:
    """Two examples proposing the same criterion yield one node, not two."""
    role = _DuplicateRole(name="merger", description="test")
    setup_dummy_responses(
        '[{"title": "First", "description": "States the claim."}]',
        '[{"title": "Second", "description": "States the claim."}]',
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.9),
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.9),
        EvaluationResponse.judged(0.1),
    )
    examples = [
        RubricExample(question="Q1", good_answer="g1", bad_answer="b1"),
        RubricExample(question="Q2", good_answer="g2", bad_answer="b2"),
    ]

    tree = await role.build_tree(examples, name="merge-test")

    assert len(tree.root.children) == 1
    assert tree.root.children[0].title == "First"
    assert tree.root.weight == 1.0
    assert tree.root.children[0].weight == pytest.approx(1.0)


async def test_children_weights_are_rebalanced_after_attach() -> None:
    """Attaching two distinct criteria splits the root weight equally between them."""
    role = _DistinctRole(name="splitter", description="test")
    setup_dummy_responses(
        '[{"title": "First", "description": "States the claim."}]',
        '[{"title": "Second", "description": "Mentions the affiliation."}]',
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.9),
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.9),
        EvaluationResponse.judged(0.1),
    )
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


async def test_node_size_overflow_splits_downward() -> None:
    """Overflowing children regroup under an intermediate node and become grandchildren."""
    role = _GroupingRole(name="grouping", description="test")
    setup_dummy_responses(
        '[{"title": "Cand 1", "description": "Alpha criterion one."},'
        ' {"title": "Cand 2", "description": "Alpha criterion two."},'
        ' {"title": "Cand 3", "description": "Alpha criterion three."}]',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
        '{"title": "Alpha scope", "description": "Criteria about alpha."}',
    )
    setup_dummy_evaluations(*([EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.1)] * 3))
    examples = [RubricExample(question="Q", good_answer="g", bad_answer="b")]

    tree = await role.build_tree(examples, name="split-test", node_size=2)

    root_children = tree.root.children
    assert len(root_children) == 2
    first, second = root_children
    assert first.title == "Alpha scope"
    assert [child.title for child in first.children] == ["Cand 1", "Cand 2"]
    assert first.weight == pytest.approx(2 / 3)
    assert second.weight == pytest.approx(1 / 3)
    assert [child.title for child in second.children] == ["Cand 3"]
    assert all(math.isclose(child.weight, 1 / 3) for child in first.children)
    assert math.isclose(sum(child.weight for child in first.children), first.weight)
    assert math.isclose(sum(child.weight for child in root_children), tree.root.weight)
    depths = _depths(tree)
    assert depths["Cand 1"] == 2
    assert depths["Cand 2"] == 2
    assert depths["Cand 3"] == 2


async def test_decompose_node_attaches_subscope_children(example: RubricExample) -> None:
    """Child criteria proposed under a node are gated, attached, and rebalanced under it."""
    role = _DistinctRole(name="decomposer", description="test")
    setup_dummy_responses('[{"title": "Sub one", "description": "States the claim precisely."}]')
    setup_dummy_evaluations(EvaluationResponse.judged(0.9), EvaluationResponse.judged(0.1))
    parent = RuleNode(title="Parent", description="Parent criterion.", weight=1.0)

    children = await role.decompose_node(parent, [example])

    assert children is not None
    assert [child.title for child in children] == ["Sub one"]
    assert parent.children[0].title == "Sub one"
    assert parent.children[0].weight == pytest.approx(1.0)


async def test_exhausted_rounds_return_none(role: ExtractionRole, example: RubricExample) -> None:
    """When every round's candidates fail the gate, extraction gives up and returns None."""
    setup_dummy_responses(
        '[{"title": "Vague one", "description": "The summary is clear."}]',
        '[{"title": "Vague two", "description": "The summary is well written."}]',
        '[{"title": "Vague three", "description": "The summary reads nicely."}]',
    )
    setup_dummy_evaluations(
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.1),
        EvaluationResponse.judged(0.1),
    )

    nodes = await role.extract_rubrics(example)

    assert nodes is None

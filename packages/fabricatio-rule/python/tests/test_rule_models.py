"""Tests for the rule tree models and the package configuration."""

import pytest
from fabricatio_rule.config import RuleConfig, rule_config
from fabricatio_rule.models.rule import CheckResult, RubricEquivalence, RubricExample, RuleNode, RuleTree


def _leaf(title: str, weight: float) -> RuleNode:
    """Build a leaf node with the given title and weight."""
    return RuleNode(title=title, description=f"Criterion {title}.", weight=weight)


def _sample_tree() -> RuleTree:
    """Build root(1.0) with children a(0.6) and b(0.4)."""
    root = RuleNode(
        title="root", description="Root criterion.", weight=1.0, children=[_leaf("a", 0.6), _leaf("b", 0.4)]
    )
    return RuleTree(name="sample", root=root)


class TestRubricExample:
    """Tests for the RubricExample validator."""

    def test_accepts_good_or_bad_answer(self) -> None:
        """An example with a good answer, a bad answer, or both is accepted."""
        RubricExample(question="q", good_answer="g")
        RubricExample(question="q", bad_answer="b")
        RubricExample(question="q", good_answer="g", bad_answer="b")

    def test_requires_one_answer(self) -> None:
        """An example without any answer is rejected."""
        with pytest.raises(ValueError, match="good_answer or bad_answer"):
            RubricExample(question="q")


class TestRuleNode:
    """Tests for the RuleNode weight invariant."""

    def test_children_weights_may_sum_to_parent(self) -> None:
        """Children whose weights sum to the parent weight are accepted."""
        node = RuleNode(title="p", description="d", weight=1.0, children=[_leaf("a", 0.5), _leaf("b", 0.5)])
        assert sum(child.weight for child in node.children) == pytest.approx(1.0)

    def test_children_weights_must_sum_to_parent(self) -> None:
        """Children whose weights miss the parent weight are rejected."""
        with pytest.raises(ValueError, match="Children weights sum"):
            RuleNode(title="p", description="d", weight=1.0, children=[_leaf("a", 0.5), _leaf("b", 0.4)])

    def test_weight_must_be_positive(self) -> None:
        """A non-positive weight is rejected."""
        with pytest.raises(ValueError, match="greater than"):
            RuleNode(title="n", description="d", weight=0.0)

    def test_bfs_order(self) -> None:
        """The bfs iterator yields the root first, then nodes level by level."""
        tree = _sample_tree()
        assert [node.title for node in tree.bfs()] == ["root", "a", "b"]
        assert [node.title for node in tree.nodes()] == ["root", "a", "b"]


class TestRuleTree:
    """Tests for the RuleTree validators."""

    def test_root_weight_must_be_one(self) -> None:
        """A root whose weight is not 1.0 is rejected."""
        with pytest.raises(ValueError, match="root weight"):
            RuleTree(name="t", root=RuleNode(title="r", description="d", weight=0.5))

    def test_node_size_requires_at_least_two(self) -> None:
        """A node size below two is rejected: a split needs groups of at least two."""
        with pytest.raises(ValueError, match="greater than or equal to 2"):
            RuleTree(name="t", root=_leaf("r", 1.0), node_size=1)


class TestCheckResult:
    """Tests for the CheckResult model."""

    def test_holds_violated_nodes(self) -> None:
        """A check result carries its violated nodes, instruction, and total weight."""
        result = CheckResult(violated=[_leaf("a", 0.6)], instruction="fix a", total_weight=0.6)
        assert result.total_weight == pytest.approx(0.6)
        assert result.violated[0].title == "a"


class TestRubricEquivalence:
    """Tests for the RubricEquivalence model."""

    def test_defaults_to_a_new_criterion(self) -> None:
        """A verdict without an explicit index marks the candidate as a new criterion."""
        assert RubricEquivalence().duplicate_of == 0


class TestRuleConfig:
    """Tests for the package configuration."""

    def test_defaults(self) -> None:
        """Every configuration field keeps its documented default."""
        cfg = RuleConfig()
        assert cfg.rubric_baseline_answer_template == "built-in/rubric_baseline_answer"
        assert cfg.rubric_criteria_from_diff_template == "built-in/rubric_criteria_from_diff"
        assert cfg.rubric_answer_with_criteria_template == "built-in/rubric_answer_with_criteria"
        assert cfg.rubric_criteria_update_template == "built-in/rubric_criteria_update"
        assert cfg.child_rubric_template == "built-in/child_rubric"
        assert cfg.group_rubric_template == "built-in/group_rubric"
        assert cfg.dedupe_rubric_template == "built-in/dedupe_rubric"
        assert cfg.partition_rubric_template == "built-in/partition_rubric"
        assert cfg.scope_routing_template == "built-in/scope_routing"
        assert cfg.censor_correction_template == "built-in/censor_correction"
        assert cfg.node_size == 4
        assert cfg.max_extraction_rounds == 3
        assert cfg.judge_backend == "auto"

    def test_singleton(self) -> None:
        """The module singleton is a RuleConfig instance."""
        assert isinstance(rule_config, RuleConfig)

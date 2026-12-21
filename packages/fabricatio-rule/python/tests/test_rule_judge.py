"""Tests for RuleJudge: evaluation-route and LLM verdict routes, selection, and fallback."""

from types import SimpleNamespace

import pytest
from fabricatio_mock.constants import DUMMY_EVALUATION_GROUP, DUMMY_LLM_GROUP
from fabricatio_mock.models.evaluation import EvaluationResponse
from fabricatio_mock.utils import code_block, setup_dummy_evaluations, setup_dummy_responses
from fabricatio_rule.capabilities import judge as judge_module
from fabricatio_rule.capabilities.check import RuleCheck
from fabricatio_rule.capabilities.extract import RubricExtraction
from fabricatio_rule.capabilities.judge import RuleJudge
from fabricatio_rule.config import rule_config
from fabricatio_rule.models.rule import RubricExample, RuleNode, RuleTree


class LlmJudgeRole(RuleJudge):
    """A verdict role with only the LLM route available (no evaluation group configured)."""

    llm_send_to: str | None = DUMMY_LLM_GROUP
    llm_no_cache: bool | None = True
    llm_no_store: bool | None = True


class DualJudgeRole(LlmJudgeRole):
    """A verdict role with both an evaluation group and the LLM group configured."""

    evaluation_send_to: str | None = DUMMY_EVALUATION_GROUP
    evaluation_no_cache: bool | None = True
    evaluation_no_store: bool | None = True


class LlmExtractionRole(RubricExtraction):
    """An extraction role whose convergence judge can only use the LLM judge."""

    llm_send_to: str | None = DUMMY_LLM_GROUP
    llm_no_cache: bool | None = True
    llm_no_store: bool | None = True


class LlmCheckRole(RuleCheck):
    """A rule-check role whose verdicts can only use the LLM judge."""

    llm_send_to: str | None = DUMMY_LLM_GROUP
    llm_no_cache: bool | None = True
    llm_no_store: bool | None = True


@pytest.fixture(autouse=True)
def _isolated_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test on the default backend and isolate the global evaluation config."""
    monkeypatch.setattr(rule_config, "judge_backend", "auto")
    monkeypatch.setattr(judge_module, "CONFIG", SimpleNamespace(evaluation=SimpleNamespace(send_to=None)))


async def test_auto_uses_evaluation_route_when_configured() -> None:
    """With an evaluation group configured, `auto` asks the evaluation route, not the LLM."""
    setup_dummy_evaluations(EvaluationResponse.judged(0.9))
    setup_dummy_responses(code_block("false", "json"))  # would flip the verdict if used

    verdict = await DualJudgeRole().judge_verdict("the state", "Does the state satisfy?")

    assert verdict is True


async def test_auto_uses_llm_when_no_evaluation_group_is_configured() -> None:
    """Without an evaluation group, `auto` answers through the LLM judge (`ajudge`)."""
    setup_dummy_responses(code_block("true", "json"))

    verdict = await LlmJudgeRole().judge_verdict("the state", "Does the state satisfy?")

    assert verdict is True


async def test_auto_falls_back_to_llm_when_the_evaluation_call_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """An evaluation-route failure degrades to the LLM judge instead of failing the verdict."""

    async def _boom(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("evaluation route is down")

    monkeypatch.setattr(DualJudgeRole, "evaluate_verdict", _boom)
    setup_dummy_responses(code_block("false", "json"))

    verdict = await DualJudgeRole().judge_verdict("the state", "Does the state satisfy?")

    assert verdict is False


async def test_llm_backend_never_touches_the_evaluation_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """`judge_backend = "llm"` answers on the completion route even when evaluation is configured."""
    monkeypatch.setattr(rule_config, "judge_backend", "llm")

    async def _boom(*args: object, **kwargs: object) -> bool:
        raise AssertionError("the evaluation route must not be called for the llm backend")

    monkeypatch.setattr(DualJudgeRole, "evaluate_verdict", _boom)
    setup_dummy_responses(code_block("true", "json"))

    verdict = await DualJudgeRole().judge_verdict("the state", "Does the state satisfy?")

    assert verdict is True


async def test_evaluation_backend_propagates_the_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """`judge_backend = "evaluation"` does not fall back: the evaluation error surfaces."""
    monkeypatch.setattr(rule_config, "judge_backend", "evaluation")

    async def _boom(*args: object, **kwargs: object) -> bool:
        raise RuntimeError("evaluation route is down")

    monkeypatch.setattr(LlmJudgeRole, "evaluate_verdict", _boom)

    with pytest.raises(RuntimeError, match="down"):
        await LlmJudgeRole().judge_verdict("the state", "Does the state satisfy?")


async def test_unknown_backend_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown `judge_backend` raises instead of silently picking a route."""
    monkeypatch.setattr(rule_config, "judge_backend", "magic")

    with pytest.raises(ValueError, match="judge_backend"):
        await LlmJudgeRole().judge_verdict("the state", "Does the state satisfy?")


async def test_extraction_convergence_runs_on_the_llm_judge() -> None:
    """Without an evaluation group, RubricExtraction judges convergence through `ajudge`."""
    role = LlmExtractionRole()
    setup_dummy_responses(
        "ordinary answer",
        '[{"title": "States the claim", "description": "States the correlation between X and Y."}]',
        "regenerated answer",
        code_block("true", "json"),  # the convergence judge accepts the regenerated answer
    )
    example = RubricExample(
        question="Does the summary state the article's main claim?",
        good_answer="The summary states that the study found a correlation between X and Y.",
        bad_answer="The summary only mentions the authors' affiliation.",
    )

    nodes = await role.extract_rubrics(example)

    assert nodes is not None
    assert [node.title for node in nodes] == ["States the claim"]


async def test_check_tree_runs_verdicts_on_the_llm_judge() -> None:
    """Without an evaluation group, RuleCheck asks the LLM judge every node's question."""
    role = LlmCheckRole()
    setup_dummy_responses(code_block("false", "json"))
    tree = RuleTree(
        name="single",
        root=RuleNode(title="root", description="Root criterion.", weight=1.0),
    )

    result = await role.check_tree(tree, "an answer that fails the criterion")

    assert [node.title for node in result.violated] == ["root"]

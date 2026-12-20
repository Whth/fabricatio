"""Judging rubric criteria through the evaluation route or an ordinary LLM completion."""

from abc import ABC
from typing import Unpack

from fabricatio_core import CONFIG
from fabricatio_core.capabilities.evaluate import UseEvaluation
from fabricatio_core.capabilities.usages import UseLLM
from fabricatio_core.journal import logger
from fabricatio_core.models.kwargs_types import EvaluationKwargs

from fabricatio_rule.config import rule_config

_JUDGE_BACKENDS = ("auto", "evaluation", "llm")


class RuleJudge(UseEvaluation, UseLLM, ABC):
    """Judges a state against one yes/no rubric criterion.

    A verdict does not have to come from a dedicated judge model: an ordinary LLM
    completion answers the same yes/no question just as well (`UseLLM.ajudge`), so two
    routes are available:

    - **evaluation** — `UseEvaluation.evaluate_verdict` on the evaluation route: a
      dedicated yes/no judge service (e.g. TypeSafe's Jev over the System One API);
    - **llm** — `UseLLM.ajudge` on the completion route: an ordinary LLM returning a
      JSON boolean produced from the `make_judgment` template.

    `rule_config.judge_backend` picks the route: `"evaluation"` uses only the evaluation
    route, `"llm"` uses only the completion judge, and `"auto"` (the default) uses the
    evaluation route when an evaluation group is configured (`evaluation_send_to` on the
    role or `[evaluation] send_to` in the config) and falls back to the LLM judge when it
    is not, or when the evaluation call fails.
    """

    def _evaluation_configured(self) -> bool:
        """Whether an evaluation route group is configured on the role or in the config."""
        return bool(self.evaluation_send_to or CONFIG.evaluation.send_to)

    async def judge_verdict(
        self,
        state: str,
        field: str,
        *,
        affirm_case: str | None = None,
        deny_case: str | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> bool:
        """Answers one yes/no criterion about `state` through the configured judge backend.

        Args:
            state: The text to judge.
            field: The yes/no question to judge the state against.
            affirm_case: What a yes means, when that needs saying.
            deny_case: What a no means, when that needs saying.
            **kwargs: Routing and cache parameters for whichever route answers.

        Returns:
            The verdict.

        Raises:
            ValueError: When `rule_config.judge_backend` is not a known backend.
        """
        backend = rule_config.judge_backend
        if backend not in _JUDGE_BACKENDS:
            raise ValueError(f"Unknown judge_backend `{backend}`; expected `auto`, `evaluation`, or `llm`.")
        if backend == "evaluation" or (backend == "auto" and self._evaluation_configured()):
            try:
                return await self.evaluate_verdict(
                    state=state,
                    field=field,
                    affirm_case=affirm_case,
                    deny_case=deny_case,
                    **kwargs,
                )
            except (ValueError, RuntimeError, OSError) as error:
                if backend == "evaluation":
                    raise
                logger.warn(f"Evaluation verdict failed ({error}); falling back to the LLM judge.")
        return await self._llm_verdict(state, field, affirm_case, deny_case, **kwargs)

    async def _llm_verdict(
        self,
        state: str,
        field: str,
        affirm_case: str | None,
        deny_case: str | None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> bool:
        """Asks the completion judge (`UseLLM.ajudge`) for the verdict."""
        verdict = await self.ajudge(
            f"{field}\n\n----- Start of State -----\n{state}\n----- End of State -----",
            affirm_case=affirm_case or "",
            deny_case=deny_case or "",
            **kwargs,
        )
        if verdict is None:
            logger.warn(f"The LLM judge returned no parsable boolean for: {field[:80]}")
        return bool(verdict)

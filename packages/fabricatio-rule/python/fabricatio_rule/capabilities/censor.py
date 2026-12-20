"""Censoring objects and strings against a rule tree: check, then correct what it rejects."""

from abc import ABC
from typing import Unpack

from fabricatio_capabilities.models.generic import ProposedUpdateAble
from fabricatio_core.capabilities.propose import Propose
from fabricatio_core.journal import logger
from fabricatio_core.models.generic import SketchedAble
from fabricatio_core.models.kwargs_types import EvaluationKwargs
from fabricatio_core.rust import TEMPLATE_MANAGER

from fabricatio_rule.capabilities.check import RuleCheck
from fabricatio_rule.config import rule_config
from fabricatio_rule.models.rule import CheckResult, RuleTree


class Censor(RuleCheck, Propose, ABC):
    """Censors objects and strings by checking them against a rule tree and correcting violations.

    The check runs through `RuleCheck.check_tree` (the configured judge backend:
    evaluation route or ordinary LLM). When the
    tree is satisfied the value passes through untouched; otherwise the LLM is asked to
    produce a corrected value guided by the check's concatenated instruction and an
    optional reference. Every method returns None when the correction itself fails.
    """

    def _correction_prompt(self, original: str, result: CheckResult, reference: str) -> str:
        """Renders the correction prompt from the original text, the violated rubrics, and the reference."""
        return TEMPLATE_MANAGER.render_template(
            rule_config.censor_correction_template,
            {"original": original, "instruction": result.instruction, "reference": reference},
        )

    async def censor_obj[M: SketchedAble](
        self, obj: M, tree: RuleTree, *, reference: str = "", **kwargs: Unpack[EvaluationKwargs]
    ) -> M | None:
        """Censors an object against a rule tree.

        The object is converted to text and checked; when no criterion is violated the
        original object is returned, otherwise the LLM proposes a corrected object
        guided by the violated rubrics and the reference.

        Args:
            obj: The object to check and correct.
            tree: The rule tree to check against.
            reference: Optional reference text guiding the correction.
            **kwargs: Routing and cache parameters for the evaluation and correction calls.

        Returns:
            The unchanged or corrected object, or None when the correction fails.
        """
        text = obj.display()
        result = await self.check_tree(tree, text, **kwargs)
        if not result.violated:
            logger.info(f"No criterion violated; `{type(obj).__name__}` passes the tree as is.")
            return obj
        logger.info(f"`{type(obj).__name__}` violates {len(result.violated)} criterion/criteria; correcting.")
        return await self.propose(obj.__class__, self._correction_prompt(text, result, reference), **kwargs)

    async def censor_obj_inplace[M: ProposedUpdateAble](
        self, obj: M, tree: RuleTree, *, reference: str = "", **kwargs: Unpack[EvaluationKwargs]
    ) -> M | None:
        """Censors an object in place: proposes a correction and updates the object from it.

        Args:
            obj: The object to check and correct in place.
            tree: The rule tree to check against.
            reference: Optional reference text guiding the correction.
            **kwargs: Routing and cache parameters for the evaluation and correction calls.

        Returns:
            The updated object, the unchanged object when the tree is satisfied, or
            None when the correction fails.
        """
        corrected = await self.censor_obj(obj, tree, reference=reference, **kwargs)
        if corrected is None:
            return None
        obj.update_from(corrected)
        return obj

    async def censor_string(
        self, input_text: str, tree: RuleTree, *, reference: str = "", **kwargs: Unpack[EvaluationKwargs]
    ) -> str | None:
        """Censors a string against a rule tree.

        Args:
            input_text: The text to check and correct.
            tree: The rule tree to check against.
            reference: Optional reference text guiding the correction.
            **kwargs: Routing and cache parameters for the evaluation and correction calls.

        Returns:
            The input unchanged when no criterion is violated, otherwise the corrected
            text, or None when the correction fails.
        """
        result = await self.check_tree(tree, input_text, **kwargs)
        if not result.violated:
            return input_text
        return await self.ageneric_string(self._correction_prompt(input_text, result, reference), **kwargs)

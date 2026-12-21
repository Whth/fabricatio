"""Extract rubric criteria from example pairs and grow them into a weighted rule tree.

Design decisions (per the overhaul spec):

- **Extraction** — ground-truth anchored, per example pair: an ordinary baseline
  answer is drawn (`rule_config.rubric_baseline_answer_template`), atomic criteria are
  proposed from the diff between that baseline and the Ground Truth Answer
  (`rule_config.rubric_criteria_from_diff_template`), and a refine loop of at most
  `rule_config.max_extraction_rounds` rounds regenerates an answer under the current
  criteria (`rule_config.rubric_answer_with_criteria_template`), judges convergence
  against the ground truth (`judge_verdict`), and revises the criteria
  (`rule_config.rubric_criteria_update_template`) while the answer stays far from it.
  Converged criteria are returned; an example without a good answer cannot anchor the
  loop and yields None with zero LLM calls. Each candidate carries a provisional
  weight of 1.0; the caller fixes weights when attaching.
- **Critic gate** — decomposition only: `decompose_node` proposes candidates from
  `rule_config.child_rubric_template` and `judge_verdict` gates every candidate on the
  example (the good answer must be judged satisfied, the bad answer must fail);
  candidates failing either side are dropped. Verdicts go through the evaluation route
  (e.g. Jev) or an ordinary LLM judge, per `rule_config.judge_backend` (see
  `capabilities.judge`).
- **Insertion** — candidates descend into the best-fitting existing scope child (the
  LLM picks the scope via `rule_config.scope_routing_template`) until a node without
  scope children is reached; there the equivalence check, attach, rebalance, and
  partition-split on overflow happen.
- **Equivalence (merge)** — before attaching, the LLM is asked
  (`rule_config.dedupe_rubric_template`) whether the candidate restates an existing
  child (earlier candidates of the same batch count too); if so the candidate is
  dropped and the earliest phrasing survives.
- **Weight policy** — attaching rebalances the parent's weight as an equal split over
  its children (last child takes the residual, so the sum stays exact) and rescales
  every descendant subtree proportionally, keeping `sum(children) == parent` at all
  depths.
- **Partition (split)** — when a node holds more than `node_size` children, the LLM
  partitions them (`rule_config.partition_rubric_template`) into at most `node_size`
  scope groups; each multi-member group becomes an intermediate node
  (`rule_config.group_rubric_template`, weighing the sum of its children) and the
  single-member groups stay as they are. The groups then **replace** the overflowing
  node in its parent's children — a sibling split, not a wrap underneath it — and at
  the root of the insertion they become the root's children. If the parent now
  overflows too, it is partitioned the same way, propagating up to the root of the
  insertion.
"""

from abc import ABC
from collections.abc import Sequence
from typing import Unpack

from fabricatio_core.capabilities.propose import Propose
from fabricatio_core.journal import logger
from fabricatio_core.models.kwargs_types import EvaluationKwargs
from fabricatio_core.rust import TEMPLATE_MANAGER

from fabricatio_rule.capabilities.judge import RuleJudge
from fabricatio_rule.config import rule_config
from fabricatio_rule.models.rule import (
    RubricCandidates,
    RubricEquivalence,
    RubricExample,
    RubricGroup,
    RubricPartition,
    RubricScopeChoice,
    RuleNode,
    RuleTree,
)


def _validate_equivalence(text: str, existing_count: int) -> RubricEquivalence | None:
    """Parses and range-checks an equivalence verdict; None makes `aask_validate` retry."""
    parsed = RubricEquivalence.instantiate_from_string(text)
    if parsed is None or not 0 <= parsed.duplicate_of <= existing_count:
        return None
    return parsed


def _validate_scope_choice(text: str, scope_count: int) -> RubricScopeChoice | None:
    """Parses and range-checks a scope choice; None makes `aask_validate` retry."""
    parsed = RubricScopeChoice.instantiate_from_string(text)
    if parsed is None or not 0 <= parsed.scope <= scope_count:
        return None
    return parsed


def _validate_partition(text: str, child_count: int, max_groups: int) -> list[list[int]] | None:
    """Parses and validates a partition: covers 0..child_count-1 exactly once, 2..max_groups groups, no empties."""
    parsed = RubricPartition.instantiate_from_string(text)
    if parsed is None:
        return None
    groups: list[list[int]] = []
    seen: set[int] = set()
    for group in parsed.root:
        indices = [index - 1 for index in group.indices]
        if not indices:
            return None
        if any(not 0 <= index < child_count for index in indices):
            return None
        if len(set(indices)) != len(indices) or any(index in seen for index in indices):
            return None
        seen.update(indices)
        groups.append(indices)
    if seen != set(range(child_count)) or len(groups) < 2 or len(groups) > max_groups:
        return None
    return groups


def _rescale_subtree(node: RuleNode) -> None:
    """Rescales a node's descendants proportionally so their weights keep summing to it."""
    if not node.children:
        return
    total = sum(child.weight for child in node.children)
    factor = node.weight / total
    for child in node.children:
        child.weight *= factor
        _rescale_subtree(child)


def _rebalance(parent: RuleNode) -> None:
    """Redistributes the parent weight equally over its children and rescales every subtree.

    Every child but the last receives `parent.weight / count`; the last receives the
    residual, so `sum(children.weight) == parent.weight` holds without float drift, and
    each child's own subtree is rescaled to its new weight.
    """
    children = parent.children
    if not children:
        return
    share = parent.weight / len(children)
    for index, child in enumerate(children):
        child.weight = share if index < len(children) - 1 else parent.weight - share * (len(children) - 1)
        _rescale_subtree(child)


def _criterion_field(description: str, question: str) -> str:
    """Builds the yes/no question the critic judge answers about an answer."""
    return (
        f"Does an answer to the question below satisfy the criterion?\nCriterion: {description}\nQuestion: {question}"
    )


def _parent_fields(parent: RuleNode | None) -> dict[str, str]:
    """The parent conditional template fields; empty when no parent is given."""
    return {
        "parent_title": parent.title if parent else "",
        "parent_description": parent.description if parent else "",
    }


def _example_context(example: RubricExample, parent: RuleNode | None) -> dict[str, str]:
    """Renders the template context shared by the child-rubric prompts."""
    return {
        "question": example.question,
        "good_answer": example.good_answer or "",
        "bad_answer": example.bad_answer or "",
        **_parent_fields(parent),
    }


def _format_criteria(nodes: Sequence[RuleNode]) -> str:
    """Lists criteria as `1. Title: description` lines, the style prompts use for listings."""
    return "\n".join(f"{index}. {node.title}: {node.description}" for index, node in enumerate(nodes, 1))


def _emit(trace: list[dict] | None, event: dict) -> None:
    """Appends one process event to the trace when tracing is on."""
    if trace is not None:
        trace.append(event)


class RubricExtraction(Propose, RuleJudge, ABC):
    """Extracts atomic rubric criteria from question/answer examples and grows a weighted rule tree.

    Extraction is ground-truth anchored: an ordinary baseline answer is drawn, criteria
    are proposed from what the Ground Truth Answer does that the baseline does not, and
    a refine loop regenerates an answer under the criteria and judges convergence
    against the ground truth — through the evaluation route or an ordinary LLM judge,
    per `rule_config.judge_backend`. Decomposition still gates: `decompose_node`
    candidates must be satisfied by the good answer and failed by the bad one. The tree
    is modified constantly — each candidate descends into the best-fitting existing
    scope child until a node without scope children is reached, where candidates
    restating an existing child are merged into it, the rest are attached under their
    parent (always a sub-scope of it), weights are rebalanced, and an overflowing node
    is split: the LLM partitions its children into scope groups that replace it in its
    parent's children, and a parent that then overflows splits the same way,
    propagating up to the insertion root.
    """

    async def extract_rubrics(
        self,
        example: RubricExample,
        *,
        parent: RuleNode | None = None,
        send_to: str | None = None,
        trace: list[dict] | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> list[RuleNode] | None:
        """Extracts rubric criteria for one example pair, anchored on its Ground Truth Answer.

        Runs a closed loop: an ordinary baseline answer is drawn, atomic criteria are
        proposed from the diff between that baseline and the Ground Truth Answer, and
        each round regenerates an answer under the current criteria and judges whether
        it matches the ground truth closely enough. Converged criteria are returned;
        a short answer revises the criteria and the loop continues, for at most
        `rule_config.max_extraction_rounds` rounds. The bad answer, when present, is
        ignored — the loop is ground-truth anchored. When `trace` is given, every LLM
        prompt/response and judge verdict is appended to it as a dict event.

        Args:
            example: The question/answer pair to extract criteria from.
            parent: When given, proposed criteria must be sub-scopes of this node.
            send_to: Routing-group variant for the LLM call.
            trace: Optional event list collecting the full process for auditing.
            **kwargs: Routing and cache parameters for the LLM and evaluation calls.

        Returns:
            The accepted criteria as provisionally weighted nodes, or None when the example
            carries no good answer, the criteria proposal could not be parsed, or the loop
            never converges.
        """
        if example.good_answer is None:
            logger.warn(f"Extraction needs a Ground Truth Answer; skipping `{example.question}`.")
            _emit(trace, {"stage": "decision", "accepted": False, "reason": "no good answer"})
            return None
        baseline_prompt = TEMPLATE_MANAGER.render_template(
            rule_config.rubric_baseline_answer_template, {"question": example.question}
        )
        baseline = await self.aask(baseline_prompt, send_to=send_to, **kwargs)
        _emit(trace, {"stage": "baseline", "prompt": baseline_prompt, "response": baseline})
        criteria = await self._propose_candidates(
            rule_config.rubric_criteria_from_diff_template,
            {
                "question": example.question,
                "ordinary_answer": baseline,
                "good_answer": example.good_answer,
                **_parent_fields(parent),
            },
            send_to,
            trace=trace,
            stage="criteria",
            **kwargs,
        )
        if criteria is None:
            logger.warn(f"The criteria proposal could not be parsed for `{example.question}`.")
            _emit(trace, {"stage": "decision", "accepted": False, "reason": "criteria unparsable"})
            return None
        for round_index in range(rule_config.max_extraction_rounds):
            answer_prompt = TEMPLATE_MANAGER.render_template(
                rule_config.rubric_answer_with_criteria_template,
                {"question": example.question, "criteria": _format_criteria(criteria)},
            )
            answer = await self.aask(answer_prompt, send_to=send_to, **kwargs)
            _emit(trace, {"stage": "regenerate", "round": round_index, "prompt": answer_prompt, "response": answer})
            if await self._is_close_to_ground_truth(answer, example, iteration=round_index, trace=trace, **kwargs):
                _emit(trace, {"stage": "decision", "accepted": True, "rounds": round_index + 1})
                return criteria
            if round_index == rule_config.max_extraction_rounds - 1:
                break
            updated = await self._propose_candidates(
                rule_config.rubric_criteria_update_template,
                {
                    "question": example.question,
                    "criteria": _format_criteria(criteria),
                    "generated_answer": answer,
                    "good_answer": example.good_answer,
                    **_parent_fields(parent),
                },
                send_to,
                trace=trace,
                stage="update",
                iteration=round_index,
                **kwargs,
            )
            if updated is None:
                logger.debug(
                    f"The criteria update could not be parsed; keeping the previous criteria for `{example.question}`."
                )
                continue
            criteria = updated
        logger.debug(
            f"Extraction did not converge within {rule_config.max_extraction_rounds} rounds for `{example.question}`."
        )
        _emit(trace, {"stage": "decision", "accepted": False, "rounds": rule_config.max_extraction_rounds})
        return None

    async def build_tree(
        self,
        examples: Sequence[RubricExample],
        *,
        name: str,
        description: str = "",
        node_size: int | None = None,
        trace: list[dict] | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> RuleTree:
        """Builds a weighted rule tree incrementally over a corpus of example pairs.

        Every example is processed on its own — extract, then scope-route each candidate
        down to the best-fitting node (equivalence-dedupe, attach, rebalance; an
        overflowing node splits into scope groups that replace it, propagating upward)
        — so no single prompt ever carries more than one example and a corpus of 1000+
        pairs stays feasible. When `trace` is given, each pair's extraction events are
        stamped with its corpus index.

        Args:
            examples: The question/answer pairs the tree is extracted from.
            name: Name of the built tree; also titles its root node.
            description: What the tree's criteria judge, briefly.
            node_size: Maximum children per node before a split; defaults to the config.
            trace: Optional event list collecting the full extraction process per pair.
            **kwargs: Routing and cache parameters for the LLM and evaluation calls.

        Returns:
            The built `RuleTree` with a weight-1.0 root.
        """
        size = node_size or rule_config.node_size
        root = RuleNode(title=name, description=description or f"Rubric criteria for {name}.", weight=1.0)
        for index, example in enumerate(examples):
            mark = len(trace) if trace is not None else 0
            candidates = await self.extract_rubrics(example, parent=root, trace=trace, **kwargs)
            if trace is not None:
                for event in trace[mark:]:
                    event["pair"] = index
            if not candidates:
                logger.debug(f"Extraction returned no criteria for: {example.question}")
                continue
            await self._attach(root, candidates, size, **kwargs)
        return RuleTree(name=name, description=description, root=root, node_size=size)

    async def decompose_node(
        self,
        node: RuleNode,
        examples: Sequence[RubricExample],
        *,
        node_size: int | None = None,
        send_to: str | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> list[RuleNode] | None:
        """Proposes sub-scope child rubrics under an existing node and attaches the accepted ones.

        The parent stays the base: every child sharpens one sub-area of the parent's
        objective. Children are proposed from `rule_config.child_rubric_template`,
        gated by the critic judge against the examples, then inserted by scope routing:
        each candidate descends into the best-fitting scope child until a node without
        scope children is reached, where equivalent candidates are merged, the rest
        attached, the node rebalanced, and an overflowing node split into scope groups
        that replace it, propagating upward.

        Args:
            node: The node to decompose; new children are attached under it.
            examples: The question/answer pairs evidencing the sub-scopes.
            node_size: Maximum children per node before a split; defaults to the config.
            send_to: Routing-group variant for the LLM call.
            **kwargs: Routing and cache parameters for the LLM and evaluation calls.

        Returns:
            The newly attached children, or None when nothing survives the gate.
        """
        size = node_size or rule_config.node_size
        accepted: list[RuleNode] = []
        for example in examples:
            context = _example_context(example, node)
            candidates = await self._propose_candidates(rule_config.child_rubric_template, context, send_to, **kwargs)
            gated, _ = await self._gate_all(candidates or [], example, **kwargs)
            accepted.extend(gated)
        if not accepted:
            return None
        await self._attach(node, accepted, size, **kwargs)
        return accepted

    async def _propose_candidates(
        self,
        template_name: str,
        context: dict[str, str],
        send_to: str | None,
        trace: list[dict] | None = None,
        stage: str = "criteria",
        iteration: int | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> list[RuleNode] | None:
        """Asks the LLM for criteria and wraps each as a provisionally weighted node."""
        prompt = TEMPLATE_MANAGER.render_template(template_name, context)
        proposals = await self.propose(RubricCandidates, prompt, send_to=send_to, **kwargs)
        if trace is not None:
            event: dict = {"stage": stage, "prompt": prompt}
            if iteration is not None:
                event["round"] = iteration
            event["response"] = [f"{item.title}: {item.description}" for item in proposals.root] if proposals else None
            trace.append(event)
        if proposals is None:
            return None
        return [RuleNode(title=item.title, description=item.description, weight=1.0) for item in proposals.root]

    async def _is_close_to_ground_truth(
        self,
        answer: str,
        example: RubricExample,
        *,
        iteration: int | None = None,
        trace: list[dict] | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> bool:
        """Judges whether `answer` matches the example's Ground Truth Answer closely enough."""
        field = (
            "Does this answer match the Ground Truth Answer closely enough — same key points,"
            f" no major omission or contradiction?\nQuestion: {example.question}"
            f"\nGround Truth Answer: {example.good_answer}"
        )
        verdict = await self.judge_verdict(
            state=answer,
            field=field,
            affirm_case="An answer that is close enough to the Ground Truth Answer.",
            deny_case="An answer that is still far from the Ground Truth Answer.",
            **kwargs,
        )
        if trace is not None:
            event: dict = {"stage": "judge", "field": field, "verdict": verdict}
            if iteration is not None:
                event["round"] = iteration
            trace.append(event)
        return verdict

    async def _gate_all(
        self, candidates: list[RuleNode], example: RubricExample, **kwargs: Unpack[EvaluationKwargs]
    ) -> tuple[list[RuleNode], list[str]]:
        """Splits candidates into those the critic gate accepts and those it rejects."""
        accepted: list[RuleNode] = []
        rejected: list[str] = []
        for candidate in candidates:
            if await self._passes_critic_gate(candidate, example, **kwargs):
                accepted.append(candidate)
            else:
                rejected.append(f"{candidate.title}: {candidate.description}")
        return accepted, rejected

    async def _passes_critic_gate(
        self, node: RuleNode, example: RubricExample, **kwargs: Unpack[EvaluationKwargs]
    ) -> bool:
        """Runs the critic gate: the good answer must satisfy, the bad answer must fail."""
        field = _criterion_field(node.description, example.question)
        affirm = f"An answer that satisfies: {node.description}"
        deny = f"An answer that fails: {node.description}"
        if example.good_answer is not None and not await self.judge_verdict(
            state=example.good_answer, field=field, affirm_case=affirm, deny_case=deny, **kwargs
        ):
            return False
        if example.bad_answer is not None:
            return not await self.judge_verdict(
                state=example.bad_answer, field=field, affirm_case=affirm, deny_case=deny, **kwargs
            )
        return True

    async def _find_equivalent(
        self, candidate: RuleNode, existing: Sequence[RuleNode], **kwargs: Unpack[EvaluationKwargs]
    ) -> RuleNode | None:
        """Asks the LLM whether `candidate` restates one of the existing criteria; returns that node if so."""
        if not existing:
            return None
        listing = "\n".join(f"{index}. {node.title}: {node.description}" for index, node in enumerate(existing, 1))
        prompt = TEMPLATE_MANAGER.render_template(
            rule_config.dedupe_rubric_template,
            {"existing": listing, "candidate": f"{candidate.title}: {candidate.description}"},
        )
        verdict = await self.aask_validate(
            question=RubricEquivalence.create_json_prompt(prompt),
            validator=lambda text: _validate_equivalence(text, len(existing)),
            **kwargs,
        )
        if verdict is None:
            logger.warn(f"Equivalence check failed for `{candidate.title}`; treating it as a new criterion.")
            return None
        return existing[verdict.duplicate_of - 1] if verdict.duplicate_of else None

    async def _choose_scope(
        self, node: RuleNode, candidate: RuleNode, **kwargs: Unpack[EvaluationKwargs]
    ) -> RuleNode | None:
        """Asks the LLM which intermediate (scope) child of `node` the candidate belongs to; None when it fits none."""
        scopes = [child for child in node.children if child.children]
        if not scopes:
            return None
        listing = "\n".join(f"{index}. {scope.title}: {scope.description}" for index, scope in enumerate(scopes, 1))
        prompt = TEMPLATE_MANAGER.render_template(
            rule_config.scope_routing_template,
            {
                "candidate": f"{candidate.title}: {candidate.description}",
                "scopes": listing,
                "parent_title": node.title,
                "parent_description": node.description,
            },
        )
        verdict = await self.aask_validate(
            question=RubricScopeChoice.create_json_prompt(prompt),
            validator=lambda text: _validate_scope_choice(text, len(scopes)),
            **kwargs,
        )
        if verdict is None:
            logger.warn(f"Scope routing failed for `{candidate.title}`; attaching it at `{node.title}`.")
            return None
        return scopes[verdict.scope - 1] if verdict.scope else None

    async def _insert(
        self, path: list[RuleNode], candidate: RuleNode, node_size: int, **kwargs: Unpack[EvaluationKwargs]
    ) -> bool:
        """Inserts one candidate under `path[-1]`, descending into the best-fitting scope child first.

        `path` is the chain from the insertion root (inclusive) to the current node (inclusive).
        When the current node has intermediate (scope) children, the LLM picks the scope the
        candidate belongs to (`scope_routing_template`) and the insert recurses there. Otherwise
        the candidate is checked for equivalence against the node's children
        (`dedupe_rubric_template`), attached on a miss, the node is rebalanced, and an overflowing
        node is split (`_split_overflow`).
        """
        node = path[-1]
        scope = await self._choose_scope(node, candidate, **kwargs)
        if scope is not None:
            return await self._insert([*path, scope], candidate, node_size, **kwargs)
        duplicate = await self._find_equivalent(candidate, node.children, **kwargs)
        if duplicate is not None:
            logger.debug(f"Merging duplicate criterion `{candidate.title}` into `{duplicate.title}`.")
            return False
        node.children.append(candidate)
        _rebalance(node)
        if len(node.children) > node_size:
            await self._split_overflow(path, node_size, **kwargs)
        return True

    async def _attach(
        self, parent: RuleNode, candidates: Sequence[RuleNode], node_size: int, **kwargs: Unpack[EvaluationKwargs]
    ) -> int:
        """Inserts every candidate under `parent` by scope routing; returns how many were added."""
        added = 0
        for candidate in candidates:
            if await self._insert([parent], candidate, node_size, **kwargs):
                added += 1
        return added

    async def _partition_children(
        self, children: Sequence[RuleNode], max_groups: int, **kwargs: Unpack[EvaluationKwargs]
    ) -> list[list[int]] | None:
        """Asks the LLM to partition the children into at most `max_groups` shared-scope groups."""
        listing = "\n".join(f"{index}. {child.title}: {child.description}" for index, child in enumerate(children, 1))
        prompt = TEMPLATE_MANAGER.render_template(
            rule_config.partition_rubric_template,
            {"children": listing, "max_groups": str(max_groups)},
        )
        return await self.aask_validate(
            question=RubricPartition.create_json_prompt(prompt),
            validator=lambda text: _validate_partition(text, len(children), max_groups),
            **kwargs,
        )

    async def _propose_group(self, children: Sequence[RuleNode], **kwargs: Unpack[EvaluationKwargs]) -> RuleNode:
        """Names the common scope of regrouped children as a new intermediate node."""
        brief = "\n".join(f"- {child.title}: {child.description}" for child in children)
        group = await self.propose(
            RubricGroup,
            TEMPLATE_MANAGER.render_template(rule_config.group_rubric_template, {"children": brief}),
            **kwargs,
        )
        weight = sum(child.weight for child in children)
        if group is None:
            logger.warn("Group scope proposal failed; naming the intermediate node from its children.")
            return RuleNode(
                title=", ".join(child.title for child in children),
                description=f"Criteria concerning: {brief}",
                weight=weight,
                children=list(children),
            )
        return RuleNode(title=group.title, description=group.description, weight=weight, children=list(children))

    async def _split_overflow(self, path: list[RuleNode], node_size: int, **kwargs: Unpack[EvaluationKwargs]) -> None:
        """B-tree split: partitions an overflowing node's children into scope groups that replace the node.

        Starting at `path[-1]` and walking up `path`: when a node holds more than `node_size`
        children, the LLM partitions them (`partition_rubric_template`) into at most `node_size`
        scope groups. Every multi-member group becomes an intermediate node named via
        `rule_config.group_rubric_template` (weight = the sum of its members); a single-member
        group keeps its member node as is. These replacements replace the overflowing node in its
        parent's `children` (for the root of `path`, they become its `children`), keeping the
        weight sums exact. If the parent now overflows too, the parent is partitioned the same
        way, continuing up to the root of `path`.
        """
        while path:
            node = path[-1]
            if len(node.children) <= node_size:
                return
            groups = await self._partition_children(node.children, node_size, **kwargs)
            if groups is None:
                logger.warn(
                    f"Node `{node.title}` overflows with {len(node.children)} children that could not be partitioned."
                )
                return
            replacements: list[RuleNode] = []
            for group in groups:
                members = [node.children[index] for index in group]
                if len(members) == 1:
                    replacements.append(members[0])
                    continue
                replacements.append(await self._propose_group(members, **kwargs))
            if len(path) == 1:
                node.children = replacements
                return
            parent = path[-2]
            position = next(index for index, child in enumerate(parent.children) if child is node)
            parent.children = parent.children[:position] + replacements + parent.children[position + 1 :]
            path = path[:-1]

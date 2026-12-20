"""Extract rubric criteria from example pairs and grow them into a weighted rule tree.

Design decisions (per the overhaul spec):

- **Extraction** renders `rule_config.rubric_extraction_template` (or the revision
  template when re-prompting after a fully rejected round) and proposes candidates as
  `RubricCandidate` models. Each candidate carries a provisional weight of 1.0; the
  caller fixes weights when attaching.
- **Critic gate** — `judge_verdict` on the example: the good answer must be judged
  satisfied (True) and the bad answer judged unsatisfied (False); candidates failing
  either side are dropped. Verdicts go through the evaluation route (e.g. Jev) or an
  ordinary LLM judge, per `rule_config.judge_backend` (see `capabilities.judge`).
  Nothing passing triggers a revision round (`rule_config.rubric_revision_template`)
  up to `rule_config.max_extraction_rounds`.
- **Merge** — a proposed criterion whose embedding cosine similarity to an existing
  child is at or above `DUPLICATE_SIMILARITY` is merged into that child (the earliest
  phrasing survives; the duplicate is dropped) instead of adding a second node.
- **Weight policy** — attaching rebalances the parent's weight as an equal split over
  its children (last child takes the residual, so the sum stays exact) and rescales
  every descendant subtree proportionally, keeping `sum(children) == parent` at all
  depths.
- **Grouping** — embedding-based (`UseEmbedding.vectorize` + cosine union-find):
  children at or above `GROUP_SIMILARITY` share a scope; an intermediate node is
  generated for each group via `rule_config.group_rubric_template` and weighs the sum
  of its children. Groups larger than the node size are chunked (order-preserving) so
  no new node overflows.
- **Split** — while a node overflows, each group's children move under a new
  intermediate node (they become grandchildren) and the pass repeats; recursion only
  descends into children that predate the split. The `RuleTree` field enforces a
  node size of at least 2, so every group shrinks the child count.
"""

import math
from abc import ABC
from collections.abc import Sequence
from typing import Unpack

from fabricatio_core.capabilities.propose import Propose
from fabricatio_core.capabilities.usages import UseEmbedding
from fabricatio_core.journal import logger
from fabricatio_core.models.kwargs_types import EvaluationKwargs
from fabricatio_core.rust import TEMPLATE_MANAGER

from fabricatio_rule.capabilities.judge import RuleJudge
from fabricatio_rule.config import rule_config
from fabricatio_rule.models.rule import RubricCandidates, RubricExample, RubricGroup, RuleNode, RuleTree

DUPLICATE_SIMILARITY: float = 0.95
"""Cosine similarity at and above which a proposed criterion merges into an existing child."""

GROUP_SIMILARITY: float = 0.8
"""Cosine similarity at and above which two children are grouped under one intermediate node."""


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity of two vectors; 0.0 when either has no magnitude."""
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norms = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norms if norms else 0.0


def _find_root(parent_of: list[int], index: int) -> int:
    """Union-find root lookup with path compression."""
    while parent_of[index] != index:
        parent_of[index] = parent_of[parent_of[index]]
        index = parent_of[index]
    return index


def _group_indices(vectors: Sequence[Sequence[float]], threshold: float) -> list[list[int]]:
    """Clusters indices by cosine similarity: union-find over pairs at or above the threshold."""
    parent_of = list(range(len(vectors)))
    for i in range(len(vectors)):
        for j in range(i + 1, len(vectors)):
            root_i, root_j = _find_root(parent_of, i), _find_root(parent_of, j)
            if _cosine(vectors[i], vectors[j]) >= threshold and root_i != root_j:
                parent_of[root_j] = root_i
    clusters: dict[int, list[int]] = {}
    for index in range(len(vectors)):
        clusters.setdefault(_find_root(parent_of, index), []).append(index)
    return [cluster for cluster in clusters.values() if len(cluster) > 1]


def _chunks(indices: list[int], size: int) -> list[list[int]]:
    """Splits a group's indices into order-preserving chunks of at most `size` members."""
    return [indices[start : start + size] for start in range(0, len(indices), size)]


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


def _example_context(example: RubricExample, parent: RuleNode | None) -> dict[str, str]:
    """Renders the template context shared by the extraction and child-rubric prompts."""
    return {
        "question": example.question,
        "good_answer": example.good_answer or "",
        "bad_answer": example.bad_answer or "",
        "parent_title": parent.title if parent else "",
        "parent_description": parent.description if parent else "",
    }


def _rejection_feedback(rejected: list[str]) -> str:
    """Summarizes the rejected candidates for the revision prompt."""
    lines = "\n".join(f"- {item}" for item in rejected)
    return (
        "The rubric critic rejected every proposed criterion:\n"
        f"{lines}\n"
        "Propose different criteria that the good answer satisfies and the bad answer fails."
    )


def _first_duplicate(pool: list[RuleNode], pool_vectors: list[list[float]], vector: list[float]) -> RuleNode | None:
    """Returns the first pooled node whose criterion the vector repeats, if any."""
    for node, pooled in zip(pool, pool_vectors, strict=True):
        if _cosine(pooled, vector) >= DUPLICATE_SIMILARITY:
            return node
    return None


class RubricExtraction(Propose, UseEmbedding, RuleJudge, ABC):
    """Extracts atomic rubric criteria from question/answer examples and grows a weighted rule tree.

    The extraction is rubric-as-critic: the LLM proposes criteria from a question plus
    its good and/or bad answer, and the critic judge gates every candidate (good ⇒
    satisfied, bad ⇒ not satisfied) — through the evaluation route or an ordinary LLM
    judge, per `rule_config.judge_backend`. The tree is modified constantly — criteria
    are attached under their parent (always a sub-scope of it), duplicates are merged,
    weights are rebalanced, and nodes split downward when their children overflow.
    """

    async def extract_rubrics(
        self,
        example: RubricExample,
        *,
        parent: RuleNode | None = None,
        send_to: str | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> list[RuleNode] | None:
        """Proposes rubric criteria for one example pair and gates each with the critic judge.

        Runs Propose-Evaluate-Revise: candidates are proposed from the extraction
        template, gated (the good answer must satisfy, the bad answer must fail), and
        when nothing passes, the revision template re-prompts with the failure feedback
        for up to `rule_config.max_extraction_rounds` rounds.

        Args:
            example: The question/answer pair to extract criteria from.
            parent: When given, proposed criteria must be sub-scopes of this node.
            send_to: Routing-group variant for the LLM call.
            **kwargs: Routing and cache parameters for the LLM and evaluation calls.

        Returns:
            The accepted criteria as provisionally weighted nodes, or None.
        """
        context = _example_context(example, parent)
        feedback = ""
        for round_index in range(rule_config.max_extraction_rounds):
            template = (
                rule_config.rubric_extraction_template if round_index == 0 else rule_config.rubric_revision_template
            )
            if round_index:
                context["feedback"] = feedback
            candidates = await self._propose_candidates(template, context, send_to, **kwargs)
            if candidates is None:
                feedback = "The previous proposal could not be parsed; propose a new list of criteria."
                continue
            accepted, rejected = await self._gate_all(candidates, example, **kwargs)
            if accepted:
                return accepted
            feedback = _rejection_feedback(rejected)
        return None

    async def build_tree(
        self,
        examples: Sequence[RubricExample],
        *,
        name: str,
        description: str = "",
        node_size: int | None = None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> RuleTree:
        """Builds a weighted rule tree incrementally over a corpus of example pairs.

        Every example is processed on its own — extract, merge/attach, rebalance, split
        on overflow — so no single prompt ever carries more than one example and a
        corpus of 1000+ pairs stays feasible.

        Args:
            examples: The question/answer pairs the tree is extracted from.
            name: Name of the built tree; also titles its root node.
            description: What the tree's criteria judge, briefly.
            node_size: Maximum children per node before a split; defaults to the config.
            **kwargs: Routing and cache parameters for the LLM and evaluation calls.

        Returns:
            The built `RuleTree` with a weight-1.0 root.
        """
        size = node_size or rule_config.node_size
        root = RuleNode(title=name, description=description or f"Rubric criteria for {name}.", weight=1.0)
        for example in examples:
            candidates = await self.extract_rubrics(example, parent=root, **kwargs)
            if not candidates:
                logger.debug(f"No criterion survived the critic gate for: {example.question}")
                continue
            await self._attach(root, candidates)
            await self._split_overflow(root, size)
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
        gated by the critic judge against the examples, merged and attached, then the node
        is rebalanced and split on overflow.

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
        await self._attach(node, accepted)
        await self._split_overflow(node, size)
        return accepted

    async def _propose_candidates(
        self,
        template_name: str,
        context: dict[str, str],
        send_to: str | None,
        **kwargs: Unpack[EvaluationKwargs],
    ) -> list[RuleNode] | None:
        """Asks the LLM for criteria and wraps each as a provisionally weighted node."""
        proposals = await self.propose(
            RubricCandidates,
            TEMPLATE_MANAGER.render_template(template_name, context),
            send_to=send_to,
            **kwargs,
        )
        if proposals is None:
            return None
        return [RuleNode(title=item.title, description=item.description, weight=1.0) for item in proposals.root]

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

    async def _attach(self, parent: RuleNode, candidates: Sequence[RuleNode]) -> int:
        """Merges duplicate candidates, attaches the rest, then rebalances the parent's weights."""
        duplicates = await self._find_duplicates(list(candidates), list(parent.children))
        added = 0
        for candidate, duplicate in zip(candidates, duplicates, strict=True):
            if duplicate is not None:
                logger.debug(f"Merging duplicate criterion `{candidate.title}` into `{duplicate.title}`.")
                continue
            parent.children.append(candidate)
            added += 1
        _rebalance(parent)
        return added

    async def _find_duplicates(self, candidates: list[RuleNode], existing: list[RuleNode]) -> list[RuleNode | None]:
        """Maps each candidate to the node it repeats — an existing child or an earlier candidate.

        A single batched embedding call covers the existing children and every candidate,
        so attaching a batch costs one `vectorize` round-trip regardless of corpus size.
        """
        vectors = await self.vectorize(
            [node.description for node in existing] + [candidate.description for candidate in candidates]
        )
        pool: list[RuleNode] = list(existing)
        pool_vectors: list[list[float]] = vectors[: len(existing)]
        matches: list[RuleNode | None] = []
        for index, candidate_vector in enumerate(vectors[len(existing) :]):
            matches.append(_first_duplicate(pool, pool_vectors, candidate_vector))
            pool.append(candidates[index])
            pool_vectors.append(candidate_vector)
        return matches

    async def _cluster_children(self, children: Sequence[RuleNode]) -> list[list[int]]:
        """Groups children that share a scope, by embedding similarity of their criteria."""
        vectors = await self.vectorize([f"{child.title}: {child.description}" for child in children])
        return _group_indices(vectors, GROUP_SIMILARITY)

    async def _propose_group(self, children: Sequence[RuleNode]) -> RuleNode:
        """Names the common scope of regrouped children as a new intermediate node."""
        brief = "\n".join(f"- {child.title}: {child.description}" for child in children)
        group = await self.propose(
            RubricGroup,
            TEMPLATE_MANAGER.render_template(rule_config.group_rubric_template, {"children": brief}),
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

    async def _split_overflow(self, node: RuleNode, node_size: int) -> None:
        """B-tree overflow split: regroups same-scope children under new intermediate nodes.

        Children sharing a scope (embedding similarity at or above `GROUP_SIMILARITY`)
        move under a generated intermediate node (depth+1) and become grandchildren
        (depth+2); the intermediate weighs the sum of its children, so every weight
        invariant holds. The pass repeats while the node overflows; recursion only
        descends into children that predate the split.
        """
        fresh_ids: set[int] = set()
        while len(node.children) > node_size:
            groups = await self._cluster_children(node.children)
            if not groups:
                logger.warn(f"Node `{node.title}` overflows with {len(node.children)} ungroupable children.")
                return
            new_children: list[RuleNode] = []
            grouped: set[int] = set()
            for group in groups:
                grouped.update(group)
                for chunk in _chunks(group, node_size):
                    intermediate = await self._propose_group([node.children[index] for index in chunk])
                    fresh_ids.add(id(intermediate))
                    new_children.append(intermediate)
            new_children.extend(child for index, child in enumerate(node.children) if index not in grouped)
            node.children = new_children
        for child in node.children:
            if id(child) not in fresh_ids and len(child.children) > node_size:
                await self._split_overflow(child, node_size)

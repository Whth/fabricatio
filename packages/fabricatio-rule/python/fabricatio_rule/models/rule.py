"""Weighted hierarchical rule tree models, rubric example types, and check results.

A `RuleTree` is a B-tree-like hierarchy of `RuleNode` criteria: every node carries a
weight, the weights of a node's children sum to that node's weight, and the root
carries weight 1.0. `RubricExample` is the corpus unit consumed by the extraction
capability, and `CheckResult` carries what a check pass produced.
"""

import math
from collections import deque
from collections.abc import Iterator
from typing import Self

from fabricatio_core.models.generic import Base, JSONList, SketchedAble
from pydantic import Field, model_validator


class RubricExample(Base):
    """A question paired with a good and/or a bad answer, the corpus unit of rubric extraction."""

    question: str
    """The question the rubric criteria will be judged against."""

    good_answer: str | None = None
    """An answer that satisfies the desired criteria, when such an example exists."""

    bad_answer: str | None = None
    """An answer that fails the desired criteria, when such an example exists."""

    @model_validator(mode="after")
    def _require_an_answer(self) -> Self:
        """Reject an example that carries neither a good nor a bad answer."""
        if not (self.good_answer or self.bad_answer):
            raise ValueError("A RubricExample needs at least one of good_answer or bad_answer.")
        return self


class RuleNode(Base):
    """One rubric criterion: a binary-judgeable description carrying a share of its parent's weight."""

    title: str
    """Short professional title of the criterion."""

    description: str
    """The criterion itself, phrased so a judge can answer yes/no about any given answer."""

    weight: float = Field(gt=0)
    """Share of the parent objective this node carries; the root of a tree carries 1.0."""

    children: list["RuleNode"] = Field(default_factory=list)
    """Sub-scope children; when present their weights sum to this node's weight."""

    @model_validator(mode="after")
    def _check_children_weight_sum(self) -> Self:
        """Enforce the tree invariant: the children weights sum to this node's weight."""
        if not self.children:
            return self
        total = sum(child.weight for child in self.children)
        if not math.isclose(total, self.weight, rel_tol=1e-6, abs_tol=1e-9):
            raise ValueError(f"Children weights sum to {total} but node `{self.title}` weighs {self.weight}.")
        return self


RuleNode.model_rebuild()


class RubricCandidate(SketchedAble):
    """One atomic rubric criterion proposed by the extractor before it is gated."""

    title: str
    """Short professional title of the proposed criterion."""

    description: str
    """The proposed binary-judgeable criterion."""


class RubricCandidates(JSONList[RubricCandidate]):
    """A proposed list of atomic rubric criteria, as the LLM returns it."""


class RubricGroup(SketchedAble):
    """The common scope of children regrouped under one intermediate node during a split."""

    title: str
    """Short professional title naming the shared scope."""

    description: str
    """The shared scope the grouped children all refine."""


class RubricPartitionGroup(SketchedAble):
    """One scope group in a proposed partition of an overflowing node's children."""

    indices: list[int]
    """1-based indices into the children list, in the order the children were given."""


class RubricPartition(JSONList[RubricPartitionGroup]):
    """A proposed partition of a node's overflowing children into shared-scope groups."""


class RubricEquivalence(SketchedAble):
    """The equivalence verdict for one candidate criterion."""

    duplicate_of: int = 0
    """1-based index of the existing criterion the candidate restates; 0 when it is new."""


class RubricScopeChoice(SketchedAble):
    """Which existing scope child a candidate criterion belongs to."""

    scope: int = 0
    """1-based index into the scope children offered, or 0 when none of them fits."""


class ArticlePrompt(SketchedAble):
    """The compressed writing prompt inferred from a whole article."""

    prompt: str = ""
    """The concise prompt (assignment / brief) the article answers, used as the head of its pairs."""


class RuleTree(Base):
    """A weighted hierarchical rule tree rooted at a weight-1.0 node."""

    name: str
    """Name of the tree."""

    description: str = ""
    """What the tree's criteria judge, briefly."""

    root: RuleNode
    """The tree root; its weight must be 1.0."""

    node_size: int = Field(default=4, ge=2)
    """Maximum number of children a node may hold before it splits; at least two."""

    @model_validator(mode="after")
    def _check_root_weight(self) -> Self:
        """Enforce that the root carries the whole objective."""
        if not math.isclose(self.root.weight, 1.0, rel_tol=1e-6, abs_tol=1e-9):
            raise ValueError(f"RuleTree root weight must be 1.0, got {self.root.weight}.")
        return self

    def bfs(self) -> Iterator[RuleNode]:
        """Yield every node breadth-first, starting at the root."""
        queue = deque([self.root])
        while queue:
            node = queue.popleft()
            yield node
            queue.extend(node.children)

    def nodes(self) -> list[RuleNode]:
        """Return every node of the tree in breadth-first order."""
        return list(self.bfs())


class CheckResult(Base):
    """The outcome of checking an answer against a rule tree."""

    violated: list[RuleNode]
    """The nodes whose criterion the answer fails, ordered by weight descending (stable)."""

    instruction: str
    """One concatenated instruction listing the violated rubrics, usable as LLM guidance."""

    total_weight: float
    """The summed weight of the violated nodes."""

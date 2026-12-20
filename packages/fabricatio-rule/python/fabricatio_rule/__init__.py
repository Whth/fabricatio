"""This package provides rule-based processing for the Fabricatio framework.

It grows weighted hierarchical rule trees from question/answer examples (rubric
extraction), checks answers against them through a verdict backend (the evaluation
route, e.g. Jev, or an ordinary LLM judge), censors
violating content, and persists built trees in a redistributable store.
"""

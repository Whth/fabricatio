"""This module contains capabilities for rule tree extraction, checking, and censoring.

It provides `RubricExtraction` (rubric-as-critic extraction and incremental tree
building), `RuleJudge` (criterion verdicts through the evaluation route or an ordinary
LLM), `RuleCheck` (batched recursive checking), `Censor` (check-and-correct against a rule
tree), and `ArticleCorpus` (writing-prompt distillation and continuation pairs from a
bare article).
"""

"""Demonstrate rule tree construction — build citation-formatting rule trees from question and answer example pairs."""

import asyncio
from typing import TYPE_CHECKING

from fabricatio import Event, WorkFlow, logger
from fabricatio import Role as RoleBase
from fabricatio.capabilities import UseLLM
from fabricatio_core.models.task import Task
from fabricatio_core.utils import ok
from fabricatio_rule.actions.rules import BuildRuleTree
from fabricatio_rule.models.rule import RubricExample

if TYPE_CHECKING:
    from fabricatio_rule.models.rule import RuleTree

_ENGLISH_EXAMPLES: list[RubricExample] = [
    RubricExample(
        question="How do I cite one article in our typst articles?",
        good_answer="Type `#cite(<YanWindEnergy2018>)`; the bibtex key wrapped in `<` and `>` is compiled into a numeric citation such as `[1]` in the upper right corner of text.",
        bad_answer="Write the author-year form as plain text, e.g. `(Yan Wind Energy et al., 2018)`, without any `#cite()` notation.",
    ),
    RubricExample(
        question="How do I cite several articles that support the same sentence?",
        good_answer="Stack multiple `#cite()` notations, e.g. `#cite(<YanWindEnergy2018>)#cite(<YanWindEnergy2019>)`, since one `#cite()` cites exactly one article.",
        bad_answer="Pass a comma-separated list inside one `#cite()`, e.g. `#cite(<a>,<b>)`.",
    ),
]

_CHINESE_EXAMPLES: list[RubricExample] = [
    RubricExample(
        question="在文章中如何引用单篇文献?",
        good_answer="输入 `#cite(<YanWindEnergy2018>)`,被尖括号包裹的 bibtex 键会被编译为右上角的数字引用,例如文本旁的 [1]。",
        bad_answer="直接以纯文本写出 `(作者, 年份)`,不使用任何 `#cite()` 标记。",
    ),
    RubricExample(
        question="同一句话如何引用多篇文献?",
        good_answer="叠加多个 `#cite()` 标记,例如 `#cite(<YanWindEnergy2018>)#cite(<YanWindEnergy2019>)`,因为每个 `#cite()` 只能引用一篇文献。",
        bad_answer="在一个 `#cite()` 内写入逗号分隔的多个键,例如 `#cite(<a>,<b>)`。",
    ),
]


class Role(RoleBase, UseLLM):
    """A researcher role with LLM capability for building writing rule trees."""


async def main() -> None:
    """Build English and Chinese citation rule trees from example pairs, then delegate a task for them."""
    Role.with_bio(
        name="Undergraduate Researcher",
    ).subscribe(
        Event.quick_instantiate(ns := "article"),
        WorkFlow(
            name="write rule trees",
            description="Build citation-formatting rule trees from example pairs.",
            steps=(
                BuildRuleTree(
                    tree_name="en_citation_rules",
                    tree_description="Criteria for typst numeric citations in English.",
                    examples=_ENGLISH_EXAMPLES,
                    output_key="en_rule_tree",
                ),
                BuildRuleTree(
                    tree_name="zh_citation_rules",
                    tree_description="Criteria for typst numeric citations in Chinese.",
                    examples=_CHINESE_EXAMPLES,
                    output_key="zh_rule_tree",
                ),
            ),
        ),
    ).configure(
        llm_max_completion_tokens=8190,
    )

    proposed_task: Task[RuleTree] = Task(name="write a rule tree")
    rule_tree = ok(await proposed_task.delegate(ns), "Failed to build rule tree")
    logger.info(f"The rule tree is: \n{rule_tree.model_dump_json(indent=2)}")


if __name__ == "__main__":
    asyncio.run(main())

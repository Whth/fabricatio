"""Example of review usage."""

import asyncio

from fabricatio import Role, logger
from fabricatio.capabilities import Censor
from fabricatio_rule.models.rule import RuleNode, RuleTree


class Coder(Role, Censor):
    """Reviewer role."""


def _style_tree() -> RuleTree:
    """Build a small rule tree for the demo without any LLM call."""
    return RuleTree(
        name="cli-style-review",
        description="Criteria for CLI code written without the clap crate.",
        root=RuleNode(
            title="CLI dependency style",
            description="The code parses command line arguments without depending on the clap crate.",
            weight=1.0,
        ),
    )


async def main() -> None:
    """Main function."""
    role = Coder(
        name="Bob",
        description="A role that reviews the code.",
    )

    code = await role.aask(
        "write a cli app using rust with clap which can generate a basic manifest of a standard rust project, output code only,no extra explanation",
    )
    logger.info(f"Code: \n{code}")
    code = await role.censor_string(code, _style_tree())

    logger.info(f"Code: \n{code}")


if __name__ == "__main__":
    asyncio.run(main())

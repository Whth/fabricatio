# `fabricatio-rule`

[MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python Versions](https://img.shields.io/pypi/pyversions/fabricatio-rule)
[![PyPI Version](https://img.shields.io/pypi/v/fabricatio-rule)](https://pypi.org/project/fabricatio-rule/)
[![PyPI Downloads](https://static.pepy.tech/badge/fabricatio-rule/week)](https://pepy.tech/projects/fabricatio-rule)
[![PyPI Downloads](https://static.pepy.tech/badge/fabricatio-rule)](https://pepy.tech/projects/fabricatio-rule)
[![Build Tool: uv](https://img.shields.io/badge/built%20with-uv-orange)](https://github.com/astral-sh/uv)

Weighted hierarchical rule trees, rubric-as-critic extraction, evaluation- or LLM-based checking, and check-then-correct enforcement for Fabricatio agents.

## Installation

```bash
pip install fabricatio[rule]
# or
uv pip install fabricatio[rule]
```

## Overview

`fabricatio-rule` grows a weighted hierarchical rule tree (B-tree-like): every `RuleNode` is an atomic, binary-judgeable rubric criterion carrying a weight; the children weights sum to their parent's weight; the root carries weight 1.0; a node holds at most `node_size` children and splits **downward** when it overflows (same-scope children are regrouped under a new intermediate node and become grandchildren).

Criteria are extracted from question/answer example pairs by the rubric-as-critic method: the LLM proposes atomic criteria, the critic judge gates every candidate on the example (the good answer must satisfy it, the bad answer must fail it), and fully rejected rounds are revised. The judge is not tied to one service: verdicts come from the **evaluation route** (a dedicated judge model such as TypeSafe's **Jev**) or from an **ordinary LLM** completion (`ajudge`), selected by `judge_backend`. The corpus is processed incrementally — one example per prompt — so 1000+ pairs stay feasible. A child rubric is always a **sub-scope** of its parent: the parent is the base and the child sharpens one sub-area of it.

Checking walks the tree breadth-first through the configured judge backend (evaluation route or ordinary LLM) and collects **all** violated nodes into one concatenated instruction usable as LLM guidance. Built trees persist in a redistributable store (manifest + blake3-hashed tree files) that can be copied between machines and read anywhere.

## Key Types

| Class | Role |
|---|---|
| `RuleNode` | One rubric criterion: `title`, `description` (binary-judgeable), `weight > 0`, and `children` whose weights sum to the node's weight. |
| `RuleTree` | `name`, `description`, weight-1.0 `root`, `node_size` (default 4). Provides `bfs()` (breadth-first iterator incl. the root) and `nodes()`. |
| `RubricExample` | A `question` plus a `good_answer` and/or `bad_answer` (at least one required) — the corpus unit of extraction. |
| `CheckResult` | `violated` nodes (weight-descending, stable), one concatenated `instruction`, and `total_weight`. |
| `TreeManifestEntry` / `TreeStoreManifest` | The store's per-tree manifest record and the manifest document. |

## Capabilities

### `RubricExtraction` — rubric-as-critic extraction

`from fabricatio_rule.capabilities.extract import RubricExtraction`

An ABC mixin (`Propose`, `UseEmbedding`, `RuleJudge`) that grows rule trees from example pairs:

```python
class RubricExtraction(Propose, UseEmbedding, RuleJudge, ABC):
    async def extract_rubrics(
        self, example: RubricExample, *, parent: RuleNode | None = None, send_to: str | None = None, **kwargs
    ) -> list[RuleNode] | None: ...

    async def build_tree(
        self, examples: Sequence[RubricExample], *, name: str, description: str = "", node_size: int | None = None, **kwargs
    ) -> RuleTree: ...

    async def decompose_node(
        self, node: RuleNode, examples: Sequence[RubricExample], *, node_size: int | None = None,
        send_to: str | None = None, **kwargs
    ) -> list[RuleNode] | None: ...
```

- `extract_rubrics` proposes atomic criteria from the extraction template (with the parent's title/description when a parent is given), gates each candidate with `judge_verdict` (good ⇒ satisfied, bad ⇒ not satisfied), and re-prompts with failure feedback via the revision template for up to `max_extraction_rounds` rounds. Returned nodes carry provisional weights; the caller fixes them.
- `build_tree` processes the corpus incrementally — one example per prompt: extract → merge/attach → rebalance → split on overflow — and returns the finished `RuleTree`.
- `decompose_node` proposes sub-scope child criteria under an existing node, gates them, then merges, attaches, rebalances, and splits.

Tree maintenance policies (documented in the module): duplicates merge by embedding cosine similarity (≥ 0.95 — the earliest phrasing survives); rebalancing splits the parent weight equally over its children (last child takes the residual) and rescales every descendant subtree; overflow splits group same-scope children (cosine ≥ 0.8) under generated intermediate nodes that weigh the sum of their children.

### `RuleJudge` — criterion verdicts, from the evaluation route or an ordinary LLM

`from fabricatio_rule.capabilities.judge import RuleJudge`

An ABC mixin (`UseEvaluation`, `UseLLM`) that answers one yes/no rubric criterion about a state. It is **not** locked to Jev — an ordinary LLM completion answers the same question well:

```python
class RuleJudge(UseEvaluation, UseLLM, ABC):
    async def judge_verdict(
        self, state: str, field: str, *, affirm_case: str | None = None, deny_case: str | None = None, **kwargs
    ) -> bool: ...
```

- **evaluation** — `evaluate_verdict` on the evaluation route (a dedicated judge service, e.g. TypeSafe's Jev over the System One API).
- **llm** — `ajudge` on the completion route: the configured LLM returns a JSON boolean produced from the `make_judgment` template.

`[ext.rule] judge_backend` picks the route: `"evaluation"` (evaluation route only), `"llm"` (ordinary LLM only), or `"auto"` (default: the evaluation route when an evaluation group is configured on the role or in `[evaluation] send_to`, otherwise — or when the evaluation call fails — the LLM judge).

### `RuleCheck` — BFS checking

`from fabricatio_rule.capabilities.check import RuleCheck`

An ABC mixin (`RuleJudge`):

```python
class RuleCheck(RuleJudge, ABC):
    async def check_tree(self, tree: RuleTree, answer: str, **kwargs) -> CheckResult: ...
    async def check_obj(self, tree: RuleTree, obj: M, **kwargs) -> CheckResult: ...
```

`check_tree` walks the tree breadth-first (verdicts asked concurrently within each level, BFS order kept in results), collects every violated node — never stopping at the first — orders them by weight descending (stable), concatenates their rubrics into one instruction usable as LLM guidance, and reports the summed weight. `check_obj` converts an object via `Display.display()` / `WithBriefing.briefing` first.

### `Censor` — check-then-correct workflows

`from fabricatio_rule.capabilities.censor import Censor`

An ABC mixin (`RuleCheck`, `Propose`):

```python
class Censor(RuleCheck, Propose, ABC):
    async def censor_obj(self, obj: M, tree: RuleTree, *, reference: str = "", **kwargs) -> M | None: ...
    async def censor_obj_inplace(self, obj: M, tree: RuleTree, *, reference: str = "", **kwargs) -> M | None: ...
    async def censor_string(self, input_text: str, tree: RuleTree, *, reference: str = "", **kwargs) -> str | None: ...
```

Each method checks the value against the tree; when no criterion is violated the original passes through untouched, otherwise the LLM produces a corrected value guided by the check's instruction and the optional reference. `None` on correction failure.

## Store

`from fabricatio_rule.store import RuleTreeReader, RuleTreeWriter`

```python
writer = RuleTreeWriter(root="rule-store")
entry = writer.save(tree)            # atomic write + manifest upsert; version bumps on re-save
writer.remove(entry.tree_id)         # -> bool

reader = RuleTreeReader(root="rule-store")
reader.list()                        # -> list[TreeManifestEntry]
tree = reader.load(entry.tree_id)    # hash-verified; raises ValueError on mismatch or unknown key
reader.verify(entry)                 # -> bool
```

Layout: `<root>/manifest.json` + `<root>/trees/<tree_id>.json`. All writes are atomic (temp file in the target directory + `os.replace`) and every manifest path is store-relative, so a copied store directory reads and verifies anywhere.

## Actions

### `BuildRuleTree`

`from fabricatio_rule.actions.rules import BuildRuleTree`

An `Action` (mixing in `RubricExtraction` and `FromMapping`) that builds a `RuleTree` from `RubricExample` pairs (configured on the action or passed to `_execute(examples=...)`) and stores it under `output_key` (default `"built_rule_tree"`). Supports batch creation via `from_mapping`.

### `CheckRuleTree`

`from fabricatio_rule.actions.rules import CheckRuleTree`

An `Action` (mixing in `RuleCheck` and `FromMapping`) that checks an answer against a rule tree (configured fields or context keys via `tree_key`/`answer_key`) and stores the `CheckResult` under `output_key` (default `"checked_rule_result"`). Supports batch creation via `from_mapping`.

## Configuration

All options below are read through the fabricatio configuration chain (see the
[Configuration Guide](../../docs/source/configuration.rst)). Set them under the
`[ext.rule]` table in `fabricatio.toml`, equivalently under
`[tool.fabricatio.ext.rule]` in `pyproject.toml`, or via
`FABRICATIO_EXT__RULE__<FIELD_UPPER>` environment variables.

```toml
[ext.rule]
rubric_extraction_template = "built-in/rubric_extraction"
rubric_revision_template = "built-in/rubric_revision"
child_rubric_template = "built-in/child_rubric"
group_rubric_template = "built-in/group_rubric"
censor_correction_template = "built-in/censor_correction"
node_size = 4
max_extraction_rounds = 3
judge_backend = "auto"
```

| Option | Type | Default | Description |
|---|---|---|---|
| `rubric_extraction_template` | `str` | `"built-in/rubric_extraction"` | Template that proposes atomic rubric criteria from a question and its good/bad answers. |
| `rubric_revision_template` | `str` | `"built-in/rubric_revision"` | Template that re-prompts the extractor after the critic gate rejected every candidate. |
| `child_rubric_template` | `str` | `"built-in/child_rubric"` | Template that proposes sub-scope child criteria under an existing node. |
| `group_rubric_template` | `str` | `"built-in/group_rubric"` | Template that names the common scope of children regrouped during a split. |
| `censor_correction_template` | `str` | `"built-in/censor_correction"` | Template that asks the LLM to correct a text the rule tree rejected. |
| `node_size` | `int` | `4` | Maximum number of children a rule node may hold before it splits downward. |
| `max_extraction_rounds` | `int` | `3` | Maximum propose-evaluate-revise rounds spent per example pair. |
| `judge_backend` | `"auto" \| "evaluation" \| "llm"` | `"auto"` | Route that answers rubric verdicts: the evaluation route (e.g. Jev), an ordinary LLM judge, or automatic (evaluation when configured, else LLM). |

Access at runtime: `from fabricatio_rule.config import rule_config`.

## Usage

```python
from fabricatio_rule.capabilities.censor import Censor
from fabricatio_rule.capabilities.extract import RubricExtraction
from fabricatio_rule.models.rule import RubricExample


class MyAgent(Censor, RubricExtraction):
    """Agent that builds, checks, and corrects content against a rule tree."""


async def example() -> None:
    examples = [
        RubricExample(
            question="Summarize the article's main claim.",
            good_answer="The summary states that the study found a correlation between X and Y.",
            bad_answer="The summary only mentions the authors' affiliation.",
        )
    ]
    agent = MyAgent(name="rule-agent")

    # Build a weighted rule tree from example pairs
    tree = await agent.build_tree(examples, name="summary-quality")

    # Check an answer; the result carries one concatenated instruction
    result = await agent.check_tree(tree, "The authors are from X university.")
    print(result.instruction, result.total_weight)

    # Or check-then-correct in one step
    corrected = await agent.censor_string("The authors are from X university.", tree)
    print(f"Corrected: {corrected}")
```

## Package Structure

```
fabricatio-rule/
├── python/fabricatio_rule/
│   ├── actions/
│   │   └── rules.py           # BuildRuleTree, CheckRuleTree
│   ├── capabilities/
│   │   ├── check.py           # RuleCheck mixin
│   │   ├── censor.py          # Censor mixin
│   │   ├── extract.py         # RubricExtraction mixin
│   │   └── judge.py           # RuleJudge mixin (evaluation route or LLM verdicts)
│   ├── models/
│   │   ├── rule.py            # RuleNode, RuleTree, RubricExample, CheckResult, proposal models
│   │   └── store.py           # TreeManifestEntry, TreeStoreManifest
│   ├── store.py               # RuleTreeReader, RuleTreeWriter
│   └── config.py              # RuleConfig, rule_config
└── python/tests/
    ├── test_rule_models.py
    ├── test_rule_extract.py
    ├── test_rule_check.py
    ├── test_rule_actions.py
    ├── test_rule_judge.py
    ├── test_rule_store.py
    └── test_rule_models.py
```

## Dependencies

- `fabricatio-core` — base interfaces, templates, the evaluation/propose/embedding capabilities, and action infrastructure
- `fabricatio-capabilities` — `ProposedUpdateAble` for in-place correction

## License

MIT — see [LICENSE](LICENSE)

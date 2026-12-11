"""Scorecard models: one run's measured quality, and the delta against a baseline.

Every number is derived from artifacts the pipeline already persisted, so a
scorecard can be recomputed at any time and two scorecards are comparable when
their ``plan_fingerprint`` matches — that means the plan tree was byte-identical
and only the writing side changed, which makes the per-scene pairs a controlled
comparison instead of two independent samples.

The package is layered by what reads what: :mod:`.artifacts` restores a run and
its manuscript sizes, :mod:`.scores` and :mod:`.prose` measure one family each,
:mod:`.scorecard` composes them, and :mod:`.reports` turns them into the tables
and comparisons a command prints. This package re-exports every model, so
callers keep importing from ``fabricatio_novel.benchmark.models``.
"""

from fabricatio_novel.benchmark.models.artifacts import SceneRef, SceneScore, StageArtifact, StoryScore
from fabricatio_novel.benchmark.models.prose import (
    BoundaryEcho,
    DuplicateSentence,
    GramTable,
    ProseScore,
    RepetitionScore,
    SentenceScore,
    VocabularyScore,
)
from fabricatio_novel.benchmark.models.reports import (
    Board,
    Comparison,
    MetricDelta,
    ProseScan,
    Scan,
    Table,
    TableColumn,
)
from fabricatio_novel.benchmark.models.scorecard import (
    DUPLICATE_WARN,
    LOW_SCENE_RATIO,
    WATCH_WARN_PER_1K,
    GateFailure,
    RunScorecard,
)
from fabricatio_novel.benchmark.models.scores import (
    ChannelScore,
    IntegrityScore,
    LanguageScore,
    MetricValue,
    ProbeScore,
    Tally,
)

__all__ = [
    "DUPLICATE_WARN",
    "LOW_SCENE_RATIO",
    "WATCH_WARN_PER_1K",
    "Board",
    "BoundaryEcho",
    "ChannelScore",
    "Comparison",
    "DuplicateSentence",
    "GateFailure",
    "GramTable",
    "IntegrityScore",
    "LanguageScore",
    "MetricDelta",
    "MetricValue",
    "ProbeScore",
    "ProseScan",
    "ProseScore",
    "RepetitionScore",
    "RunScorecard",
    "Scan",
    "SceneRef",
    "SceneScore",
    "SentenceScore",
    "StageArtifact",
    "StoryScore",
    "Table",
    "TableColumn",
    "Tally",
    "VocabularyScore",
]

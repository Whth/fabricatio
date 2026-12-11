"""Run-level scores: the retrieval channel, script fidelity, integrity and probes.

These models read one run as a whole rather than one scene at a time, and they
share two small primitives with the prose measures: one reported number
(``MetricValue``) and one repeated token (``Tally``).
"""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Self

import orjson
from pydantic import BaseModel, ConfigDict, Field, computed_field

from fabricatio_novel.benchmark.models.artifacts import SceneRef
from fabricatio_novel.benchmark.probes import TermProbes
from fabricatio_novel.models.context.novel import NovelContext, RagNovelContext
from fabricatio_novel.models.context.rag import RagStoryContext
from fabricatio_novel.rust import Metric as ReportedMetric
from fabricatio_novel.rust import measure_probes, measure_script, significant_terms


class MetricValue(BaseModel):
    """One number a measure reported, named ``<measure>.<metric>``."""

    model_config = ConfigDict(frozen=True)

    name: str
    """The measure it came from, a dot, and what it counts."""

    value: float
    """The number."""

    @classmethod
    def collect(cls, reported: Sequence[ReportedMetric]) -> list[Self]:
        """The numbers one measure's report carries, in the order it reported them."""
        return [cls(name=metric.name, value=metric.value) for metric in reported]


class Tally(BaseModel):
    """One repeated token and how often it occurs."""

    model_config = ConfigDict(frozen=True)

    text: str
    count: int


class ChannelScore(BaseModel):
    """The RAG reference channel of the run: the documents each level retrieved, read from the retrieved styles."""

    model_config = ConfigDict(frozen=True)

    novel_docs: int = 0
    """Documents the novel retrieved from its outline; ``0`` outside a RAG run."""
    novel_doc_chars: int = 0
    """Total size of the novel's retrieved documents."""
    docs_per_story: list[int] = Field(default_factory=list)
    doc_chars: int = 0

    @classmethod
    def of(cls, novel: NovelContext) -> Self:
        """Measure the reference channel: the novel's own documents, then how many each story got."""
        novel_documents = list(novel.retrieved_styles) if isinstance(novel, RagNovelContext) else []
        stories = [story for chapter in novel.child_contexts for story in chapter.child_contexts]
        documents = [list(story.retrieved_styles) if isinstance(story, RagStoryContext) else [] for story in stories]
        return cls(
            novel_docs=len(novel_documents),
            novel_doc_chars=sum(len(doc) for doc in novel_documents),
            docs_per_story=[len(docs) for docs in documents],
            doc_chars=sum(len(doc) for docs in documents for doc in docs),
        )


class LanguageScore(BaseModel):
    """Script fidelity of the prose against the script of the outline."""

    model_config = ConfigDict(frozen=True)

    declared: str
    outline_cjk_ratio: float
    prose_cjk_ratio: float
    expected_cjk: bool
    prose_chars: int = 0
    """How many characters the composed prose holds, whitespace included."""
    prose_latin_share: float = 0.0
    """The share of the prose's non-whitespace characters that is Latin."""
    prose_digit_share: float = 0.0
    """The share of the prose's non-whitespace characters that is a digit."""
    prose_other_share: float = 0.0
    """The share of the prose's non-whitespace characters that is neither CJK, Latin nor a digit: punctuation and other scripts."""
    metrics: list[MetricValue] = Field(default_factory=list, exclude=True)
    """Every number the script measure reported; merged into the scorecard's flat metric list."""

    @classmethod
    def of(cls, novel: NovelContext, prose: str) -> Self:
        """Compare the script of the composed prose with the script of the outline it was written from."""
        outline = measure_script(novel.outline)
        measured = measure_script(prose)
        return cls(
            declared=novel.language,
            outline_cjk_ratio=outline.cjk_share,
            prose_cjk_ratio=measured.cjk_share,
            expected_cjk=outline.cjk_share >= 0.5,
            prose_chars=measured.chars,
            prose_latin_share=measured.latin_share,
            prose_digit_share=measured.digit_share,
            prose_other_share=measured.other_share,
            metrics=MetricValue.collect(measured.metrics()),
        )

    @computed_field
    @property
    def prose_cjk_display(self) -> str:
        """The prose's CJK share as a report prints it."""
        return f"{self.prose_cjk_ratio:.0%}"

    @computed_field
    @property
    def outline_cjk_display(self) -> str:
        """The outline's CJK share as a report prints it."""
        return f"{self.outline_cjk_ratio:.0%}"


class IntegrityScore(BaseModel):
    """The export's structural integrity."""

    model_config = ConfigDict(frozen=True)

    chapter_files: int
    concat_mismatches: list[str] = Field(default_factory=list)
    epub_bytes: int | None = None
    empty_scenes: list[int] = Field(default_factory=list)

    @classmethod
    def of(cls, run_dir: Path, refs: Sequence[SceneRef]) -> Self:
        """Check that the exported chapter text matches the scenes, and report export size and empty scenes."""
        chapters: dict[str, list[str]] = {}
        for ref in refs:
            chapters.setdefault(ref.chapter.title, []).append(ref.scene.content)
        chapter_dir = run_dir / "chapters"
        chapter_files = sorted(chapter_dir.glob("*.txt")) if chapter_dir.is_dir() else []
        mismatches = [
            f"{path.name}: exported {len(path.read_text(encoding='utf-8').strip())} chars "
            f"vs {len(prose.strip())} chars from the scenes"
            for index, prose in enumerate(("\n\n".join(scenes) for scenes in chapters.values()), start=1)
            if (path := next((path for path in chapter_files if path.stem == f"{index:02d}"), None)) is not None
            and path.read_text(encoding="utf-8").strip() != prose.strip()
        ]
        epub = next(run_dir.glob("*.epub"), None)
        return cls(
            chapter_files=len(chapter_files),
            concat_mismatches=mismatches,
            epub_bytes=epub.stat().st_size if epub is not None else None,
            empty_scenes=[ref.index for ref in refs if not ref.scene.content.strip()],
        )

    @computed_field
    @property
    def epub_mb_display(self) -> str | None:
        """The export's size in megabytes as a report prints it; ``None`` when the run has no EPUB."""
        return None if self.epub_bytes is None else f"{self.epub_bytes / 1e6:.1f}"


class ProbeScore(BaseModel):
    """What the term probes measured; every field stays at its default without a probe file."""

    model_config = ConfigDict(frozen=True)

    configured: bool = False
    """Whether the run was scored against a probe file."""

    gated: dict[str, int] = Field(default_factory=dict)
    """Counts of the gated terms present in the prose; any hit fails the run."""

    watch: dict[str, int] = Field(default_factory=dict)
    """Counts of the watch terms present in the prose."""

    watch_per_1k: float = 0.0
    """Watch-term occurrences per 1000 prose characters."""

    watch_unlicensed: dict[str, int] = Field(default_factory=dict)
    """Watch terms the outline, the metadata and the bible never use themselves."""

    aliases: dict[str, dict[str, int]] = Field(default_factory=dict)
    """Per alias group, keyed by its joined names: the variants the prose mixes and their counts."""

    alias_groups: int = 0
    """How many alias groups the prose mixes two or more variants of."""

    metrics: list[MetricValue] = Field(default_factory=list, exclude=True)
    """Every number the probe measure reported; merged into the scorecard's flat metric list."""

    @classmethod
    def of(cls, novel: NovelContext, prose: str, probes: TermProbes | None) -> Self:
        """Measure the supplied term probes; without a probe table every field stays at its default."""
        if probes is None:
            return cls()
        return cls.measured(prose, probes, licensed=cls._root_terms(novel))

    @classmethod
    def of_text(cls, prose: str, probes: TermProbes) -> Self:
        """Measure prose that carries no plan tree, so every watch hit counts as unlicensed vocabulary."""
        return cls.measured(prose, probes, licensed=frozenset())

    @classmethod
    def measured(cls, prose: str, probes: TermProbes, licensed: AbstractSet[str]) -> Self:
        """Count every probe term in the prose; ``licensed`` names the watch hits a plan tree uses itself."""
        measured = measure_probes(
            prose,
            list(probes.watch),
            list(probes.gated),
            [list(group) for group in probes.aliases],
            set(licensed),
        )
        return cls(
            configured=True,
            gated=dict(measured.gated),
            watch=dict(measured.watch),
            watch_per_1k=measured.watch_per_1k,
            watch_unlicensed=dict(measured.unlicensed),
            aliases={
                "|".join(group): counts
                for group, counted in zip(probes.aliases, measured.aliases, strict=True)
                if len(counts := dict(counted)) >= 2
            },
            alias_groups=measured.mixed_groups,
            metrics=MetricValue.collect(measured.metrics()),
        )

    @staticmethod
    def _root_terms(novel: NovelContext) -> set[str]:
        """Return the vocabulary the outline, the metadata and the bible use."""
        bible = novel.series_bible.as_prompt() if novel.series_bible is not None else ""
        return significant_terms(
            "\n".join(part for part in (novel.outline, novel.title, novel.description, bible) if part)
        )

    @computed_field
    @property
    def gated_total(self) -> int:
        """The gated terms' total occurrences."""
        return sum(self.gated.values())

    @computed_field
    @property
    def unlicensed_total(self) -> int:
        """The total occurrences of watch terms no outline, metadata or bible text uses."""
        return sum(self.watch_unlicensed.values())

    @computed_field
    @property
    def watch_display(self) -> str:
        """The watch-term rate as a report prints it."""
        return f"{self.watch_per_1k:.2f}"

    @computed_field
    @property
    def aliases_display(self) -> str:
        """The mixed alias groups as JSON, because a template prints a dict as ``[object]``."""
        return orjson.dumps(self.aliases).decode()

"""Run artifacts and the manuscript they carry.

Stage snapshots on disk, the scene positions flattened out of a context tree,
and the per-scene and per-story size scores read off them. Nothing here
measures the prose; these models only restore what a run persisted.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import orjson
from fabricatio_core.rust import word_count
from pydantic import BaseModel, ConfigDict, ValidationError

from fabricatio_novel.models.context.chapter import ChapterContext
from fabricatio_novel.models.context.novel import NovelContext, RagNovelContext
from fabricatio_novel.models.context.scene import SceneContext
from fabricatio_novel.models.context.story import StoryContext


@dataclass(frozen=True, slots=True)
class SceneRef:
    """One scene's position in the manuscript and the three context levels it hangs from."""

    index: int
    chapter: ChapterContext
    story: StoryContext
    scene: SceneContext

    @classmethod
    def collect(cls, novel: NovelContext) -> list[Self]:
        """Flatten the context tree into manuscript order."""
        refs: list[Self] = []
        for chapter in novel.child_contexts:
            for story in chapter.child_contexts:
                for scene in story.child_contexts:
                    refs.append(cls(index=len(refs) + 1, chapter=chapter, story=story, scene=scene))
        return refs


class StageArtifact(BaseModel):
    """One persisted stage snapshot of a run."""

    model_config = ConfigDict(frozen=True)

    name: str
    path: str
    digest: str
    chars: int
    modified: datetime

    @classmethod
    def collect(cls, run_dir: Path) -> list[Self]:
        """Read the persisted stage snapshots of a run, in name order."""
        stages: list[Self] = []
        for stage_dir in sorted(path for path in run_dir.iterdir() if path.is_dir() and path.name.startswith("stage_")):
            snapshot = next(stage_dir.glob("*.json"), None)
            if snapshot is None:
                continue
            body = snapshot.read_bytes()
            stages.append(
                cls(
                    name=stage_dir.name,
                    path=str(snapshot),
                    digest=hashlib.md5(body, usedforsecurity=False).hexdigest()[:12],
                    chars=len(body),
                    modified=datetime.fromtimestamp(snapshot.stat().st_mtime, tz=UTC).astimezone(),
                )
            )
        return stages

    def load(self) -> NovelContext:
        """Read this snapshot back into the pipeline's own context model.

        A snapshot whose stories carry their ``rag`` settings restores as
        :class:`RagNovelContext`, which brings the sealed stories' retrieval
        state back through the chapter's type-constrained children; plain
        snapshots fail that stricter validation and load as :class:`NovelContext`.
        The dispatch is decided by the data's shape, never by per-item repair.
        """
        data = orjson.loads(Path(self.path).read_bytes())
        try:
            return RagNovelContext.model_validate(data)
        except ValidationError:
            return NovelContext.model_validate(data)

    def load_optional(self) -> NovelContext | None:
        """Read this snapshot, returning ``None`` for a stage that does not validate as the pipeline's own tree."""
        try:
            return self.load()
        except ValueError:
            return None

    @classmethod
    def newest_with_prose(cls, stages: Sequence[Self]) -> Self:
        """Return the newest stage carrying composed prose, i.e. the finished manuscript.

        Raises ``ValueError`` when no snapshot carries composed prose: a run that
        never reached the writing stage cannot be scored.
        """
        for stage in reversed(stages):
            novel = stage.load_optional()
            if novel is not None and any(ref.scene.content for ref in SceneRef.collect(novel)):
                return stage
        raise ValueError("no stage snapshot carries composed prose")


class SceneScore(BaseModel):
    """One scene: its budget and its actual size, both in the pipeline's own words."""

    model_config = ConfigDict(frozen=True)

    index: int
    story: str
    title: str
    words: int
    target: int
    ratio: float

    @classmethod
    def of(cls, ref: SceneRef) -> Self:
        """Measure one scene's size against its planned word count, in the pipeline's own words."""
        words = word_count(ref.scene.content)
        target = ref.scene.expected_word_count
        return cls(
            index=ref.index,
            story=ref.story.title,
            title=ref.scene.title,
            words=words,
            target=target,
            ratio=words / target if target > 0 else 0.0,
        )


class StoryScore(BaseModel):
    """One story's share of the run, in the pipeline's own words."""

    model_config = ConfigDict(frozen=True)

    title: str
    scenes: int
    words: int
    target: int
    ratio: float

    @classmethod
    def from_scene_scores(cls, scores: Sequence[SceneScore]) -> list[Self]:
        """Aggregate the measured scenes into their stories, in manuscript order."""
        totals: dict[str, tuple[int, int, int]] = {}
        for score in scores:
            scenes, words, target = totals.get(score.story, (0, 0, 0))
            totals[score.story] = (scenes + 1, words + score.words, target + score.target)
        return [
            cls(title=title, scenes=scenes, words=words, target=target, ratio=words / target if target > 0 else 0.0)
            for title, (scenes, words, target) in totals.items()
        ]

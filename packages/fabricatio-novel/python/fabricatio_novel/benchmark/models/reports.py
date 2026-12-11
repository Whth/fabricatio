"""The printed reports: measured pipe tables, the board, the scan and the comparison.

Handlebars can neither measure a column nor pad a cell, so the tables are
finished here and the templates print them as-is. The board and the scan are
tables plus their row factories; the comparison is per-metric deltas.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, computed_field

from fabricatio_novel.benchmark.enums import Metric, Verdict
from fabricatio_novel.benchmark.models.scorecard import GateFailure, RunScorecard
from fabricatio_novel.benchmark.models.scores import ProbeScore
from fabricatio_novel.benchmark.probes import TermProbes


class TableColumn(BaseModel):
    """One column of a report table: the heading above it, its width and the side its cells sit on."""

    model_config = ConfigDict(frozen=True)

    label: str
    """The heading printed above the column."""

    width: int
    """Character width the heading and every cell of the column are padded to."""

    right_aligned: bool = False
    """Whether the cells sit against the right edge, as numbers do, instead of the left, as text does."""

    @classmethod
    def measured(cls, label: str, cells: Sequence[str], *, right_aligned: bool = False) -> Self:
        """Measure a column whose heading and cells are padded to their widest entry."""
        return cls(
            label=label,
            width=max(len(label), max((len(cell) for cell in cells), default=0)),
            right_aligned=right_aligned,
        )

    def padded(self, cell: str) -> str:
        """The cell padded to this column's width."""
        return cell.rjust(self.width) if self.right_aligned else cell.ljust(self.width)


class Table(BaseModel):
    """A pipe table as a report prints it: its measured columns and the cells of every row."""

    model_config = ConfigDict(frozen=True)

    columns: list[TableColumn]
    """The columns in print order; every row carries one cell per column, in the same order."""

    rows: list[list[str]]
    """The body cells, one list per row."""

    @classmethod
    def measured(cls, columns: Sequence[tuple[str, bool]], rows: Sequence[tuple[str, ...]]) -> Self:
        """Measure a table from its headings in print order and the cells of every row.

        Each entry of ``columns`` is a heading and whether its cells sit against
        the right edge; a column is as wide as its heading and its widest cell.
        """
        return cls(
            columns=[
                TableColumn.measured(label, [row[index] for row in rows], right_aligned=right_aligned)
                for index, (label, right_aligned) in enumerate(columns)
            ],
            rows=[list(row) for row in rows],
        )

    @computed_field
    @property
    def display(self) -> str:
        """The table as a report prints it: heading, rule row and every cell padded to its column."""
        rule = "|" + "|".join("-" * (column.width + 2) for column in self.columns) + "|"

        def line(cells: Sequence[str]) -> str:
            padded = [column.padded(cell) for column, cell in zip(self.columns, cells, strict=True)]
            return "| " + " | ".join(padded) + " |"

        return "\n".join([line([column.label for column in self.columns]), rule, *(line(row) for row in self.rows)])


class Board(Table):
    """The newest runs side by side, measured into the table they print."""

    COLUMNS: ClassVar[tuple[tuple[str, bool], ...]] = (
        ("run", False),
        ("min", True),
        ("scenes", True),
        ("ratio", True),
        ("echo", True),
        ("dup", True),
        ("sent", True),
        ("vocab", True),
        ("gated", True),
        ("watch/1k", True),
        ("gates", False),
    )
    """The board's headings in print order, each with whether its cells sit against the right edge."""

    @classmethod
    def of(cls, cards: Sequence[RunScorecard]) -> Self:
        """Measure the board's table over the given runs, in the order they are given in."""
        return cls.measured(cls.COLUMNS, [card.board_row for card in cards])


class ProseScan(BaseModel):
    """One text file measured against the probe table, without a run directory behind it."""

    model_config = ConfigDict(frozen=True)

    path: str
    """The file, as the command that measured it named it."""

    chars: int
    """How many characters of text were measured."""

    probes: ProbeScore

    @classmethod
    def of(cls, path: Path, probes: TermProbes) -> Self:
        """Read one text file and measure it against the table.

        Raises ``OSError`` when the file is unreadable and ``UnicodeDecodeError``
        when it is not UTF-8.
        """
        prose = path.read_text(encoding="utf-8")
        return cls(path=str(path), chars=len(prose), probes=ProbeScore.of_text(prose, probes))

    @property
    def passed(self) -> bool:
        """Whether no gated term was found; mixed alias groups are reported, never fatal."""
        return not self.probes.gated

    @property
    def cells(self) -> tuple[str, ...]:
        """This file's cells on the scan table, in column order."""
        return (
            self.path,
            str(self.chars),
            str(self.probes.gated_total),
            self.probes.watch_display,
            "|".join(self.probes.aliases) or "none",
            "PASS" if self.passed else "FAIL",
        )


class Scan(Table):
    """The scanned files side by side, measured into the table they print."""

    COLUMNS: ClassVar[tuple[tuple[str, bool], ...]] = (
        ("file", False),
        ("chars", True),
        ("gated", True),
        ("watch/1k", True),
        ("aliases", False),
        ("verdict", False),
    )
    """The scan table's headings in print order, each with whether its cells sit against the right edge."""

    @classmethod
    def of(cls, scans: Sequence[ProseScan]) -> Self:
        """Measure the scan table over the given files, in the order they are given in."""
        return cls.measured(cls.COLUMNS, [scan.cells for scan in scans])


class MetricDelta(BaseModel):
    """One continuous metric's change between two scorecards."""

    model_config = ConfigDict(frozen=True)

    metric: Metric
    baseline: float
    candidate: float
    relative_change: float | None
    """Change as a fraction of the baseline (0.2 means +20%); ``None`` when the baseline is zero."""
    verdict: Verdict
    """``Verdict.IMPROVED``, ``Verdict.REGRESSED``, ``Verdict.DRIFTED`` for a directionless metric that moved off its baseline, or ``Verdict.NOISE`` while the change stays inside the band."""

    @computed_field
    @property
    def baseline_display(self) -> str:
        """The baseline value as the comparison table prints it."""
        return f"{self.baseline:.3f}"

    @computed_field
    @property
    def candidate_display(self) -> str:
        """The candidate value as the comparison table prints it."""
        return f"{self.candidate:.3f}"

    @computed_field
    @property
    def change_display(self) -> str:
        """The relative change as the comparison table prints it; ``n/a`` when the baseline is zero."""
        return "n/a" if self.relative_change is None else f"{self.relative_change:+.1%}"

    @property
    def cells(self) -> tuple[str, ...]:
        """This delta's cells on the metric table, in column order."""
        return (
            self.metric.value,
            self.baseline_display,
            self.candidate_display,
            self.change_display,
            self.verdict.value,
        )


class Comparison(BaseModel):
    """A candidate run measured against a baseline run."""

    model_config = ConfigDict(frozen=True)

    baseline_run: str
    candidate_run: str
    paired: bool
    """True when both runs share a plan fingerprint, so per-scene pairs are controlled."""
    scene_pairs: int
    scenes_shorter: int
    scenes_longer: int
    sign_test_p: float | None
    COLUMNS: ClassVar[tuple[tuple[str, bool], ...]] = (
        ("metric", False),
        ("baseline", True),
        ("candidate", True),
        ("change", True),
        ("verdict", False),
    )
    """The metric table's headings in print order, each with whether its cells sit against the right edge."""

    deltas: list[MetricDelta]
    new_gate_failures: list[GateFailure]
    fixed_gate_failures: list[GateFailure]
    verdict: Verdict

    @computed_field
    @property
    def p_value_display(self) -> str:
        """The sign-test p-value as the comparison header prints it; empty for an unpaired comparison."""
        return "" if self.sign_test_p is None else f"{self.sign_test_p:.3f}"

    @computed_field
    @property
    def table(self) -> Table:
        """The metric table: one row per delta, its columns measured across them."""
        return Table.measured(self.COLUMNS, [delta.cells for delta in self.deltas])

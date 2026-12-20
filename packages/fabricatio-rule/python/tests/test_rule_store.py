"""Tests for the rule tree store: round-trips, manifest contents, verification, portability."""

import shutil
from pathlib import Path

import pytest
from fabricatio_core.rust import blake3_hash
from fabricatio_rule.models.rule import RuleNode, RuleTree
from fabricatio_rule.store import RuleTreeReader, RuleTreeWriter


def _tree() -> RuleTree:
    """Build a small tree with children for store round-trips."""
    root = RuleNode(
        title="root",
        description="Root criterion.",
        weight=1.0,
        children=[
            RuleNode(title="a", description="A criterion.", weight=0.5),
            RuleNode(title="b", description="B criterion.", weight=0.5),
        ],
    )
    return RuleTree(name="Sample Tree", description="A sample.", root=root, node_size=3)


def test_save_load_round_trip(tmp_path: Path) -> None:
    """A saved tree loads back identically, with a correct manifest entry."""
    writer = RuleTreeWriter(root=tmp_path)
    entry = writer.save(_tree())

    assert entry.tree_id == "sample-tree"
    assert entry.version == 1
    assert entry.node_count == 3
    assert entry.node_size == 3
    assert entry.path == "trees/sample-tree.json"
    assert entry.hash == blake3_hash((tmp_path / entry.path).read_bytes())

    loaded = RuleTreeReader(root=tmp_path).load(entry.tree_id)
    assert loaded == _tree()


def test_resave_bumps_the_version(tmp_path: Path) -> None:
    """Re-saving under the same id bumps the version and keeps created_at."""
    writer = RuleTreeWriter(root=tmp_path)
    first = writer.save(_tree())
    second = writer.save(_tree())

    assert second.version == first.version + 1
    assert second.created_at == first.created_at
    assert second.tree_id == first.tree_id


def test_save_overrides_name_and_description(tmp_path: Path) -> None:
    """Explicit name and description override the tree's own fields."""
    writer = RuleTreeWriter(root=tmp_path)
    entry = writer.save(_tree(), name="Renamed", description="Overridden.")

    assert entry.tree_id == "renamed"
    assert entry.name == "Renamed"
    assert entry.description == "Overridden."


def test_remove_drops_the_entry_and_file(tmp_path: Path) -> None:
    """Removing a tree deletes its file and manifest entry; removing again returns False."""
    writer = RuleTreeWriter(root=tmp_path)
    writer.save(_tree())

    assert writer.remove("sample-tree") is True
    assert writer.remove("sample-tree") is False
    assert RuleTreeReader(root=tmp_path).list() == []
    assert not (tmp_path / "trees" / "sample-tree.json").exists()


def test_hash_mismatch_is_detected(tmp_path: Path) -> None:
    """A tampered tree file fails verification and loading."""
    writer = RuleTreeWriter(root=tmp_path)
    entry = writer.save(_tree())
    target = tmp_path / entry.path
    target.write_bytes(target.read_bytes() + b" ")

    reader = RuleTreeReader(root=tmp_path)
    assert reader.verify(entry) is False
    with pytest.raises(ValueError, match="hash"):
        reader.load("sample-tree")


def test_copied_store_reads_with_relative_paths(tmp_path: Path) -> None:
    """A copied store directory reads and verifies from its new location."""
    writer = RuleTreeWriter(root=tmp_path / "store")
    writer.save(_tree())
    copied = tmp_path / "copy"
    shutil.copytree(tmp_path / "store", copied)

    assert RuleTreeReader(root=copied).load("Sample Tree") == _tree()


def test_manifest_contents(tmp_path: Path) -> None:
    """The manifest records the schema version, a store id, and the tree entry."""
    writer = RuleTreeWriter(root=tmp_path)
    writer.save(_tree())

    manifest = RuleTreeReader(root=tmp_path)._manifest()
    assert manifest.schema_version == 1
    assert manifest.store_id
    assert [entry.name for entry in manifest.entries] == ["Sample Tree"]

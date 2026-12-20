"""Reader and writer for the redistributable rule tree store.

A store directory holds `manifest.json` plus `trees/<tree_id>.json` files. All writes
are atomic (temp file in the target directory + `Path.replace`) and every manifest path
is store-relative, so a copied store directory reads and verifies anywhere.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fabricatio_core.journal import logger
from fabricatio_core.models.generic import Base
from fabricatio_core.rust import blake3_hash
from fabricatio_core.utils import ok

from fabricatio_rule.models.rule import RuleTree
from fabricatio_rule.models.store import TreeManifestEntry, TreeStoreManifest

MANIFEST_NAME = "manifest.json"
"""Name of the manifest file at a store root."""

TREES_DIR_NAME = "trees"
"""Name of the directory holding serialized tree files."""


def _slug(name: str) -> str:
    """Derives a store-local tree id from a human-readable name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "tree"


def _now() -> datetime:
    """The current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def _atomic_write(target: Path, content: bytes) -> None:
    """Writes content to target through a same-directory temp file and an atomic replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
    temp.write_bytes(content)
    temp.replace(target)


class RuleTreeWriter(Base):
    """Writes rule trees and their manifest into a store directory, atomically."""

    root: Path
    """The store directory; it is created on the first save."""

    @property
    def trees_dir(self) -> Path:
        """Directory holding the serialized tree files."""
        return self.root / TREES_DIR_NAME

    @property
    def manifest_path(self) -> Path:
        """Path of the store manifest file."""
        return self.root / MANIFEST_NAME

    def _read_manifest(self) -> TreeStoreManifest:
        """Loads the manifest, minting a fresh one when the store does not exist yet."""
        if not self.manifest_path.exists():
            return TreeStoreManifest(store_id=uuid4().hex, updated_at=_now())
        return TreeStoreManifest.model_validate_json(self.manifest_path.read_text(encoding="utf-8"))

    def save(self, tree: RuleTree, *, name: str | None = None, description: str | None = None) -> TreeManifestEntry:
        """Serializes and saves a tree, upserting its manifest entry and bumping the version.

        Args:
            tree: The tree to save.
            name: Overrides the tree name (and hence its store-local id) when given.
            description: Overrides the recorded description when given.

        Returns:
            The manifest entry written for this tree.
        """
        tree_name = name or tree.name
        tree_description = description if description is not None else tree.description
        tree_id = _slug(tree_name)
        content = tree.model_dump_json()
        target = self.trees_dir / f"{tree_id}.json"
        _atomic_write(target, content.encode())
        now = _now()
        manifest = self._read_manifest()
        existing = next((entry for entry in manifest.entries if entry.tree_id == tree_id), None)
        entry = TreeManifestEntry(
            tree_id=tree_id,
            name=tree_name,
            description=tree_description,
            version=existing.version + 1 if existing else 1,
            hash=blake3_hash(content.encode()),
            path=target.relative_to(self.root).as_posix(),
            node_count=len(tree.nodes()),
            root_weight=tree.root.weight,
            node_size=tree.node_size,
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )
        manifest.entries = [item for item in manifest.entries if item.tree_id != tree_id] + [entry]
        manifest.updated_at = now
        _atomic_write(self.manifest_path, manifest.model_dump_json().encode())
        logger.info(f"Saved rule tree `{tree_name}` (id `{tree_id}`, v{entry.version}) to {self.root}.")
        return entry

    def remove(self, tree_id: str) -> bool:
        """Removes a tree file and its manifest entry; True when anything was removed."""
        manifest = self._read_manifest()
        entry = next((item for item in manifest.entries if item.tree_id == tree_id), None)
        if entry is None:
            return False
        target = self.root / entry.path
        if target.exists():
            target.unlink()
        manifest.entries = [item for item in manifest.entries if item.tree_id != tree_id]
        manifest.updated_at = _now()
        _atomic_write(self.manifest_path, manifest.model_dump_json().encode())
        return True


class RuleTreeReader(Base):
    """Reads rule trees from a store directory, verifying each tree's manifest hash."""

    root: Path
    """The store directory to read from."""

    def _manifest(self) -> TreeStoreManifest:
        """Loads the store manifest, refusing to read a store that was never written."""
        path = self.root / MANIFEST_NAME
        if not path.exists():
            raise FileNotFoundError(f"No rule tree store at {self.root}: `{MANIFEST_NAME}` is missing.")
        return TreeStoreManifest.model_validate_json(path.read_text(encoding="utf-8"))

    def _find(self, key: str) -> TreeManifestEntry:
        """Finds a manifest entry by tree id, falling back to the tree name."""
        entries = self._manifest().entries
        return ok(
            next((entry for entry in entries if entry.tree_id == key), None)
            or next((entry for entry in entries if entry.name == key), None),
            f"No tree with id or name `{key}` in the store.",
        )

    def list(self) -> list[TreeManifestEntry]:
        """Lists every tree entry recorded in the store manifest."""
        return self._manifest().entries

    def verify(self, entry: TreeManifestEntry) -> bool:
        """Checks a tree file against the manifest hash recorded for it."""
        target = self.root / entry.path
        return target.exists() and blake3_hash(target.read_bytes()) == entry.hash

    def load(self, tree_id_or_name: str) -> RuleTree:
        """Loads a tree by id or name after verifying its manifest hash.

        Args:
            tree_id_or_name: The store-local tree id or the human-readable tree name.

        Returns:
            The deserialized `RuleTree`.

        Raises:
            FileNotFoundError: When the store has no manifest.
            ValueError: When no entry matches, or the tree file fails its hash check.
        """
        entry = self._find(tree_id_or_name)
        if not self.verify(entry):
            raise ValueError(f"Rule tree `{entry.tree_id}` failed its manifest hash check at `{entry.path}`.")
        return RuleTree.model_validate_json((self.root / entry.path).read_text(encoding="utf-8"))

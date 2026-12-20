"""Manifest models for the redistributable rule tree store.

A store directory holds one `manifest.json` and a `trees/` directory of serialized
`RuleTree` JSON files. Every manifest record carries a blake3 hash of the tree file
so a copied store can be verified and read anywhere.
"""

from datetime import datetime

from fabricatio_core.models.generic import Base
from pydantic import Field


class TreeManifestEntry(Base):
    """One tree's record in the store manifest: identity, integrity hash, and location."""

    tree_id: str
    """Stable store-local identifier of the tree, derived from its name."""

    name: str
    """Human-readable name of the tree."""

    description: str = ""
    """What the tree's criteria judge, briefly."""

    version: int
    """Incremented on every re-save under the same tree_id."""

    hash: str
    """blake3 hash of the serialized tree JSON file, for integrity verification."""

    path: str
    """Store-relative path of the tree file, e.g. `trees/<tree_id>.json`."""

    node_count: int
    """Number of nodes in the serialized tree."""

    root_weight: float
    """Weight of the tree root, recorded for quick inspection."""

    node_size: int
    """The tree's configured node size, recorded for quick inspection."""

    created_at: datetime
    """When the tree was first saved into this store."""

    updated_at: datetime
    """When the tree was last saved into this store."""


class TreeStoreManifest(Base):
    """The manifest at a store root: schema version, store identity, and every tree entry."""

    schema_version: int = 1
    """Version of the manifest schema, for forward-compatible readers."""

    store_id: str
    """Identifier of this store, generated when the store is first written."""

    updated_at: datetime
    """When the manifest was last written."""

    entries: list[TreeManifestEntry] = Field(default_factory=list)
    """Every tree currently held by the store."""

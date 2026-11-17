"""Compatibility facade for manual reconciliation of existing works."""
from __future__ import annotations

from .archive.reconciliation import ARTIST_PREFIX, ReconcileHandler

__all__ = ["ARTIST_PREFIX", "ReconcileHandler"]

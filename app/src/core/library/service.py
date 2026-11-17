"""Unified Library read facade composing gallery, reading, tag, and source overview services."""
from __future__ import annotations

from .gallery import GalleryQueryMixin
from .reading import LibraryReadingMixin
from .source_overview import LibrarySourceOverviewMixin
from .tags import LibraryTagsMixin


class Library(GalleryQueryMixin, LibraryReadingMixin, LibraryTagsMixin, LibrarySourceOverviewMixin):
    def __init__(self, database):
        self.database = database
        self.account_id = None
        self.bookmarks = None

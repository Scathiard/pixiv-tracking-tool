"""ArchiveHandler task handler composition."""
from __future__ import annotations

from ..download import AssetDownloader
from ..media import Publisher
from .execution import ArchiveExecutionMixin
from .observation import ArchiveObservationMixin
from .planning import ArchivePlanningMixin


class ArchiveHandler(ArchiveObservationMixin, ArchivePlanningMixin, ArchiveExecutionMixin):
    def __init__(self, kind, database, publisher: Publisher, client, downloader=None, *, bookmarks=None, profiles=None, source_status=None):
        self.kind, self.database, self.publisher, self.client = kind, database, publisher, client
        self.downloader = downloader or AssetDownloader()
        self.bookmarks, self.profiles = bookmarks, profiles
        self.source_status = source_status

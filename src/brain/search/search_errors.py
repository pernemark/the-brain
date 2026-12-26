"""The errors of the search package. Each has fixed text: no response body, document text, title,
path or id ever reaches an exception or a log line."""

from __future__ import annotations


class SearchError(Exception):
    """Base class. The message is the fixed text of the subclass."""

    text = "the search index operation failed"

    def __init__(self) -> None:
        super().__init__(self.text)


class IndexUnavailable(SearchError):
    text = "the search index could not be reached"


class IndexRejected(SearchError):
    text = "the search index refused a request or gave an unusable answer"


class IndexBlocked(IndexRejected):
    text = "the search index takes no writes now, usually because its disk is nearly full"


class IndexOvertaken(SearchError):
    text = "a document was written by another call since; nothing is saved and the job is repeated"


class IndexStale(SearchError):
    text = "the search index does not match this configuration and must be rebuilt"


class IndexBusy(SearchError):
    text = "another index job or a rebuild holds the index"


class RebuildIncomplete(SearchError):
    text = "the rebuilt index does not hold what the ledger describes; it was not switched to"


class RebuildBusy(SearchError):
    text = "another rebuild or check of the index is running"


class EmbeddingsUnavailable(SearchError):
    text = "the embeddings service did not answer for the index"


class CodeIndexUnavailable(SearchError):
    text = "the code index could not be reached"


class CodeIndexRejected(SearchError):
    text = "the code index refused a request or gave an unusable answer"


class SpoolFailed(SearchError):
    text = "a request to the code indexer could not be written"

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


class IndexStale(SearchError):
    text = "the search index does not match this configuration and must be rebuilt"


class IndexBusy(SearchError):
    text = "another index job of this source is running"


class EmbeddingsUnavailable(SearchError):
    text = "the embeddings service did not answer for the index"

"""Every pipeline job handler the worker registers (shared file, M04-12 decision 2).

Binding convention for every pipeline item (M07-2, M08-3, M08-5, M09-8, M09-9, M12-4). A pipeline
module defines a module-level ``JOB_KIND: str`` and ``JOB_AFTER`` (the value of
``brain.core.job_registry.JobHandler.after``: ``AFTER_RUN``, another pipeline kind or ``None``). Its
item imports the module here and adds one block to :func:`job_handlers` that:

- builds the handler's dependencies from ``env.settings`` (and ``env.connect``, ``env.store``,
  ``env.clock``);
- registers every closable resource on ``resources``
  (``await resources.enter_async_context(...)`` or ``resources.push_async_callback(...)``), so that
  the composition root closes it at shutdown, in reverse order;
- returns ``JobHandler(kind=module.JOB_KIND, handler=..., after=module.JOB_AFTER)`` among the
  results.

Building opens no connection and makes no request: a resource that must connect does so on first
use, or is opened through ``resources``. The embedder (M08-1) is built here, inside the block of
the first item that needs it (M09-9; M08-3 reuses the object), not by the composition root
(M04-12 decision 4).

``tests/worker/test_job_registrations.py`` scans ``src/brain/`` (by ``ast``) for module-level
``JOB_KIND`` assignments and fails when such a module is not imported here with its ``JOB_KIND``
used, or a ``JOB_KIND`` used here belongs to a module without one.
"""

from __future__ import annotations

import contextlib

from brain.core.engine_env import Env
from brain.core.http_embedder import HttpEmbedder
from brain.core.job_registry import JobHandler
from brain.extraction import adapters, extract_job
from brain.relationships import infer_job, link_job
from brain.search import code_index_job, index_job, reindex_job
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient


async def job_handlers(env: Env, resources: contextlib.AsyncExitStack) -> tuple[JobHandler, ...]:
    """The pipeline registrations, built from ``env``; ``resources`` closes what they open."""
    extractors = adapters.production_extractors(env.settings)
    extract = JobHandler(
        kind=extract_job.JOB_KIND,
        handler=extract_job.build_handler(env, extractors),
        after=extract_job.JOB_AFTER,
    )
    embedder = None
    if env.settings.embeddings_endpoint is not None:
        embedder = HttpEmbedder(env.settings)
        resources.push_async_callback(embedder.aclose)
    search = OpenSearchClient(env.settings)
    resources.push_async_callback(search.aclose)
    index = JobHandler(
        kind=index_job.JOB_KIND,
        handler=index_job.build_handler(env, embedder, search),
        after=index_job.JOB_AFTER,
    )
    infer = JobHandler(
        kind=infer_job.JOB_KIND,
        handler=infer_job.build_handler(env, embedder),
        after=infer_job.JOB_AFTER,
    )
    link = JobHandler(
        kind=link_job.JOB_KIND,
        handler=link_job.build_handler(env),
        after=link_job.JOB_AFTER,
    )
    zoekt = ZoektClient(env.settings)
    resources.push_async_callback(zoekt.aclose)
    code = JobHandler(
        kind=code_index_job.JOB_KIND,
        handler=code_index_job.build_handler(env, zoekt),
        after=code_index_job.JOB_AFTER,
    )
    reindex = JobHandler(
        kind=reindex_job.JOB_KIND,
        handler=reindex_job.build_handler(env, embedder, search, zoekt),
        after=reindex_job.JOB_AFTER,
    )
    return (extract, index, infer, link, code, reindex)

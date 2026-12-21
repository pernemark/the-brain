"""M08-1 criterion 9: the text goes only to the configured endpoint. Synthetic texts only."""

import logging

import pytest

from brain.core.embeddings import EmbeddingsError
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import bad_bodies, embed_texts, http_embedder
from tests.core.fetch_servers import listener

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-9-TEXT"


def cases(trap_url: str) -> dict[str, tuple[Scripted, ...]]:
    return {
        "ok": (),
        "shuffled": (Scripted(shuffle=True),),
        "retried 503": (Scripted(status=503),),
        "retry-after": (Scripted(status=429, headers=(("Retry-After", "1"),)),),
        "401": (Scripted(status=401),),
        "400": (Scripted(status=400),),
        "500 three times": (Scripted(status=500),) * 3,
        "redirect to the trap": (
            Scripted(status=302, headers=(("Location", trap_url + "/v1/embeddings"),)),
        ),
        "redirect 307": (
            Scripted(status=307, headers=(("Location", trap_url + "/v1/embeddings"),)),
        ),
        "closed": (Scripted(close=True),) * 3,
        "stall": (Scripted(delay=30.0),) * 2,
        **{f"bad: {name}": (case,) for name, case in bad_bodies().items()},
    }


async def test_no_case_sends_a_text_anywhere_else_or_logs_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with listener() as trap:
        trap_url = f"http://127.0.0.1:{trap.port}"
        for name, script in cases(trap_url).items():
            with EmbeddingsStandIn(8) as stand_in:
                for scripted in script:
                    stand_in.queue(scripted)
                embedder = http_embedder(
                    stand_in.url, embeddings_timeout_seconds=0.3, embeddings_max_attempts=3
                )
                try:
                    await embed_texts(embedder, (CANARY + " a", CANARY + " b"))
                except EmbeddingsError:
                    pass
                finally:
                    await embedder.aclose()
                assert stand_in.requests, name
            assert trap.connections == 0, name
    logs = " ".join(" ".join(str(v) for v in vars(r).values()) for r in caplog.records)
    assert CANARY not in logs
    assert logs  # the attempts were logged, with fixed fields only

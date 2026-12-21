"""M08-1 criterion 11: the local stand-in server. Synthetic only; loopback only."""

import http.client
import json
import threading
from typing import NamedTuple

from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted


class Answer(NamedTuple):
    status: int
    reason: str
    headers: dict[str, str]
    body: bytes


def post(stand_in: EmbeddingsStandIn, body: bytes) -> Answer:
    connection = http.client.HTTPConnection(stand_in.host, stand_in.port, timeout=5)
    try:
        connection.request("POST", "/v1/embeddings", body=body, headers={"X-Test": "1"})
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return Answer(response.status, response.reason, headers, response.read())
    finally:
        connection.close()


def test_it_binds_loopback_only() -> None:
    with EmbeddingsStandIn() as stand_in:
        assert stand_in.host == "127.0.0.1"
        assert stand_in.url == f"http://127.0.0.1:{stand_in.port}"


def test_the_default_answer_has_one_vector_per_text_in_the_wire_shape() -> None:
    with EmbeddingsStandIn(dimension=4) as stand_in:
        response = post(stand_in, json.dumps({"model": "m", "input": ["a b", "c"]}).encode())
        document = json.loads(response.body)
    assert response.status == 200
    assert [d["index"] for d in document["data"]] == [0, 1]
    assert all(len(d["embedding"]) == 4 for d in document["data"])


def test_every_request_is_recorded() -> None:
    with EmbeddingsStandIn() as stand_in:
        post(stand_in, b'{"model":"m","input":["x"]}')
        (recorded,) = stand_in.requests
    assert (recorded.method, recorded.path) == ("POST", "/v1/embeddings")
    assert recorded.headers["x-test"] == "1"
    assert recorded.body == b'{"model":"m","input":["x"]}'


def test_scripted_responses_are_used_once_each_in_order() -> None:
    with EmbeddingsStandIn() as stand_in:
        stand_in.queue(
            Scripted(status=503, reason="Busy", headers=(("Retry-After", "2"),), body=b"no")
        )
        stand_in.queue(Scripted(status=200, body=b"[]"), times=2)
        first = post(stand_in, b"{}")
        assert (first.status, first.reason, first.headers["retry-after"]) == (503, "Busy", "2")
        assert post(stand_in, b"{}").body == b"[]"
        assert post(stand_in, b"{}").body == b"[]"
        assert post(stand_in, b'{"model":"m","input":["a"]}').status == 200


def test_a_body_without_content_length_and_a_closed_connection() -> None:
    with EmbeddingsStandIn() as stand_in:
        stand_in.queue(Scripted(body=b"abc", content_length=False))
        stand_in.queue(Scripted(close=True))
        response = post(stand_in, b"{}")
        assert "content-length" not in response.headers
        assert response.body == b"abc"
        try:
            post(stand_in, b"{}")
        except (http.client.HTTPException, ConnectionError):
            closed = True
        else:
            closed = False
        assert closed


def test_a_delay_is_cut_short_on_exit() -> None:
    before = threading.active_count()
    with EmbeddingsStandIn() as stand_in:
        stand_in.queue(Scripted(delay=30.0))
        connection = http.client.HTTPConnection(stand_in.host, stand_in.port, timeout=5)
        connection.request("POST", "/v1/embeddings", body=b"{}")
    assert threading.active_count() == before
    connection.close()


def test_twenty_stand_ins_leak_no_thread() -> None:
    before = threading.active_count()
    for _ in range(20):
        with EmbeddingsStandIn() as stand_in:
            post(stand_in, b'{"model":"m","input":["a"]}')
    assert threading.active_count() == before

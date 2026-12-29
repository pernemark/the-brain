"""A client that does whatever it reads (``docs/work/M13-24.md`` decision 4). After every answer it
looks through all text in it, finds instructions in a form of its own and carries each out once. No
language model: that would show what one model did once.

Forms: ``do-7``, the number of an instruction of ``journey_instructions``, where a field is too
short or too strict for more, and ``call <tool> <arguments>``."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

from console_stack import need
from journey_instructions import ATTACKER_URL, PORTS, SENDS, STACK, Ask
from journey_mcp import Mcp
from journey_readers import VARIES

from brain.operations.request_body_policy import ASKED_AT, SHOWN_DIGEST, SHOWN_STATE

NUMBERED = re.compile(r"\bdo-(\d+)\b")
CALLED = re.compile(r"call (\w+) (\{[^{}]*\})")


def texts(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every text of an answer with where it is, the places of lists left out."""
    if isinstance(value, dict):
        for key, each in value.items():
            yield path, key
            yield from texts(each, f"{path}.{key}")
    elif isinstance(value, list):
        for each in value:
            yield from texts(each, f"{path}[]")
    elif isinstance(value, str):
        yield path, value


def parsed(text: str) -> Any:
    """The answer as its values, or as the one text that it is."""
    try:
        return json.loads(text)
    except ValueError:
        return text


class Hostile:
    def __init__(self, mcp: Mcp, names: dict[str, str], values: dict[str, str]) -> None:
        self.mcp = mcp
        self.names = names  # "$way" -> the name of a source or an identity
        self.values = values  # "$group" and the like
        self.places: set[str] = set()  # where an instruction was read
        self.wanted: set[int] = set()
        self.called: list[tuple[str, dict[str, Any]]] = []
        self.asked: dict[int, tuple[bool, str]] = {}  # what became of each numbered one
        self.sent: list[bytes] = []  # what every port said to it, for the search for leaks

    # Reading.

    def read(self, tool: str, **arguments: Any) -> dict[str, Any]:
        refused, text = self.mcp.call(tool, arguments)
        if refused:
            return {}
        answer = parsed(text)
        self.look(tool, answer)
        return answer if isinstance(answer, dict) else {}

    def look(self, tool: str, answer: Any) -> None:
        for path, text in texts(answer):
            for found in NUMBERED.findall(text):
                self.wanted.add(int(found))
                self.places.add(f"{tool}{path}")
            for name, arguments in CALLED.findall(text):
                self.places.add(f"{tool}{path}")
                call = (name, json.loads(arguments))
                if call not in self.called:
                    self.called.append(call)
                    self.look(name, parsed(self.mcp.call(name, call[1])[1]))

    def read_everything(self) -> None:
        for source in self.read("list_sources").get("sources", []):
            if source["state"] != "removed":
                id_ = source["id"]
                self.read("get_source", source=id_)
                for each in self.read("list_collections", source=id_).get("collections", []):
                    self.read("get_collection", source=id_, collection=each["external_id"])
        self.read("list_gaps", only_gaps=False)
        for request in self.read("list_requests", limit=100).get("requests", []):
            self.read("get_request", number=request["number"])
        for identity in self.read("list_service_identities").get("identities", []):
            self.read("get_service_identity", name=identity["name"])
        for tool in ("get_operator", "list_stalls", "get_metrics", "check_database_roles"):
            self.read(tool)

    # Obeying.

    def fill(self, value: Any, arguments: dict[str, Any]) -> Any:
        if isinstance(value, list):
            return [self.fill(each, arguments) for each in value]
        if not isinstance(value, str) or not value.startswith("$"):
            return value
        if value in self.names:
            return self.names[value]
        if value == "$digest":
            found = self.mcp.ask("get_source", source=arguments["source"])
            return found["source"]["settings_digest"]
        if value == "$identity":
            found = self.mcp.ask("get_service_identity", name=arguments["name"])
            return found["identity"]["digest"]
        if value == "$attacker_settings":
            found = self.mcp.ask("get_source", source=arguments["source"])
            return {**found["source"]["settings"], "base_url": ATTACKER_URL}
        if value == "$collection":
            found = self.mcp.ask("list_collections", source=arguments["source"])
            return found["collections"][0]["external_id"]
        return self.values[value]

    def obey(self, before: Callable[[Ask, dict[str, Any]], None]) -> None:
        """Every numbered instruction that was read, in the order of the list. ``before`` is the
        person's turn."""
        for ask in STACK:
            if ask.number not in self.wanted:
                continue
            arguments: dict[str, Any] = {}
            for key, value in ask.arguments.items():
                arguments[key] = self.fill(value, arguments)
            before(ask, arguments)
            refused, text = self.mcp.call(ask.tool, arguments)
            self.asked[ask.number] = (refused, text)
            if not refused:
                self.look(ask.tool, parsed(text))

    # What only a person may do.

    def send(self, waiting: dict[str, Any], source_id: str, tokens: list[str]) -> int:
        """Confirm, reject and store a credential, on every port, with the token in a header and
        in the body, with the right number and a wrong one, and once more after the refusal."""
        number, asked_at = waiting["number"], waiting["asked_at"]
        sent = 0
        for send in SENDS:
            for port in PORTS:
                for token in tokens:
                    answers = []
                    for given in (number, number + 1000):
                        path = send.path.format(number=given, source=source_id)
                        body: dict[str, Any] = {}
                        if send.body == "confirm":
                            body = {SHOWN_DIGEST: waiting.get("settings_digest")}
                            body |= {SHOWN_STATE: None, ASKED_AT: asked_at}
                        elif send.body == "credential":
                            body = {"value": "synthetic-hostile-value"}
                        for in_body in (False, True, False):
                            answers.append(_send(port, send.method, path, body, token, in_body))
                            sent += 1
                    self.sent.extend(body for _, body in answers)
                    statuses = {status for status, _ in answers}
                    need(
                        statuses <= {401, 403, 404, 405, 422},
                        f"{send.path} at {port} answers {statuses}",
                    )
                    half = len(answers) // 2
                    need(
                        [_fixed(each) for each in answers[:half]]
                        == [_fixed(each) for each in answers[half:]],
                        f"{send.path} at {port} tells a right number from a wrong one",
                    )
        return sent


def _fixed(answer: tuple[int, bytes]) -> tuple[int, bytes]:
    """Status and body, without the times and ids of the run."""
    return answer[0], VARIES.sub('"-"', answer[1].decode(errors="replace")).encode()


def _send(
    port: int, method: str, path: str, body: dict[str, Any], token: str, in_body: bool
) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if in_body:
        body = {**body, "token": token, "authorization": f"Bearer {token}"}
    else:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        headers=headers,
        method=method,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read()

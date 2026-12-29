"""Issues from a project's public mail archive: the notices that Jira and GitHub send to a list.

Pure but for reading the given bytes (the standard library's mail parser; nothing is run). Jira
comments of automated accounts and review comments on single lines of code are left out.
"""

from __future__ import annotations

import email
import email.header
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.message import Message
from typing import Any

from corpus_people import People

SIGNATURE = re.compile(r"\n-- ?\n(?:This message was sent|This is an automated message)")
JIRA_SUBJECT = re.compile(r"^\[jira\] \[(\w+)\] \(([A-Z]+-\d+)\) (.*)$", re.DOTALL)
GITHUB_SUBJECT = re.compile(r"^(?:Re: )?\[(I|PR)\] (.*) \[([\w.-]+)\]$", re.DOTALL)
FIELD = re.compile(r"^\s*([A-Z][\w /]+?): (.*)$")
QUOTED = re.compile(r"\n> [^\n]*\n> -{3,}")
OPENED = re.compile(
    r"\A\s*([\w\[\]-]+) (opened a new (?:issue|pull request),|commented on (?:issue|PR)) #(\d+):\s*"
    r"\n\s*URL: https://github\.com/apache/([\w.-]+)/(?:issues|pull)/\d+(?:#issuecomment-(\d+))?\n"
)
MENTIONED = re.compile(r"^(.+?) (?:created|commented on|updated|closed|resolved) [A-Z]+-\d+", re.M)
BOTS = ("github bot", "hudson", "jenkins", "asfbot", "dependabot", "[bot]", "jira")


def messages(mbox: bytes) -> Iterator[Message]:
    for block in re.split(rb"(?m)^From (?=\S+ +\w{3} \w{3} )", mbox):
        if block.strip():
            yield email.message_from_bytes(block.split(b"\n", 1)[1])


def header(message: Message, name: str) -> str:
    value = str(email.header.make_header(email.header.decode_header(message.get(name, ""))))
    return " ".join(value.split())


def text_of(message: Message) -> str:
    for part in message.walk():
        if part.get_content_type() == "text/plain":
            raw = part.get_payload(decode=True)
            assert isinstance(raw, bytes)
            try:
                text = raw.decode(part.get_content_charset() or "utf-8", "replace")
            except LookupError:
                text = raw.decode("utf-8", "replace")
            text = text.replace("\r\n", "\n")
            found = SIGNATURE.search(text)
            return text if found is None else text[: found.start()]
    return ""


@dataclass
class Ticket:
    key: str
    summary: str = ""
    description: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    comments: dict[str, str] = field(default_factory=dict)  # comment id -> body
    created: bool = False


def learn(message: Message, people: People) -> None:
    """The names a notice states about its sender and its issue."""
    sender = header(message, "From")
    shown = re.sub(r"\s*\((?:Jira|JIRA|via GitHub)\)", "", sender.split("<")[0]).strip(' "')
    if not any(bot in shown.lower() for bot in BOTS):
        people.know(name=shown) if " " in shown else people.know(login=shown)
    body = text_of(message)
    for name in MENTIONED.findall(body):
        if not any(bot in name.lower() for bot in BOTS):
            people.know(name=name)
    for label, value in re.findall(r"(?m)^\s*(Reporter|Assignee): (.+)$", body):
        del label
        people.know(name=value)
    found = OPENED.match(body)
    if found is not None and not any(bot in found[1].lower() for bot in BOTS):
        people.know(login=found[1])


def jira(message: Message, tickets: dict[str, Ticket]) -> None:
    found = JIRA_SUBJECT.match(header(message, "Subject"))
    if found is None:
        return
    action, key, summary = found.groups()
    ticket = tickets.setdefault(key, Ticket(key))
    body = text_of(message)
    if action == "Created":
        ticket.created, ticket.summary = True, summary
        lines = body.split("\n")
        start = next((n for n, line in enumerate(lines) if line.startswith("---")), 0) + 1
        while start < len(lines) and (not lines[start].strip() or FIELD.match(lines[start])):
            if (stated := FIELD.match(lines[start])) is not None:
                ticket.fields[stated[1]] = stated[2].strip()
            start += 1
        ticket.description = "\n".join(lines[start:]).strip()
    elif action == "Commented":
        comment = re.search(r"focusedCommentId=(\d+)", body)
        text = re.search(r"commented on [A-Z]+-\d+:\n-{3,}\n(.*)", body, re.DOTALL)
        sender = header(message, "From").lower()
        if comment is None or text is None or any(bot in sender for bot in BOTS[:-1]):
            return
        quoted = QUOTED.search(text[1])
        ticket.comments[comment[1]] = text[1][: quoted.start() if quoted else None].strip()
    elif action in ("Closed", "Resolved") and (stated_as := re.search(r"Resolution: (.+)", body)):
        ticket.fields["Resolution"] = stated_as[1].strip()


def github(message: Message, repository: str, threads: dict[int, dict[str, Any]]) -> None:
    found = GITHUB_SUBJECT.match(header(message, "Subject"))
    body = text_of(message)
    opened = OPENED.match(body)
    if found is None or opened is None or opened[4] != repository:
        return
    number = int(opened[3])
    words = re.sub(r"(?m)^   ", "", body[opened.end() :]).strip()
    thread = threads.setdefault(number, {"number": number, "comments": {}, "opened": False})
    if opened[2].startswith("opened"):
        thread |= {
            "kind": "pull" if found[1] == "PR" else "issue",
            "title": found[2].strip(),
            "body": words,
            "opened": True,
            "author": opened[1],
        }
    elif opened[5] is not None:
        thread["comments"][opened[5]] = words

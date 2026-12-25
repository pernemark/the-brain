"""The operator's way through the console of the running stack, in Chrome, against a synthetic
issue tracker (``docs/work/M13-13.md`` decision 5). ``scripts/dev/smoke-console-browser.sh`` starts
it with a private directory that holds ``credential``, and cleans up after it, however it ends.

    python console_drive.py WORK_DIRECTORY SOURCE_NAME WORD

Everything is synthetic. No secret is printed: a failure's text is looked through for both first.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import signal
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn, cast

from console_leaks import control, find
from console_page_record import RecordingPage
from console_stack import (
    ALIAS,
    BOTH,
    HERE,
    ORIGIN,
    ROOT,
    STARTED,
    TRACKER,
    Failed,
    Stack,
    need,
    until,
)
from tests.console.chrome import Browser, chrome_path
from tests.console.fake import FakeConsole
from tests.console.operator import Operator
from tests.console.stub import Stub

GROUP = "synthetic-readers"
BASE_URL = f"{ORIGIN}/jira"
SETTINGS = {"base_url": BASE_URL, "token_ref": "console:token", "projects": [{"key": "SMOKE"}]}
CONSOLE = "http://127.0.0.1:8081"
# The page asks once after the sign-in for the number of requests. Until M13-29 brings the route,
# its 404 is the one answer that is no success; M13-29 puts the empty list back.
REQUESTS = f"404 {CONSOLE}/api/requests?state=waiting&limit=1"
ITEMS = ["20001", "comment:30001"]
VOLUME = "/data/source-credentials"
HOLD = ".hold"
ROWS = "[...document.querySelectorAll('tbody tr')].map(r => [...r.cells].map(c => c.textContent))"


def passed(text: str) -> None:
    print(f"ok: {text}", flush=True)


class Probe:
    """The one process in ``brain`` that answers every question of decision 6."""

    def __init__(self, stack: Stack, source_id: str) -> None:
        script = (HERE / "console_probe.py").read_text()
        command = ["docker", "exec", "-i", stack.container("brain"), "python", "-c", script]
        self.process = subprocess.Popen(
            [*command, source_id, stack.word, BASE_URL, GROUP],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def ask(self) -> dict[str, Any]:
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self.process.stdin.write("\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        need(line, "the question in brain failed")
        found: dict[str, Any] = json.loads(line)
        return found

    def close(self) -> None:
        assert self.process.stdin is not None
        self.process.stdin.close()
        need(self.process.wait(30) == 0, "the process in brain failed")


class Drive:
    def __init__(self, stack: Stack, browser: Browser, name: str) -> None:
        self.stack = stack
        self.name = name
        self.browser = browser
        self.secrets = {
            "the credential": (stack.work / "credential").read_text(),
            "the operator token": (ROOT / "secrets/operator_token").read_text().strip(),
        }
        self.page = RecordingPage(browser, CONSOLE)
        # The page is the stack's own: only `sign_in` would read the stub, without a token.
        self.operator = Operator(self.page, cast(Stub, None), FakeConsole())
        self.source_id = ""

    def go(self) -> None:
        self.save()
        self.refused()
        self.stack.allow(self.source_id)
        self.stack.tracker_stayed()
        self.stack.committed_process()
        passed("stage two adds the entry to worker and console, and only these two are made again")
        self.test_and_switch_on()
        self.runs()
        probe = Probe(self.stack, self.source_id)
        self.visible(probe)
        self.nowhere("while the source is on", files=1)
        self.remove(probe)
        probe.close()
        self.nowhere("after the removal", files=0)
        self.the_end()

    # Step 1.

    def save(self) -> None:
        page = self.page
        page.open()
        page.js("void (window.smokeTab = 'the same tab')")
        self.operator.sign_in(self.secrets["the operator token"])
        self.operator.add()
        page.fill("Name", self.name)
        # A click on the label focuses the list, and in newer versions opens it. A typed letter
        # finds the entry; an open list takes it over with Enter.
        page.click("Type", "label")
        key = {"key": "j", "code": "KeyJ", "windowsVirtualKeyCode": ord("J")}
        page.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "j", **key})
        page.call("Input.dispatchKeyEvent", {"type": "keyUp", **key})
        if page.js("document.querySelector('select').value") != "jira":
            page.key("Enter")
        page.wait("document.querySelector('select').value === 'jira'")
        due = datetime.now(UTC) + timedelta(hours=12)
        page.fill("Sync schedule", f"{due.minute} {due.hour} * * *")
        page.fill("Settings", json.dumps(SETTINGS))
        page.fill("Access token", self.secrets["the credential"])
        self.press("Save and approve credential")
        page.wait_text(f"{self.name} is saved and its credential is approved.", limit=60)
        self.operator.idle()
        address = str(page.js("location.hash"))
        found = re.fullmatch(r"#/sources/([0-9a-f-]{36})/edit", address)
        need(found, "the form has not the address of the saved source")
        assert found is not None
        self.source_id = found[1]
        need(self.row() == ["f", "f"], "the saved source is not off")
        passed("signed in, and the source is saved with its credential, approved, and off")

    def press(self, label: str) -> None:
        self.operator.idle()
        self.page.wait(
            "document.querySelector('#main .actions .primary').textContent === $0", label
        )
        self.operator.press_main()

    def row(self) -> list[str]:
        """Is the source on, is it removed."""
        query = f"SELECT enabled, removed_at IS NOT NULL FROM sources WHERE id = '{self.source_id}'"
        (row,) = self.stack.sql(query)
        return row

    # Step 2.

    def refused(self) -> None:
        stack = self.stack
        need(stack.requests() == [], "the tracker was asked before anybody was told to")
        for service in BOTH:
            status = stack.python(service, "console_fetch.py", "plain", f"{ORIGIN}/ready")
            need(status == "200", f"{service} does not reach the tracker: {status}")
        asked = stack.requests()
        clients = [each["client"] for each in asked]
        need(clients == [stack.address(each) for each in BOTH], "the tracker did not see both ask")
        need({each["path"] for each in asked} == {"/ready"}, "the tracker saw another request")
        passed(
            "control: console and worker reach the tracker with a plain client, and it sees both"
        )

        need(self.fetches() == [], "the console has already fetched for the source")
        self.press("Test connection")
        report = self.report()
        need(report.startswith("Test failed."), f"without the entry the page says: {report}")
        fetches = until("the console's record of the refused fetch", 20, self.fetches)
        need(
            {(each["msg"], each["reason"]) for each in fetches}
            == {("fetch refused", "credential")},
            f"the console did not refuse the credential: {self.told(fetches)}",
        )
        need(stack.requests() == asked, "a request of the page's test arrived without the entry")
        passed(
            "without the entry the page's test fails: fetch refused, credential; nothing arrived"
        )

        for service in ("console", "worker"):
            given = ("platform", f"{ORIGIN}/ready", self.source_id)
            answer = stack.python(service, "console_fetch.py", *given)
            need(answer == "refused: address", f"the address in {service}: {answer}")
        need(stack.requests() == asked, "a request to the address arrived without the entry")
        stack.tracker_stayed()
        passed(
            "without the entry the address alone is refused in console and worker; nothing arrived"
        )

    def report(self) -> str:
        found = "(e => /^Test (passed|failed)/.test(e.textContent) && e.textContent)"
        text = str(self.page.wait(f"{found}(document.querySelector('.report'))", limit=150))
        self.operator.idle()
        return text

    def fetches(self) -> list[dict[str, Any]]:
        records = self.stack.records("console", self.source_id)
        return [each for each in records if str(each["msg"]).startswith("fetch ")]

    @staticmethod
    def told(records: list[dict[str, Any]]) -> str:
        return ", ".join(f"{each['msg']} ({each.get('reason')})" for each in records)

    # Step 4.

    def test_and_switch_on(self) -> None:
        self.press("Test connection")
        report = self.report()
        need(report.startswith("Test passed"), f"with the entry the page says: {report}")
        arrived = self.arrived()
        console = self.stack.address("console")
        need({each["client"] for each in arrived} == {console}, "the test is not the console's")
        passed(f"with the entry the test passes in the same tab: {report}")
        self.press("Switch on")
        self.page.wait_text(f"{self.name} is on.", limit=60)
        need(self.row() == ["t", "f"], "the source is not on")
        passed("the source is on")

    def arrived(self) -> list[dict[str, Any]]:
        """The requests beside the control's; each that got a 200 had the entered credential."""
        found = [each for each in self.stack.requests() if each["path"] != "/ready"]
        good = [each for each in found if each["status"] == 200]
        need(good, "no request got an answer")
        need({each["credential"] for each in good} == {"right"}, "a 200 without the credential")
        need(
            {each["credential"] for each in found} == {"right"}, "a request without the credential"
        )
        return found

    # Step 5.

    def runs(self) -> None:
        self.operator.go(f"#/sources/{self.source_id}")
        first = self.finished_runs(1, limit=120)
        line = self.page.text(".sync-line")
        need(line.startswith("Synced "), f"the page says of the last sync: {line}")
        passed("the page shows the scheduler's sync as the last one, succeeded")
        self.page.click("Sync now", "button")
        self.page.wait_text(f"A sync of {self.name} is queued.", limit=60)
        second = self.finished_runs(2, limit=120)
        need(second[1:] == first, "the first run is no more in the list")

        query = (
            "SELECT r.job_key, r.status, j.id, j.state FROM sync_runs r JOIN jobs j "
            f"ON j.idempotency_key = r.job_key WHERE r.source_id = '{self.source_id}' "
            "ORDER BY r.started_at"
        )

        def ended() -> list[list[str]]:
            rows = self.stack.sql(query)
            return rows if all(row[3] == "succeeded" for row in rows) else []

        rows = until("the jobs of the two runs", 30, ended)
        need(len(rows) == 2, f"{len(rows)} runs in the database")
        due = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00Z"
        keys = [rf"sync:{self.source_id}:{due}", rf"sync:{self.source_id}:console:[0-9a-f-]{{36}}"]
        for row, key, what in zip(rows, keys, ("scheduler", "page"), strict=True):
            need(re.fullmatch(key, row[0]), f"a run is not the {what}'s")
            need(row[1] == "succeeded", f"the {what}'s run is {row[1]}")

        def logged() -> bool:
            records = self.stack.records("worker")
            done = {each.get("job_id") for each in records if each["msg"] == "job succeeded"}
            return {row[2] for row in rows} <= done

        until("the worker's records of the two runs", 20, logged)
        worker = self.stack.address("worker")
        need(worker in {each["client"] for each in self.arrived()}, "the worker asked nothing")
        passed("the first run is the scheduler's, the second the page's, both the worker's own")

    def finished_runs(self, wanted: int, limit: float) -> list[list[str]]:
        """Fire the page's refresh timer until the list has ``wanted`` runs, all succeeded."""

        def shown() -> list[list[str]]:
            self.page.tick()
            self.page.quiet()
            rows: list[list[str]] = self.page.js(ROWS)
            failed = [row for row in rows if row[2] == "failed"]
            need(not failed, f"the page shows a failed run: {failed}")
            done = [row for row in rows if row[2] == "succeeded"]
            return done if len(done) == len(rows) == wanted else []

        return until(f"{wanted} succeeded runs on the page", limit, shown)

    # Step 6.

    def visible(self, probe: Probe) -> None:
        def indexed() -> dict[str, Any]:
            found = probe.ask()
            for subject in ("other", "signed_in"):  # at no moment, not only once it is indexed
                need(not found["found"][subject], f"the subject {subject} finds the issue")
            whole = found["found"]["granted"] and found["live_assets"] == ITEMS
            return found if whole else {}

        self.shows_only_the_group(until("the issue is found in brain", 180, indexed))
        passed("brain finds the issue for the tracker's group, for no other and no signed-in user")

    def shows_only_the_group(self, answer: dict[str, Any]) -> None:
        need(answer["found"]["granted"] == [answer["issue"]], "the group finds something else")
        need(answer["visible"]["granted"] == ITEMS, "the group does not see both items")
        need(answer["reason"]["granted"] == "visible", "the issue is not visible to the group")
        for subject in ("other", "signed_in"):
            nothing = not answer["found"][subject] and not answer["visible"][subject]
            need(nothing, f"the subject {subject} finds the issue or sees an item")
            need(answer["reason"][subject] == "no_grant", f"{subject}: {answer['reason'][subject]}")

    def remove(self, probe: Probe) -> None:
        page = self.page
        # Asked again at the last moment, or the cache would be cold: a decision lives a minute.
        before = probe.ask()
        self.shows_only_the_group(before)
        x, y = page.point(HOLD)
        page.mouse("mouseMoved", x, y)
        page.mouse("mousePressed", x, y)
        page.wait_text(f"{self.name} is removed. Its content is hidden now.", limit=60)
        after = probe.ask()
        page.mouse("mouseReleased", x, y)
        self.operator.settled()
        need(self.row() == ["f", "t"], "the source is not removed")
        for subject in ("granted", "other", "signed_in"):
            nothing = not after["found"][subject] and not after["visible"][subject]
            need(nothing, f"after the removal the subject {subject} finds or sees something")
        reason = after["reason"]["granted"]
        need(reason == "out_of_scope", f"after the removal the reason for the group is {reason}")
        need(after["index"], "the index alias is gone, so the empty answer says nothing")
        need(after["issue"] == before["issue"], "the row of the issue is gone")
        need(after["live_assets"] == ITEMS, "the rows of the items are gone or deleted")
        need(after["warm"], "the visible decision was no longer cached at the first question")
        passed("removed by a hold; at the first question nobody finds it: out_of_scope, cache warm")

    # Step 7.

    def nowhere(self, when: str, files: int) -> None:
        stack, id_ = self.stack, self.source_id.encode()
        places: dict[str, bytes] = {}
        answers = self.page.answers()
        need(id_ in answers, "the page's answers do not hold the source's id")
        places["an answer the page got"] = answers
        places["an address the page asked"] = self.page.addresses()

        containers = stack.inspect_all()
        logs = [(f"{each.name} before", each.name, each.log) for each in stack.saved]
        for each in containers:
            service = each["Config"]["Labels"]["com.docker.compose.service"]
            logs.append((service, service, stack.log(each["Id"])))
        for what, service, log in logs:
            if service in STARTED:
                need(STARTED[service].encode() in log, f"no start record in the log of {what}")
                handled = what != "worker before"
                need(id_ in log or not handled, f"the log of {what} has not the source's id")
            places[f"the log of {what}"] = log

        for each in containers:
            places[f"docker inspect of {each['Name']}"] = json.dumps(each).encode()
        for saved in stack.saved:
            places[f"docker inspect of {saved.name} before"] = json.dumps(saved.inspect).encode()
        need(TRACKER in {name for _, name, _ in logs}, "the tracker is not among the containers")

        dump = stack.dump()
        need(id_ in dump, "the dump does not hold the source's id")
        need(b"PostgreSQL database dump complete" in dump, "the dump is not whole")
        places["the database"] = dump

        found = [
            f"{secret} is in {place} ({', '.join(forms)})"
            for secret, value in self.secrets.items()
            for place, data in places.items()
            if (forms := find(data, value))
        ]
        need(not found, "; ".join(found))
        self.volume(files)
        logged = len([place for place in places if place.startswith("the log of")])
        passed(
            f"{when}, neither secret is in {len(self.page.bodies)} answers, {logged} logs, "
            f"{len(containers) + len(stack.saved)} inspects or a dump of {len(dump) // 1024} KiB; "
            f"credential files of the source: {files}"
        )

    def volume(self, files: int) -> None:
        listed = self.stack.compose("exec", "-T", "console", "ls", "-A", VOLUME).decode().split()
        mine = [name for name in listed if self.source_id.replace("-", "") in name.replace("-", "")]
        wanted = [f"ui.{self.source_id.replace('-', '')}.token"][:files]
        need(mine == wanted, f"{len(mine)} credential files of the source in the volume")

    def the_end(self) -> None:
        self.arrived()
        self.stack.tracker_stayed()
        page = self.page
        need(page.js("window.smokeTab") == "the same tab", "the page was loaded anew")
        need(page.documents == 1, f"{page.documents} documents were loaded")
        need(page.refusals() == [REQUESTS], f"answers that are no success: {page.refusals()}")
        page.finish()
        passed("one tab, no reload, no page error, no policy violation, no request elsewhere")


def with_parent() -> None:
    """End with the script that started this one, also when that one is killed."""
    kill_me = 1  # PR_SET_PDEATHSIG
    ctypes.CDLL(None).prctl(kill_me, signal.SIGKILL)


def stopped(number: int, frame: object) -> NoReturn:
    raise SystemExit(128 + number)


def main() -> int:
    with_parent()
    signal.signal(signal.SIGTERM, stopped)
    work, name, word = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    values = [(work / "credential").read_text()]
    values.append((ROOT / "secrets/operator_token").read_text().strip())
    browser = None
    try:
        passed(f"control: the finder finds each of {control(values)} planted forms")
        stack = Stack(work, word, GROUP)
        stack.committed_process()
        stack.start_tracker()
        passed(f"stage one adds {TRACKER} ({ALIAS}) and nothing else; it is healthy")
        browser = Browser(chrome_path())
        passed(f"{browser.version} is the browser")
        Drive(stack, browser, name).go()
        return 0
    except SystemExit:
        raise
    except BaseException as error:  # pytest's skip without Chrome is a failure here
        text = str(error) if isinstance(error, Failed) else traceback.format_exc()
        if any(find(text.encode(), value) for value in values):
            text = f"{type(error).__name__} (not shown: a secret is in the text)"
        print(f"FAIL: {text}", file=sys.stderr, flush=True)
        return 1
    finally:
        if browser is not None:
            browser.close()


if __name__ == "__main__":
    started = time.monotonic()
    status = main()
    if status == 0:
        passed(f"the browser part took {time.monotonic() - started:.0f} s")
    sys.stdout.flush()
    os._exit(status)

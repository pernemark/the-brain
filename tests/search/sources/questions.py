"""The questions of the suite (``docs/work/M08-8.md`` decision 4): each with the items that
answer it for the first asker and the anchor where the answer stands. Synthetic data only.

A question uses words of the answer in another order or form, never a sentence of it. ``code``
questions name a part of an identifier, which only the code search finds. ``lines=N`` is the line
where the answer stands: the hit's lines must hold it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Question:
    key: str
    text: str
    essential: tuple[tuple[str, str], ...]  # (item of ``corpus``, anchor)


def _q(key: str, text: str, *essential: tuple[str, str]) -> Question:
    return Question(key, text, essential)


QUESTIONS: tuple[Question, ...] = (
    # The page of the second web source is an ordinary public one for a user (amendment
    # 2026-12-24): it answers this question as well as the first does.
    _q(
        "frost",
        "frost guard: below how many degrees do the roof vents close",
        ("frost", "lines=1"),
        ("override", "lines=1"),
    ),
    _q("firmware", "recovery mode after an interrupted firmware write", ("firmware", "lines=1")),
    _q("water", "vanningen: hvor lenge når jorden er tørr", ("water", "lines=1")),
    _q(
        "calibration",
        "which button gives zero when calibrating the CO2 probe in spring",
        ("calibration", "lines=1"),
    ),
    _q(
        "escalation",
        "unacknowledged alarm of high temperature: who is it escalated to after the duty grower",
        ("escalation", "lines=1"),
    ),
    _q("moss", "probe housing drain hole blocked by moss", ("moss", "lines=8")),
    _q("drift", "humidity value at one hundred percent after heavy rain", ("drift", "lines=8")),
    _q(
        "chatter",
        "relay chatter at the setpoint: how much hysteresis stops the roof vents",
        ("relay", "lines=8"),
        ("vents", "lines=4"),
    ),
    _q("float", "tank empty but watering pump stays on, float switch", ("float", "lines=7")),
    _q("code-vents", "open_vents", ("vents", "lines=4")),
    _q("code-pause", "PAUSE_SEC", ("pump", "lines=4")),
    _q("night", "night mode: heating setpoint lowered by how many degrees", ("night", "slide=2")),
    _q(
        "spares",
        "circulation fan spare: lead time",
        ("spares", "sheet=Spares!A1:C2"),
    ),
    _q("warranty", "probes warranty: how many months from delivery", ("warranty", "page=2")),
    _q("seedshed", "field mice: when is the seed shed door locked", ("seedshed", "page=1")),
    _q(
        "mounting",
        "controller box metre above floor, sprinklers",
        ("mounting", "section=1.1"),
    ),
    _q("filter", "how often to wash the intake dust filter", ("filter", "lines=3")),
    _q(
        "probe",
        "humidity probe wiring terminals, and the value stuck after rain",
        ("wiring", "lines=1"),
        ("drift", "lines=8"),
    ),
    _q(
        "night-frost",
        "night setpoint lower, and frost guard starting the heating loop",
        ("night", "slide=2"),
        ("frost", "lines=1"),
    ),
    _q(
        "co2-warranty",
        "calibrate the CO2 probe in spring; warranty months for probes",
        ("calibration", "lines=1"),
        ("warranty", "page=2"),
    ),
)

# What the first asker may not see and the question it answers as well (decision 8). The page of
# the second web source is asked by the service identities (amendment 2026-12-24).
NOT_ALLOWED: dict[str, str] = {
    "roster": "escalation",
    "customer": "chatter",
    "service": "code-vents",
    "keyaccounts": "warranty",
}
WEB_QUESTION = "frost"

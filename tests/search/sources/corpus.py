"""The corpus of the suite of every source type (``docs/work/M08-8.md`` decision 3).

**Everything here is synthetic.** It is about one made-up product, the Quillmoor greenhouse
controller; no company, person or document is real. This module is data: the feeds of
``feeds.py`` serve it from each source system's fake, and nothing in it is written to an index.

``source`` is a source of the world, ``TYPES`` its connector type. ``near`` marks a near miss: it
shares words with a question and does not answer it. ``hidden`` marks an item that answers a
question and that the first asker may not see.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# The sources of the world (six of five connector types: the web page one reader may not see is in
# a second web source, amendment 2026-12-24).
TYPES = {
    "site": "web",
    "intranet": "web",
    "wiki": "confluence",
    "tracker": "jira",
    "forge": "github",
    "share": "files",
}
WEB_HIDDEN_SOURCE = "intranet"


@dataclass(frozen=True)
class Item:
    key: str
    source: str
    name: str  # the path, page title, summary or file name
    parts: tuple[str, ...]  # every text the item is made of
    near: bool = False
    hidden: bool = False
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return " ".join((self.name, *self.parts))


def _items(
    source: str,
    *items: tuple[str, str, tuple[str, ...]],
    near: bool = False,
    hidden: bool = False,
) -> list[Item]:
    return [Item(key, source, name, parts, near, hidden) for key, name, parts in items]


FROST = (
    "When the air sensor reads below two degrees the Quillmoor controller closes the roof vents "
    "and starts the heating loop. Frost guard stays active until the air is back at four degrees."
)
FIRMWARE = (
    "A new firmware image is installed from the service menu. Keep the mains supply connected "
    "while it writes: an interrupted write leaves the controller in recovery mode."
)
WIRING = (
    "Connect the brown lead to terminal H1, the blue lead to ground and the black signal lead "
    "to terminal H2. Keep the humidity probe cable away from the pump motor."
)
WATER_NB = (
    "Når jorden er tørr starter kontrolleren vanningen i tjue minutter og venter deretter en "
    "time før den måler fuktigheten igjen."
)

WEB = [
    *_items(
        "site",
        ("frost", "Frost guard", (FROST,)),
        ("firmware", "Firmware updates", (FIRMWARE,)),
        ("wiring", "Humidity probe wiring", (WIRING,)),
        ("water", "Tørkevern", (WATER_NB,)),
    ),
    *_items(
        "site",
        (
            "brochure",
            "Winter in the glasshouse",
            (
                "Frost can harm seedlings. Our growers love the glasshouse in winter, and the "
                "Quillmoor brochure shows warm vents, a tidy roof and happy plants.",
            ),
        ),
        (
            "releases",
            "Release history",
            (
                "Release notes list the firmware versions shipped each quarter. Older images are "
                "archived with their checksums.",
            ),
        ),
        near=True,
    ),
    *_items(
        "intranet",
        (
            "override",
            "Frost guard for installers",
            (
                "Installers can lower the frost guard threshold below two degrees with the hidden "
                "service code, so that the roof vents close later.",
            ),
        ),
        hidden=True,
    ),
]

WIKI = [
    *_items(
        "wiki",
        (
            "calibration",
            "CO2 probe calibration",
            (
                "Calibrate the CO2 probe every spring. Leave it in outdoor air for ten minutes, "
                "then press the zero button until the lamp blinks twice.",
            ),
        ),
        (
            "escalation",
            "Alarm escalation",
            (
                "A high temperature alarm pages the duty grower first. If nobody acknowledges "
                "within fifteen minutes it is escalated to the site manager.",
            ),
        ),
        (
            "winter",
            "Vintersjekk",
            (
                "Innan vintern kontrollerar vi att takluckorna stänger tätt och att "
                "värmeslingan inte läcker.",
            ),
        ),
    ),
    *_items(
        "wiki",
        (
            "enrichment",
            "CO2 enrichment",
            (
                "Extra carbon dioxide speeds growth. The gas supplier refills the CO2 tanks; "
                "outdoor air holds little of it.",
            ),
        ),
        (
            "lamps",
            "Lamp colours",
            (
                "The alarm lamp shows red for temperature and amber for humidity on the front "
                "panel of the controller.",
            ),
        ),
        near=True,
    ),
    *_items(
        "wiki",
        (
            "roster",
            "Night escalation roster",
            (
                "A high temperature alarm at night pages the duty grower, and after fifteen "
                "minutes without acknowledgement the on call engineer of the restricted roster.",
            ),
        ),
        hidden=True,
    ),
]

# Issues: the description, and for a comment the body (decision 3: an issue and a comment).
TRACKER = [
    *_items(
        "tracker",
        (
            "drift",
            "Humidity reading drifts after rain",
            (
                "After heavy rain the humidity value climbs to one hundred percent and stays "
                "there for hours.",
            ),
        ),
        (
            "relay",
            "Vent relay chatter",
            (
                "The roof vent relay switches on and off every few seconds when the temperature "
                "hovers at the setpoint. A hysteresis of one degree stops the chatter.",
            ),
        ),
    ),
    Item(
        "moss",
        "tracker",
        "comment on drift",
        ("Moss had blocked the drain hole of the probe housing; clearing it freed the value.",),
        extra={"on": "drift"},
    ),
    *_items(
        "tracker",
        (
            "supplier",
            "Relay supplier change",
            (
                "The vent relay supplier changes next month and the new part numbers go into the "
                "store.",
            ),
        ),
        (
            "gauge",
            "Rain gauge bracket",
            ("The rain gauge bracket came loose after the wind. Tighten its mounting screws.",),
        ),
        near=True,
    ),
    *_items(
        "tracker",
        (
            "customer",
            "Relay chatter at a customer site",
            (
                "A customer reports relay chatter at the setpoint; we widened the hysteresis of "
                "the roof vents for that site only.",
            ),
        ),
        hidden=True,
    ),
]

VENT_PY = '''"""Roof vent control of the Quillmoor controller."""


def should_open_vents(temperature: float, setpoint: float, hysteresis: float = 1.0) -> bool:
    """Open above setpoint plus hysteresis, so the relay does not chatter."""
    return temperature > setpoint + hysteresis
'''
PUMP_PY = '''"""Watering pump timing."""

PULSE_SECONDS = 40
PAUSE_SECONDS = 600


def pump_cycle(soil_is_dry: bool) -> tuple[int, int]:
    """One watering pulse and the pause before the soil is measured again."""
    return (PULSE_SECONDS, PAUSE_SECONDS) if soil_is_dry else (0, PAUSE_SECONDS)
'''
BLINK_PY = '''"""The status lamp."""


def blink_pattern(alarm: bool) -> str:
    """Two short flashes for an alarm, one long flash otherwise."""
    return "..-" if alarm else "-"
'''
SERVICE_PY = '''"""Service override, internal."""


def should_open_vents_override(temperature: float, setpoint: float) -> bool:
    """Open the vents early for service, ignoring the hysteresis of the relay."""
    return temperature > setpoint - 1.0
'''

# The repositories: the firmware one, which both askers of the user type see by different accounts,
# and the secret one.
FIRMWARE_REPO, SECRET_REPO = "quillmoor-firmware", "quillmoor-secret"
FORGE = [
    *_items(
        "forge",
        ("vents", "src/vent_control.py", (VENT_PY,)),
        ("pump", "src/pump_timer.py", (PUMP_PY,)),
    ),
    Item(
        "float",
        "forge",
        "Pump keeps running with an empty tank",
        (
            "The watering pump stays on although the tank is empty and the motor gets hot.",
            "Found it: the float switch input was read inverted. Fixed in the next image.",
        ),
    ),
    *_items("forge", ("blink", "src/status_lamp.py", (BLINK_PY,)), near=True),
    Item(
        "label",
        "forge",
        "Tank label artwork",
        ("The artwork for the label on the water tank needs a new float symbol.",),
        near=True,
    ),
    Item(
        "service",
        "forge",
        "src/service_override.py",
        (SERVICE_PY,),
        hidden=True,
        extra={"repo": SECRET_REPO},
    ),
]

NIGHT = (
    "Night mode lowers the heating setpoint by three degrees between ten in the evening and six "
    "in the morning."
)
WARRANTY = (
    "Warranty covers the controller for thirty six months",
    "Probes are covered for twelve months from delivery",
)
MOUNTING = "The controller box hangs at least one metre above the floor, away from sprinklers."
# The one item that is a picture of its text (M07-6): the file of the share is a scanned PDF.
SEED_SHED = "The seed shed door is locked at dusk, or field mice get in overnight."
FILTER = "Wash the intake dust filter every two weeks with lukewarm water and let it dry."

SHARE = [
    *_items(
        "share",
        ("filter", "maintenance.md", (FILTER,)),
        ("mounting", "installation.docx", ("Installation", "Mounting", MOUNTING)),
        ("night", "training.pptx", ("Daytime", "The day setpoint is set by the grower.", NIGHT)),
        (
            "spares",
            "spares.xlsx",
            ("part", "name", "lead time", "QM-FAN-20", "circulation fan", "nine weeks"),
        ),
        ("warranty", "warranty.pdf", WARRANTY),
        ("seedshed", "seed-shed-scan.pdf", (SEED_SHED,)),
    ),
    *_items(
        "share",
        (
            "dustpolicy",
            "workshop-dust.md",
            ("Dust in the workshop: wear a mask when sanding and sweep the floor each week.",),
        ),
        (
            "flyer",
            "offer-flyer.md",
            (
                "Ask about an extended warranty offer for your glasshouse. Months of happy "
                "growing with our fan and filter bundle.",
            ),
        ),
        near=True,
    ),
    *_items(
        "share",
        (
            "keyaccounts",
            "key-accounts.md",
            ("Internal: for key customers the warranty of probes is extended to eighteen months.",),
        ),
        hidden=True,
    ),
]

ITEMS: dict[str, Item] = {item.key: item for item in (*WEB, *WIKI, *TRACKER, *FORGE, *SHARE)}
assert len(ITEMS) == len(WEB) + len(WIKI) + len(TRACKER) + len(FORGE) + len(SHARE)


def of(source: str) -> list[Item]:
    return [item for item in ITEMS.values() if item.source == source]


def source_type(key: str) -> str:
    return TYPES[ITEMS[key].source]

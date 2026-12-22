"""The synthetic corpus of the end-to-end ``related`` suite (M09-12 decision 6). Hosts are under
``example.org``; nothing here is from a real system."""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.github import thread_policy

GIT = "https://git.example.org"
DOCS = "https://docs.example.org/guide"
ORDERS_REPO, PLATFORM_REPO = "Octo/orders", "Octo/platform"

README = f"{ORDERS_REPO}/README.md"
POM = f"{ORDERS_REPO}/pom.xml"
OTHER_POM = f"{ORDERS_REPO}/other/pom.xml"
MIGRATION = f"{ORDERS_REPO}/db/V1__orders.sql"
API = f"{ORDERS_REPO}/api.yaml"
COMMON = f"{ORDERS_REPO}/common.yaml"
LIB_POM = f"{PLATFORM_REPO}/lib/pom.xml"
ISSUE_12 = thread_policy.path(PLATFORM_REPO, thread_policy.ThreadId("issue", 1, 12))
LIMITS = "guide/limits.html"
GUIDE = "guide/index"
GLOSSARY = "guide/glossary.html"
TICKET = "ABC/ABC-7"

LIMITS_URL, GUIDE_URL, GLOSSARY_URL = f"{DOCS}/limits.html", f"{DOCS}/", f"{DOCS}/glossary.html"
BRANCH_URL = f"{GIT}/{PLATFORM_REPO}/blob/main/lib/pom.xml"
COMPONENT = f"openapi:{COMMON}#/components/schemas/Order"

PLAIN = "text/plain"
MARKDOWN = "text/markdown"
HTML = "text/html"
XML = "application/xml"
YAML = "application/yaml"
SQL = "application/sql"

LIMIT_TEXT = (
    "Order limits protect the warehouse from oversized baskets. Every customer account may place "
    "at most twenty open orders, each order holds at most fifty lines, and the combined value of "
    "one order stays below the agreed ceiling. Requests above the ceiling are rejected with a "
    "clear reason, logged for the support team, and reviewed weekly so the limits follow real "
    "seasonal demand rather than guesses made long ago."
)
ALMOST_LIMIT_TEXT = LIMIT_TEXT.replace("weekly", "monthly")


@dataclass(frozen=True)
class Item:
    """One item of a source: its external id is its path."""

    path: str
    media_type: str
    url: str
    content: str
    collection: str | None = None


def pom(version: str) -> str:
    return (
        '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
        "  <groupId>org.example</groupId>\n"
        "  <artifactId>lib</artifactId>\n"
        f"  <version>{version}</version>\n"
        "</project>\n"
    )


def _dependency(version: str, extra: str = "") -> str:
    return (
        "    <dependency>\n"
        "      <groupId>org.example</groupId>\n"
        "      <artifactId>lib</artifactId>\n"
        f"      <version>{version}</version>{extra}\n"
        "    </dependency>\n"
    )


def orders_pom(*dependencies: str) -> str:
    return (
        '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
        "  <dependencies>\n" + "".join(dependencies) + "  </dependencies>\n</project>\n"
    )


ORDERS_POM = orders_pom(_dependency("1.2"), _dependency("1.3", "\n      <type>test-jar</type>"))
ORDERS_POM_ONE_VERSION = orders_pom(_dependency("1.3", "\n      <type>test-jar</type>"))


def github(path: str, media_type: str, content: str) -> Item:
    repository = "/".join(path.split("/")[:2])
    rest = path.removeprefix(f"{repository}/")
    return Item(path, media_type, f"{GIT}/{repository}/blob/0a1b2c/{rest}", content, repository)


def web(path: str, url: str, content: str) -> Item:
    return Item(path, HTML, url, f"<html><body>\n{content}\n</body></html>\n")


README_ITEM = github(
    README,
    MARKDOWN,
    "# Orders\n\nPlanned in ABC-7.\n\n"
    "The [schema](db/V1__orders.sql) and the [interface](api.yaml).\n\n"
    "Older [notes](/docs/a.md).\n\n"
    f"The [library]({BRANCH_URL}) on its main branch.\n",
)

CORPUS: dict[str, tuple[Item, ...]] = {
    "orders": (
        README_ITEM,
        github(POM, XML, ORDERS_POM),
        github(
            MIGRATION,
            SQL,
            "CREATE TABLE orders (id int PRIMARY KEY, total int);\n"
            "CREATE TABLE line (order_id int REFERENCES orders (id));\n"
            "ALTER TABLE orders ADD COLUMN total numeric;\n",
        ),
        github(
            API,
            YAML,
            "openapi: 3.0.0\n"
            "info:\n  title: Orders\n  version: '1'\n"
            "paths:\n  /orders:\n    get:\n      operationId: listOrders\n"
            "      responses:\n        '200':\n          description: ok\n"
            "          content:\n            application/json:\n              schema:\n"
            "                $ref: './common.yaml#/components/schemas/Order'\n",
        ),
        github(
            COMMON,
            YAML,
            "openapi: 3.0.0\n"
            "info:\n  title: Common\n  version: '1'\n"
            "components:\n  schemas:\n    Order:\n      type: object\n",
        ),
    ),
    "platform": (
        github(LIB_POM, XML, pom("1.3")),
        Item(
            ISSUE_12,
            PLAIN,
            f"{GIT}/{ISSUE_12}",
            "Please publish the next library build.\n",
            PLATFORM_REPO,
        ),
    ),
    "docs": (
        web(
            LIMITS,
            LIMITS_URL,
            f"<h1>Order limits</h1>\n<p>{LIMIT_TEXT}</p>\n"
            '<p>See <a href="/guide/">the guide</a> and '
            '<a href="glossary.html">the words</a>.</p>\n'
            "<p>Followed up in Octo/platform#12.</p>",
        ),
        web(GUIDE, GUIDE_URL, "<h1>Guide</h1>\n<p>Start here.</p>"),
    ),
    "tracker": (
        Item(
            TICKET,
            PLAIN,
            "https://tracker.example.org/browse/ABC-7",
            f"{ALMOST_LIMIT_TEXT}\n\n{LIMITS_URL}\n{GUIDE_URL}\n{GLOSSARY_URL}\n",
            "ABC",
        ),
    ),
}
GLOSSARY_ITEM = web(GLOSSARY, GLOSSARY_URL, "<h1>Words</h1>\n<p>Basket: an order not sent.</p>")
OTHER_POM_ITEM = github(OTHER_POM, XML, pom("2.0"))

"""What the public corpus holds (M11-2): the lists, names, keys and numbers that cut it.

A change of a list is a new recording. No rule picks single items by hand.
"""

from __future__ import annotations

from typing import NamedTuple

LISTS = "https://lists.apache.org/api/mbox.lua"
CWIKI = "https://cwiki.apache.org/confluence/rest/api"
ACT = "https://publications.europa.eu/resource/celex/32016R0679"
SUPPLEMENT = (
    "https://www.efta.int/sites/default/files/documents/eea-supplements/norwegian/2018-no/"
    "su-nr-46-no-19-07-2018.pdf"
)
HOSTS = frozenset(
    {"lists.apache.org", "cwiki.apache.org", "publications.europa.eu", "www.efta.int"}
)


class Repository(NamedTuple):
    name: str
    commit: str
    prefixes: tuple[str, ...]  # a directory ends with "/"; "dir/*" is its own files only
    mail_domain: str
    months: tuple[str, str]
    threads: int  # the first so many threads by number that were opened in those months


REPOSITORIES = (
    Repository(
        "maven-resolver",
        "16fcbb6b27772a8ef520620d2c8d3c2ad5525365",
        (
            "maven-resolver-connector-basic/src/",
            "maven-resolver-named-locks/src/",
            "src/site/markdown/",
            "README.md",
            "LICENSE",
            "NOTICE",
        ),
        "maven.apache.org",
        ("2025-09", "2025-12"),
        40,
    ),
    Repository(
        "commons-csv",
        "9b5eaf2acd645cd24d5a7cfa509cc3b87b76832b",
        (
            "src/main/java/",
            "src/test/java/org/apache/commons/csv/*",
            "README.md",
            "LICENSE.txt",
            "NOTICE.txt",
            "CONTRIBUTING.md",
            "SECURITY.md",
        ),
        "commons.apache.org",
        ("2024-01", "2025-12"),
        20,
    ),
)
JIRA_PROJECT = "MRESOLVER"
JIRA_KEYS = range(300, 332)
JIRA_MONTHS = ("2022-11", "2024-03")
SPACE = "MAVEN"
WIKI_SEARCHES = ("ancestor = 5964567", 'title ~ "resolver"')
LANGUAGES = {"en": "eng", "sv": "swe", "da": "dan", "fi": "fin"}
ARTICLES = range(12, 32)
NORWEGIAN_PAGES = (45, 57)  # of EEA Supplement No 46: the same articles, 12 to 31

# Owners on GitHub that the texts link to and that are organisations (or GitHub's own path), in
# lower case. Every other owner is taken for a person and replaced.
ORGANISATIONS = frozenset(
    {
        "apache",
        "bndtools",
        "codehaus-plexus",
        "eclipse",
        "eclipse-ecf",
        "eclipse-m2e",
        "google",
        "groovy",
        "javaee",
        "jbangdev",
        "jfrogdev",
        "jitpack",
        "jnr",
        "jpmml",
        "jvm-repo-rebuild",
        "kordamp",
        "maveniverse",
        "moditect",
        "mojohaus",
        "openapitools",
        "quarkusio",
        "smallrye",
        "spring-projects",
        "takari",
        "user-attachments",
        "wildfly",
    }
)

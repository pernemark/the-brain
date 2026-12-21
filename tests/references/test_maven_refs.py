"""The POM references (M09-4 criteria 4 to 7). Synthetic projects under ``org.example``."""

from __future__ import annotations

import pytest

from brain.extraction import LineAnchor
from brain.references import InvalidReference, Reference, parse_pom
from tests.references.pom_support import NS, by_kind, parse, pom, summary

PARENT = """<groupId>org.example</groupId>
<artifactId>root</artifactId>
<version>1.0.0</version>
<packaging>pom</packaging>
<modules>
  <module>api</module>
  <module>../sibling</module>
</modules>
<dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>org.example</groupId>
      <artifactId>lib</artifactId>
      <version>2.5</version>
    </dependency>
  </dependencies>
</dependencyManagement>
"""


def test_multi_module_project_with_exact_anchors() -> None:
    parsed = parse(PARENT, path="services/pom.xml")
    lines = {r.target: r.anchor for r in parsed.references}
    assert summary(parsed) == [
        ("maven_artifact", "maven:org.example:root", "1.0.0"),
        ("maven_module", "path:services/api/pom.xml", None),
        ("maven_module", "path:sibling/pom.xml", None),
        ("maven_managed", "maven:org.example:lib", "2.5"),
    ]
    assert lines["maven:org.example:root"] == LineAnchor(3, 3)
    assert lines["path:services/api/pom.xml"] == LineAnchor(7, 7)
    assert lines["path:sibling/pom.xml"] == LineAnchor(8, 8)
    assert lines["maven:org.example:lib"] == LineAnchor(12, 16)
    assert parsed.dropped == ()
    assert not parsed.truncated


CHILD = """<parent>
  <groupId>org.example</groupId>
  <artifactId>root</artifactId>
  <version>1.0.0</version>
  <relativePath>../pom.xml</relativePath>
</parent>
<artifactId>api</artifactId>
<properties>
  <lib.version>3.1</lib.version>
  <other>${lib.version}-x</other>
</properties>
<dependencies>
  <dependency>
    <groupId>${project.groupId}</groupId>
    <artifactId>core</artifactId>
    <version>${project.version}</version>
    <scope>test</scope>
  </dependency>
  <dependency>
    <groupId>org.example</groupId>
    <artifactId>lib</artifactId>
  </dependency>
  <dependency>
    <groupId>org.example</groupId>
    <artifactId>other</artifactId>
    <version>${other}</version>
  </dependency>
  <dependency>
    <groupId>org.example</groupId>
    <artifactId>unmanaged</artifactId>
  </dependency>
</dependencies>
<dependencyManagement><dependencies><dependency>
  <groupId>org.example</groupId><artifactId>lib</artifactId><version>${lib.version}</version>
</dependency></dependencies></dependencyManagement>
"""


def test_inheritance_properties_and_managed_versions() -> None:
    parsed = parse(CHILD)
    got = {(r.kind, r.target): (r.qualifier, r.anchor) for r in parsed.references}
    assert got[("maven_parent", "maven:org.example:root")] == ("1.0.0", LineAnchor(2, 7))
    # groupId and version inherited from the parent; anchor is the artifactId element
    assert got[("maven_artifact", "maven:org.example:api")] == ("1.0.0", LineAnchor(8, 8))
    assert got[("maven_dependency", "maven:org.example:core")] == ("1.0.0", LineAnchor(14, 19))
    # no version: the managed one of this POM, itself from a property
    assert got[("maven_dependency", "maven:org.example:lib")] == ("3.1", LineAnchor(20, 23))
    assert got[("maven_dependency", "maven:org.example:other")][0] == "3.1-x"
    assert got[("maven_dependency", "maven:org.example:unmanaged")][0] is None
    assert got[("maven_managed", "maven:org.example:lib")][0] == "3.1"
    orders = [r.anchor.first for r in parsed.references]  # type: ignore[union-attr]
    assert orders == sorted(orders)


def test_artifact_without_parent_or_group_is_dropped() -> None:
    parsed = parse("<artifactId>a</artifactId>")
    assert parsed.references == ()
    assert parsed.dropped == (("coordinates", 1),)
    assert parse("<groupId>org.example</groupId>").dropped == (("coordinates", 1),)


def test_drop_reasons_and_version_cases() -> None:
    body = """<groupId>org.example</groupId><artifactId>a</artifactId>
<dependencies>
 <dependency><groupId>${nope}</groupId><artifactId>x</artifactId></dependency>
 <dependency><groupId>bad group</groupId><artifactId>x</artifactId></dependency>
 <dependency><artifactId>x</artifactId></dependency>
 <dependency><groupId>org.example</groupId><artifactId>v1</artifactId>
  <version>${nope}</version></dependency>
 <dependency><groupId>org.example</groupId><artifactId>v2</artifactId>
  <version>1 0</version></dependency>
 <dependency><groupId>org.example</groupId><artifactId>v3</artifactId>
  <version>[1,2)</version></dependency>
</dependencies>"""
    parsed = parse(body)
    assert summary(parsed) == [
        ("maven_artifact", "maven:org.example:a", None),
        ("maven_dependency", "maven:org.example:v1", None),
        ("maven_dependency", "maven:org.example:v2", None),
        ("maven_dependency", "maven:org.example:v3", "[1,2)"),
    ]
    assert parsed.dropped == (("coordinates", 2), ("unresolved", 1), ("version", 2))


def test_module_forms() -> None:
    body = (
        "<groupId>g</groupId><artifactId>a</artifactId><modules>"
        + "".join(
            f"<module>{m}</module>"
            for m in ("child", "../sibling", "sub/pom-alt.xml", "../../escape", "/abs", "a\\b")
        )
        + "</modules>"
    )
    parsed = parse(body, path="x/y/pom.xml")
    assert [r.target for r in by_kind(parsed, "maven_module")] == [
        "path:x/y/child/pom.xml",
        "path:x/sibling/pom.xml",
        "path:x/y/sub/pom-alt.xml",
        "path:escape/pom.xml",
    ]
    assert parsed.dropped == (("path", 2),)
    parsed = parse(body, path="pom.xml")
    assert [r.target for r in by_kind(parsed, "maven_module")] == [
        "path:child/pom.xml",
        "path:sub/pom-alt.xml",
    ]
    assert parsed.dropped == (("path", 4),)


def test_profiles_and_plugins_give_nothing() -> None:
    body = """<groupId>g</groupId><artifactId>a</artifactId>
<profiles><profile><id>p</id><modules><module>m</module></modules>
 <dependencies><dependency><groupId>g</groupId><artifactId>d</artifactId></dependency></dependencies>
</profile></profiles>
<build><plugins><plugin><groupId>g</groupId><artifactId>pl</artifactId>
 <dependencies><dependency><groupId>g</groupId><artifactId>pd</artifactId></dependency></dependencies>
</plugin></plugins></build>"""
    assert summary(parse(body)) == [("maven_artifact", "maven:g:a", None)]


def test_namespaces() -> None:
    body = "<groupId>g</groupId><artifactId>a</artifactId>"
    for ns in (NS, "http://maven.apache.org/POM/4.1.0", None):
        assert len(parse(body, ns=ns).references) == 1
    # elements of another namespace are ignored wherever they occur
    other = (
        '<x:groupId xmlns:x="urn:o">bad</x:groupId><groupId>g</groupId><artifactId>a</artifactId>'
        '<x:dependencies xmlns:x="urn:o"><x:dependency/></x:dependencies>'
    )
    assert summary(parse(other)) == [("maven_artifact", "maven:g:a", None)]
    # a no-namespace child under a namespaced root is another namespace
    mixed = (
        f'<project xmlns="{NS}"><groupId xmlns="">g</groupId><artifactId>a</artifactId></project>'
    )
    assert parse_pom(mixed.encode(), path="pom.xml").references == ()


def test_text_is_stripped_and_mixed_content_uses_text_before_first_child() -> None:
    body = "<groupId>\n  g \n</groupId><artifactId>a<!-- c -->b<x>q</x>tail</artifactId>"
    parsed = parse(body)
    assert [r.target for r in parsed.references] == ["maven:g:ab"]


def test_properties_first_definition_wins_and_sources() -> None:
    body = """<groupId>g</groupId><artifactId>a</artifactId><version>${v}</version>
<parent><groupId>pg</groupId><artifactId>pa</artifactId><version>9</version></parent>
<properties><v>${project.parent.version}.${project.artifactId}</v><v>second</v></properties>
<dependencies>
 <dependency><groupId>${project.parent.groupId}</groupId><artifactId>${project.artifactId}</artifactId>
  <version>${env.HOME}</version></dependency>
</dependencies>"""
    parsed = parse(body)
    assert summary(parsed) == [
        ("maven_artifact", "maven:g:a", "9.a"),
        ("maven_parent", "maven:pg:pa", "9"),
        ("maven_dependency", "maven:pg:a", None),
    ]
    assert parsed.dropped == (("version", 1),)


def test_bad_path_raises_invalid_reference() -> None:
    for bad in ("", "/pom.xml", "../pom.xml", "a\\pom.xml", "a//pom.xml", 3):
        with pytest.raises(InvalidReference):
            parse_pom(pom("<artifactId>a</artifactId>"), path=bad)  # type: ignore[arg-type]


def test_references_are_valid_and_distinct() -> None:
    body = (
        "<groupId>g</groupId><artifactId>a</artifactId><modules>"
        + "<module>m</module>\n" * 3
        + "</modules>"
    )
    parsed = parse(body)
    assert all(type(r) is Reference for r in parsed.references)
    assert len(by_kind(parsed, "maven_module")) == 3  # distinct anchors: each kept


def test_truncated_at_the_reference_bound() -> None:
    deps = "<dependency><groupId>g</groupId><artifactId>d{}</artifactId></dependency>"
    body = "<dependencies>" + "".join(deps.format(i) for i in range(10_001)) + "</dependencies>"
    parsed = parse(body)
    assert len(parsed.references) == 10_000
    assert parsed.truncated

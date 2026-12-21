"""``parse_openapi`` references (M09-5 criterion 6). Synthetic documents only (spec D12)."""

from __future__ import annotations

import json

import pytest

from brain.extraction import LineAnchor
from brain.references import MAX_REFERENCES, InvalidReference, ParseRefused, parse_openapi
from tests.references.openapi_support import API_YAML, PATH, by_kind, parse, summary

SELF = "openapi:services/api/openapi.yaml"
EXPECTED = [
    ("openapi_operation", "api:GET /items", "listItems", 9, 22),
    ("openapi_ref", f"{SELF}#/components/schemas/ItemList", None, 20, 20),
    ("openapi_ref", "openapi:common/errors.yaml#/components/responses/NotFound", None, 22, 22),
    ("openapi_operation", "api:POST /items", "createItem", 23, 31),
    ("openapi_ref", f"{SELF}#/components/schemas/Item", None, 28, 28),
    ("openapi_operation", "api:GET /items/{}", "getItem", 38, 42),
    ("openapi_operation", "api:DELETE /items/{}", None, 43, 46),
    ("openapi_operation", "api:GET /health", None, 48, 53),
    ("openapi_component", f"{SELF}#/components/schemas/Item", None, 56, 62),
    ("openapi_ref", f"{SELF}#/components/schemas/Id", None, 62, 62),
    ("openapi_component", f"{SELF}#/components/schemas/ItemList", None, 63, 66),
    ("openapi_ref", f"{SELF}#/components/schemas/Item", None, 66, 66),
    ("openapi_component", f"{SELF}#/components/schemas/Id", None, 67, 69),
]


def test_yaml_document() -> None:
    parsed = parse(API_YAML)
    assert summary(parsed) == EXPECTED
    assert parsed.dropped == (("operation_id", 2), ("remote", 1))
    assert not parsed.truncated
    assert parsed.references[0].anchor == LineAnchor(9, 22)


def test_crlf_gives_the_same_anchors() -> None:
    assert summary(parse(API_YAML.replace("\n", "\r\n"))) == EXPECTED


def test_json_form_with_tab_indentation() -> None:
    doc = {
        "openapi": "3.1.0",
        "paths": {"/items/{id}": {"get": {"operationId": "getItem"}}},
        "components": {
            "schemas": {"Item": {"properties": {"a": {"$ref": "#/components/schemas/B"}}}}
        },
    }
    text = json.dumps(doc, indent="\t")
    assert "\t" in text
    parsed = parse(text)
    assert [(r.kind, r.target, r.qualifier) for r in parsed.references] == [
        ("openapi_operation", "api:GET /items/{}", "getItem"),
        ("openapi_component", f"{SELF}#/components/schemas/Item", None),
        ("openapi_ref", f"{SELF}#/components/schemas/B", None),
    ]
    lines = text.split("\n")
    ref = by_kind(parsed, "openapi_ref")[0]
    assert isinstance(ref.anchor, LineAnchor)
    assert '"$ref"' in lines[ref.anchor.first - 1]


def test_swagger_two() -> None:
    text = """\
swagger: "2.0"
paths:
  /pets/{petId}:
    get:
      operationId: getPet
      responses:
        "200":
          schema:
            $ref: "#/definitions/Pet"
          examples:
            application/json:
              $ref: "#/not/a/reference"
definitions:
  Pet:
    type: object
parameters:
  Limit:
    name: limit
responses:
  Gone:
    description: gone
securityDefinitions:
  key:
    type: apiKey
"""
    assert summary(parse(text)) == [
        ("openapi_operation", "api:GET /pets/{}", "getPet", 4, 12),
        ("openapi_ref", f"{SELF}#/definitions/Pet", None, 9, 9),
        ("openapi_component", f"{SELF}#/definitions/Pet", None, 14, 15),
        ("openapi_component", f"{SELF}#/parameters/Limit", None, 17, 18),
        ("openapi_component", f"{SELF}#/responses/Gone", None, 20, 21),
        ("openapi_component", f"{SELF}#/securityDefinitions/key", None, 23, 24),
    ]


def test_same_api_in_30_and_31_gives_equal_operation_targets() -> None:
    first = [r.target for r in by_kind(parse(API_YAML), "openapi_operation")]
    older = [
        r.target for r in by_kind(parse(API_YAML.replace("3.1.0", "3.0.3")), "openapi_operation")
    ]
    assert first == older
    assert len(first) == 5


def test_parameter_names_do_not_change_the_target() -> None:
    one = parse("openapi: 3.1.0\npaths:\n  /items/{id}:\n    get: {}\n")
    two = parse("openapi: 3.1.0\npaths:\n  /items/{itemId}:\n    get: {}\n")
    assert one.references[0].target == two.references[0].target == "api:GET /items/{}"


def test_the_five_methods_and_query() -> None:
    text = "openapi: 3.2.0\npaths:\n  /a:\n" + "".join(
        f"    {m}: {{}}\n" for m in ("put", "options", "head", "patch", "trace", "query", "Get")
    )
    assert [r.target for r in parse(text).references] == [
        f"api:{m} /a" for m in ("PUT", "OPTIONS", "HEAD", "PATCH", "TRACE", "QUERY")
    ]


def test_operation_that_is_not_a_mapping_is_dropped() -> None:
    parsed = parse("openapi: 3.1.0\npaths:\n  /a:\n    get: nope\n    post: {}\n")
    assert [r.target for r in parsed.references] == ["api:POST /a"]
    assert ("invalid", 1) in parsed.dropped


def test_bad_template_drops_the_path_item_but_reads_its_refs() -> None:
    text = """\
openapi: 3.1.0
paths:
  /a/{:
    get: {}
    $ref: "other.yaml#/Item"
  items:
    get: {}
  /ok:
    get: {}
  x-ext: {get: {}}
"""
    parsed = parse(text)
    assert [(r.kind, r.target) for r in parsed.references] == [
        ("openapi_ref", "openapi:services/api/other.yaml#/Item"),
        ("openapi_operation", "api:GET /ok"),
    ]
    assert dict(parsed.dropped) == {"template": 2, "operation_id": 1}


def test_operation_id_variants() -> None:
    text = """\
openapi: 3.1.0
paths:
  /a:
    get: {operationId: ok-1}
    put: {operationId: "has space"}
    post: {operationId: {a: 1}}
    delete: {operationId: ""}
"""
    parsed = parse(text)
    assert [r.qualifier for r in parsed.references] == ["ok-1", None, None, None]
    assert dict(parsed.dropped) == {"operation_id": 3}


def test_ref_under_property_named_default_but_not_under_default() -> None:
    text = """\
openapi: 3.1.0
components:
  schemas:
    A:
      properties:
        default: {$ref: "#/components/schemas/B"}
        example: {$ref: "#/components/schemas/C"}
      default: {$ref: "#/components/schemas/D"}
      enum: [{$ref: "#/components/schemas/E"}]
      const: {$ref: "#/components/schemas/F"}
      examples:
        - $ref: "#/components/schemas/G"
      patternProperties:
        "^x": {$ref: "#/components/schemas/H"}
      $ref: {type: string}
"""
    targets = [r.target.rsplit("/", 1)[1] for r in by_kind(parse(text), "openapi_ref")]
    assert targets == ["B", "C", "H"]


def test_example_objects_keep_refs_but_not_values() -> None:
    text = """\
openapi: 3.1.0
paths:
  /a:
    get:
      responses:
        default:
          $ref: "#/components/responses/Error"
        "200":
          content:
            application/json:
              examples:
                one:
                  value: {$ref: "#/literal"}
                  summary: s
                two:
                  $ref: "#/components/examples/Two"
components:
  examples:
    Two:
      value: {$ref: "#/literal"}
      externalValue: x
"""
    parsed = parse(text)
    assert [r.target.split("#")[1] for r in by_kind(parsed, "openapi_ref")] == [
        "/components/responses/Error",
        "/components/examples/Two",
    ]
    assert [r.target.split("#")[1] for r in by_kind(parsed, "openapi_component")] == [
        "/components/examples/Two"
    ]


def test_extensions_are_skipped_everywhere() -> None:
    text = """\
openapi: 3.1.0
x-top: {$ref: "#/a"}
info: {x-info: {$ref: "#/b"}}
components:
  x-types: {A: {}}
  schemas:
    S: {x-ext: {$ref: "#/c"}}
"""
    assert [r.target for r in parse(text).references] == [f"{SELF}#/components/schemas/S"]


def test_duplicate_keys_refuse() -> None:
    cases = [
        "openapi: 3.1.0\npaths:\n  /a: {}\n  /a: {}\n",
        "openapi: 3.1.0\ncomponents:\n  schemas:\n    A: {type: a, type: b}\n",
        "openapi: 3.1.0\ncomponents:\n  schemas:\n    A: {}\n    A: {}\n",
        "openapi: 3.1.0\nopenapi: 3.1.0\n",
        "openapi: 3.1.0\npaths:\n  /a:\n    get: {}\n    get: {}\n",
    ]
    for text in cases:
        with pytest.raises(ParseRefused) as caught:
            parse(text)
        assert caught.value.reason == "duplicate_key"


def test_duplicate_inside_a_skipped_value_is_accepted() -> None:
    text = (
        "openapi: 3.1.0\ncomponents:\n  schemas:\n    A:\n"
        "      example: {a: 1, a: 2}\n      x-y: {b: 1, b: 2}\n"
    )
    assert len(parse(text).references) == 1


def test_block_scalar_description_ends_at_its_last_line() -> None:
    text = """\
openapi: 3.1.0
paths:
  /a:
    get:
      description: |
        one
        two

      responses: {}
    put:
      description: >-
        folded
        text
  /b:
    get: {}
"""
    got = [(r.target, r.anchor.first, r.anchor.last) for r in parse(text).references]  # type: ignore[union-attr]
    assert got == [
        ("api:GET /a", 4, 9),
        ("api:PUT /a", 10, 13),
        ("api:GET /b", 15, 15),
    ]


def test_ids_make_relative_and_local_refs_unresolved() -> None:
    text = """\
openapi: 3.1.0
components:
  schemas:
    A:
      $id: "https://example.org/schemas/a"
      properties:
        p: {$ref: "other.yaml#/X"}
        q: {$ref: "#/components/schemas/B"}
        r: {$ref: "https://example.org/z.yaml"}
    B:
      properties:
        p: {$ref: "other.yaml#/X"}
"""
    parsed = parse(text)
    assert [r.target for r in by_kind(parsed, "openapi_ref")] == [
        "openapi:services/api/other.yaml#/X"
    ]
    assert dict(parsed.dropped) == {"unresolved": 2, "remote": 1}


def test_component_names_are_checked() -> None:
    text = 'openapi: 3.1.0\ncomponents:\n  schemas:\n    "My Item": {}\n    ok.a-b_c: {}\n'
    parsed = parse(text)
    assert [r.target.rsplit("/", 1)[1] for r in parsed.references] == ["ok.a-b_c"]
    assert dict(parsed.dropped) == {"invalid": 1}


def test_non_scalar_keys_are_ignored() -> None:
    text = "openapi: 3.1.0\ncomponents:\n  schemas:\n    ? [a]\n    : {$ref: '#/x'}\n    B: {}\n"
    assert [r.target.rsplit("/", 1)[1] for r in parse(text).references] == ["B"]


def test_webhooks_and_callbacks_are_not_operations_but_refs_are_read() -> None:
    text = """\
openapi: 3.1.0
webhooks:
  newItem:
    post:
      requestBody: {$ref: "#/components/requestBodies/R"}
paths:
  /a:
    get:
      callbacks:
        onEvent:
          "{$request.body#/url}":
            post:
              requestBody: {$ref: "#/components/requestBodies/R2"}
"""
    parsed = parse(text)
    assert [r.kind for r in parsed.references] == [
        "openapi_ref",
        "openapi_operation",
        "openapi_ref",
    ]


def test_references_are_deduplicated_and_bounded() -> None:
    text = "openapi: 3.1.0\ncomponents:\n  schemas:\n    A:\n"
    text += "      items: [{$ref: '#/a'}, {$ref: '#/a'}, {$ref: '#/a'}]\n"
    assert len(by_kind(parse(text), "openapi_ref")) == 1
    many = "openapi: 3.1.0\ncomponents:\n  schemas:\n" + "".join(
        f"    S{i}: {{}}\n" for i in range(MAX_REFERENCES + 5)
    )
    parsed = parse(many)
    assert parsed.truncated
    assert len(parsed.references) == MAX_REFERENCES


@pytest.mark.parametrize("path", ["", "/a.yaml", "a/../b.yaml", "a\\b.yaml", "C:/x.yaml", 3, None])
def test_bad_path_raises_invalid_reference(path: object) -> None:
    with pytest.raises(InvalidReference):
        parse_openapi(API_YAML.encode(), path=path)  # type: ignore[arg-type]


def test_not_openapi_documents() -> None:
    for text in (
        "[1, 2]",
        "just text",
        "{}",
        "openapi: 4.0.0\n",
        "openapi: 3.1.0\nswagger: '2.0'\n",
        "openapi: 3.1.0-rc0\n",
        "openapi: 3.0\n",
        "swagger: '2.1'\n",
        "openapi: {a: 1}\n",
    ):
        with pytest.raises(ParseRefused) as caught:
            parse(text)
        assert caught.value.reason == "not_openapi", text


def test_swagger_unquoted_is_read_as_text() -> None:
    assert parse("swagger: 2.0\npaths: {}\n").references == ()


def test_result_is_deterministic() -> None:
    assert parse(API_YAML) == parse(API_YAML)
    assert PATH in parse(API_YAML).references[1].target

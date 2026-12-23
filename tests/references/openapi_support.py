"""Synthetic OpenAPI text for the M09-5 tests (spec D12): invented services under ``services/``
and ``common/``, servers on ``example.org``. No public API description is copied."""

from __future__ import annotations

from brain.references import Parsed, Reference, parse_openapi

PATH = "services/api/openapi.yaml"

# Line numbers below are 1-based and pinned by test_openapi_refs.py.
API_YAML = """\
openapi: 3.1.0
info:
  title: Synthetic items service
  version: "1"
servers:
  - url: https://api.example.org/v1
paths:
  /items:
    get:
      operationId: listItems
      responses:
        "200":
          description: |
            The items,
            as a list.

          content:
            application/json:
              schema:
                $ref: "#/components/schemas/ItemList"
        default:
          $ref: "../../common/errors.yaml#/components/responses/NotFound"
    post:
      operationId: createItem
      requestBody:
        content:
          application/json:
            schema: {$ref: "#/components/schemas/Item"}
      responses:
        "201":
          description: created
  /items/{id}:
    parameters:
      - name: id
        in: path
        required: true
        schema: {type: string}
    get:
      operationId: getItem
      responses:
        "200":
          description: one
    delete:
      responses:
        "204":
          description: gone
  /health:
    get:
      x-internal: {$ref: "#/ignored/extension"}
      responses:
        "200":
          description: ok
          $ref: "https://example.org/shared.yaml#/Remote"
components:
  schemas:
    Item:
      type: object
      example:
        $ref: "#/ignored/example"
      properties:
        id: {type: string}
        default: {$ref: "#/components/schemas/Id"}
    ItemList:
      type: array
      items:
        $ref: "#/components/schemas/Item"
    Id:
      type: string
      default: {$ref: "#/ignored/default"}
"""


def parse(text: str | bytes, path: str = PATH) -> Parsed:
    data = text if isinstance(text, bytes) else text.encode()
    return parse_openapi(data, path=path)


def summary(parsed: Parsed) -> list[tuple[str, str, str | None, int, int]]:
    return [
        (r.kind, r.target, r.qualifier, r.anchor.first, r.anchor.last)  # type: ignore[union-attr]
        for r in parsed.references
    ]


def by_kind(parsed: Parsed, kind: str) -> list[Reference]:
    return [r for r in parsed.references if r.kind == kind]

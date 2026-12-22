"""The references of one parsed SQL statement (M09-6 criterion 5, spec D10).

Only tables and column definitions are read; the tree is walked with ``sqlglot``'s iterative
``find_all`` and with loops, never by recursion. The bodies of functions, procedures and ``DO``
blocks are not parsed, and queries give their tables only. Nothing is executed.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import ErrorLevel

from brain.extraction import LineAnchor
from brain.references.reference import Reference
from brain.references.sql_policy import (
    DEFAULT_SCHEMA,
    column_key,
    fold_identifier,
    table_key,
    type_qualifier,
)
from brain.references.sql_tokens import Lines, Statement

# Ranks inside one statement (the order of the bullets of criterion 5), then document order.
TABLE, COLUMN, FOREIGN, USE, COLUMN_USE = range(5)


def _kind(node: exp.Expression) -> str:
    return str(node.args.get("kind") or "").upper()


def _name(ident: exp.Identifier) -> str | None:
    return fold_identifier(ident.this, quoted=bool(ident.quoted))


def _column_identifier(node: object) -> exp.Identifier | None:
    """The identifier of a bare column (an ``Identifier`` or an unqualified ``Column``)."""
    if isinstance(node, exp.Column) and not any(
        node.args.get(k) for k in ("table", "db", "catalog")
    ):
        node = node.this
    return node if isinstance(node, exp.Identifier) else None


def _named(table: object) -> bool:
    return isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier)


class StatementReader:
    """References found in one statement, with the rank and offset that order them."""

    def __init__(self, lines: Lines, statement: Statement, *, schema_known: bool) -> None:
        self.lines = lines
        self.statement = statement
        self.schema_known = schema_known
        self.found: list[tuple[int, int, Reference]] = []
        self.dropped: dict[str, int] = {}
        self._keys: dict[int, str | None] = {}
        self._consumed: set[int] = set()
        self._ctes: set[str] = set()

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def _offset(self, ident: exp.Identifier) -> int:
        start = ident.meta.get("start")
        return start if type(start) is int else self.statement.start

    def _line(self, ident: exp.Identifier) -> LineAnchor:
        line = self.lines.line(self._offset(ident))
        return LineAnchor(line, line)

    def _emit(self, rank: int, offset: int, kind: str, target: str, anchor: LineAnchor) -> None:
        self.found.append((rank, offset, Reference(kind, target, anchor)))

    def _key_of(self, catalog: object, db: object, name: exp.Identifier, memo: int) -> str | None:
        if memo in self._keys:
            return self._keys[memo]
        key = self._resolve(catalog, db, name)
        self._keys[memo] = key
        return key

    def _resolve(self, catalog: object, db: object, name: exp.Identifier) -> str | None:
        table = _name(name)
        if catalog is not None or table is None:
            self.drop("invalid")
            return None
        if db is None:
            if not self.schema_known:
                self.drop("unresolved")
                return None
            return table_key(DEFAULT_SCHEMA, table)
        schema = _name(db) if isinstance(db, exp.Identifier) else None
        if schema is None:
            self.drop("invalid")
            return None
        return table_key(schema, table)

    def table(self, node: exp.Table) -> str | None:
        """The key of a named table (the drop is counted once); ``node.this`` is an identifier."""
        name = node.this
        assert isinstance(name, exp.Identifier)
        return self._key_of(node.args.get("catalog"), node.args.get("db"), name, id(node))

    def _define_table(self, node: object) -> str | None:
        if not isinstance(node, exp.Table) or not _named(node):
            return None
        self._consumed.add(id(node))
        key = self.table(node)
        if key is not None:
            self._emit(TABLE, self._offset(node.this), "sql_table", key, self.statement.anchor)
        return key

    def _column_use(
        self, rank: int, owner: str | None, node: object, anchor: LineAnchor | None
    ) -> None:
        ident = _column_identifier(node)
        if ident is None or owner is None:
            return
        name = _name(ident)
        if name is None:
            self.drop("invalid")
            return
        self._emit(
            rank,
            self._offset(ident),
            "sql_column_use",
            column_key(owner, name),
            anchor or self._line(ident),
        )

    def _column(self, owner: str | None, node: exp.ColumnDef) -> None:
        ident = node.this
        if owner is None or not isinstance(ident, exp.Identifier):
            return
        name = _name(ident)
        if name is None:
            self.drop("invalid")
            return
        kind = node.args.get("kind")
        qualifier = None
        if isinstance(kind, exp.Expression):
            qualifier = type_qualifier(
                Postgres().generate(kind, unsupported_level=ErrorLevel.IGNORE)
            )
        if qualifier is None:
            self.drop("type")
        ref = Reference("sql_column", column_key(owner, name), self._line(ident), qualifier)
        self.found.append((COLUMN, self._offset(ident), ref))

    def _foreign_keys(self, root: exp.Expr, owner: str | None) -> None:
        for ref in root.find_all(exp.Reference):
            target = ref.this
            table = target.this if isinstance(target, exp.Schema) else target
            if not isinstance(table, exp.Table) or not _named(table):
                continue
            self._consumed.add(id(table))
            key = self.table(table)
            if key is None:
                continue
            self._emit(
                FOREIGN, self._offset(table.this), "sql_foreign_key", key, self.statement.anchor
            )
            for column in target.expressions if isinstance(target, exp.Schema) else ():
                self._column_use(FOREIGN, key, column, self.statement.anchor)
            if isinstance(ref.parent, exp.ForeignKey):
                for local in ref.parent.expressions:
                    self._column_use(COLUMN_USE, owner, local, None)

    def _uses(self, root: exp.Expr) -> None:
        """``sql_table_use`` for every table not read as a definition or a foreign key."""
        for cte in root.find_all(exp.CTE):
            alias = cte.args.get("alias")
            name = alias.this if isinstance(alias, exp.TableAlias) else None
            folded = _name(name) if isinstance(name, exp.Identifier) else None
            if folded is not None:
                self._ctes.add(folded)
        for node in root.find_all(exp.Table):
            if id(node) in self._consumed or not _named(node):
                continue
            ident = node.this
            assert isinstance(ident, exp.Identifier)
            if (
                not node.args.get("db")
                and not node.args.get("catalog")
                and _name(ident) in self._ctes
            ):
                continue
            key = self.table(node)
            if key is not None:
                self._emit(USE, self._offset(ident), "sql_table_use", key, self.statement.anchor)

    def _create(self, node: exp.Create) -> None:
        kind = _kind(node)
        head = node.this
        if kind in ("TABLE", "VIEW"):
            schema = head if isinstance(head, exp.Schema) else None
            owner = self._define_table(schema.this if schema is not None else head)
            if kind == "TABLE":
                for item in schema.expressions if schema is not None else ():
                    if isinstance(item, exp.ColumnDef):
                        self._column(owner, item)
                self._foreign_keys(node, owner)
        elif kind == "INDEX" and isinstance(head, exp.Index):
            table = head.args.get("table")
            owner = self.table(table) if isinstance(table, exp.Table) and _named(table) else None
            params = head.args.get("params")
            for key in (
                (params.args.get("columns") or [])
                if isinstance(params, exp.IndexParameters)
                else []
            ):
                self._column_use(
                    COLUMN_USE, owner, key.this if isinstance(key, exp.Ordered) else None, None
                )
        elif kind != "TRIGGER":
            return
        self._uses(node)

    def _alter(self, node: exp.Alter) -> None:
        head = node.this
        owner = self.table(head) if isinstance(head, exp.Table) and _named(head) else None
        for action in node.args.get("actions") or []:
            if isinstance(action, exp.ColumnDef):
                self._column(owner, action)
            elif isinstance(action, (exp.AlterColumn, exp.RenameColumn)):
                self._column_use(COLUMN_USE, owner, action.this, None)
            elif isinstance(action, exp.Drop) and _kind(action) == "COLUMN":
                for column in action.args.get("tables") or []:
                    self._column_use(COLUMN_USE, owner, column, None)
            elif isinstance(action, exp.AlterRename):
                self._define_table(action.this)
        self._foreign_keys(node, owner)
        self._uses(node)

    def _comment(self, node: exp.Comment) -> None:
        kind = _kind(node)
        column = node.this
        if kind == "TABLE":
            self._uses(node)
        elif kind == "COLUMN" and isinstance(column, exp.Column):
            ident = column.this
            table = column.args.get("table")
            if not isinstance(table, exp.Identifier):
                self.drop("invalid")
                return
            owner = self._key_of(
                column.args.get("catalog"), column.args.get("db"), table, id(column)
            )
            if owner is not None:
                self._emit(USE, self._offset(table), "sql_table_use", owner, self.statement.anchor)
                self._column_use(COLUMN_USE, owner, ident, None)

    def read(self, node: exp.Expr) -> None:
        """Collect the references of the statement tree ``node`` (an ``exp.Command`` and any
        statement not listed give none)."""
        if isinstance(node, exp.Create):
            self._create(node)
        elif isinstance(node, exp.Alter) and _kind(node) == "TABLE":
            self._alter(node)
        elif isinstance(node, exp.Comment):
            self._comment(node)
        elif (
            (isinstance(node, exp.Grant) and _kind(node) in ("", "TABLE"))
            or (isinstance(node, exp.Drop) and _kind(node) == "TABLE")
            or isinstance(node, (exp.TruncateTable, exp.Insert, exp.Update, exp.Delete, exp.Query))
        ):
            self._uses(node)

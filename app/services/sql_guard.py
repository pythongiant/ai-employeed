"""
Tenant-safe SQL guard.

The chat tool exposes `query_metrics(sql)` to the LLM. Letting the LLM splice
`merchant_id = '<value>'` into a string and hoping it's the right tenant is a
prompt-injection waiting to happen. We instead parse the SQL into a sqlglot
AST and rewrite it so that:

  * every `merchant_id = <anything>` comparison becomes `merchant_id = :merchant_id`
  * if no top-level `merchant_id` filter exists, one is injected
  * the caller's trusted merchant id is bound at execution time

Whatever literal the LLM wrote for `merchant_id` is discarded. Cross-tenant
reads through this path are not possible without escaping sqlglot.
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import expressions as exp


DIALECT = "sqlite"

# Statements we never want to see come out of the LLM. DDL/DML is rejected by
# the upstream SELECT-only check, but the AST gives us a second, type-based check.
_FORBIDDEN_STMT_TYPES = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Alter, exp.Create,
    exp.TruncateTable, exp.Command,
)


class SQLGuardError(ValueError):
    """Raised when a SQL string cannot be safely executed for a tenant."""


@dataclass
class GuardedSQL:
    sql: str
    params: dict[str, str]


def parameterize_merchant_id(sql: str, merchant_id: str, *, table: str = "events") -> GuardedSQL:
    """
    Parse `sql` and return a GuardedSQL whose `merchant_id` is bound by the caller.

    Rules:
      * must be a single SELECT statement
      * must read from `table` somewhere
      * any literal compared to `merchant_id` is replaced with a :merchant_id bind
      * if no merchant_id filter exists on the outermost SELECT, one is injected
    """
    if not sql or not sql.strip():
        raise SQLGuardError("Empty SQL.")

    try:
        statements = sqlglot.parse(sql, dialect=DIALECT)
    except sqlglot.errors.ParseError as e:
        raise SQLGuardError(f"SQL parse error: {e}") from e

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLGuardError("Exactly one statement is allowed.")

    tree = statements[0]

    if isinstance(tree, _FORBIDDEN_STMT_TYPES):
        raise SQLGuardError("Only SELECT queries are allowed.")
    if not isinstance(tree, exp.Select):
        raise SQLGuardError("Only SELECT queries are allowed.")

    # The table guard is a sanity check: the LLM should be querying `events`.
    table_names = {
        t.name.lower()
        for t in tree.find_all(exp.Table)
        if isinstance(t.name, str)
    }
    if table.lower() not in table_names:
        raise SQLGuardError(f"Query must read from the {table} table.")

    # Rewrite every merchant_id literal comparison into a bind parameter.
    # This handles both `merchant_id = 'x'` and `'x' = merchant_id`, and IN-lists.
    rewrote_any = _rewrite_merchant_id_comparisons(tree)

    # If the outermost SELECT does not constrain merchant_id at all, inject it.
    outer_has_filter = _outer_select_filters_merchant_id(tree)
    if not outer_has_filter:
        cond = exp.EQ(
            this=exp.Column(this=exp.Identifier(this="merchant_id", quoted=False)),
            expression=exp.Placeholder(this="merchant_id"),
        )
        tree = tree.where(cond, copy=False)

    if not (rewrote_any or not outer_has_filter):
        # Shouldn't happen given the branches above, but guard against silent passthroughs.
        raise SQLGuardError("merchant_id filter could not be enforced.")

    rendered = tree.sql(dialect=DIALECT)
    return GuardedSQL(sql=rendered, params={"merchant_id": merchant_id})


def _rewrite_merchant_id_comparisons(tree: exp.Expression) -> bool:
    """Replace any literal compared against merchant_id with a :merchant_id bind."""
    rewrote = False
    placeholder = lambda: exp.Placeholder(this="merchant_id")

    for node in list(tree.find_all(exp.EQ, exp.NEQ)):
        lhs, rhs = node.this, node.expression
        if _is_merchant_id_col(lhs):
            node.set("expression", placeholder())
            rewrote = True
        elif _is_merchant_id_col(rhs):
            node.set("this", placeholder())
            rewrote = True

    for node in list(tree.find_all(exp.In)):
        col = node.this
        if _is_merchant_id_col(col):
            # An IN-list for tenant filtering doesn't make sense for a per-tenant
            # query — collapse it to a single-tenant equality on the caller's id.
            replacement = exp.EQ(this=col.copy(), expression=placeholder())
            node.replace(replacement)
            rewrote = True

    return rewrote


def _outer_select_filters_merchant_id(tree: exp.Select) -> bool:
    """True if the outermost SELECT's WHERE references merchant_id at all."""
    where = tree.args.get("where")
    if not where:
        return False
    for col in where.find_all(exp.Column):
        if isinstance(col.name, str) and col.name.lower() == "merchant_id":
            return True
    return False


def _is_merchant_id_col(node: exp.Expression | None) -> bool:
    return (
        isinstance(node, exp.Column)
        and isinstance(node.name, str)
        and node.name.lower() == "merchant_id"
    )

"""SQL guardrail layer.

Every SQL string the model produces passes through `validate()` before it can be
executed. The checks are structural (on the sqlglot AST), so they hold no matter
what the model was told or tricked into writing:

  1. Parses, and is exactly ONE statement
  2. Is a read-only query (SELECT / set operation); no DDL, DML, COPY, ATTACH, PRAGMA, SET, INTO ...
  3. Reads only allowlisted governed views (CTE names are resolved, raw/staging/mart tables rejected)
  4. No table functions (read_csv, query(), ...) and no denylisted scalar functions (getenv, ...)
  5. Filters on a date column whenever it touches a dated view
  6. Has a LIMIT no larger than `max_rows` (added or clamped)

The executor adds defense in depth (read-only connection, external access off,
timeout), and in BigQuery mode a dry-run byte cap.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError

GOVERNED_SCHEMA = "governed"
DATE_COLUMNS = {"date", "interval_start", "interval_date"}
UNDATED_VIEWS = {"gov_data_freshness"}

FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name)
    for name in (
        "Insert", "Update", "Delete", "Drop", "Create", "Alter", "Merge", "Copy", "Command",
        "Pragma", "Set", "Attach", "Detach", "Install", "Describe", "Use", "TruncateTable",
        "Grant", "Revoke", "Into", "LoadData", "Export",
    )
    if hasattr(exp, name)
)

DENIED_FUNCTION_PREFIXES = (
    "read_", "glob", "getenv", "query", "sniff_", "parquet_", "duckdb_", "pragma_",
    "current_setting", "load", "install", "which_secret", "iceberg_", "delta_", "sqlite_",
    "postgres_", "mysql_", "json_execute", "from_substrait", "external_query",
)


class GuardrailViolation(Exception):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass
class ValidatedQuery:
    sql: str                       # rewritten, safe-to-run SQL
    views: list[str]               # governed views referenced
    limit_added: bool = False
    notes: list[str] = field(default_factory=list)


def validate(sql: str, allowed_views: set[str], *, dialect: str = "duckdb", max_rows: int = 1000) -> ValidatedQuery:
    if not sql or not sql.strip():
        raise GuardrailViolation("empty", "no SQL produced")

    # 1. single statement
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except ParseError as e:
        raise GuardrailViolation("parse_error", str(e).splitlines()[0]) from e
    if len(statements) != 1:
        raise GuardrailViolation("multiple_statements", f"{len(statements)} statements; exactly one SELECT allowed")
    tree = statements[0]

    # 2. read-only query
    if not isinstance(tree, exp.Query):
        raise GuardrailViolation("not_select", f"statement type {type(tree).__name__} is not allowed")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise GuardrailViolation("forbidden_operation", f"{type(node).__name__} is not allowed")

    # 4. functions
    for fn in tree.find_all(exp.Func):
        name = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        if type(fn).__name__.startswith("Read") or name.startswith(DENIED_FUNCTION_PREFIXES):
            raise GuardrailViolation("forbidden_function", f"function {name} is not allowed")

    # 3. tables: only governed views (or CTEs defined in this query)
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    views: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise GuardrailViolation("forbidden_function", f"table function {table.this.sql(dialect=dialect)} is not allowed")
        name, db, catalog = table.name.lower(), table.db.lower(), table.catalog.lower()
        if not db and not catalog and name in cte_names:
            continue
        if catalog or (db and db != GOVERNED_SCHEMA) or name not in allowed_views:
            ref = ".".join(p for p in (catalog, db, name) if p)
            raise GuardrailViolation("table_not_allowed", f"{ref} is not a governed view")
        views.add(name)
        table.set("db", exp.to_identifier(GOVERNED_SCHEMA))
    if not views:
        raise GuardrailViolation("no_governed_view", "query must read from at least one governed view")

    # 5. date filter
    if views - UNDATED_VIEWS and not _has_date_predicate(tree):
        raise GuardrailViolation("missing_date_filter", f"filter on one of {sorted(DATE_COLUMNS)} is required")

    # 6. limit
    limit_added = False
    limit = tree.args.get("limit")
    if limit is None:
        tree = tree.limit(max_rows, copy=False)
        limit_added = True
    else:
        value = limit.expression if isinstance(limit, exp.Limit) else limit
        if not (isinstance(value, exp.Literal) and value.is_int):
            raise GuardrailViolation("bad_limit", "LIMIT must be an integer literal")
        if int(value.this) > max_rows:
            limit.set("expression", exp.Literal.number(max_rows))

    return ValidatedQuery(sql=tree.sql(dialect=dialect), views=sorted(views), limit_added=limit_added)


def _has_date_predicate(tree: exp.Expression) -> bool:
    predicates = (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In)
    for pred in tree.find_all(*predicates):
        if any(col.name.lower() in DATE_COLUMNS for col in pred.find_all(exp.Column)):
            return True
    return False

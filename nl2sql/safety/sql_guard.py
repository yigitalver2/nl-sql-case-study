"""SQL doğrulayıcı.

SQL'i çalıştırmadan önce sqlglot ile sözdizimi ağacına (AST) çevirip denetler:
  1. boş değil, çok uzun değil, ayrıştırılabilir ve tek ifade
  2. yalnızca okuma (SELECT / UNION / EXCEPT / INTERSECT)
  3. yalnızca izin verilen tablolar; sistem tabloları ve tablo fonksiyonları yasak
  4. kişisel veri sütunu (e-posta) hiçbir yoldan okunamaz
  5. tehlikeli fonksiyonlar yasak

Çalıştırılan SQL, doğrulanan orijinal metindir; sqlglot'un yeniden ürettiği
metin değildir.
"""

from __future__ import annotations

import logging

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# sqlglot desteklemediği sözdizimini "Command" olarak ayrıştırırken uyarı basar;
# Command zaten reddedildiği için uyarı kapatılır.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_SQL_LENGTH = 20_000

BASE_TABLES = frozenset(
    {"categories", "customers", "products", "orders", "order_items", "returns"}
)

# Kişisel veri sütunları ve bu sütunları içeren tablolar.
BLOCKED_COLUMNS = frozenset({"email"})
PII_TABLES = frozenset({"customers"})

_ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Except, exp.Intersect)

# Ağacın herhangi bir yerinde görülürse sorgu reddedilir.
_FORBIDDEN_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge,
    exp.Create, exp.Drop, exp.Alter, exp.TruncateTable,
    exp.Command, exp.Pragma, exp.Attach, exp.Detach,
    exp.Transaction, exp.Commit, exp.Rollback,
)

_BLOCKED_FUNCTIONS = frozenset(
    {
        "load_extension", "fts3_tokenizer", "readfile", "writefile", "edit",
        "zeroblob", "randomblob",
    }
)

_ALLOWED_SCHEMAS = frozenset({"", "main", "temp"})


class SQLValidationError(Exception):
    """SQL rejected by the validator.

    code: machine-readable reason.
    retryable: whether asking the model to rewrite the query makes sense.
      False for security rejections (writes, multiple statements, system tables).
    """

    def __init__(self, code: str, message: str, *, retryable: bool):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _fail(code: str, msg: str, retryable: bool) -> SQLValidationError:
    return SQLValidationError(code, msg, retryable=retryable)


def _func_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return (node.name or "").lower()
    return (node.sql_name() or "").lower()


def _owning_select_if_projection_star(star: exp.Star) -> exp.Select | None:
    """`SELECT *` ya da `t.*` ise ait olduğu SELECT'i, COUNT(*) gibi bir
    fonksiyon argümanıysa None döndürür."""
    parent = star.parent
    if isinstance(parent, exp.Column):  # t.*
        parent = parent.parent
    return parent if isinstance(parent, exp.Select) else None


def _direct_source_tables(select: exp.Select) -> set[str]:
    """SELECT'in kendi FROM/JOIN'inde doğrudan geçen tablolar (alt sorgular hariç)."""
    sources = []
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is not None:
        sources.append(from_.this)
    for j in select.args.get("joins") or []:
        sources.append(j.this)
    return {(s.name or "").lower() for s in sources if isinstance(s, exp.Table)}


def _parse_single_statement(sql) -> exp.Expression:
    if not isinstance(sql, str) or not sql.strip():
        raise _fail("EMPTY", "Empty SQL.", True)
    if len(sql) > MAX_SQL_LENGTH:
        raise _fail("TOO_LONG", f"SQL is longer than {MAX_SQL_LENGTH} characters.", True)
    try:
        parsed = sqlglot.parse(sql, read="sqlite")
    except ParseError as e:
        raise _fail("PARSE_ERROR", f"SQL could not be parsed: {e}", True) from e

    statements = [s for s in parsed if s is not None and not isinstance(s, exp.Semicolon)]
    if not statements:
        raise _fail("EMPTY", "Empty SQL.", True)
    if len(statements) > 1:
        raise _fail("MULTIPLE_STATEMENTS", "Only a single SQL statement is allowed.", False)
    return statements[0]


def _check_read_only(tree: exp.Expression) -> None:
    if not isinstance(tree, _ALLOWED_ROOTS):
        raise _fail(
            "NOT_SELECT",
            f"Only read-only SELECT queries are allowed; got: {type(tree).__name__}.",
            False,
        )
    node = next(tree.find_all(*_FORBIDDEN_NODES), None)
    if node is not None:
        raise _fail("NOT_SELECT", f"Forbidden operation inside query: {type(node).__name__}.", False)


def _check_table(t: exp.Table, allowed: set[str], cte_names: set[str]) -> str | None:
    """İzinli gerçek tabloysa adını, sorgunun kendi CTE'siyse None döndürür."""
    name = (t.name or "").lower()
    schema = (t.db or "").lower()
    if not name:
        # pragma_table_info(...), json_each(...) gibi tablo fonksiyonları
        raise _fail("FORBIDDEN_TABLE", "Table-valued functions are not allowed.", False)
    if schema not in _ALLOWED_SCHEMAS:
        raise _fail("FORBIDDEN_TABLE", f"Schema not allowed: {schema}.", False)
    if name.startswith(("sqlite_", "pragma_")):
        raise _fail("FORBIDDEN_TABLE", f"Access to system table is not allowed: {name}.", False)
    if name in cte_names and not schema:
        return None
    if name not in allowed:
        raise _fail(
            "UNKNOWN_TABLE",
            f"Unknown table: {name}. Available tables: {', '.join(sorted(allowed))}.",
            True,
        )
    return name


def _check_tables(tree: exp.Expression, allowed: set[str]) -> set[str]:
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    checked = (_check_table(t, allowed, cte_names) for t in tree.find_all(exp.Table))
    return {name for name in checked if name is not None}


def _check_pii(tree: exp.Expression, tables: set[str]) -> None:
    # Sütun, USING(...) ve takma ad dahil her tanımlayıcı kontrol edilir.
    for ident in tree.find_all(exp.Identifier):
        if (ident.name or "").lower() in BLOCKED_COLUMNS:
            raise _fail("PII_COLUMN", f"Access to personal data column is not allowed: {ident.name}.", True)

    # Kendi FROM/JOIN'inde kişisel veri tablosu olan SELECT'te `*` / `t.*` yasak.
    if not tables & PII_TABLES:
        return
    for star in tree.find_all(exp.Star):
        owner = _owning_select_if_projection_star(star)
        if owner is not None and _direct_source_tables(owner) & PII_TABLES:
            raise _fail(
                "PII_STAR",
                "SELECT * is not allowed on the customers table (it contains email); list columns explicitly.",
                True,
            )


def _check_functions(tree: exp.Expression) -> None:
    for fn in tree.find_all(exp.Func):
        if _func_name(fn) in _BLOCKED_FUNCTIONS:
            raise _fail("FORBIDDEN_FUNCTION", f"Function not allowed: {_func_name(fn)}.", False)


def validate_sql(sql: str, *, allowed_tables: frozenset[str] | set[str] = BASE_TABLES) -> str:
    """SQL'i sırayla denetler; ilk ihlalde SQLValidationError fırlatır, geçerse SQL'i döndürür."""
    tree = _parse_single_statement(sql)
    _check_read_only(tree)
    tables = _check_tables(tree, {t.lower() for t in allowed_tables})
    _check_pii(tree, tables)
    _check_functions(tree)
    return sql.strip()

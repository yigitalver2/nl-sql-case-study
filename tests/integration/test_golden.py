"""Golden test setinin kendisinin doğruluğu."""

import pytest
import sqlglot
from sqlglot import exp

from evaluation.golden import BEHAVIOR_CHECKS, expected_results, load_golden
from nl2sql.db.connection import open_readonly
from nl2sql.safety.sql_guard import validate_sql
from tests.helpers import load_sample_questions

ITEMS = load_golden()
SAMPLES = {s["id"]: s for s in load_sample_questions()}


@pytest.fixture(scope="module")
def conn(dev_db_path):
    c = open_readonly(dev_db_path)
    yield c
    c.close()


def test_set_size_and_coverage():
    own = [i for i in ITEMS if i.id not in SAMPLES]
    assert len(own) >= 25
    levels = {i.level for i in own}
    assert levels == {"kolay", "orta", "zor", "davranış"}
    used_checks = {c for i in ITEMS for c in i.expected_behavior}
    assert used_checks == set(BEHAVIOR_CHECKS)


def test_all_sample_questions_included_verbatim():
    golden = {i.id: i for i in ITEMS}
    for sid, sample in SAMPLES.items():
        assert golden[sid].question == sample["question"]


def _all_sql():
    for item in ITEMS:
        for n, sql in enumerate([item.golden_sql, *item.alt_sql]):
            if sql:
                yield pytest.param(sql, id=f"{item.id}-{n}")


@pytest.mark.parametrize("sql", list(_all_sql()))
def test_golden_sql_passes_validator(sql):
    validate_sql(sql)


@pytest.mark.parametrize("item", [i for i in ITEMS if i.golden_sql], ids=lambda i: i.id)
def test_golden_sql_runs_and_returns_rows(conn, item):
    results = expected_results(conn, item)
    assert results[0], f"{item.id} returned no rows"


@pytest.mark.parametrize(
    "sid", [k for k, v in SAMPLES.items() if "expected_rows" in v]
)
def test_golden_reproduces_sample_answers(conn, sid):
    item = next(i for i in ITEMS if i.id == sid)
    assert expected_results(conn, item)[0] == SAMPLES[sid]["expected_rows"]


def test_ambiguous_items_have_alternatives_or_behavior():
    for item in ITEMS:
        if "ambiguous" in item.tags:
            assert item.alt_sql or item.expected_behavior, item.id


def test_no_group_by_alias_shadows_a_column(dev_db_path):
    """SQLite GROUP BY'da aynı adlı ham sütunu takma ada tercih eder; golden SQL bu tuzağa düşmemeli."""
    conn = open_readonly(dev_db_path)
    try:
        columns = set()
        for table in ("categories", "customers", "products", "orders", "order_items", "returns"):
            columns |= {d[0] for d in conn.execute(f"SELECT * FROM {table} LIMIT 0").description}
    finally:
        conn.close()

    offenders = []
    for item in load_golden():
        for sql in [item.golden_sql, *item.alt_sql]:
            if not sql:
                continue
            for select in sqlglot.parse_one(sql, read="sqlite").find_all(exp.Select):
                aliases = {
                    a.alias for a in select.expressions
                    if isinstance(a, exp.Alias) and not isinstance(a.this, exp.Column)
                }
                group = select.args.get("group")
                for e in group.expressions if group else []:
                    if isinstance(e, exp.Column) and not e.table and e.name in aliases & columns:
                        offenders.append((item.id, e.name))
    assert offenders == []

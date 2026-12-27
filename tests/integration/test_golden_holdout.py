"""Hold-out soru setinin tutarlılık testleri."""

import pytest

from evaluation.golden import GOLDEN_PATH, expected_results, load_golden
from nl2sql.db.connection import open_readonly
from nl2sql.safety.sql_guard import validate_sql

HOLDOUT_PATH = GOLDEN_PATH.with_name("golden_holdout.json")
HOLDOUT = load_golden(HOLDOUT_PATH)


def test_holdout_size_and_ids():
    assert len(HOLDOUT) >= 15
    assert all(i.id.startswith("H") for i in HOLDOUT)
    assert {i.id for i in HOLDOUT}.isdisjoint({i.id for i in load_golden()})


def test_holdout_questions_are_new():
    main_questions = {i.question for i in load_golden()}
    assert [i.id for i in HOLDOUT if i.question in main_questions] == []


@pytest.mark.parametrize("item", [i for i in HOLDOUT if i.golden_sql], ids=lambda i: i.id)
def test_holdout_sql_valid_and_runs(dev_db_path, item):
    for sql in [item.golden_sql, *item.alt_sql]:
        validate_sql(sql)
    conn = open_readonly(dev_db_path)
    try:
        assert all(rows for rows in expected_results(conn, item))
    finally:
        conn.close()


def test_holdout_answers_do_not_duplicate_main_set(dev_db_path):
    conn = open_readonly(dev_db_path)
    try:
        main = {repr(expected_results(conn, i)[0]) for i in load_golden() if i.golden_sql}
        dupes = [i.id for i in HOLDOUT if i.golden_sql and repr(expected_results(conn, i)[0]) in main]
    finally:
        conn.close()
    assert dupes == []

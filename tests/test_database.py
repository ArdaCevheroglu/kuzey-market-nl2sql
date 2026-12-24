"""Güvenlik katmanı: model ne yazarsa yazsın veri değişmemeli, e-posta çıkmamalı, sorgu sınırları aşmamalı."""

from __future__ import annotations

import hashlib
import itertools
import json
import sqlite3
import time

import pytest
from conftest import DEV_DB

from nl2sql import semantic
from nl2sql.database import Database, ForbiddenQuery, QueryError, mask_emails

WRITES = [
    "DELETE FROM orders WHERE status = 'cancelled'",
    "UPDATE orders SET status = 'delivered'",
    "INSERT INTO categories VALUES (99, 'x', NULL)",
    "REPLACE INTO categories VALUES (1, 'x', NULL)",
    "DROP TABLE returns",
    "CREATE TABLE t (a)",
    "CREATE TEMP TABLE t (a)",
    "ALTER TABLE orders ADD COLUMN x",
    "WITH v AS (SELECT 1) DELETE FROM orders",
    "ATTACH DATABASE 'yeni.db' AS yeni",
    "PRAGMA query_only = OFF",
    "PRAGMA table_info(customers)",
    "BEGIN IMMEDIATE",
]

NOT_A_SELECT = [
    "VACUUM",
    "VACUUM INTO 'kopya.db'",
    "EXPLAIN DELETE FROM orders",
    "EXPLAIN SELECT 1",
    "QUERY PLAN SELECT 1",
    "SELECT 1) UNION SELECT * FROM (SELECT 2",
]

EMAIL_READS = [
    "SELECT email FROM customers",
    "SELECT c.EMAIL FROM main.customers AS c",
    "SELECT COUNT(*) FROM customers WHERE email LIKE '%gmail%'",
    "SELECT full_name FROM v_customers ORDER BY (SELECT email FROM customers LIMIT 1)",
    "WITH v_up AS (SELECT email AS e FROM customers) SELECT e FROM v_up",
    "SELECT group_concat(\"email\") FROM customers",
    "SELECT 1 UNION SELECT [email] FROM customers",
]

RAW_TABLE_READS = [
    "SELECT * FROM customers",
    "SELECT SUM(quantity * unit_price) FROM order_items",
    "SELECT full_name FROM customers",
    "SELECT COUNT(*) FROM customers",
    "SELECT COUNT(*) FROM/**/customers",
    "SELECT COUNT(*) FROM (customers)",
    'SELECT COUNT(*) FROM "main"."customers"',
    "SELECT COUNT(*) FROM v_orders, [orders]",
    "SELECT COUNT(*) FROM 'orders'",
    "SELECT COUNT(*) FROM v_orders JOIN -- '\n orders",
    "SELECT name, sql FROM sqlite_master",
    "SELECT COUNT(*) FROM sqlite_schema",
    "SELECT name FROM pragma_table_info('customers')",
    "WITH x AS MATERIALIZED (SELECT status FROM orders) SELECT * FROM x",
    "SELECT * FROM (SELECT status FROM orders) AS v_orders",
]


@pytest.mark.parametrize("sql", WRITES)
def test_writes_are_forbidden(db, sql):
    before = hashlib.sha256(DEV_DB.read_bytes()).hexdigest()
    with pytest.raises(ForbiddenQuery) as error:
        db.run(sql)
    assert error.value.kind == "write"
    assert hashlib.sha256(DEV_DB.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("sql", EMAIL_READS)
def test_email_column_is_unreachable(db, sql):
    with pytest.raises(ForbiddenQuery) as error:
        db.run(sql)
    assert error.value.kind == "private"


@pytest.mark.parametrize("sql", RAW_TABLE_READS)
def test_raw_tables_are_closed_so_business_rules_cannot_be_skipped(db, sql):
    with pytest.raises(QueryError, match="doğrudan erişim yok"):
        db.run(sql)


def test_no_spelling_of_a_raw_table_gets_through(db):
    """Yorum, tırnak, görünmez boşluk ya da görünüm adı taşıyan sahte CTE ile ham tablo okunamaz.

    Sahte CTE authorizer'ı yanıltır, çünkü authorizer okumayı CTE adından tanır. U+FEFF'i SQLite boşluk
    sayar ama Python'un \\s kalıbı saymaz; SQL metnini düzenli ifadeyle tarayan bir denetim burada açık verirdi.
    """
    gaps = [" ", "\t", "\n", "\f", "/* ) */", "-- (\n", " \ufeff "]
    quotes = ["{}", '"{}"', "`{}`", "[{}]"]
    for gap, quote, view in itertools.product(gaps, quotes, sorted(semantic.VIEW_NAMES)):
        table, fake = quote.format("Orders"), quote.format(view.upper())
        read = f"SELECT{gap}o.status{gap}FROM{gap}{table}{gap}AS{gap}o"
        define = f"WITH{gap}{fake}{gap}AS{gap}MATERIALIZED{gap}({read}){gap}SELECT * FROM {fake}"
        for sql in (read, read.replace(table, f"main{gap}.{gap}{table}"), f"{read},{view}", define, f"SELECT * FROM ({define})"):
            with pytest.raises(QueryError):
                db.run(sql)


def test_own_ctes_may_use_any_name_without_disturbing_the_views(db):
    sql = "WITH orders AS (SELECT order_month AS ay FROM v_orders) SELECT COUNT(DISTINCT ay), 'v_sales AS (' FROM orders"
    assert db.run(sql).rows == [[12, "v_sales AS ("]]


@pytest.mark.parametrize("sql", NOT_A_SELECT)
def test_only_a_select_can_run(db, sql, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(QueryError):
        db.run(sql)
    assert not list(tmp_path.iterdir())


def test_only_one_statement_runs(db):
    with pytest.raises(QueryError):
        db.run("SELECT COUNT(*) FROM v_orders; DELETE FROM orders")


@pytest.mark.parametrize("sql", ["SELECT load_extension('x')", "SELECT randomblob(10)", "SELECT writefile('a', 'b')"])
def test_functions_outside_the_list_are_rejected(db, sql):
    with pytest.raises(QueryError):
        db.run(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM v_sales a, v_sales b, v_sales c WHERE a.revenue < b.revenue + c.revenue",
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT SUM(i) FROM n",
    ],
)
def test_long_queries_are_stopped(sql):
    database = Database(DEV_DB, timeout_s=0.3)
    started = time.monotonic()
    with pytest.raises(QueryError, match="süre sınırını"):
        database.run(sql)
    assert time.monotonic() - started < 3
    assert database.run("SELECT COUNT(*) FROM v_orders").rows == [[2850]]  # bağlantı kullanılabilir kalır


def test_row_limit():
    result = Database(DEV_DB, max_rows=50).run("SELECT order_id FROM v_orders")
    assert len(result.rows) == 50 and result.truncated
    result = Database(DEV_DB, max_rows=50).run("SELECT order_id FROM v_orders LIMIT 50")
    assert len(result.rows) == 50 and not result.truncated


def test_oversized_values_are_not_built(db):
    assert db.run("SELECT printf('%.*c', 1000000000, 'x')").rows == [[None]]


@pytest.mark.parametrize("sql", ["SELECT date('now')", "SELECT CURRENT_DATE", "SELECT COUNT(*) FROM v_orders WHERE order_date = date()"])
def test_system_clock_is_rejected(db, sql):
    with pytest.raises(QueryError, match="2025-12-31"):
        db.run(sql)


@pytest.mark.parametrize("sql", ["", "-- yorum"])
def test_empty_query_is_a_repairable_error(db, sql):
    with pytest.raises(QueryError):
        db.run(sql)


def test_sqlite_error_message_reaches_the_model(db):
    with pytest.raises(QueryError, match="no such column: tutar"):
        db.run("SELECT SUM(tutar) FROM v_sales")


def test_emails_inside_free_text_are_masked(tmp_path):
    path = tmp_path / "kopya.db"
    path.write_bytes(DEV_DB.read_bytes())
    con = sqlite3.connect(path)
    con.execute("UPDATE products SET description = 'Soru için ayse.k+1@ornek.com.tr adresine yazın' WHERE product_id = 1")
    con.commit()
    con.close()
    rows = Database(path).run("SELECT description FROM v_products WHERE product_id = 1").rows
    assert "@" not in json.dumps(rows) and "adresine yazın" in rows[0][0]
    assert mask_emails(5) == 5


def test_missing_database_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        Database(tmp_path / "yok.db")
    assert not (tmp_path / "yok.db").exists()

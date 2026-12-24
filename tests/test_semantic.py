"""Görünümler iş kurallarını doğru taşıyor mu? Her kural ham tablolarla ayrıca hesaplanıp karşılaştırılır."""

from __future__ import annotations

import sqlite3

import pytest

from nl2sql import semantic
from nl2sql.database import Database
from nl2sql.prompt import build_system_prompt

REVENUE = "ROUND(SUM(i.quantity * i.unit_price - i.discount_amount), 2)"
SALES = "FROM order_items i JOIN orders o USING (order_id) WHERE o.status <> 'cancelled'"


@pytest.fixture(params=["dev", "shadow"])
def pair(request, shadow_db):
    """(korumalı bağlantı, ham bağlantı): kurallar iki veritabanında da sınanır."""
    from conftest import DEV_DB

    path = DEV_DB if request.param == "dev" else shadow_db
    raw = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    yield Database(path), lambda sql: [list(row) for row in raw.execute(sql)]
    raw.close()


def test_views_have_exactly_the_documented_columns(pair):
    db, _ = pair
    for view in semantic.VIEWS:
        assert db.run(f"SELECT * FROM {view.name} LIMIT 1").columns == list(view.columns)


def test_revenue_excludes_cancelled_orders_and_ignores_returns(pair):
    db, raw = pair
    assert db.run("SELECT ROUND(SUM(revenue), 2) FROM v_sales").rows == raw(f"SELECT {REVENUE} {SALES}")


def test_every_order_line_is_either_sold_or_cancelled(pair):
    db, raw = pair
    cancelled = db.run("SELECT ROUND(SUM(amount), 2), COUNT(*) FROM v_cancelled_items").rows
    assert cancelled == raw(f"SELECT {REVENUE}, COUNT(*) {SALES.replace('<>', '=')}")
    assert cancelled[0][1] + db.run("SELECT COUNT(*) FROM v_sales").rows[0][0] == raw("SELECT COUNT(*) FROM order_items")[0][0]


def test_partial_returns_do_not_duplicate_revenue(pair):
    db, raw = pair
    refunds = raw(
        "SELECT ROUND(SUM(r.refund_amount), 2) FROM returns r JOIN order_items i USING (order_item_id) "
        "JOIN orders o USING (order_id) WHERE o.status <> 'cancelled'"
    )
    assert db.run("SELECT ROUND(SUM(refund_amount), 2) FROM v_sales").rows == refunds
    assert db.run("SELECT COUNT(*) FROM v_sales").rows == raw(f"SELECT COUNT(*) {SALES}")


def test_months_follow_turkish_time(pair):
    db, raw = pair
    in_turkey = "SELECT strftime('%Y-%m', order_ts, '+3 hours') AS m, COUNT(*) FROM orders GROUP BY m ORDER BY m"
    in_utc = "SELECT strftime('%Y-%m', order_ts) AS m, COUNT(*) FROM orders GROUP BY m ORDER BY m"
    rows = db.run("SELECT order_month, COUNT(*) FROM v_orders GROUP BY 1 ORDER BY 1").rows
    assert rows == raw(in_turkey) and rows != raw(in_utc)


def test_deleted_customers_are_flagged_and_their_orders_kept(pair):
    db, raw = pair
    assert db.run("SELECT COUNT(*) FROM v_customers WHERE is_deleted = 0").rows == raw("SELECT COUNT(*) FROM customers WHERE is_deleted = 0")
    assert db.run("SELECT COUNT(*) FROM v_orders").rows == raw("SELECT COUNT(*) FROM orders")


def test_category_tree_covers_every_level(shadow_db):
    db = Database(shadow_db)
    inside = lambda name: {row[0] for row in db.run(f"SELECT category_id FROM v_category_tree WHERE ancestor = '{name}'").rows}
    assert 90 in inside("Elektronik") and 90 in inside("Telefon")  # Elektronik > Telefon > Telefon Kılıfı
    assert inside("Telefon Kılıfı") == {90}
    assert db.run("SELECT DISTINCT main_category FROM v_products WHERE category_id = 90").rows == [["Elektronik"]]
    assert db.run("SELECT * FROM v_categories WHERE category_id = 90").rows == [[90, "Telefon Kılıfı", "Telefon", "Elektronik"]]
    assert db.run("SELECT COUNT(*), COUNT(parent_category) FROM v_categories").rows == [[14, 9]]


def test_category_cycle_does_not_hang(shadow_db, tmp_path):
    path = tmp_path / "dongu.db"
    path.write_bytes(shadow_db.read_bytes())
    con = sqlite3.connect(path)
    con.execute("UPDATE categories SET parent_id = 90 WHERE name = 'Elektronik'")
    con.commit()
    con.close()
    assert Database(path).run("SELECT COUNT(*) FROM v_category_tree").rows[0][0] > 0


def test_every_city_spelling_maps_to_one_name(pair):
    db, raw = pair
    listed = [row[0] for row in db.run("SELECT DISTINCT city FROM v_customers WHERE city IS NOT NULL").rows]
    assert len({semantic.fold(city) for city in listed}) == len(listed)
    assert set(listed) <= set(semantic.PROVINCES)
    known = "SELECT COUNT(*) FROM customers WHERE TRIM(COALESCE(city, '')) <> ''"
    assert db.run("SELECT COUNT(*) FROM v_customers WHERE city IS NOT NULL").rows == raw(known)


def test_city_names():
    assert len(semantic.PROVINCES) == len(set(semantic.PROVINCES)) == 81
    names = semantic.city_names([(" ISTANBUL", 3), ("Eskisehir", 9), ("Eskişehir", 7), ("", 2), ("Lefkoşa", 4), ("lefkosa", 1), ("O'Neil", 1)])
    assert names == {
        " ISTANBUL": "İstanbul",
        "Eskisehir": "Eskişehir",  # yanlış yazım daha sık olsa da il listesindeki yazım alınır
        "Eskişehir": "Eskişehir",
        "": None,
        "Lefkoşa": "Lefkoşa",
        "lefkosa": "Lefkoşa",
        "O'Neil": "O'Neil",
    }
    assert "'O''Neil'" in semantic.city_sql({"o'neil": "O'Neil"})


def test_text_search_ignores_case_and_turkish_letters(pair):
    db, raw = pair
    expected = raw("SELECT COUNT(*) FROM products WHERE name LIKE '%Çaydanlık%' OR name LIKE '%ÇAYDANLIK%'")
    assert expected[0][0] > 1
    for spelling in ("çaydanlık", "ÇAYDANLIK", "caydanlik", "Çaydanlık"):
        assert db.run(f"SELECT COUNT(*) FROM v_products WHERE product_name LIKE '%{spelling}%'").rows == expected


@pytest.mark.parametrize(
    "condition",
    [
        "LOWER(o.customer_name) = LOWER('selin öztürk')",
        "UPPER(o.customer_name) = 'SELİN ÖZTÜRK'",
        "LOWER(TRIM(o.customer_name)) = 'selin öztürk'",
        "LOWER(o.customer_name) LIKE LOWER('%selin öztürk%')",
        "o.customer_name LIKE 'Selin Öztürk'",
        "LOWER(o.customer_name) IN ('selin öztürk', LOWER('Olmayan Kişi'))",
        "NOT LOWER(o.customer_name) <> LOWER('Selin Öztürk')",
        "o.order_id NOT IN (SELECT order_id FROM v_orders WHERE LOWER(customer_name) NOT IN ('SELİN ÖZTÜRK'))",
    ],
)
def test_names_are_found_however_the_model_compares_them(pair, condition):
    """SQLite'ın LOWER fonksiyonu Ö, Ü, İ harflerini çevirmez; olduğu gibi bırakılsa bu aramalar boş dönerdi."""
    db, raw = pair
    expected = raw("SELECT COUNT(*) FROM orders JOIN customers USING (customer_id) WHERE full_name = 'Selin Öztürk'")
    assert expected[0][0] > 0
    assert db.run(f"SELECT COUNT(*) FROM v_orders o WHERE {condition}").rows == expected


def test_text_search_keeps_special_characters_literal():
    assert semantic.fix_text_search("LOWER(x) = '%50_'") == "(x GLOB '%50_')"
    assert semantic.fix_text_search("x LIKE 'a[1]*%'") == "x GLOB '[aAâÂ][[]1][*]*'"
    assert semantic.fix_text_search("x LIKE 'O''N_'") == "x GLOB '[oOöÖ]''[nN]?'"


@pytest.mark.parametrize(
    "sql", ["x LIKE '10!%' ESCAPE '!'", "x LIKE '%' || y || '%'", "LOWER(x) = LOWER(y)", "LOWER(x) IN (SELECT y FROM z)", "SELECT LOWER('A')"]
)
def test_searches_that_cannot_be_converted_are_left_as_written(sql):
    assert semantic.fix_text_search(sql) == sql


def test_expand_adds_only_the_needed_views():
    sql = semantic.expand("SELECT COUNT(*) FROM v_sales")
    assert sql.index("v_customers AS (") < sql.index("v_orders AS (") < sql.index("v_sales AS (") and "v_products AS (" not in sql
    merged = semantic.expand("with recursive x as (SELECT 1 FROM v_orders) SELECT * FROM x")
    assert merged.count("WITH RECURSIVE") == 1 and merged.endswith("x as (SELECT 1 FROM v_orders) SELECT * FROM x")
    assert semantic.expand("SELECT 1") == "SELECT 1"


def test_reported_sql_runs_in_plain_sqlite(pair):
    db, raw = pair
    result = db.run("SELECT c.city, COUNT(*) FROM v_customers c JOIN v_orders o ON o.customer_id = c.customer_id GROUP BY 1 ORDER BY 2 DESC, 1")
    assert raw(result.sql) == result.rows


def test_main_year_is_where_most_orders_are(shadow_db):
    profile = Database(shadow_db).profile
    assert (profile.last_day, profile.main_year) == ("2026-01-01", "2025")


def test_free_text_does_not_reach_the_prompt():
    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE categories (category_id, name, parent_id);
        CREATE TABLE customers (city);
        CREATE TABLE orders (order_ts, coupon_code, status);
        CREATE TABLE returns (reason);
        INSERT INTO returns VALUES ('Müşteri uzun uzun derdini anlatmış ve telefon numarasını bırakmış');
        INSERT INTO customers VALUES ('ANKARA'), ('Şehir alanına yazılmış, şehir adı olamayacak kadar uzun bir metin');
        """
    )
    profile = semantic.read_profile(con)
    assert profile.reasons == [] and profile.first_day == "" and profile.main_year == ""
    prompt = build_system_prompt(profile, [])
    assert "- Şehirler: Ankara\n" in prompt and "derdini" not in prompt and "olamayacak kadar" not in prompt

"""Hata vermeden yanlış sayı döndüren sorgular fark ediliyor mu? Gereksiz uyarı çıkıyor mu?"""

from __future__ import annotations

import pytest

from nl2sql.prompt import ExampleStore
from nl2sql.review import find_problems

VALUES = ["Moda", "Kitap", "Ev & Yaşam", "İzmir", "İstanbul", "Muş", "Kars", "Aydın", "KASIM20"]


def problems(question: str, sql: str) -> str:
    return " ".join(find_problems(question, sql, VALUES))


@pytest.mark.parametrize(
    ("question", "sql", "missing"),
    [
        ("Moda kategorisinde kaç ürün var?", "SELECT COUNT(*) FROM v_products", "'Moda'"),
        ("Moda kategorisinde kaç ürün var?", "SELECT COUNT(*) FROM v_products WHERE main_category = 'Moda'", ""),
        ("Ev & Yaşam cirosu", "SELECT SUM(revenue) FROM v_sales", "'Ev & Yaşam'"),
        ("kitapların cirosu", "SELECT SUM(revenue) FROM v_sales", "'Kitap'"),
        ("izmirli müşterilerin cirosu", "SELECT SUM(revenue) FROM v_sales", "'İzmir'"),
        ("istanbuldaki siparişler", "SELECT COUNT(*) FROM v_orders", "'İstanbul'"),
        ("İstanbul'daki siparişler", "SELECT COUNT(*) FROM v_orders WHERE city = 'İstanbul'", ""),
        ("kasım20 kaç siparişte kullanıldı?", "SELECT COUNT(*) FROM v_orders", "'KASIM20'"),
        ("2024 ve 2025 cirosu", "SELECT SUM(revenue) FROM v_sales WHERE order_month LIKE '2025-%'", "'2024'"),
        ("Roman 2025 kaç adet sattı?", "SELECT 1 FROM v_products WHERE product_name LIKE '%Roman 2025%'", ""),
        # Muş, Kars ve Aydın bu sözcüklerin içinde geçer ama şehir olarak sorulmamıştır
        ("Müşterilerin sipariş sayısını karşılaştır, aydınlatma hariç", "SELECT COUNT(*) FROM v_orders", ""),
    ],
)
def test_conditions_named_in_the_question_are_looked_up_in_the_query(question, sql, missing):
    found = problems(question, sql)
    assert missing in found if missing else not found


def test_all_problems_are_reported_together():
    found = find_problems("2025'te İzmir'de satışta kaç ürün var?", "SELECT COUNT(*) FROM v_products", VALUES)
    assert len(found) == 3


@pytest.mark.parametrize(
    "question",
    ["Kasım'da kaç farklı müşteri sipariş verdi?", "Kaç kişi kupon kullandı?", "Şehirlere göre müşteri sayıları", "En çok müşterimiz hangi şehirde?"],
)
def test_customer_counts_must_say_what_happens_to_deleted_accounts(question):
    counted = "SELECT COUNT(DISTINCT customer_id) FROM v_orders"
    assert "is_deleted" in problems(question, counted)
    assert not problems(question, f"{counted} WHERE customer_id IN (SELECT customer_id FROM v_customers WHERE is_deleted = 0)")
    assert not problems("Müşteriler en çok ne aldı?", counted)


@pytest.mark.parametrize("question", ["Satışta kaç ürün var?", "Satıştaki en ucuz ürün?", "Kaç aktif ürün var?", "Artık satılmayan ürünlerin cirosu?"])
def test_products_on_sale_are_filtered_by_is_active(question):
    assert "is_active" in problems(question, "SELECT COUNT(*) FROM v_products")
    assert not problems(question, "SELECT COUNT(*) FROM v_products WHERE is_active = 1")


@pytest.mark.parametrize("question", ["Hiç satılmamış ürünler?", "Hiç iade yapmayan şehir?", "En az satan ürün hangisi?", "En az sipariş veren kim?"])
def test_items_without_any_record_must_be_included(question):
    inner_join = "SELECT p.product_name FROM v_sales s JOIN v_products p ON p.product_id = s.product_id GROUP BY p.product_id ORDER BY SUM(s.quantity) LIMIT 1"
    assert "NOT EXISTS" in problems(question, inner_join)
    assert not problems(question, inner_join.replace(" JOIN", " LEFT JOIN"))
    assert not problems("En az 3 sipariş veren şehirler?", inner_join)  # "en az" burada alt sınır


@pytest.mark.parametrize(
    ("sql", "useless"),
    [
        ("WITH t AS (SELECT SUM(ciro) AS x FROM u ORDER BY ciro DESC LIMIT 5) SELECT ROUND(100 * x, 2) FROM t", True),
        ("SELECT ROUND(100.0 * SUM(revenue) / 7, 2) AS x FROM v_sales ORDER BY revenue DESC LIMIT 10", True),
        ("SELECT SUM(ciro) FROM (SELECT SUM(revenue) AS ciro FROM v_sales GROUP BY product_id ORDER BY ciro DESC LIMIT 5)", False),
        ("SELECT product_id, SUM(quantity) AS n FROM v_sales GROUP BY product_id ORDER BY SUM(quantity) DESC LIMIT 5", False),
        ("SELECT c.city, (SELECT COUNT(*) FROM v_orders o WHERE o.city = c.city) AS n FROM v_customers c ORDER BY n DESC LIMIT 5", False),
        ("SELECT order_date, SUM(revenue) OVER (ORDER BY order_date) FROM v_sales ORDER BY order_date LIMIT 5", False),
        ("SELECT SUM(revenue) FROM v_sales LIMIT 1", False),
    ],
)
def test_limit_on_a_total_has_no_effect(sql, useless):
    assert ("LIMIT etkisizdir" in problems("İlk 5 ürünün payı?", sql)) is useless


def test_filters_in_a_left_join_condition_do_not_filter():
    sql = "SELECT p.product_name FROM v_products p LEFT JOIN v_sales s ON s.product_id = p.product_id {} GROUP BY p.product_id"
    assert "WHERE'e taşı" in problems("En az satan ürün?", sql.format("AND p.is_active = 1"))
    assert not problems("En az satan ürün?", sql.format("WHERE p.is_active = 1"))


def test_breakdowns_use_the_direct_category_unless_main_is_asked():
    grouped = "SELECT main_category, SUM(revenue) FROM v_sales JOIN v_products USING (product_id) {} GROUP BY 1"
    assert "category kullan" in problems("Kategorilere göre ciro?", grouped.format(""))
    assert not problems("Ana kategorilere göre ciro?", grouped.format(""))
    assert not problems("Moda ve Kitap kategorilerinin cirosu?", grouped.format("WHERE main_category IN ('Moda', 'Kitap')"))


def test_customers_sharing_a_name_must_not_be_merged():
    question = "Selin Öztürk ne kadar harcadı?"
    merged = "SELECT SUM(s.revenue) FROM v_sales s WHERE s.customer_name LIKE '%Selin Öztürk%'"
    assert "customer_id" in problems(question, merged)
    assert "customer_id" in problems(question, "SELECT SUM(revenue) FROM v_sales WHERE LOWER(customer_name) = 'selin öztürk'")
    assert "ad ve şehri" in problems(question, f"{merged} GROUP BY s.customer_id")
    joined = "SELECT c.city, SUM(s.revenue) FROM v_sales s JOIN v_customers c ON c.customer_id = s.customer_id WHERE c.full_name = 'Selin Öztürk'"
    assert "customer_id" in problems(question, joined)
    assert not problems(question, f"{joined} GROUP BY c.customer_id")
    assert not problems("Selin Öztürk'ün siparişleri?", "SELECT city, order_date FROM v_orders WHERE customer_name = 'Selin Öztürk'")
    assert not problems("Selin Öztürk adında biri var mı?", "SELECT COUNT(*) FROM v_customers WHERE full_name = 'Selin Öztürk'")


def test_the_prompt_examples_pass_the_review(db):
    for example in ExampleStore().queries:
        assert not find_problems(example["question"], example["sql"], db.profile.filter_values), example["question"]

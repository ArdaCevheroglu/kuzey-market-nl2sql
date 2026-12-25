"""Hata vermeden yanlış sayı döndüren sorgular fark ediliyor mu? Gereksiz uyarı çıkıyor mu?"""

from __future__ import annotations

import pytest

from nl2sql.prompt import ExampleStore
from nl2sql.review import asks_for_one, find_problems, unasked_amounts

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


def test_refunds_are_subtracted_only_from_net_revenue():
    gross, net = "SELECT SUM(revenue) FROM v_sales", "SELECT SUM(revenue - refund_amount) FROM v_sales"
    assert "iadeler düşülmez" in problems("Silinmiş müşterilerin toplam cirosu?", net) and not problems("Toplam ciro?", gross)
    assert "Net ciro" in problems("Aylık net ciromuz?", gross) and not problems("Aylık net ciromuz?", net)
    assert not problems("İadeler düşülünce ciro ne kadar?", net)


def test_customers_who_ordered_are_not_mixed_with_those_who_never_did():
    never_returned = "SELECT COUNT(*) FROM v_customers WHERE is_deleted = 0 AND customer_id NOT IN (SELECT customer_id FROM v_returns)"
    assert "Sipariş vermiş olma" in problems("Sipariş verip hiç iade yapmamış kaç müşterimiz var?", never_returned)
    assert not problems("Hiç iade yapmamış kaç müşterimiz var?", never_returned)
    ordered = f"{never_returned} AND customer_id IN (SELECT customer_id FROM v_orders)"
    assert not problems("Sipariş verip hiç iade yapmamış kaç müşterimiz var?", ordered)


def test_shares_keep_sales_with_an_unknown_city_in_the_total():
    share = "SELECT city, 100.0 * SUM(revenue) / SUM(SUM(revenue)) OVER () AS pay FROM v_sales {} GROUP BY city"
    assert "paydadan düşer" in problems("Şehirlerin cirodaki payı?", share.format("WHERE city IS NOT NULL"))
    assert not problems("Şehirlerin cirodaki payı?", share.format(""))
    whole = "SELECT city, 100.0 * SUM(revenue) / (SELECT SUM(revenue) FROM v_sales) FROM v_sales WHERE city IS NOT NULL GROUP BY city"
    assert not problems("Şehirlerin cirodaki payı?", whole)


def test_the_category_tree_must_be_filtered_when_joined():
    joined = "SELECT {} FROM v_sales s JOIN v_products p ON p.product_id = s.product_id JOIN v_category_tree t ON t.category_id = p.category_id {}"
    share = "SUM(CASE WHEN t.ancestor = 'Moda' THEN s.revenue ELSE 0 END) / SUM(s.revenue)"
    assert "satırlar çoğalır" in problems("Moda cirosunun payı?", joined.format(share, "WHERE p.main_category = 'Moda'"))
    assert not problems("Moda ve Kitap cirosu?", joined.format("SUM(s.revenue)", "WHERE t.ancestor IN ('Moda', 'Kitap')"))
    subquery = "SELECT COUNT(*) FROM v_products WHERE category_id IN (SELECT category_id FROM v_category_tree WHERE ancestor = 'Moda')"
    assert not problems("Moda kategorisinde kaç ürün var?", subquery)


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


@pytest.mark.parametrize(
    "condition",
    ["order_month BETWEEN '2025-01' AND '2025-12'", "order_date BETWEEN '2025-01-01' AND '2025-12-31'", "order_month LIKE '2025-%'",
     "substr(order_date, 1, 4) = '2025'", "strftime('%Y', order_date)='2025'", "order_month GLOB '2025*'"],
)  # fmt: skip
def test_a_year_nobody_asked_for_is_questioned(condition):
    sql = f"SELECT AVG(shipping_fee) FROM v_orders WHERE {condition}"
    assert "Yıl koşulunu kaldır" in problems("Ortalama kargo ücreti ne kadar?", sql)
    for period in ("2025'te", "Bu yıl", "Aylara göre", "Hangi ayda", "Mart ayında", "28 Kasım'da", "Son 12 ayda", "Her çeyrekte"):
        assert not problems(f"{period} ortalama kargo ücreti ne kadar?", sql)
    assert problems("Aydın'da ayrı ayrı müşterilerin bugüne kadarki kargo ücreti?", sql.replace("WHERE", "WHERE city = 'Aydın' AND"))


def test_a_month_without_a_year_may_be_filtered_by_year():
    for condition in ("order_month = '2025-03'", "order_month BETWEEN '2025-01' AND '2025-06'", "order_date >= '2025-12-01'"):
        assert not problems("Mart ayında kaç sipariş var?", f"SELECT COUNT(*) FROM v_orders WHERE {condition}")


def test_past_sales_are_not_limited_to_active_products_or_customers():
    active = "SELECT p.product_name, SUM(s.quantity) AS n FROM v_sales s JOIN v_products p USING (product_id) WHERE p.is_active = 1 GROUP BY 1"
    assert "satıştan kalkmış ürünler" in problems("En çok satan 3 ürün?", active)
    assert not problems("Satıştaki ürünlerden en çok satan 3 tanesi?", active)
    assert not problems("Kaç ürünümüz var?", "SELECT COUNT(*) FROM v_products WHERE is_active = 1")

    not_deleted = "SELECT s.city, SUM(s.revenue) AS ciro FROM v_sales s JOIN v_customers c USING (customer_id) WHERE c.is_deleted = 0 GROUP BY 1"
    assert "is_deleted koşulunu kaldır" in problems("Şehirlere göre ciro?", not_deleted)
    assert not problems("Hesabını silmemiş müşterilerin şehirlere göre cirosu?", not_deleted)
    assert not problems("Kaç kullanıcımız var?", "SELECT COUNT(*) FROM v_customers WHERE is_deleted = 0")
    for wording in ("Halen sattığımız", "Mevcut", "Satışı devam eden", "Pasifler hariç"):
        assert not problems(f"{wording} ürünlerden en çok satan 3 tanesi?", active)


def test_averages_are_taken_over_the_unit_that_was_asked():
    assert "kalem ortalamasını" in problems("Aylık ortalama ciro?", "SELECT order_month, AVG(revenue) AS x FROM v_sales GROUP BY order_month")
    assert "kalem ortalamasını" in problems("Kitap siparişlerinde ortalama adet?", "SELECT AVG(s.quantity) FROM v_products p JOIN v_sales s USING (product_id)")
    per_month = "SELECT AVG(revenue) FROM (SELECT SUM(revenue) AS revenue FROM v_sales GROUP BY order_month)"
    assert not problems("Aylık ortalama ciro?", per_month)


@pytest.mark.parametrize(
    ("sql", "wrong"),
    [
        ("SELECT COUNT(*) AS siparis_sayisi, SUM(revenue) AS ciro FROM v_sales", True),
        ("SELECT o.city, COUNT(o.order_id) AS siparis_sayisi, SUM(s.revenue) AS ciro FROM v_orders o "
         "JOIN v_sales s ON o.order_id = s.order_id GROUP BY o.city", True),
        ("SELECT COUNT(*) AS iadeli_siparis_sayisi FROM v_returns", True),
        ("SELECT COUNT(order_id) AS iptal_siparis FROM v_cancelled_items", True),
        ("SELECT ROUND(1.0 * SUM(s.quantity) / COUNT(*), 2) AS ortalama FROM v_sales s", True),
        ("SELECT ROUND(SUM(revenue) / COUNT(order_id), 2) AS ortalama_sepet FROM v_sales", True),
        ("SELECT COUNT(DISTINCT order_id) AS siparis_sayisi, SUM(revenue) / COUNT(DISTINCT order_id) AS sepet FROM v_sales", False),
        ("SELECT (SELECT COUNT(*) FROM v_orders) AS siparis_sayisi, (SELECT SUM(revenue) FROM v_sales) AS ciro", False),
        ("SELECT COUNT(*) AS siparis_sayisi, SUM(tutar) AS ciro FROM (SELECT SUM(revenue) AS tutar FROM v_sales GROUP BY order_id)", False),
        ("WITH a AS (SELECT city, COUNT(*) AS siparis FROM v_orders GROUP BY city) SELECT a.siparis FROM a JOIN v_sales s ON s.city = a.city", False),
        ("SELECT COUNT(*) AS siparis_sayisi FROM v_orders WHERE order_id IN (SELECT order_id FROM v_sales WHERE quantity > 3)", False),
        ("SELECT COUNT(*) AS satir_sayisi FROM v_sales", False),
        ("SELECT ROUND(1.0 * SUM(quantity) / COUNT(*), 2) AS kayit_basina_iade FROM v_returns", False),
    ],
)
def test_order_lines_are_not_counted_as_orders(sql, wrong):
    """v_sales'te satır başına bir kalem vardır: Kasım'da 351 siparişin 594 kalemi, sipariş sayısı diye gösterilmişti."""
    assert bool(problems("Sipariş sayısı ve ciro nedir?", sql)) == wrong


@pytest.mark.parametrize(
    ("question", "sql"),
    [
        ("Toplam kaç sipariş kalemi satıldı?", "SELECT COUNT(*) AS siparis_kalemi_sayisi FROM v_sales"),
        ("Siparişlerde toplam kaç satır var?", "SELECT COUNT(*) AS siparis_satiri FROM v_sales"),
        ("Ortalama kalem tutarı ne kadar?", "SELECT ROUND(AVG(revenue), 2) AS ortalama FROM v_sales"),
    ],
)
def test_lines_are_counted_when_the_question_asks_for_lines(question, sql):
    assert not problems(question, sql)


@pytest.mark.parametrize(
    "sql, empty",
    [
        ("SELECT COUNT(*) AS iptal, SUM(s.revenue) AS tutar FROM v_orders o JOIN v_sales s ON s.order_id = o.order_id WHERE o.status = 'cancelled'", True),
        ("SELECT SUM(s.revenue) AS tutar FROM v_sales s JOIN v_orders o ON o.order_id = s.order_id AND o.status = 'cancelled'", True),
        ("SELECT SUM(revenue) AS tutar FROM v_sales WHERE order_id IN (SELECT order_id FROM v_orders WHERE status = 'cancelled')", True),
        ("SELECT SUM(c.amount) AS tutar FROM v_orders o JOIN v_cancelled_items c ON c.order_id = o.order_id WHERE o.status = 'cancelled'", False),
        ("SELECT (SELECT SUM(revenue) FROM v_sales) AS ciro, (SELECT COUNT(*) FROM v_orders WHERE status = 'cancelled') AS iptal", False),
        ("SELECT SUM(revenue) AS ciro FROM v_sales WHERE order_id NOT IN (SELECT order_id FROM v_orders WHERE status = 'cancelled')", False),
        ("SELECT COUNT(*) AS iptal FROM v_orders WHERE customer_id IN (SELECT customer_id FROM v_sales) AND status = 'cancelled'", False),
        ("SELECT o.city, SUM(o.status = 'cancelled') AS iptal FROM v_orders o LEFT JOIN v_sales s ON s.order_id = o.order_id GROUP BY o.city", False),
    ],
)
def test_cancelled_orders_are_not_looked_up_in_sales(sql, empty):
    assert ("v_cancelled_items'tan al" in problems("Kaç sipariş iptal edildi, tutarı ne kadar?", sql)) is empty


BY_LINE = "ON r.order_item_id = s.order_item_id"


@pytest.mark.parametrize(
    "sql, repeated",
    [
        (f"SELECT s.city, ROUND(SUM(s.revenue - COALESCE(r.refund_amount, 0)), 2) AS net FROM v_sales s LEFT JOIN v_returns r {BY_LINE} GROUP BY 1", True),
        (f"SELECT 100.0 * SUM(r.quantity) / SUM(s.quantity) AS oran FROM v_sales s LEFT JOIN v_returns r {BY_LINE}", True),
        ("SELECT SUM(s.revenue) AS ciro FROM v_returns r JOIN v_sales AS s USING (order_item_id)", True),
        ("SELECT SUM(revenue - refund_amount) AS net FROM v_sales", False),
        (f"SELECT SUM(r.refund_amount) AS iade, SUM(r.quantity) AS adet FROM v_returns r JOIN v_sales s {BY_LINE}", False),
        (f"SELECT AVG(julianday(r.return_date) - julianday(s.order_date)) AS gun FROM v_returns r JOIN v_sales s {BY_LINE}", False),
        (
            "SELECT SUM(s.revenue - COALESCE(r.iade, 0)) AS net FROM v_sales s LEFT JOIN "
            f"(SELECT order_item_id, SUM(refund_amount) AS iade FROM v_returns GROUP BY order_item_id) r {BY_LINE}",
            False,
        ),
        ("SELECT (SELECT SUM(revenue) FROM v_sales) - (SELECT SUM(refund_amount) FROM v_returns) AS net", False),
    ],
)
def test_sales_are_not_summed_once_per_return(sql, repeated):
    assert ("v_returns'e bağlanma" in problems("Aylara göre net ciro ve iade oranı?", sql)) is repeated


def test_a_share_of_all_customers_includes_those_who_never_ordered():
    buyers = "SELECT 100.0 * SUM(n > 1) / COUNT(*) FROM (SELECT customer_id, COUNT(*) AS n FROM v_orders GROUP BY 1) JOIN v_customers c USING (customer_id) {}"
    assert "bütün müşterilerdir" in problems("Müşterilerimizin yüzde kaçı iki kez alışveriş etti?", buyers.format("WHERE is_deleted = 0"))
    assert not problems("Sipariş veren müşterilerin yüzde kaçı iki kez alışveriş etti?", buyers.format("WHERE is_deleted = 0"))
    everyone = "SELECT 100.0 * SUM(is_deleted) / COUNT(*) FROM v_customers"
    assert not problems("Müşterilerin yüzde kaçı hesabını silmiş?", everyone)


@pytest.mark.parametrize(
    ("question", "one"),
    [
        ("Ankara'da en çok hangi kategoriden alışveriş yapılmış?", True),
        ("2025'te en düşük cirolu ay hangisi?", True),
        ("En çok harcayan müşterimiz kim?", True),
        ("En çok satan 5 ürün hangisi?", False),
        ("En çok satan üç ürün hangisi?", False),
        ("En çok satan ürünler hangileri?", False),
        ("En çok hangi ürünler satılıyor?", False),
        ("Her ay en çok satan ürün hangisi?", False),
        ("Şehirlere göre en çok satan ürün hangisi?", False),
        ("Hangi ürünün fiyatı 100 TL?", False),
    ],
)
def test_questions_that_ask_for_a_single_record(question, one):
    assert asks_for_one(question) is one


def test_filters_in_a_left_join_condition_do_not_filter():
    sql = "SELECT p.product_name FROM v_products p LEFT JOIN v_sales s ON s.product_id = p.product_id {} GROUP BY p.product_id"
    assert "WHERE'e taşı" in problems("En az satan ürün?", sql.format("AND p.is_active = 1"))
    assert not problems("En az satan ürün?", sql.format("WHERE p.is_active = 1"))


@pytest.mark.parametrize(
    ("question", "sql", "wrong"),
    [
        (
            "Aynı gün iki sipariş veren kaç müşteri var?",
            "SELECT COUNT(*) FROM (SELECT customer_id FROM v_orders GROUP BY customer_id, order_date HAVING COUNT(*) > 1)",
            True,
        ),
        (
            "Aynı gün iki sipariş veren kaç müşteri var?",
            "WITH g AS (SELECT customer_id, order_date FROM v_orders GROUP BY order_date, customer_id HAVING COUNT(*) > 1) SELECT COUNT(*) FROM g",
            True,
        ),
        (
            "Aynı gün iki sipariş veren kaç müşteri var?",
            "SELECT COUNT(DISTINCT customer_id) FROM (SELECT customer_id FROM v_orders GROUP BY customer_id, order_date HAVING COUNT(*) > 1)",
            False,
        ),
        ("İki sipariş veren kaç müşteri var?", "SELECT COUNT(*) FROM (SELECT customer_id FROM v_orders GROUP BY customer_id HAVING COUNT(*) = 2)", False),
        ("Şehirlere göre kaç müşteri var?", "SELECT city, COUNT(*) FROM v_customers WHERE is_deleted = 0 GROUP BY city", False),
    ],
)
def test_groups_are_not_counted_as_customers(question, sql, wrong):
    assert ("COUNT(DISTINCT" in problems(question, sql)) is wrong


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


@pytest.mark.parametrize(
    "condition",
    ["customer_name IN (SELECT full_name FROM v_customers WHERE is_deleted = 1)", "EXISTS (SELECT 1 FROM v_customers c WHERE c.full_name = s.customer_name)"],
)
def test_customers_are_matched_by_id_not_by_name(condition):
    found = problems("Hesabını silmiş müşterilerin cirosu?", f"SELECT SUM(revenue) FROM v_sales s WHERE {condition}")
    assert "adla eşleştirme" in found and "ile grupla" not in found  # soru toplam istiyor, kişi listesi değil


@pytest.mark.parametrize(
    ("question", "unasked"),
    [
        ("Toplam cirodaki payı en yüksek 3 şehir hangileri, payları yüzde kaç?", ["ciro"]),
        ("Cironun yüzde kaçı hangi şehirden geliyor?", ["ciro"]),
        ("Şehirlerin cirosu ve toplam içindeki payı nedir?", []),
        ("Hangi şehre kaç TL sattık, toplamın yüzde kaçı?", []),
        ("Satışlar nasıl gidiyor?", []),  # yüzde istenmiyor, ciro cevabın kendisi
        ("Şehirlere göre satış ne kadar, payı nedir?", []),
    ],
)
def test_an_amount_next_to_a_share_is_questioned_unless_asked(question, unasked):
    assert unasked_amounts(question, {"sehir": "text", "ciro": "money", "pay": "percent"}) == unasked
    assert unasked_amounts(question, {"sehir": "text", "ciro": "money"}) == []


def test_the_prompt_examples_pass_the_review(db):
    for example in ExampleStore().queries:
        assert not find_problems(example["question"], example["sql"], db.profile.filter_values), example["question"]
        assert not asks_for_one(example["question"]) or len(db.run(example["sql"]).rows) == 1, example["question"]
        formats = {column["name"]: column["format"] for column in example["columns"]}
        assert not unasked_amounts(example["question"], formats), example["question"]

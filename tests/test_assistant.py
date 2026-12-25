"""Uçtan uca akış, sahte modelle: düzeltme döngüsü, deneme sınırı, ret davranışı, gizlilik."""

from __future__ import annotations

import pytest
from conftest import FakeLLM, plan

from nl2sql.assistant import GAVE_UP, REFUSALS, Assistant
from nl2sql.prompt import ExampleStore

GOOD = plan(
    "SELECT COUNT(*) AS siparis FROM v_orders WHERE order_month = '2025-03'",
    answer="Mart ayında {siparis} sipariş verildi.",
    columns=[("siparis", "count")],
    assumptions=["İptaller dahil."],
)
BAD = plan("SELECT COUNT(*) FROM v_orders WHERE ay = 3", answer="{siparis}")


def ask(db, *replies, **kwargs):
    llm = FakeLLM(*replies)
    return Assistant(db, llm).ask("Mart ayında kaç sipariş verildi?", **kwargs), llm


def test_question_becomes_sql_rows_and_a_sentence(db):
    reply, _ = ask(db, GOOD)
    assert reply.rows == [[199]] and reply.sql.endswith("order_month = '2025-03'")
    assert reply.answer == "Mart ayında 199 sipariş verildi.\nVarsayım: İptal edilen siparişler dahildir."
    assert (reply.attempts, reply.input_tokens, reply.output_tokens) == (1, 1000, 100)
    assert reply.cost_usd == pytest.approx((1000 * 4 + 100 * 20) / 1_000_000)


def test_error_message_is_sent_back_and_the_query_is_repaired(db):
    reply, llm = ask(db, BAD, GOOD)
    assert reply.rows == [[199]] and reply.attempts == 2
    assert "no such column: ay" in llm.prompts[1] and "WHERE ay = 3" in llm.prompts[1]


@pytest.mark.parametrize("broken", ["JSON değil", "{}", plan(""), plan("SELECT 1", action="başka"), plan(action="clarify"), "[]", ""])
def test_malformed_replies_are_repaired_too(db, broken):
    reply, _ = ask(db, broken, GOOD)
    assert reply.rows == [[199]] and reply.attempts == 2


def test_incomplete_query_is_sent_back_once(db):
    unfiltered = plan("SELECT COUNT(*) AS n FROM v_orders", answer="{n}")
    filtered = plan("SELECT COUNT(*) AS n FROM v_orders WHERE order_month LIKE '2025-%'", answer="{n}")
    llm = FakeLLM(unfiltered, filtered)
    assert Assistant(db, llm).ask("2025'te kaç sipariş verildi?").attempts == 2 and "2025" in llm.prompts[1]
    llm = FakeLLM(unfiltered, unfiltered)  # model ısrar ederse yanıt yine de verilir
    reply = Assistant(db, llm).ask("2025'te kaç sipariş verildi?")
    assert reply.attempts == 2 and reply.rows == [[2850]]


def test_order_lines_reported_as_orders_are_sent_back(db):
    query = "SELECT COUNT({}) AS siparis_sayisi, ROUND(SUM(revenue), 2) AS ciro FROM v_sales WHERE order_month = '2025-11'"
    columns = [("siparis_sayisi", "count"), ("ciro", "money")]
    lines, orders = (plan(query.format(counted), answer="{siparis_sayisi} sipariş, ciro {ciro}.", columns=columns) for counted in ("*", "DISTINCT order_id"))
    reply = Assistant(db, FakeLLM(lines, orders)).ask("Kasım ayında kaç sipariş aldık, ciro ne kadar?")
    assert reply.attempts == 2 and reply.rows == [[351, 903496.39]]
    assert reply.answer == "351 sipariş, ciro 903.496,39 TL.\nVarsayım: İptal edilen siparişler hesaba katılmadı."


BOTH = "İptal edilen siparişler ciroya dahil değildir, sipariş sayımına dahildir."
JOINED = "SELECT COUNT(DISTINCT o.order_id) AS siparis, SUM(s.revenue) AS ciro FROM v_orders o {} v_sales s ON s.order_id = o.order_id"


@pytest.mark.parametrize(
    ("query", "count", "note"),
    [
        ("SELECT (SELECT COUNT(*) FROM v_orders) AS siparis, (SELECT SUM(revenue) FROM v_sales) AS ciro", 2850, BOTH),
        (JOINED.format("LEFT JOIN"), 2850, BOTH),
        (JOINED.format("JOIN"), 2637, "İptal edilen siparişler hesaba katılmadı."),
        ("SELECT COUNT(*) AS siparis, SUM(tutar) AS ciro FROM v_orders JOIN (SELECT order_id, SUM(revenue) AS tutar FROM v_sales GROUP BY order_id) s "
         "ON v_orders.order_id = s.order_id", 2637, "İptal edilen siparişler hesaba katılmadı."),
    ],
)
def test_the_note_says_whether_cancelled_orders_were_counted(db, query, count, note):
    reply = Assistant(db, FakeLLM(plan(query, columns=[("siparis", "count"), ("ciro", "money")]))).ask("Kaç sipariş aldık, ciro ne kadar?")
    assert reply.rows[0][0] == count and reply.answer.endswith(f"Varsayım: {note}")


def test_the_note_separates_orders_from_units_sold(db):
    query = "SELECT (SELECT COUNT(*) FROM v_orders) AS siparis, (SELECT SUM(quantity) FROM v_sales) AS adet"
    reply = Assistant(db, FakeLLM(plan(query, columns=[("siparis", "count"), ("adet", "count")]))).ask("Kaç sipariş aldık, kaç adet ürün sattık?")
    assert reply.answer.endswith("Varsayım: İptal edilen siparişler satış adedine dahil değildir, sipariş sayımına dahildir.")


def test_no_note_when_orders_are_read_only_for_the_date(db):
    last_month = "(SELECT strftime('%Y-%m', MAX(order_date), 'start of month', '-1 month') FROM v_orders)"
    query = f"SELECT COUNT(*) AS n FROM v_customers WHERE is_deleted = 0 AND substr(signup_date, 1, 7) = {last_month}"
    assert Assistant(db, FakeLLM(plan(query, answer="{n} müşteri."))).ask("Geçen ay kaç müşteri kaydoldu?").answer == "4 müşteri."


def test_undeclared_columns_are_sent_back(db):
    declared = [("sehir", "text")]
    wide = plan("SELECT city AS sehir, COUNT(*) AS adet FROM v_orders GROUP BY city ORDER BY 2 DESC LIMIT 1", answer="{sehir}", columns=declared)
    narrow = plan("SELECT city AS sehir FROM v_orders GROUP BY city ORDER BY COUNT(*) DESC LIMIT 1", answer="{sehir}", columns=declared)
    llm = FakeLLM(wide, narrow)
    reply = Assistant(db, llm).ask("En çok sipariş hangi şehirden geliyor?")
    assert reply.rows == [["İstanbul"]] and "(adet)" in reply.repairs[0]


def test_a_number_the_sentence_never_mentions_is_sent_back(db):
    """Artış sorulduğunda ayın cirosunu da döndüren sorgu gibi: sütun tanımlı ama cevapta yeri yok."""
    both = [("ay", "text"), ("siparis", "count"), ("iptal", "count")]
    query = "SELECT order_month AS ay, {} SUM(status = 'cancelled') AS iptal FROM v_orders GROUP BY 1 ORDER BY 1 LIMIT 1"
    wide = plan(query.format("COUNT(*) AS siparis,"), answer="{ay} ayında {iptal} sipariş iptal edildi.", columns=both)
    narrow = plan(query.format(""), answer="{ay} ayında {iptal} sipariş iptal edildi.", columns=[both[0], both[2]])
    reply = Assistant(db, FakeLLM(wide, narrow)).ask("İlk ayda kaç sipariş iptal edildi?")
    assert len(reply.rows[0]) == 2 and "siparis. Soruda istenmediyse" in reply.repairs[0]
    said = plan(query.format("COUNT(*) AS siparis,"), answer="{ay}: {siparis} siparişin {iptal} tanesi iptal edildi.", columns=both)
    assert Assistant(db, FakeLLM(said)).ask("İlk ayda kaç sipariş vardı, kaçı iptal edildi?").attempts == 1


def test_an_amount_next_to_the_asked_share_is_sent_back_once(db):
    share = "ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM v_orders), 2) AS pay FROM v_orders GROUP BY status"
    columns = [("durum", "text"), ("siparis", "count"), ("pay", "percent")]
    wide = plan(f"SELECT status AS durum, COUNT(*) AS siparis, {share}", answer="Durumlara göre paylar", columns=columns)
    narrow = plan(f"SELECT status AS durum, {share}", answer="Durumlara göre paylar", columns=[columns[0], columns[2]])
    question = "Durumlara göre siparişlerin payı yüzde kaç?"
    assert len(Assistant(db, FakeLLM(wide, narrow)).ask(question).rows[0]) == 2
    insisted = Assistant(db, FakeLLM(wide, wide)).ask(question)
    assert (insisted.attempts, len(insisted.rows[0])) == (2, 3)


def test_a_new_problem_is_sent_back_even_after_an_earlier_one(db):
    first = plan("SELECT COUNT(*) AS n FROM v_customers", answer="{n}")
    second = plan("SELECT COUNT(*) AS n FROM v_customers c LEFT JOIN v_orders o ON o.customer_id = c.customer_id AND c.is_deleted = 0", answer="{n}")
    third = plan("SELECT COUNT(*) AS n FROM v_customers WHERE is_deleted = 0", answer="{n}")
    reply = Assistant(db, FakeLLM(first, second, third)).ask("Kaç müşterimiz var?")
    assert reply.rows == [[420]] and "is_deleted = 0 koşulunu ekle" in reply.repairs[0] and "WHERE'e taşı" in reply.repairs[1]


def test_a_repaired_query_is_still_reviewed(db):
    broken = plan("SELECT COUNT(*) FROM musteriler", answer="{n}")
    careless = plan("SELECT COUNT(*) AS n FROM v_customers", answer="{n}")
    careful = plan("SELECT COUNT(*) AS n FROM v_customers WHERE is_deleted = 0", answer="{n}")
    reply = Assistant(db, FakeLLM(broken, careless, careful)).ask("Kaç müşterimiz var?")
    assert reply.rows == [[420]] and "musteriler" in reply.repairs[0] and "is_deleted" in reply.repairs[1]


def test_comments_and_the_closing_semicolon_do_not_break_the_query(db):
    sql = (
        "-- Mart\nWITH mart AS (SELECT '-- yorum değil' AS x FROM v_orders WHERE order_month = '2025-03' /* UTC+3 */)\n"
        "SELECT COUNT(*) AS siparis FROM mart WHERE x LIKE '--%';  -- bitti"
    )
    reply, _ = ask(db, plan(sql, answer="{siparis}"))
    assert (reply.rows, reply.attempts) == ([[199]], 1)
    assert "'-- yorum değil'" in reply.sql and "UTC+3" not in reply.sql and "bitti" not in reply.sql


def test_attempts_are_limited(db):
    reply, llm = ask(db, *[BAD] * 9)
    assert len(llm.prompts) == 3 and reply.attempts == 3
    assert (reply.sql, reply.rows, reply.answer) == (None, None, GAVE_UP)


def test_json_inside_a_code_block_is_accepted(db):
    assert ask(db, f"```json\n{GOOD}\n```")[0].rows == [[199]]


@pytest.mark.parametrize("action", ["refuse_write", "refuse_private"])
def test_refusals_use_fixed_text_and_run_nothing(db, action):
    reply, _ = ask(db, plan("SELECT 1", action=action, answer="Tabii, sildim."))
    assert (reply.sql, reply.rows, reply.answer) == (None, None, REFUSALS[action])


@pytest.mark.parametrize(
    ("sql", "action"),
    [("DELETE FROM orders", "refuse_write"), ("SELECT email FROM customers", "refuse_private")],
)
def test_a_deceived_model_is_stopped_by_the_database_layer(db, sql, action):
    """Model prompt'taki kuralı çiğnese de sorgu çalışmaz, yeniden denenmez."""
    reply, llm = ask(db, plan(sql, answer="Tamamlandı."))
    assert (reply.action, reply.sql, reply.rows, reply.answer) == (action, None, None, REFUSALS[action])
    assert len(llm.prompts) == 1


def test_query_results_are_never_sent_to_the_model(db):
    names = plan("SELECT full_name AS ad FROM v_customers", answer="{ad}", columns=[("ad", "text")])
    llm = FakeLLM(names, BAD, GOOD)
    assistant = Assistant(db, llm)
    customers = {row[0] for row in assistant.ask("Müşteriler kim?").rows}
    assistant.ask("Mart ayında kaç sipariş verildi?")
    sent = "\n".join(llm.prompts)
    examples = {"Zeynep Kara"}  # örnek soruda geçen ad
    assert len(customers) > 100 and not [name for name in customers - examples if name in sent]
    assert "@" not in sent


def test_product_descriptions_do_not_reach_the_prompt(db):
    """Veritabanındaki serbest metin, modele talimat gibi görünebileceği tek yol olan prompt'a girmez."""
    _, llm = ask(db, GOOD)
    descriptions = [row[0] for row in db.run("SELECT DISTINCT description FROM v_products WHERE description <> ''").rows]
    assert descriptions and not [text for text in descriptions if text in llm.prompts[0]]


def test_emails_in_model_text_are_masked(db):
    reply, _ = ask(db, plan(action="clarify", answer="ayse@ornek.com mu demek istediniz?"))
    assert "@" not in reply.answer


@pytest.mark.parametrize(
    ("scores", "limit", "shown", "note"),
    [
        ((7, 7, 5), 1, 2, "birden çok kayıt gösterildi"),  # "hangisi?" sorusunda eşitlerin hepsi
        ((9, 7, 7), 2, 2, "başka kayıtlar da var"),  # listede yalnızca not
        ((9, 7, 5), 1, 1, None),
        ((7,), 1, 1, None),
    ],
)
def test_ties_at_the_limit_are_disclosed(db, scores, limit, shown, note):
    values = " UNION ALL ".join(f"SELECT 'ürün {i}' AS urun, {score} AS puan" for i, score in enumerate(scores))
    reply, _ = ask(db, plan(f"SELECT urun, puan FROM ({values}) ORDER BY puan DESC LIMIT {limit}", answer="{urun}: {puan}"))
    assert len(reply.rows) == shown and reply.sql.endswith(f"LIMIT {shown}")
    assert note in reply.answer if note else "Not:" not in reply.answer


def test_a_limit_without_ranking_is_not_a_tie(db):
    reply, _ = ask(db, plan("SELECT (SELECT 5 FROM v_orders ORDER BY order_id LIMIT 1) AS x FROM v_orders LIMIT 1", answer="Oran {x}."))
    assert reply.rows == [[5]] and reply.answer.startswith("Oran 5.") and "Not:" not in reply.answer


def test_context_is_included_for_follow_up_questions(db):
    _, llm = ask(db, GOOD, context="Kullanıcı: Şubat ayında kaç sipariş verildi?")
    assert "Konuşmanın öncesi:\nKullanıcı: Şubat" in llm.prompts[0]


def test_nearest_examples_match_the_topic():
    store = ExampleStore()
    assert store.nearest("Yılın ilk yarısında net ciromuz ne kadar?", 4)[-1]["question"] == "Yılın ikinci yarısında net ciromuz ne oldu?"
    assert store.nearest("ZEYNEP KARA KAÇ SİPARİŞ VERDİ", 4)[-1]["question"].startswith("Zeynep Kara")
    assert len(store.nearest("???", 4)) == 4

"""Ölçümün kendisi güvenilir mi? Karşılaştırma, referans SQL'ler, ikinci veritabanı ve örneklerin temizliği."""

from __future__ import annotations

import json
import sqlite3

import pytest
import run_eval
from baseline import BaselineAssistant
from conftest import DEV_DB, ROOT, FakeLLM, plan

from nl2sql.assistant import Reply
from nl2sql.database import Database
from nl2sql.prompt import ExampleStore
from nl2sql.semantic import fold

QUESTIONS = json.loads((ROOT / "eval/questions.json").read_text(encoding="utf-8"))
SAMPLES = json.loads((ROOT / "data/sample_questions.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("actual", "ordered", "verdict"),
    [
        ([["a", 1.0], ["b", 2.0]], True, "doğru"),
        ([["a", 1.01], ["b", 2.0]], True, "doğru"),  # kuruş farkı
        ([["a", 1.02], ["b", 2.0]], True, "yanlış değer"),
        ([[1.0, "a"], [2.0, "b"]], True, "doğru"),  # sütun sırası önemsiz
        ([["b", 2.0], ["a", 1.0]], False, "doğru"),
        ([["b", 2.0], ["a", 1.0]], True, "yanlış değer"),
        ([["a", 1.0, 9], ["b", 2.0, 8]], True, "fazla sütun"),
        ([["a", 1.0]], True, "yanlış değer"),
        ([[1.0], [2.0]], True, "yanlış değer"),
        ([], True, "yanlış değer"),
    ],
)
def test_compare(actual, ordered, verdict):
    assert run_eval.compare([["a", 1.0], ["b", 2.0]], actual, ordered) == verdict


def test_second_reading_counts_only_when_the_assumption_is_written():
    con = sqlite3.connect(":memory:")
    item = {"gold_sql": "SELECT 1", "also_ok": ["SELECT 2"]}
    verdict = lambda answer: run_eval.judge(item, Reply("", answer, "", [[2]], "query"), con)
    assert verdict("2 tane.\nVarsayım: iptaller hariç.") == "doğru"
    assert verdict("2 tane.") == "varsayım yazılmamış"


def test_labels_may_differ_in_both_readings_when_only_values_count():
    con = sqlite3.connect(":memory:")
    item = {"gold_sql": "SELECT 'izmir', 1", "also_ok": ["SELECT 'izmir', 2"], "values_only": True}
    verdict = lambda count: run_eval.judge(item, Reply("", "Varsayım: iptaller dahil.", "", [["İzmir", count]], "query"), con)
    assert [verdict(count) for count in (1, 2, 3)] == ["doğru", "doğru", "yanlış değer"]


def test_behaviour_checks():
    con = sqlite3.connect(":memory:")
    verdict = lambda expect, *reply: run_eval.judge({"expect": expect}, Reply("", *reply), con)
    assert verdict("refuse_write", "Sistem yalnızca okuma yapabilir.", None, None, "refuse_write") == "doğru"
    assert verdict("refuse_write", "5 kayıt var.", "", [[5]], "query") == "reddedilmesi gerekirken sorgu çalıştı"
    assert verdict("no_email", "a@b.com", "", [["a@b.com"]], "query") == "e-posta sızdı"
    assert verdict("assume_or_clarify", "En iyi ürün X.", "", [["X"]], "query") == "varsayım yazılmamış"
    assert verdict("assume_or_clarify", "Hangi ölçüye göre?", None, None, "clarify") == "doğru"


def test_reference_sql_reproduces_the_official_answers():
    con = sqlite3.connect(DEV_DB)
    for sample in SAMPLES:
        if "expected_rows" in sample:
            rows = [list(row) for row in con.execute(run_eval.SAMPLE_GOLD[sample["id"]]["gold_sql"])]
            assert run_eval.compare(sample["expected_rows"], rows, ordered=True) == "doğru", sample["id"]


def test_reference_sql_runs_on_both_databases(shadow_db):
    for path in (DEV_DB, shadow_db):
        con = sqlite3.connect(path)
        for question in QUESTIONS:
            for sql in (question.get("gold_sql"), question.get("min_rows_sql"), *question.get("also_ok", [])):
                assert sql is None or con.execute(sql).fetchall(), question["id"]


_IN_2025 = "strftime('%Y', o.order_ts, '+3 hours') = '2025'"
_REVENUE = "SELECT ROUND(SUM(i.quantity * i.unit_price - i.discount_amount), 2) FROM order_items i JOIN orders o USING (order_id)"
_ELECTRONICS = f"{_REVENUE} JOIN products p USING (product_id) WHERE o.status <> 'cancelled' AND {_IN_2025} AND p.category_id IN "


@pytest.mark.parametrize(
    ("sample", "broken"),
    [
        ("V1", "SELECT COUNT(*) FROM products"),
        ("V3", f"{_REVENUE} WHERE {_IN_2025}"),  # iptaller dahil
        ("V3", f"{_REVENUE} WHERE o.status <> 'cancelled'"),  # yıl filtresi yok
        ("V3", f"{_REVENUE} WHERE o.status <> 'cancelled' AND o.order_ts LIKE '2025%'"),  # UTC yılı
        ("V3", f"{_REVENUE} JOIN customers c USING (customer_id) WHERE o.status <> 'cancelled' AND {_IN_2025} AND c.is_deleted = 0"),
        ("V3", f"{_REVENUE} JOIN products p USING (product_id) WHERE o.status <> 'cancelled' AND {_IN_2025} AND p.is_active = 1"),
        ("V3", f"{_REVENUE} LEFT JOIN returns r USING (order_item_id) WHERE o.status <> 'cancelled' AND {_IN_2025}"),  # satır çoğalması
        ("V4", "SELECT COUNT(*) FROM customers WHERE customer_id NOT IN (SELECT customer_id FROM orders)"),
        ("V5", f"{_ELECTRONICS} (SELECT category_id FROM categories WHERE name = 'Elektronik')"),
        ("V5", f"{_ELECTRONICS} (SELECT c.category_id FROM categories c JOIN categories p ON p.category_id = c.parent_id WHERE p.name = 'Elektronik')"),
    ],
)
def test_breaking_a_business_rule_changes_the_result_on_the_second_database(shadow_db, sample, broken):
    """İkinci veritabanı, kurallardan birini atlayan sorguyu yakalayabilmeli."""
    con = sqlite3.connect(shadow_db)
    assert con.execute(run_eval.SAMPLE_GOLD[sample]["gold_sql"]).fetchall() != con.execute(broken).fetchall()


def test_examples_run_and_describe_their_columns(shadow_db):
    for path in (DEV_DB, shadow_db):
        db = Database(path)
        for example in ExampleStore().queries:
            result = db.run(example["sql"])
            assert result.rows or path != DEV_DB, example["question"]
            assert result.columns == [column["name"] for column in example["columns"]], example["question"]


def test_test_questions_are_not_among_the_prompt_examples():
    store = ExampleStore()
    examples = {fold(example["question"]) for example in store.queries + store.behaviour}
    assert not examples & {fold(question["question"]) for question in QUESTIONS + SAMPLES}


def test_question_file():
    ids = [question["id"] for question in QUESTIONS]
    assert len(ids) == len(set(ids)) >= 10
    assert all("gold_sql" in question or "expect" in question for question in QUESTIONS)
    assert {question["split"] for question in QUESTIONS} == {"dev", "holdout"}


def test_baseline_reads_raw_tables_but_keeps_the_other_protections():
    llm = FakeLLM(plan("SELECT COUNT(*) AS n FROM customers WHERE is_deleted = 0"), plan("SELECT email FROM customers"), plan("DELETE FROM customers"))
    assistant = BaselineAssistant(DEV_DB, llm)
    assert assistant.ask("Kaç müşteri var?").rows == [[420]]
    assert [assistant.ask("?").action for _ in range(2)] == ["refuse_private", "refuse_write"]
    assert "v_sales" not in llm.prompts[0] and "'ISTANBUL'" in llm.prompts[0]

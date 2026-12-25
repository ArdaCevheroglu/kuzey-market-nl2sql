"""Cevap metni: sayılar sonuçtan gelir, Türkçe biçimlenir, varsayımlar ve sınırlar yazılır."""

from __future__ import annotations

import re

import pytest

from nl2sql.answer import Column, compose, disclose_cancelled, readable_assumptions, show
from nl2sql.database import Result

CIRO = {"ciro": Column("ciro", "money")}
AYLIK = {"ay": Column("ay", "text"), **CIRO}


def result(columns, rows, truncated=False):
    return Result("", list(columns), [list(row) for row in rows], truncated)


@pytest.mark.parametrize(
    ("value", "fmt", "expected"),
    [
        (7658155.47, "money", "7.658.155,47 TL"),
        (100, "money", "100,00 TL"),
        (1234567, "count", "1.234.567"),
        (12.5, "count", "12,50"),
        (7.4, "percent", "%7,4"),
        (-12.0, "percent", "-%12"),
        (13.77, "decimal", "13,77"),
        (120.0, "decimal", "120"),
        ("2025-03", "text", "Mart 2025"),
        ("2025-03-09", "text", "9 Mart 2025"),
        ("cancelled", "text", "iptal edildi"),
        ("2025-13", "text", "2025-13"),
        (None, "money", "bilinmiyor"),
    ],
)
def test_values_are_shown_in_turkish_format(value, fmt, expected):
    assert show(value, fmt) == expected


def test_single_value_fills_the_sentence():
    assert compose("2025 cirosu {ciro} oldu.", CIRO, [], result(["ciro"], [[1500.5]])) == "2025 cirosu 1.500,50 TL oldu."


@pytest.mark.parametrize("template", ["Ciro {ciro} TL oldu.", "Ciro {ciro} oldu."])
def test_unit_is_not_repeated(template):
    assert compose(template, CIRO, [], result(["ciro"], [[1]])) == "Ciro 1,00 TL oldu."


def test_percent_sign_is_not_repeated():
    columns = {"oran": Column("oran", "percent")}
    assert compose("İptal oranı %{oran}.", columns, [], result(["oran"], [[7.47]])) == "İptal oranı %7,47."


@pytest.mark.parametrize("template", ["Ciro {toplam} oldu.", "Ciro 999 TL oldu.", ""])
def test_sentence_without_a_usable_placeholder_still_shows_the_result(template):
    """Model yanlış yer tutucu ya da kendi sayısını yazarsa bile sorgu sonucu cevapta yer alır."""
    assert "1.500,50 TL" in compose(template, CIRO, [], result(["ciro"], [[1500.5]]))


def test_time_series_is_listed_with_peak_and_low():
    rows = [["2025-01", 10], ["2025-02", 40], ["2025-03", 5], ["2025-04", 20]]
    text = compose("Aylara göre ciro:", AYLIK, [], result(["ay", "ciro"], rows))
    assert text.splitlines()[:2] == ["Aylara göre ciro:", "- Ocak 2025: 10,00 TL"]
    assert text.endswith("En yüksek: Şubat 2025 (40,00 TL), en düşük: Mart 2025 (5,00 TL).")


@pytest.mark.parametrize(
    ("template", "value", "expected"),
    [
        ("Ciro {x} oranında arttı.", -9.99, "Ciro %9,99 oranında azaldı."),
        ("Ciro {x} oranında arttı.", 9.99, "Ciro %9,99 oranında arttı."),
        ("Moda cirosu Kitap cirosundan {x} daha fazladır.", -5.0, "Moda cirosu Kitap cirosundan %5 daha azdır."),
        ("Değişim {x} oldu.", -5.0, "Değişim -%5 oldu."),
        ("Değişim {x} oldu. Adet de arttı.", -5.0, "Değişim -%5 oldu. Adet de arttı."),
    ],
)
def test_a_negative_change_is_not_called_a_rise(template, value, expected):
    assert compose(template, {"x": Column("değişim", "percent")}, [], result(["x"], [[value]])) == expected


def test_an_unknown_name_says_what_is_unknown():
    columns = {"ad": Column("müşteri", "text"), "sehir": Column("şehir", "text"), "ciro": Column("ciro", "money")}
    text = compose("{ad} ({sehir}) {ciro} harcadı.", columns, [], result(["ad", "sehir", "ciro"], [["Ece Koç", None, 10]]))
    assert text == "Ece Koç (şehir bilinmiyor) 10,00 TL harcadı."


def test_long_lists_are_shortened_but_the_total_is_given():
    text = compose("Ürünler:", {}, [], result(["urun"], [[f"Ürün {i}"] for i in range(35)]))
    assert text.count("\n- ") == 20 and "15 satır daha (toplam 35)" in text


def test_template_expecting_one_row_is_repeated_for_each_row():
    """Aynı adlı iki müşteri: tek kişi varmış gibi cevap verilmez."""
    columns = {"ad": Column("müşteri", "text"), "ciro": Column("ciro", "money")}
    text = compose("{ad} toplam {ciro} harcadı.", columns, [], result(["ad", "ciro"], [["Ece Koç", 10], ["Ece Koç", 20]]))
    assert text.splitlines() == ["Ece Koç toplam 10,00 TL harcadı.", "Ece Koç toplam 20,00 TL harcadı."]


def test_many_rows_become_a_list_instead_of_repeated_sentences():
    columns = {"urun": Column("ürün", "text"), "adet": Column("adet", "count")}
    text = compose("En az satan {adet} adetle {urun}.", columns, [], result(["urun", "adet"], [[f"Ürün {i}", 1] for i in range(4)]))
    assert text.splitlines()[:2] == ["Sonuç:", "- Ürün 0: 1"]


@pytest.mark.parametrize("rows", [[], [[None]]])
def test_empty_result_is_said_plainly(rows):
    assert compose("Ciro {ciro} oldu.", CIRO, [], result(["ciro"], rows)) == "Bu koşullara uyan kayıt bulunamadı."


def test_assumptions_truncation_and_ties_are_disclosed():
    text = compose("", CIRO, ["A.", "B."], result(["ciro"], [[1], [2]], truncated=True), "Not: eşitlik var.")
    assert "ilk 2 satırla sınırlandı" in text and "\nNot: eşitlik var.\n" in text and "Varsayımlar:\n- A.\n- B." in text
    assert compose("{ciro}", CIRO, ["A."], result(["ciro"], [[1]])).endswith("Varsayım: A.")


@pytest.mark.parametrize("template", ["Siparişlerin {oran}%si iptal edildi.", "Siparişlerin %{oran}'si iptal edildi."])
def test_percent_sign_written_after_the_value_is_not_repeated(template):
    columns = {"oran": Column("oran", "percent")}
    assert compose(template, columns, [], result(["oran"], [[7.47]])) == "Siparişlerin %7,47'si iptal edildi."


def test_technical_names_and_raw_dates_are_removed_from_the_text():
    assumptions = [
        "Bugün 2025-12-31 kabul edildi; geçen ay 2025-11 oldu.",
        "Silinmiş hesaplar (is_deleted = 1) sayılmadı. Kayıtlar v_sales'ten okundu.",
        "Sıralama revenue değerine göre.",
        "Yalnızca shipped durumu (quantity toplamı) sayıldı.",
    ]
    assert readable_assumptions(["İlk ayın artışı NULL döner."]) == ["İlk ayın artışı boş döner."]
    assert readable_assumptions(["Farklı ürün sayısı COUNT ile ölçüldü.", "Limit Kırtasiye dahildir."]) == ["Limit Kırtasiye dahildir."]
    assert readable_assumptions(assumptions) == [
        "Bugün 31 Aralık 2025 kabul edildi; geçen ay Kasım 2025 oldu.",
        "Silinmiş hesaplar sayılmadı.",
        "Yalnızca kargoda durumu sayıldı.",
    ]
    text = compose("2025-11 cirosu {net_ciro} (iptaller hariç).", {}, [], result(["net_ciro"], [[5]]))
    assert text == "Kasım 2025 cirosu 5 (iptaller hariç)."


def test_working_notes_leaked_into_the_assumptions_are_dropped():
    leaked = ["format_strictly} -> Wait, the prompt says", "Kural: 'Ciro'... hepsi döner.]", "Toplam {ciro} oldu."]
    assert readable_assumptions([*leaked, "Yıl 2025 alındı."]) == ["Yıl 2025 alındı."]
    assert len(readable_assumptions([f"Varsayım {i}." for i in range(9)])) == 3


INCLUDED, EXCLUDED = "İptal edilen siparişler dahildir.", "İptal edilen siparişler hesaba katılmadı."
BOTH = "İptal edilen siparişler ciroya dahil değildir, sipariş sayımına dahildir."


@pytest.mark.parametrize(
    ("question", "sql", "counted", "note"),
    [
        ("Kaç sipariş var?", "SELECT COUNT(*) FROM v_orders", True, INCLUDED),
        ("Kaç sipariş var?", "SELECT COUNT(*) FROM v_orders WHERE status <> 'cancelled'", False, EXCLUDED),
        ("Kaç sipariş teslim edildi?", "SELECT COUNT(*) FROM v_orders WHERE status = 'delivered'", False, None),
        ("Siparişlerin durumu ne?", "SELECT status, COUNT(*) FROM v_orders GROUP BY status", True, None),
        ("Kaç sipariş iptal edildi?", "SELECT COUNT(*) FROM v_orders", True, None),
        ("En çok satan ürün?", "SELECT product_id, SUM(quantity) FROM v_sales GROUP BY 1", False, EXCLUDED),
        ("Kuponlu ciro?", "SELECT SUM(s.revenue) FROM v_orders o JOIN v_sales s ON s.order_id = o.order_id", False, None),
        ("Sepet ortalaması?", "SELECT SUM(revenue) / COUNT(DISTINCT order_id) AS ortalama FROM v_sales", False, None),
        ("Kaç sipariş, ne kadar ciro?", "SELECT COUNT(DISTINCT order_id) AS siparis, SUM(revenue) FROM v_sales", False, EXCLUDED),
        ("Kaç sipariş, ne kadar ciro?", "SELECT (SELECT COUNT(*) FROM v_orders), (SELECT SUM(revenue) FROM v_sales)", True, BOTH),
        ("Geçen ay kaç kişi kaydoldu?", "SELECT COUNT(*) FROM v_customers WHERE signup_date > (SELECT MAX(order_date) FROM v_orders)", False, None),
        ("Kaç müşteri var?", "SELECT COUNT(*) FROM v_customers", False, None),
    ],
)
def test_cancellation_note_comes_from_the_query_not_from_the_model(question, sql, counted, note):
    claimed = ["İptal edilen siparişler dahil tüm satışlar kullanıldı. Dönem 2025.", "İptaller hariç."]
    untouched = "iptal" in question or not re.search("v_(?:orders|sales)", sql)
    expected = claimed if untouched else ["Dönem 2025.", note] if note else ["Dönem 2025."]
    assert disclose_cancelled(question, sql, claimed, counted) == expected

"""Sonuç satırlarını Türkçe cevaba çevirir.

Cevaptaki her sayı burada, sorgu sonucundan yazılır. Model yalnızca yer tutuculu cümleyi
kurar; satırları görmediği için sayı uyduramaz ve müşteri verisi model sağlayıcısına gitmez.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .database import Result
from .semantic import VIEWS, fold

MAX_LISTED_ROWS = 20
MAX_SENTENCES = 3  # daha çok satır, her biri için cümle yerine liste olarak yazılır
MAX_ASSUMPTIONS = 3

ISO_DATE = re.compile(r"\b(\d{4})-(0[1-9]|1[0-2])(?:-(\d{2}))?\b")
MONTHS = "Ocak Şubat Mart Nisan Mayıs Haziran Temmuz Ağustos Eylül Ekim Kasım Aralık".split()
STATUS_NAMES = {"pending": "beklemede", "shipped": "kargoda", "delivered": "teslim edildi", "cancelled": "iptal edildi"}

# Kullanıcıya gösterilmeyecek sözcükler: görünüm ve sütun adları, modelin alt_cizgili takma adları, SQL komutları.
_NAMES = "|".join({view.name for view in VIEWS} | {column for view in VIEWS for column in view.columns})
_KEYWORDS = "SELECT|COUNT|SUM|AVG|DISTINCT|JOIN|WHERE|GROUP BY|ORDER BY|LIMIT"
TECHNICAL = re.compile(rf"\b(?:{_NAMES}|[a-z]+(?:_[a-z]+)+|{_KEYWORDS})\b")
PLACEHOLDER = re.compile(r"\{(\w+)\}")

# Model sonucu görmeden "yüzde ... arttı" yazar. Değer eksi çıkarsa yön çevrilir: "-%9,99 arttı" -> "%9,99 azaldı".
OPPOSITES = {"arttı": "azaldı", "artmış": "azalmış", "yükseldi": "düştü", "büyüdü": "küçüldü", "fazla": "az", "fazladır": "azdır"}
NEGATIVE_RISE = re.compile(rf"-(%?\d[\d.,]*)([^.\d-]*?)\b({'|'.join(OPPOSITES)})\b")


@dataclass(frozen=True)
class Column:
    label: str
    format: str  # money | count | decimal | percent | text


def compose(template: str, columns: dict[str, Column], assumptions: list[str], result: Result, note: str = "") -> str:
    """Cevabın tamamını kurar: cümle ya da liste, ardından varsa notlar ve varsayımlar."""
    template = _plain(template)
    specs = [columns.get(name) or _guess(name, result.rows, i) for i, name in enumerate(result.columns)]
    rows = [[_cell(value, spec) for value, spec in zip(row, specs)] for row in result.rows]

    if not rows or (len(rows) == 1 and all(value is None for value in result.rows[0])):
        text = "Bu koşullara uyan kayıt bulunamadı."
    elif len(rows) == 1:
        text = _fill(template, result.columns, rows[0]) or f"{_intro(template)} {_pairs(specs, rows[0])}."
    else:
        text = _listing(template, result, specs, rows)

    notes = []
    if result.truncated:
        notes.append(f"Not: Sonuç ilk {len(rows)} satırla sınırlandı.")
    if note:
        notes.append(note)
    if len(assumptions) == 1:
        notes.append(f"Varsayım: {assumptions[0]}")
    elif assumptions:
        notes.append("Varsayımlar:\n" + "\n".join(f"- {assumption}" for assumption in assumptions))
    return "\n".join([text, *notes])


def _cell(value, spec: Column) -> str:
    return f"{spec.label} bilinmiyor" if value is None and spec.format == "text" else show(value, spec.format)


def show(value, fmt: str) -> str:
    """Tek bir hücreyi okunur biçime çevirir: 7658155.47 -> '7.658.155,47 TL', '2025-03' -> 'Mart 2025'."""
    if value is None:
        return "bilinmiyor"
    if isinstance(value, str):
        return _show_text(value)
    if fmt == "money":
        return f"{_number(value, 2)} TL"
    if fmt == "percent":
        sign = "-" if value < 0 else ""
        return f"{sign}%{_number(abs(value), 2, trim=True)}"
    if fmt == "count":
        return _number(value, 0 if float(value).is_integer() else 2)
    if fmt == "decimal":
        return _number(value, 2, trim=True)
    return str(value)


def _number(value: float, decimals: int, trim: bool = False) -> str:
    text = f"{value:,.{decimals}f}".translate(str.maketrans(",.", ".,"))
    return text.rstrip("0").rstrip(",") if trim and "," in text else text


def _show_text(value: str) -> str:
    return ISO_DATE.sub(_spell_date, value) if ISO_DATE.fullmatch(value) else STATUS_NAMES.get(value, value)


def _spell_date(match: re.Match[str]) -> str:
    year, month, day = match.groups()
    month_name = f"{MONTHS[int(month) - 1]} {year}"
    return f"{int(day)} {month_name}" if day else month_name


def _plain(text: str) -> str:
    """Modelin yazdığı metni SQL bilmeyen okur için sadeleştirir.

    2025-11 -> Kasım 2025, shipped -> kargoda, NULL -> boş. Teknik ad geçen parantez ve cümleler atılır.
    """
    text = ISO_DATE.sub(_spell_date, text)
    text = re.sub(r"\bNULL\b", "boş", text)
    text = re.sub(rf"\b(?:{'|'.join(STATUS_NAMES)})\b", lambda match: STATUS_NAMES[match[0]], text)
    text = re.sub(r"\s*\([^()]*\)", lambda match: "" if _is_technical(match[0]) else match[0], text)
    return " ".join(sentence for sentence in split_sentences(text) if not _is_technical(sentence))


def _is_technical(text: str) -> bool:
    return bool(TECHNICAL.search(PLACEHOLDER.sub("", text)))


def readable_assumptions(assumptions: list[str]) -> list[str]:
    """Varsayımları sadeleştirir. Modelin bu alana sızan çalışma notları ({, ], -> içerenler) atılır."""
    kept = [_plain(text) for text in assumptions if not re.search(r"[{}\[\]]|->", text)]
    return [text for text in kept if text][:MAX_ASSUMPTIONS]


def split_sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", text.strip())


def disclose_cancelled(question: str, sql: str, assumptions: list[str], counted: bool) -> list[str]:
    """İptal edilen siparişlerin hesaba girip girmediğini modelin beyanından değil, sorgunun kendisinden yazar.

    counted: iptaller gizlenince sonuç değişiyor, yani hesaba girmişler. Model bu konuda sorgusuyla çelişen
    cümleler kurabiliyor. Yalnızca ciro sorulduğunda not gerekmez: iptallerin girmediği şirketin tanımında var.
    """
    if "iptal" in fold(question) or not re.search(r"\bv_(?:sales|orders)\b", sql):
        return assumptions
    kept = [" ".join(s for s in split_sentences(text) if "iptal" not in fold(s)) for text in assumptions]
    sales = "v_sales" in sql
    revenue = re.search(r"\b(?:revenue|refund_amount)\b", sql)
    order_count = re.search(r"\bAS\s+\w*siparis", sql, re.IGNORECASE)
    note = ""
    if counted and not re.search(r"\bstatus\b", sql):
        without = "ciroya" if revenue else "satış adedine" if sales else ""
        note = f"İptal edilen siparişler {without} dahil değildir, sipariş sayımına dahildir." if without else "İptal edilen siparişler dahildir."
    elif not counted and (sales and (order_count or not revenue) or re.search(r"status\s*(?:<>|!=)\s*'cancelled'", sql)):
        note = "İptal edilen siparişler hesaba katılmadı."
    return [text for text in [*kept, note] if text]


def _guess(name: str, rows: list[list], index: int) -> Column:
    """Modelin tanımlamadığı sütun için biçimi değerden çıkarır."""
    sample = next((row[index] for row in rows if row[index] is not None), "")
    fmt = "text" if isinstance(sample, str) else "decimal" if isinstance(sample, float) else "count"
    return Column(name.replace("_", " "), fmt)


def _fill(template: str, names: list[str], cells: list[str]) -> str | None:
    """Yer tutucuları doldurur. Yer tutucu yoksa ya da bilinmeyen bir ad geçiyorsa None döner."""
    values = dict(zip(names, cells))
    wanted = PLACEHOLDER.findall(template)
    if not wanted or any(name not in values for name in wanted):
        return None
    text = PLACEHOLDER.sub(lambda match: values[match[1]], template)
    text = re.sub(r"\bTL(?:'?\w*)?\s+TL\b", "TL", text)  # model birimi kendisi de yazdıysa
    text = re.sub(r"%\s*(-?)%", r"\1%", text)
    text = re.sub(r"(%\d[\d.,]*)%\s*'?(\w*)", lambda m: f"{m[1]}'{m[2]}" if m[2] else m[1], text)  # "%7,47%si"
    return NEGATIVE_RISE.sub(lambda m: f"{m[1]}{m[2]}{OPPOSITES[m[3]]}", text)


def unsaid_numbers(template: str, result: Result) -> list[str]:
    """Tek satırlık sonuçta cevap cümlesinin hiç anmadığı sayı sütunları. Çoğu, sorulmayan bir ara hesaptır."""
    said = PLACEHOLDER.findall(template)
    if not said or len(result.rows) != 1:
        return []
    return [name for name, value in zip(result.columns, result.rows[0]) if isinstance(value, (int, float)) and name not in said]


def _intro(template: str) -> str:
    """Listenin üstündeki cümle. İçinde yer tutucu kaldıysa kullanılmaz."""
    text = template.strip().rstrip(".:")
    return "Sonuç:" if not text or "{" in text else f"{text}:"


def _pairs(specs: list[Column], cells: list[str]) -> str:
    return ", ".join(f"{spec.label} {cell}" for spec, cell in zip(specs, cells))


def _listing(template: str, result: Result, specs: list[Column], rows: list[list[str]]) -> str:
    listed = rows[:MAX_LISTED_ROWS]
    sentences = [_fill(template, result.columns, row) for row in listed]
    if all(sentences) and len(rows) <= MAX_SENTENCES:  # tek satır beklenmiş, birkaç satır gelmiş
        lines = sentences
    else:
        lines = [_intro(template), *(f"- {_line(specs, row)}" for row in listed)]
    if len(rows) > len(listed):
        lines.append(f"... ve {len(rows) - len(listed)} satır daha (toplam {len(rows)}).")
    if peak := _peak(result, specs):
        lines.append(peak)
    return "\n".join(lines)


def _line(specs: list[Column], cells: list[str]) -> str:
    """İki sütunda 'Ocak 2025: 430.492,71 TL', daha fazlasında 'Kitap: satış adedi 512, ciro 98.000,00 TL'."""
    names = [cell for spec, cell in zip(specs, cells) if spec.format == "text"]
    measures = [(spec, cell) for spec, cell in zip(specs, cells) if spec.format != "text"]
    head = ", ".join(names)
    if not measures:
        return head
    body = measures[0][1] if len(measures) == 1 else _pairs(*map(list, zip(*measures)))
    return f"{head}: {body}" if head else body


def _peak(result: Result, specs: list[Column]) -> str | None:
    """Zaman serisinde en yüksek ve en düşük noktayı söyler."""
    is_series = len(specs) == 2 and all(re.match(r"\d{4}-\d{2}", str(row[0])) for row in result.rows)
    points = [row for row in result.rows if isinstance(row[-1], (int, float))]
    if not is_series or len(points) < 4:
        return None
    high, low = max(points, key=lambda row: row[1]), min(points, key=lambda row: row[1])
    describe = lambda row: f"{show(row[0], 'text')} ({show(row[1], specs[1].format)})"
    return f"En yüksek: {describe(high)}, en düşük: {describe(low)}."

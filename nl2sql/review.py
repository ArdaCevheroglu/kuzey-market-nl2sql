"""Hata vermeden yanlış sayı döndüren sorgular için denetimler.

SQLite bozuk sorguda hata verir, eksik sorguda vermez: "Moda'da kaç ürün var?" sorusunda kategori
koşulu atlanırsa sorgu çalışır ve bütün ürünleri sayar. Buradaki denetimler geliştirme sorularında
görülen bu tür eksikleri arar. Bulunanlar modele geri gönderilir. Aynı itiraz ikinci kez yapılmaz,
çünkü koşul bazen gerçekten gereksizdir.

Kalıplar `fold` edilmiş metinde aranır: küçük harf, Türkçe karaktersiz, tek boşluklu.
"""

from __future__ import annotations

import re

from .answer import MONTHS
from .semantic import fold

# Şehir ya da kategori adından sonra gelebilecek ekler: izmirli, istanbuldaki, kitapların.
# Rastgele bir devamı kabul etmek "Muş"u "müşteri"de, "Kars"ı "karşılaştır"da bulurdu.
_SUFFIX = r"(?:l[iu]\w*|l[ae]r\w*|[dt][ae](?:n|ki\w*)?)?"

# Soruda ilk kalıp geçiyorsa sorguda ikincisi de geçmelidir.
_REQUIRED = (
    (
        r"\b(?:kac(?: (?:farkli|ayri|tekil|yeni|aktif))*|en (?:cok|fazla|az)) (?:musteri|kisi)|\bmusteri\w* (?:sayi|yuzde kac)",
        r"\bis_deleted\b",
        "Müşteri sayısına hesabını silenler girmez. is_deleted = 0 koşulunu ekle.",
    ),
    (
        r"\bsatista(?:ki\w*)?\b|\baktif urun|\bartik satil(?:mayan|miyor)",
        r"\bis_active\b",
        "Ürünün satışta olup olmadığı is_active sütunundadır (1: satışta, 0: artık satılmıyor). Bu koşulu ekle.",
    ),
    (
        r"\bhic\b.*\w(?:mayan|meyen|mamis|memis)|\ben az (?:satan|satil|siparis ver|harcayan|iade)",
        r"\bleft join\b|\bnot exists\b|\bnot in\b|\bcoalesce\b|\bexcept\b|\bis null\b",
        "Hiç kaydı olmayanlar da sonuca girer. FROM'a ürünleri ya da müşterileri yaz, NOT EXISTS ya da "
        "LEFT JOIN ile COALESCE(SUM(...), 0) kullan. Süzme koşulları WHERE'de kalsın.",
    ),
    (
        r"\bsiparis ver(?:ip|en|mis)\b|\balisveris yap(?:ip|an|mis)\b",
        r"\b(?:v_)?(?:orders|sales)\b",
        "Sipariş vermiş olma koşulu sorguda yok. Hiç siparişi olmayan müşterileri ele.",
    ),
    (
        r"\bnet (?:ciro|gelir|satis)",
        r"\brefund_amount\b",
        "Net ciro, iade edilen tutar (refund_amount) düşülmüş cirodur.",
    ),
    (
        r"(?:^|[^n] )musteriler\w*in yuzde kaci",  # "sipariş veren müşterilerin yüzde kaçı" bütün müşterileri sormaz
        r"\bfrom (?:v_)?customers\b",
        "Yüzdenin paydası bütün müşterilerdir, hiç sipariş vermeyenler de girer. Paydayı sipariş kayıtlarından değil müşteri listesinden say.",
    ),
)

# Bir yılın tamamını seçen koşul: BETWEEN '2025-01' AND '2025-12', LIKE '2025%', = '2025'. "Çeyreklere göre" gibi zaman
# ifadesi olan soruda gerekebilir, "ortalama kargo ücreti" gibi hiç zaman geçmeyen soruda veriyi sessizce daraltır.
_WHOLE_YEAR = re.compile(r"'(20\d\d)-01(?:-01)?' and '\1-12(?:-31)?'|(?:=|like|glob) ?'(20\d\d)(?:-?[%*])?'")
_TIME_WORD = re.compile(
    rf"\b(?:20\d\d|yil|sene|mevsim|ceyre|hafta|gun|saat|donem|son \d|{fold('|'.join(MONTHS))}|ay(?:da|in\w*|i|a|lar\w*|lik\w*)?\b)"
)

# Satış, iade ve iptal görünümlerinde bir siparişin birden çok satırı olur. Satır saymak orada sipariş saymak değildir.
_ROW_COUNT = r"\bcount\((?:\*|(?:\w+\.)?order_id)\)"

_ASKS_LINES = r"\bkalem|\bsatir"

# Tersi: sorguda ilk kalıp geçiyorsa soruda ikincisi de geçmelidir. Geçmiyorsa sonucu kimsenin istemediği bir koşul ya da kalem sayımı değiştiriyordur.
_UNASKED = (
    (
        r"\brefund_amount\b",
        r"\bnet\b|\biade|\bgeri\b",
        "Soru net ciro ya da iade sormuyor. Ciro denince iadeler düşülmez, refund_amount'u hesaptan çıkar.",
    ),
    (
        r"^(?=.*\bis_deleted ?= ?0\b).*\b(?:v_sales|order_items|(?:v_)?(?:orders|returns))\b",
        r"\bmusteri|\bkisi|\bkim|\buye|\bhesab|\balici|\bkullanici",
        "Hesabını silen müşterilerin siparişleri ve cirosu hesapta kalır. is_deleted koşulunu kaldır.",
    ),
    (
        r"^(?=.*\bis_active ?= ?1\b).*\b(?:v_sales|order_items|(?:v_)?returns)\b",
        r"\bsatista|\baktif|\bpasif|\bartik|\bhal[ae]|\bguncel|\bmevcut|\bdevam ed|\bsu an|\bhic\b|\ben az\b",  # son ikisi satışı değil ürün listesini sorar
        "Geçmiş satış ve iadelerde satıştan kalkmış ürünler de sayılır. is_active koşulunu kaldır.",
    ),
    (
        _WHOLE_YEAR,
        _TIME_WORD,
        "Soruda dönem geçmiyor ama sorgu tek bir yılı alıyor. Yıl koşulunu kaldır, bütün veriyi kullan.",
    ),
    (
        rf"{_ROW_COUNT} as \w*siparis(?:(?!\b(?:from|select)\b).)*\bfrom (?:(?!\bselect\b)[^()])*\bv_(?:sales|returns|cancelled_items)\b",
        _ASKS_LINES,
        "Bu görünümde bir siparişin birden çok satırı olur, COUNT(*) ve COUNT(order_id) satırları sayar. "
        "Siparişleri COUNT(DISTINCT order_id) ile say.",
    ),
    (
        rf"(?:\bavg\((?:\w+\.)?(?:revenue|quantity)\)|\bsum\([^()<>=]*\)[^(),]*/ ?{_ROW_COUNT})"
        r"(?:(?!\bfrom\b).)* from (?:(?!\bselect\b|\().)*\bv_sales\b",
        _ASKS_LINES,
        "v_sales'te her satır bir sipariş kalemidir; AVG de satır sayısına bölmek de kalem ortalamasını verir. "
        "Önce sorulan birime (ay, gün, sipariş, müşteri) göre topla, sonra bu toplamların ortalamasını al.",
    ),
)

# Pay ya da oran isteyen sorular. "Satışlar nasıl gidiyor?" bunu istemez, orada yüzdenin yanındaki ciro cevabın kendisidir.
_ASKS_SHARE = re.compile(r"\byuzde|%|\boran|\bpay|\bbolum|\bkacta kac|\bne kadari\b")

# Yüzdenin yanında miktarı da isteyen sorular: "cirosu ve payı", "kaç sipariş, yüzde kaçı". "Yüzde kaç" ve "cirodaki payı" miktar istemez.
_ASKS_AMOUNT = re.compile(r"(?<!\byuzde )\bkac\b|\bne kadar\b|\btutar|\bade[td]|\bsayi|\bciro(?:su|lari|muz)|\btl\b")

# customer_name = 'Selin Öztürk' bir kişiyi arar, customer_name IN (SELECT full_name ...) iki listeyi adla eşler.
_NAME_FILTER = re.compile(r"\b(?:customer|full)_name\)* ?(?:=|like\b|glob\b|in ?\() ?(?:\w+\()?'")
_NAME_JOIN = r"\b(?:customer|full)_name\)* ?(?:=|in ?\() ?(?:select\b|\w+\.(?:customer|full)_name\b)"
_TOTAL = re.compile(r"\b(?:sum|count|avg)\(")

# SELECT SUM(x) FROM ... ORDER BY ... LIMIT 5. Tek satır döndüğü için LIMIT etkisizdir, toplam bütün
# kayıtlardan hesaplanır. GROUP BY ve pencere fonksiyonu (OVER) varsa sorun yoktur.
_BALANCED = r"(?:(?!\b(?:select|group by)\b)(?:[^()]|\((?:[^()]|\([^()]*\))*\)))*"
_LIMIT_ON_TOTAL = (
    r"\bselect (?:(?!\b(?:from|select)\b).)*\b(?:sum|count|avg)\((?:(?!\b(?:from|select|over)\b).)*\bfrom\b"
    rf"{_BALANCED}\border by\b{_BALANCED}\blimit (?!1\b)\d"
)

# v_sales iptal edilen siparişleri içermez. Onlarla birleştirilince hata vermeden 0 ya da NULL döner.
_CANCELLED = r"\bstatus ?(?:=|in ?\() ?'cancelled'"
_CANCELLED_IN_SALES = (
    rf"\bv_sales\b{_BALANCED}(?:{_CANCELLED}|(?<!not )\bin ?\( ?select (?:\w+\.)?order_id from v_orders\b[^()]*{_CANCELLED})"
)

# Soru ne olursa olsun geri gönderilen SQL kalıpları.
_MISTAKES = (
    (_LIMIT_ON_TOTAL, "Toplama yapan SELECT'te LIMIT etkisizdir. Önce alt sorguda sırala ve LIMIT uygula, sonra dışarıda topla."),
    (
        r"\bleft join\b(?:(?!\b(?:join|where|group by)\b).)*\bis_(?:active|deleted)\b",
        "LEFT JOIN'in ON koşuluna yazılan is_active ya da is_deleted satır elemez. Bu koşulu WHERE'e taşı.",
    ),
    (_NAME_JOIN, "Müşterileri adla eşleştirme, aynı adı taşıyanlar karışır. customer_id ile eşleştir."),
    (
        _CANCELLED_IN_SALES,
        "v_sales'te iptal edilen sipariş yoktur, bu sorgu hep boş döner. İptal edilen siparişlerin tutarını (amount) ve ürünlerini v_cancelled_items'tan al.",
    ),
    (
        r"^(?=.*\bcity is not null\b).*\bover ?\( ?\)",
        "OVER () toplamına yalnızca WHERE'den kalan satırlar girer, şehri bilinmeyenler paydadan düşer. "
        "Paydayı (SELECT SUM(...) FROM ...) alt sorgusuyla hesapla.",
    ),
)


def find_problems(question: str, sql: str, known_values: list[str]) -> list[str]:
    """Bulduğu eksikleri modele yazılacak cümleler olarak döner. known_values: kategori, şehir ve kupon adları."""
    asked, written = fold(question), fold(sql)

    mentioned = dict.fromkeys(re.findall(r"\b20\d\d\b", question))
    mentioned |= {value: None for value in known_values if re.search(rf"\b{re.escape(fold(value))}{_SUFFIX}\b", asked)}
    problems = [
        f"Soruda '{value}' geçiyor ama sorguda bu koşul yok. Filtreyi ekle." for value in mentioned if fold(value) not in written
    ]
    problems += [
        advice for pattern, required, advice in _REQUIRED if re.search(pattern, asked) and not re.search(required, written)
    ]
    problems += [advice for pattern, reason, advice in _UNASKED if re.search(pattern, written) and not re.search(reason, asked)]
    problems += [advice for pattern, advice in _MISTAKES if re.search(pattern, written)]
    if _multiplies_rows_by_category(written):
        problems.append(
            "v_category_tree her ürünü bütün üst kategorileriyle eşler, süzmeden bağlanınca satırlar çoğalır. "
            "Kategoriyi category_id IN (SELECT category_id FROM v_category_tree WHERE ancestor = '...') ile seç."
        )
    if _repeats_sales_per_return(written):
        problems.append(
            "v_returns'te aynı satışın birden çok iadesi olabilir, bağlanınca satışın cirosu ve adedi o kadar kez toplanır. "
            "v_returns'e bağlanma, v_sales'teki refund_amount ve returned_quantity sütunlarını kullan."
        )
    if _counts_groups(asked, written):
        problems.append("İç sorgu birden çok sütuna göre grupladığı için COUNT(*) aynı kaydı birden çok kez sayar. COUNT(DISTINCT ...) ile say.")
    if _uses_main_category_unasked(asked, written):
        problems.append("Soru ana kategori demiyor. Kırılımda main_category yerine category kullan ve bunu varsayım olarak yaz.")
    if _merges_namesakes(written):
        problems.append("Aynı adı taşıyan farklı müşteriler var. customer_id ile grupla, SELECT'te kimlik yerine ad ve şehri göster.")
    return problems


def asks_for_one(question: str) -> bool:
    """'En çok satan ürün hangisi?' tek kayıt ister. 'Hangileri', 'ilk 5', 'her ay' ve 'şehirlere göre' liste ister."""
    asked = fold(question)
    superlative = re.search(r"\ben (?:cok|az|yuksek|dusuk|buyuk|kucuk|fazla|pahali|ucuz|sik)\b", asked)
    wants_list = re.search(r"\bher\b|\bgore\b|\bhangileri\b|\bkimler\b|\bhangi \w+l[ae]r\b|\b(?!20\d\d\b)\d+\b|\b(?:iki|uc|dort|bes|on)\b", asked)
    return bool(superlative and re.search(r"\bhangi(?:si)?\b|\bkim\b", asked) and not wants_list)


def unasked_amounts(question: str, formats: dict[str, str]) -> list[str]:
    """Yalnızca pay ya da oran sorulmuşken yüzdenin yanında dönen tutar ve adet sütunları. formats: sütun adı -> biçim."""
    asked = fold(question)
    if "percent" not in formats.values() or not _ASKS_SHARE.search(asked) or _ASKS_AMOUNT.search(asked):
        return []
    return [name for name, fmt in formats.items() if fmt in ("money", "count")]


def _uses_main_category_unasked(asked: str, written: str) -> bool:
    filtered = re.search(r"\bmain_category ?(?:=|in\b)", written)  # "Moda ve Kitap kategorilerini karşılaştır"
    return "kategori" in asked and "ana kategori" not in asked and "main_category" in written and not filtered


def _multiplies_rows_by_category(written: str) -> bool:
    outside_case = re.sub(r"\bcase when\b.*?\bend\b", "", written)  # CASE satır elemez
    return bool(re.search(r"\bjoin v_category_tree\b", written)) and not re.search(r"\b(?:ancestor|is_main)\b", outside_case)


def _repeats_sales_per_return(written: str) -> bool:
    """SUM(s.revenue) FROM v_sales s JOIN v_returns r: iki kez kısmi iade edilen satırın cirosu iki kez toplanır."""
    for columns, tables in re.findall(r"\bselect ((?:(?!\b(?:from|select)\b).)*)\bfrom ((?:(?!\b(?:select|where)\b)[^()])*)", written):
        sales = re.search(r"\bv_sales\b(?: as)?(?: (\w+))?", tables)
        measures = sales and rf"\bsum\((?:[^()]|\([^()]*\))*\b(?:revenue|discount_amount|{sales[1]}\.quantity)\b"
        if sales and "v_returns" in tables and re.search(measures, columns):
            return True
    return False


def _counts_groups(asked: str, written: str) -> bool:
    """'Aynı gün iki sipariş veren kaç müşteri var?': GROUP BY customer_id, order_date üstündeki COUNT(*) müşteri değil müşteri-gün sayar."""
    if "count(distinct" in written or not re.search(r"\bcount\(\*\)[^()]* from (?!v_)", written):
        return False
    return any(
        re.search(rf"\bkac (?:farkli )?{noun}", asked) and re.search(rf"\bgroup by (?=[^()]*\b{key}\b)[^()]*,", written)
        for noun, key in (("musteri", "customer_id"), ("urun", "product_id"), ("siparis", "order_id"))
    )


def _merges_namesakes(written: str) -> bool:
    if not _NAME_FILTER.search(written) or not re.search(r"\b(?:v_)?(?:sales|orders|returns|cancelled_items)\b", written):
        return False
    grouped = re.search(r"\bgroup by [^()]*\bcustomer_id\b", written)
    return "city" not in written or bool(_TOTAL.search(written) and not grouped)

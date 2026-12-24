"""İş kurallarını taşıyan SQL görünümleri.

Model ham tabloları değil buradaki görünümleri sorgular. "İptal edilen sipariş ciroya
girmez", "aylar Türkiye saatine göredir" gibi kurallar böylece her sorguda yeniden
yazılmaz, tek yerde durur.

Görünümler veritabanına yazılmaz; sorgunun başına CTE olarak eklenir (bkz. expand).
Çalıştırılan ve raporlanan SQL aynıdır, düz sqlite3 ile de çalışır.
Ham tablolar `main.` önekiyle yazılır ki modelin `orders` adını verdiği bir CTE onların yerine geçmesin.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

# --------------------------------------------------------------------------------------
# Görünümler
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class View:
    name: str
    about: str
    columns: dict[str, str]  # sütun adı -> modele gösterilen açıklama
    sql: str


CATEGORY_TREE = View(
    "v_category_tree",
    "Yalnızca kategori filtresi için, saymak için değil. Her kategori, kendisi ve bütün alt kategorileriyle eşleşir; "
    "ancestor süzülmeden bağlanırsa satırlar çoğalır.",
    {
        "ancestor": "kategori adı (ana, ara ya da alt düzey)",
        "category_id": "bu kategorinin ya da alt kategorilerinden birinin kimliği",
        "is_main": "ancestor en üst düzey kategoriyse 1",
    },
    # Özyinelemeli: her kategoriden başlayıp alt kategorilere iner.
    # UNION (UNION ALL değil): parent_id zincirinde döngü olsa bile özyineleme biter.
    """
    SELECT name AS ancestor, category_id, parent_id IS NULL AS is_main FROM main.categories
    UNION
    SELECT t.ancestor, c.category_id, t.is_main
    FROM v_category_tree t JOIN main.categories c ON c.parent_id = t.category_id
    """,
)

CATEGORIES = View(
    "v_categories",
    "Kategoriler, satır başına bir kategori.",
    {
        "category_id": "",
        "category": "kategori adı",
        "parent_category": "bir üst kategori, ana kategorilerde NULL",
        "main_category": "en üst düzey kategori",
    },
    """
    SELECT c.category_id, c.name AS category, p.name AS parent_category,
           (SELECT t.ancestor FROM v_category_tree t
             WHERE t.category_id = c.category_id AND t.is_main) AS main_category
    FROM main.categories c LEFT JOIN main.categories p ON p.category_id = c.parent_id
    """,
)

PRODUCTS = View(
    "v_products",
    "Ürünler, satır başına bir ürün. Pasif ürünler de vardır.",
    {
        "product_id": "",
        "product_name": "",
        "category_id": "",
        "category": "ürünün doğrudan bağlı olduğu kategori",
        "main_category": "en üst düzey kategori",
        "list_price": "güncel liste fiyatı, TL",
        "is_active": "1: satışta, 0: artık satılmıyor",
        "description": "",
    },
    """
    SELECT p.product_id, p.name AS product_name, p.category_id, c.category, c.main_category,
           p.list_price, p.is_active, p.description
    FROM main.products p LEFT JOIN v_categories c ON c.category_id = p.category_id
    """,
)

CUSTOMERS = View(
    "v_customers",
    "Müşteriler, satır başına bir müşteri. Müşteri saymak ve kayıt tarihi için. E-posta bilerek yoktur.",
    {
        "customer_id": "",
        "full_name": "tekil değildir, aynı adı taşıyan farklı müşteriler var",
        "city": "yazımı düzeltilmiş şehir, bilinmiyorsa NULL",
        "signup_date": "YYYY-MM-DD",
        "is_deleted": "1: hesabını silmiş",
    },
    """
    SELECT customer_id, full_name, {city} AS city, signup_date, is_deleted
    FROM main.customers
    """,
)

ORDERS = View(
    "v_orders",
    "Bütün siparişler, satır başına bir sipariş. İptal edilenler de vardır.",
    {
        "order_id": "",
        "customer_id": "",
        "customer_name": "tekil değildir",
        "city": "müşterinin şehri, bilinmiyorsa NULL",
        "status": "",
        "coupon_code": "kupon kullanılmadıysa NULL",
        "shipping_fee": "kargo ücreti, TL",
        "order_time": "Türkiye saati, YYYY-MM-DD HH:MM:SS",
        "order_date": "Türkiye saatine göre gün, YYYY-MM-DD",
        "order_month": "Türkiye saatine göre ay, YYYY-MM",
    },
    # Ad ve şehir burada durur ki ciroyu şehre bölen sorgu v_customers'a bağlanıp
    # alışkanlıkla is_deleted = 0 yazmasın: silinmiş müşterilerin siparişleri ciroya dahildir.
    """
    SELECT o.order_id, o.customer_id, c.full_name AS customer_name, c.city,
           o.status, o.coupon_code, o.shipping_fee,
           datetime(o.order_ts, '+3 hours') AS order_time,
           date(o.order_ts, '+3 hours') AS order_date,
           strftime('%Y-%m', o.order_ts, '+3 hours') AS order_month
    FROM main.orders o LEFT JOIN v_customers c ON c.customer_id = o.customer_id
    """,
)

SALES = View(
    "v_sales",
    "Ciroya giren sipariş satırları, satır başına bir sipariş kalemi. "
    "İptal edilen siparişler yoktur.",
    {
        "order_item_id": "",
        "order_id": "",
        "customer_id": "",
        "customer_name": "tekil değildir",
        "city": "müşterinin şehri, bilinmiyorsa NULL",
        "product_id": "",
        "coupon_code": "kupon kullanılmadıysa NULL",
        "order_date": "Türkiye saatine göre gün, YYYY-MM-DD",
        "order_month": "Türkiye saatine göre ay, YYYY-MM",
        "quantity": "satılan adet",
        "unit_price": "satış anındaki birim fiyat, TL",
        "discount_amount": "satıra uygulanan toplam indirim, TL",
        "revenue": "satırın cirosu, TL (indirim düşülmüş)",
        "returned_quantity": "bu satırdan iade edilen adet, yoksa 0",
        "refund_amount": "bu satır için iade edilen tutar, yoksa 0",
    },
    # İadeler önce satır bazında toplanır. Doğrudan JOIN yapılsaydı iki kez kısmi iade
    # edilen bir satırın cirosu iki kez sayılırdı.
    """
    SELECT i.order_item_id, i.order_id, o.customer_id, o.customer_name, o.city,
           i.product_id, o.coupon_code, o.order_date, o.order_month, i.quantity, i.unit_price, i.discount_amount,
           i.quantity * i.unit_price - i.discount_amount AS revenue,
           COALESCE(r.quantity, 0) AS returned_quantity,
           COALESCE(r.refund_amount, 0) AS refund_amount
    FROM main.order_items i
    JOIN v_orders o ON o.order_id = i.order_id AND o.status <> 'cancelled'
    LEFT JOIN (SELECT order_item_id, SUM(quantity) AS quantity,
                      SUM(refund_amount) AS refund_amount
               FROM main.returns GROUP BY order_item_id) r ON r.order_item_id = i.order_item_id
    """,
)

CANCELLED = View(
    "v_cancelled_items",
    "İptal edilen siparişlerin satırları, ciroya girmez. İptal edilen tutar ve ürünler yalnızca buradadır.",
    {
        "order_id": "",
        "customer_id": "",
        "customer_name": "tekil değildir",
        "city": "müşterinin şehri, bilinmiyorsa NULL",
        "product_id": "",
        "order_date": "",
        "order_month": "",
        "quantity": "",
        "amount": "satırın tutarı, TL (indirim düşülmüş)",
    },
    """
    SELECT i.order_id, o.customer_id, o.customer_name, o.city, i.product_id, o.order_date, o.order_month,
           i.quantity, i.quantity * i.unit_price - i.discount_amount AS amount
    FROM main.order_items i
    JOIN v_orders o ON o.order_id = i.order_id AND o.status = 'cancelled'
    """,
)

RETURNS = View(
    "v_returns",
    "İade kayıtları, satır başına bir iade.",
    {
        "return_id": "",
        "order_item_id": "",
        "order_id": "",
        "customer_id": "",
        "customer_name": "tekil değildir",
        "city": "müşterinin şehri, bilinmiyorsa NULL",
        "product_id": "",
        "return_date": "iadenin yapıldığı gün, YYYY-MM-DD",
        "return_month": "YYYY-MM",
        "quantity": "iade edilen adet",
        "reason": "iade nedeni",
        "refund_amount": "iade edilen tutar, TL",
    },
    """
    SELECT r.return_id, r.order_item_id, i.order_id, o.customer_id, o.customer_name, o.city, i.product_id,
           r.return_date, substr(r.return_date, 1, 7) AS return_month,
           r.quantity, r.reason, r.refund_amount
    FROM main.returns r
    JOIN main.order_items i ON i.order_item_id = r.order_item_id
    JOIN v_orders o ON o.order_id = i.order_id
    """,
)

# Sıra önemlidir: her görünüm yalnızca kendinden öncekilere başvurabilir.
VIEWS = (CATEGORY_TREE, CATEGORIES, PRODUCTS, CUSTOMERS, ORDERS, SALES, CANCELLED, RETURNS)

VIEW_NAMES = frozenset(view.name for view in VIEWS)


def expand(sql: str, city_sql: str = "city") -> str:
    """Sorgunun kullandığı görünümlerin tanımını sorgunun başına CTE olarak ekler."""
    used: list[View] = []
    text = sql
    for view in reversed(VIEWS):
        if re.search(rf"\b{view.name}\b", text):
            used.insert(0, view)
            text += view.sql  # bu görünümün dayandığı görünümler de eklensin
    if not used:
        return sql

    definitions = ",\n".join(
        f"{view.name} AS (\n    {view.sql.replace('{city}', city_sql).strip()}\n)" for view in used
    )
    own_with = re.match(r"\s*WITH\s+(?:RECURSIVE\s+)?", sql, re.IGNORECASE)
    if own_with:  # modelin kendi CTE'leri varsa listeyi birleştir
        return f"WITH RECURSIVE {definitions},\n{sql[own_with.end():]}"
    return f"WITH RECURSIVE {definitions}\n{sql}"


# --------------------------------------------------------------------------------------
# Türkçe metin: şehir yazımları ve ad araması
# --------------------------------------------------------------------------------------

PROVINCES = (
    "Adana Adıyaman Afyonkarahisar Ağrı Aksaray Amasya Ankara Antalya Ardahan Artvin Aydın "
    "Balıkesir Bartın Batman Bayburt Bilecik Bingöl Bitlis Bolu Burdur Bursa Çanakkale "
    "Çankırı Çorum Denizli Diyarbakır Düzce Edirne Elazığ Erzincan Erzurum Eskişehir "
    "Gaziantep Giresun Gümüşhane Hakkari Hatay Iğdır Isparta İstanbul İzmir Kahramanmaraş "
    "Karabük Karaman Kars Kastamonu Kayseri Kırıkkale Kırklareli Kırşehir Kilis Kocaeli "
    "Konya Kütahya Malatya Manisa Mardin Mersin Muğla Muş Nevşehir Niğde Ordu Osmaniye Rize "
    "Sakarya Samsun Siirt Sinop Sivas Şanlıurfa Şırnak Tekirdağ Tokat Trabzon Tunceli Uşak "
    "Van Yalova Yozgat Zonguldak"
).split()

_FOLD = str.maketrans("ıİşŞğĞüÜöÖçÇâÂîÎûÛ", "iissgguuooccaaiiuu")
_VARIANTS = {"c": "cCçÇ", "g": "gGğĞ", "i": "iIıİîÎ", "o": "oOöÖ", "s": "sSşŞ", "u": "uUüÜûÛ", "a": "aAâÂ"}


def fold(text: str) -> str:
    """Büyük/küçük harf, Türkçe karakter ve boşluk farklarını giderir: ' İSTANBUL' -> 'istanbul'."""
    # U+0307: 'İ'.lower() sonucunda kalan birleşik nokta
    return " ".join(text.translate(_FOLD).lower().replace("\u0307", "").split())


def city_names(raw_cities: list[tuple[str, int]]) -> dict[str, str | None]:
    """Veritabanındaki her ham şehir yazımını tek bir doğru yazıma eşler.

    Doğru yazım il listesinden gelir. Listede olmayan bir yerse en sık kullanılan yazım alınır.
    """
    groups: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for raw, count in raw_cities:
        groups[fold(raw)].append((count, raw))
    provinces = {fold(name): name for name in PROVINCES}

    names: dict[str, str | None] = {}
    for key, spellings in groups.items():
        correct = provinces.get(key) or " ".join(max(spellings)[1].split()) or None
        names.update((raw, correct) for _, raw in spellings)
    return names


def city_sql(names: dict[str, str | None]) -> str:
    """Şehir düzeltmesini SQL ifadesine çevirir: CASE city WHEN 'izmir' THEN 'İzmir' ... END."""

    def quote(value: str | None) -> str:
        return "NULL" if value is None else "'" + value.replace("'", "''") + "'"

    fixes = [f"WHEN {quote(raw)} THEN {quote(name)}" for raw, name in sorted(names.items()) if raw != name]
    return f"CASE city {' '.join(fixes)} ELSE city END" if fixes else "city"


_STRING = r"'(?:[^']|'')*'"
_LITERAL = rf"(?:{_STRING}|(?:LOWER|UPPER)\(\s*{_STRING}\s*\))"  # 'x' ya da LOWER('x')
_LIKE = re.compile(rf"\bLIKE\s*(?P<text>{_LITERAL})(?!\s*(?:ESCAPE\b|\|\|))", re.IGNORECASE)
_LOWERED = re.compile(
    rf"\b(?:LOWER|UPPER)\((?P<expression>(?:[^()]|\([^()]*\))+)\)\s*"
    rf"(?:(?P<sign>=|<>|!=)\s*(?P<text>{_LITERAL})(?!\s*\|\|)"
    rf"|(?P<word>(?:NOT\s+)?IN)\s*\(\s*(?P<list>{_LITERAL}(?:\s*,\s*{_LITERAL})*)\s*\))",
    re.IGNORECASE,
)


def fix_text_search(sql: str) -> str:
    """Büyük/küçük harf gözetmeyen metin aramalarını Türkçede de çalışan GLOB aramasına çevirir.

    SQLite'ta LIKE ve LOWER yalnızca ASCII harfleri tanır: 'çaydanlık' araması 'Çaydanlık' ürününü,
    LOWER(city) = 'izmir' koşulu 'İzmir'i bulamaz ve sorgu hata vermeden boş döner. GLOB'un karakter
    kümeleri ([cCçÇ]) ek fonksiyon tanımlamadan aynı işi yapar. Dönüştürülen biçimler: LIKE 'x' ve
    LOWER(ifade) =, <>, IN 'x'. Kalanlar modelin yazdığı gibi bırakılır.
    """

    def compare(match: re.Match[str]) -> str:
        texts = re.findall(_STRING, match["text"] or match["list"])
        tests = " OR ".join(f"{match['expression']} GLOB {_glob(text, is_like=False)}" for text in texts)
        negated = match["sign"] in ("<>", "!=") or (match["word"] or "").upper().startswith("NOT")
        return f"NOT ({tests})" if negated else f"({tests})"

    sql = _LOWERED.sub(compare, sql)
    return _LIKE.sub(lambda match: f"GLOB {_glob(re.search(_STRING, match['text'])[0], is_like=True)}", sql)


def _glob(literal: str, is_like: bool) -> str:
    """Tırnaklı SQL metnini, harflerin bütün yazımlarını kabul eden kalıba çevirir: 'çay' -> '[cCçÇ][aAâÂ][yY]'."""
    pattern = ""
    for char in literal[1:-1]:
        base = fold(char)
        if is_like and char in "%_":
            pattern += "*" if char == "%" else "?"
        elif char in "*?[":
            pattern += f"[{char}]"
        elif len(base) == 1 and base.isalpha():
            pattern += f"[{_VARIANTS.get(base, base + base.upper())}]"
        else:
            pattern += char
    return f"'{pattern}'"


# --------------------------------------------------------------------------------------
# Veri profili: modele verilen, kişisel olmayan özet
# --------------------------------------------------------------------------------------

MAX_LISTED_VALUES = 40
MAX_VALUE_LENGTH = 40


@dataclass(frozen=True)
class Profile:
    first_day: str
    last_day: str
    main_year: str  # siparişlerin çoğunun verildiği yıl
    categories: str
    cities: dict[str, str | None]
    coupons: list[str]
    reasons: list[str]
    statuses: list[str]
    filter_values: list[str]  # soruda geçerse sorguda da geçmesi beklenen kategori, şehir ve kuponlar


def read_profile(con: sqlite3.Connection) -> Profile:
    """Bağlanılan veritabanını tanır. Modele satır değil, yalnızca bu özet gider."""

    def values(sql: str) -> list[str]:
        found = [str(row[0]) for row in con.execute(sql)]
        # Çok sayıda ya da uzun değer kategori değil serbest metindir; prompt'a taşınmaz.
        listed = len(found) <= MAX_LISTED_VALUES and all(len(v) <= MAX_VALUE_LENGTH for v in found)
        return found if listed else []

    first_day, last_day = con.execute(
        "SELECT MIN(date(order_ts, '+3 hours')), MAX(date(order_ts, '+3 hours')) FROM orders"
    ).fetchone()
    # Son günün yılı kullanılamaz: 31 Aralık 21:00 UTC'den sonraki tek bir sipariş onu bir sonraki yıla taşır.
    main_year = con.execute(
        "SELECT strftime('%Y', order_ts, '+3 hours') FROM orders GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()
    raw_cities = con.execute("SELECT city, COUNT(*) FROM customers WHERE city IS NOT NULL GROUP BY city")
    cities = city_names(raw_cities.fetchall())
    categories = con.execute("SELECT category_id, name, parent_id FROM categories").fetchall()
    coupons = values("SELECT DISTINCT coupon_code FROM orders WHERE coupon_code IS NOT NULL ORDER BY 1")
    return Profile(
        first_day=first_day or "",
        last_day=last_day or "",
        main_year=main_year[0] if main_year else "",
        categories=_category_outline(categories),
        cities=cities,
        coupons=coupons,
        reasons=values("SELECT DISTINCT reason FROM returns ORDER BY 1"),
        statuses=values("SELECT DISTINCT status FROM orders ORDER BY 1"),
        filter_values=[name for _, name, _ in categories] + sorted({city for city in cities.values() if city}) + coupons,
    )


def _category_outline(rows: list[tuple[int, str, int | None]]) -> str:
    """Ağacı tek satırda yazar: 'Elektronik (Telefon, Bilgisayar), Kitap'."""
    children: dict[int | None, list[tuple[int, str]]] = defaultdict(list)
    for category_id, name, parent_id in rows:
        children[parent_id].append((category_id, name))

    def outline(parent: int | None, seen: frozenset[int]) -> str:
        parts = []
        for category_id, name in children[parent]:
            inner = outline(category_id, seen | {category_id}) if category_id not in seen else ""
            parts.append(f"{name} ({inner})" if inner else name)
        return ", ".join(parts)

    return outline(None, frozenset())

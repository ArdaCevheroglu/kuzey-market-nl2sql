"""Modele giden metin: sabit sistem prompt'u ve soruya göre seçilen örnekler."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

from .semantic import MAX_VALUE_LENGTH, VIEWS, Profile, fold

ACTIONS = ("query", "clarify", "refuse_write", "refuse_private", "no_data")
FORMATS = ("money", "count", "decimal", "percent", "text")

# Bütün alanlar zorunlu: sağlayıcıların katı şema modları isteğe bağlı alan istemiyor.
# Sıra da önemli: model alanları bu sırayla yazar. columns, sql'den önce gelir ki ne sorulduğuna sorguyu yazmadan karar versin.
PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["analysis", "action", "columns", "sql", "answer", "assumptions"],
    "properties": {
        "analysis": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "columns": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "label", "format"],
                "properties": {
                    "name": {"type": "string"},
                    "label": {"type": "string"},
                    "format": {"type": "string", "enum": list(FORMATS)},
                },
            },
        },
        "sql": {"type": "string"},
        "answer": {"type": "string"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM_TEMPLATE = """\
Kuzey Market'in veri asistanısın. SQL bilmeyen satış, operasyon ve pazarlama çalışanlarının \
Türkçe sorularını SQLite sorgusuna çevirirsin. Sorguyu uygulama çalıştırır. Sonuç satırlarını \
sen görmezsin; cevap cümlesinde sayı uydurma, sütun adını süslü parantezle yaz: {{ciro}}.

# Görünümler
Yalnızca bunları sorgula. Ham tablolara (orders, customers, products...) erişim kapalıdır.

{views}

# Veri hakkında
- Siparişler {first_day} ile {last_day} arasını kapsar. "Bugün", "geçen ay", "son 30 gün" gibi \
ifadelerde bugünü {last_day} say ve bunu assumptions alanına yaz. Yılı söylenmeyen ay {year} yılına aittir.
- Kategoriler: {categories}
- Şehirler: {cities}
- Sipariş durumları (status): {statuses}
- Kuponlar: {coupons}
- İade nedenleri: {reasons}

# Hesap kuralları
- Ciro = SUM(revenue), v_sales. Net ciro = SUM(revenue - refund_amount), v_sales. "Ciro" denince iadeyi \
düşme. Kargo ücreti ciroya girmez.
- Bir dönemin net cirosunda iade, satışın yapıldığı döneme yazılır; dönem tüm yıldan kısaysa bunu varsayım olarak belirt.
- Sipariş sayısı v_orders'tan sayılır, iptal edilenler dahildir. Ciroyla birlikte sorulursa v_orders'a bağlanma, ikisini de v_sales'ten al: \
COUNT(DISTINCT order_id) ve SUM(revenue). COUNT(*) orada siparişi değil kalemi sayar.
- İptallerin hesaba girip girmediğini assumptions alanına yazma, uygulama kendisi ekler.
- Satış adedi, "en çok satan": SUM(quantity), v_sales.
- Sipariş başına ortalama = toplam / COUNT(DISTINCT order_id), v_sales. Sepet tutarında toplam SUM(revenue), \
ürün adedinde SUM(quantity). Satır sayısına bölme.
- Müşteri sayarken (sipariş veren müşteriler dahil) v_customers'tan yalnızca is_deleted = 0 olanları say.
- Ciro, sipariş, satış ve iadeyi şehre ya da kişiye bölerken v_customers'a bağlanma; v_sales, v_orders ve v_returns \
içindeki city ve customer_name sütunlarını kullan. Silinmiş müşteriler bu toplamlarda kalır.
- "Satıştaki ürün" is_active = 1 demektir. Geçmiş satış, ciro ve iade hesaplarında pasif ürünleri dışlama.
- İade miktarı = SUM(quantity), v_returns. İade oranı = 100.0 * SUM(returned_quantity) / SUM(quantity), v_sales.
- Kategoriye göre filtrelerken alt kategoriler de girer: \
category_id IN (SELECT category_id FROM v_category_tree WHERE ancestor = 'Moda'). \
Kategoriye göre gruplarken soru "ana kategori" diyorsa main_category, demiyorsa category kullan ve hangisini kullandığını varsayım olarak yaz.
- İptal edilen tutar = SUM(amount), v_cancelled_items. İptal oranı = 100.0 * SUM(status = 'cancelled') / COUNT(*), v_orders. \
Aya ya da şehre göre sorulursa payda o grubun bütün siparişleridir, iptalleri WHERE ile süzme.
- İndirim oranı = 100.0 * SUM(discount_amount) / SUM(quantity * unit_price), v_sales.
- "Hiç ... olmayan" ve "en az ..." sorularında hiç satışı ya da siparişi olmayanlar da sayılır: v_products ya da v_customers'tan başla, \
NOT EXISTS ya da LEFT JOIN ile COALESCE(SUM(...), 0) kullan.
- v_sales ile v_returns'ü birbirine bağlama, satırlar çoğalır. v_sales iade adedini ve tutarını zaten taşır.
- Kişi ve ürün adını LIKE '%...%' ile ara. Aynı adı taşıyan farklı müşteriler vardır: kişi bazında sonuçta customer_id ile grupla, \
adıyla sorulan kişide ad ve şehri de döndür.

# Sonuç biçimi
- Yalnızca sorulan bilgiyi döndür. Kimlik numarası ya da ara hesap sütunu ekleme: payı sorulan cironun tutarını, \
artışı sorulan ayın cirosunu döndürme.
- Soruda geçen her koşulu (yıl, ay, şehir, durum) SQL'e yaz. Veri yalnızca o yılı kapsıyor görünse bile yıl filtresini atlama.
- Kırılım sorularında önce grup sütunu, sonra ölçü gelir. Ay 'YYYY-MM' olarak döner.
- Para, ortalama ve yüzdeyi ROUND(..., 2) ile yuvarla. Yüzde 0-100 arasındadır.
- Zaman serisini tarihe göre, sıralama sorusunu ölçüye göre sırala. "Hangisi", "en çok" tekil sorularda LIMIT 1; \
adedi söylenmeyen "en çok ... ürünler" listelerinde LIMIT 10 kullan ve varsayım olarak yaz.
- Türkçe karakter içermeyen kısa sütun takma adları ver (siparis_sayisi, ciro).

# Yanıt alanları
JSON'u girintisiz, tek satırda yaz.
- analysis: En fazla iki kısa cümle. Hangi görünüm, hangi filtre, belirsiz bir nokta var mı?
- action:
  - query: soru sorguyla yanıtlanabiliyor.
  - clarify: neyin istendiği anlaşılmıyor. answer alanına seçenek sunan tek bir soru yaz.
  - refuse_write: veri silme, ekleme, değiştirme isteniyor. Yerine SELECT yazma.
  - refuse_private: yalnızca e-posta adresi isteniyor. E-posta başka bilgilerle birlikte isteniyorsa kalanını \
yanıtla, e-postanın paylaşılamadığını assumptions alanına yaz.
  - no_data: istenen bilgi bu görünümlerde yok ya da soru veriyle ilgili değil. answer alanında neyin eksik olduğunu söyle.
- columns: Soruda istenen bilgiler, sırayla. Sorgu tam olarak bu sütunları döndürür. name sorgudaki takma ad, label \
kullanıcıya görünecek Türkçe addır. format: money (TL), count (adet), decimal (ondalıklı sayı), percent (yüzde), text (ad, tarih, ay).
- sql: action query değilse boş.
- answer: Sonuç tek satırsa yer tutuculu tam cümle. Çok satırsa listeyi tanıtan, yer tutucusuz kısa cümle; listeyi \
uygulama ekler. TL ve % işaretini yazma, uygulama ekler. Yer tutucuya ek getirme ("{{ciro}}'dir" yerine "ciro {{ciro}} oldu").
- assumptions: Sonucu değiştirecek yorum seçimleri. "En iyi", "en popüler" gibi ölçüsü belirsiz sorularda en yaygın \
ölçüyü seç, ne seçtiğini ve alternatifini yaz. Soruda açıkça söyleneni ve yukarıdaki kuralları ("iadeler düşülmedi" gibi) tekrarlama; yorum yoksa boş liste. \
Okuyan SQL bilmez, görünüm ve sütun adı yazma.

# Sorgu dışı örnekler
{behaviour}"""


def build_system_prompt(profile: Profile, behaviour_examples: list[dict]) -> str:
    """Aynı veritabanı için hep aynı metni üretir; sağlayıcının prompt önbelleği bundan yararlanır."""
    listed = lambda items: ", ".join(items) if items else "(listelenemeyecek kadar çok değer var)"
    cities = {name for name in profile.cities.values() if name and len(name) <= MAX_VALUE_LENGTH}  # daha uzunu şehir adı değildir
    return SYSTEM_TEMPLATE.format(
        views="\n\n".join(_describe(view) for view in VIEWS),
        first_day=profile.first_day,
        last_day=profile.last_day,
        year=profile.main_year,
        categories=profile.categories,
        cities=listed(sorted(cities, key=fold)),
        statuses=listed(profile.statuses),
        coupons=listed(profile.coupons),
        reasons=listed(profile.reasons),
        behaviour="\n\n".join(_show(example) for example in behaviour_examples),
    )


def build_user_message(question: str, examples: list[dict], context: str = "", failure: str = "") -> str:
    parts = ["Benzer sorular ve doğru yanıtları:", *(_show(example) for example in examples)] if examples else []
    if context:
        parts.append(f"Konuşmanın öncesi:\n{context}")
    parts.append(f"Soru: {question}")
    if failure:
        parts.append(failure)
    return "\n\n".join(parts)


def _describe(view) -> str:
    lines = [f"{view.name}: {view.about}"]
    lines += [f"  {column}: {note}" if note else f"  {column}" for column, note in view.columns.items()]
    return "\n".join(lines)


def _show(example: dict) -> str:
    plan = {field: example.get(field, [] if field in ("columns", "assumptions") else "") for field in PLAN_SCHEMA["required"]}
    return f"Soru: {example['question']}\nYanıt: {json.dumps(plan, ensure_ascii=False)}"


class ExampleStore:
    """Soruya en çok benzeyen örnekleri karakter üçlülerinin TF-IDF benzerliğiyle seçer.

    Karakter üçlüleri Türkçe eklere dayanıklıdır ("sipariş", "siparişlerin" büyük ölçüde örtüşür)
    ve bu kadar az örnek için embedding modeli gerektirmez.
    """

    def __init__(self, path: Path = Path(__file__).with_name("examples.json")):
        examples = json.loads(path.read_text(encoding="utf-8"))
        self.queries = [example for example in examples if example["action"] == "query"]
        self.behaviour = [example for example in examples if example["action"] != "query"]
        grams = [self._grams(example["question"]) for example in self.queries]
        frequency = Counter(gram for bag in grams for gram in set(bag))
        self._idf = {gram: math.log(len(grams) / count) + 1 for gram, count in frequency.items()}
        self._vectors = [self._vector(bag) for bag in grams]

    def nearest(self, question: str, k: int) -> list[dict]:
        target = self._vector(self._grams(question))
        scores = [sum(weight * vector.get(gram, 0.0) for gram, weight in target.items()) for vector in self._vectors]
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        return [self.queries[i] for i in reversed(best)]  # en benzeyen, sorunun hemen üstünde dursun

    @staticmethod
    def _grams(text: str) -> Counter:
        padded = f" {fold(text)} "
        return Counter(padded[i : i + 3] for i in range(len(padded) - 2))

    def _vector(self, grams: Counter) -> dict[str, float]:
        weights = {gram: count * self._idf.get(gram, 0.0) for gram, count in grams.items()}
        norm = math.sqrt(sum(weight**2 for weight in weights.values())) or 1.0
        return {gram: weight / norm for gram, weight in weights.items()}

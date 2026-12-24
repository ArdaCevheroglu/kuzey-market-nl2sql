"""Karşılaştırma için görünümsüz sürüm: model ham tabloları görür, iş kuralları yalnızca prompt'tadır.

Üründe kullanılmaz. Görünümlerin doğruluğa katkısını ölçmek için vardır:

    python eval/run_eval.py --db data/ecommerce_dev.db --variant gorunumsuz
"""

from __future__ import annotations

import re
from pathlib import Path

from nl2sql.assistant import Assistant
from nl2sql.database import Database

TABLES = """\
# Tablolar
- categories(category_id, name, parent_id): Ürün kategorileri. parent_id üst kategoriyi gösterir, ana kategorilerde boştur.
- customers(customer_id, full_name, email, city, signup_date, is_deleted): Müşteriler. is_deleted = 1 olanlar hesabını silmiştir. \
signup_date YYYY-MM-DD biçimindedir. full_name tekil değildir. email sütunu okunamaz.
- products(product_id, name, category_id, list_price, is_active, description): Ürünler. list_price güncel liste fiyatıdır. \
is_active = 0 olanlar artık satılmıyor.
- orders(order_id, customer_id, order_ts, status, coupon_code, shipping_fee): Siparişler. order_ts UTC olarak tutulur, \
YYYY-MM-DD HH:MM:SS biçimindedir. Kupon kullanılmadıysa coupon_code NULL'dır.
- order_items(order_item_id, order_id, product_id, quantity, unit_price, discount_amount): Sipariş satırları. unit_price satış \
anındaki birim fiyattır. discount_amount o satıra uygulanan toplam indirimdir (TL).
- returns(return_id, order_item_id, return_date, quantity, reason, refund_amount): İadeler. Bir sipariş satırının bir kısmı ya da \
tamamı, birden çok kayıtla iade edilmiş olabilir. return_date YYYY-MM-DD biçimindedir.

"""

RULES = """\
# Hesap kuralları
- Ciro = SUM(quantity * unit_price - discount_amount), iptal edilmemiş siparişlerin satırlarından. Net ciro = ciro - iade edilen \
tutarlar (refund_amount). "Ciro" denince iadeyi düşme. Kargo ücreti ciroya girmez.
- Ay, gün ve yıl Türkiye saatine (UTC+3) göredir. order_ts'yi '+3 hours' ile çevir. signup_date ve return_date yerel gündür.
- Bir dönemin net cirosunda iade, satışın yapıldığı döneme yazılır; dönem tüm yıldan kısaysa bunu varsayım olarak belirt.
- Sipariş sayısına iptal edilenler dahildir. Soru sipariş durumundan söz etmiyorsa "iptal edilen siparişler dahil" varsayımını yaz.
- Satış adedi, "en çok satan": iptal edilmemiş siparişlerde SUM(quantity).
- Ortalama sipariş (sepet) tutarı = ciro / iptal edilmemiş sipariş sayısı.
- Müşteri sayarken (sipariş veren müşteriler dahil) yalnızca is_deleted = 0 olanları say. Ciro, sipariş ve satış toplamlarında \
silinmiş müşterileri dışlama.
- "Satıştaki ürün" is_active = 1 demektir. Geçmiş satış, ciro ve iade hesaplarında pasif ürünleri dışlama.
- İade miktarı = iade kayıtlarındaki SUM(quantity). İade oranı = 100.0 * iade edilen adet / iptal edilmemiş siparişlerde satılan adet.
- Kategoriler ağaç yapısındadır. Kategoriye göre filtrelerken bütün alt kategoriler de girer. Gruplarken soru "ana kategori" \
diyorsa en üst düzeyi, demiyorsa ürünün bağlı olduğu kategoriyi kullan ve hangisini kullandığını varsayım olarak yaz.
- Şehir adları tutarsız yazılmıştır, aynı şehrin bütün yazımlarını birleştir ve doğru yazımla göster. Yazımlar: {cities}
- Kişi ve ürün adını LIKE '%...%' ile ara. Müşteri bazında gruplarken customer_id ile grupla.

"""


class RawDatabase(Database):
    """Ham tabloları okuyabilir. Yazma, e-posta, süre ve satır korumaları aynıdır."""

    views_only = False


class BaselineAssistant(Assistant):
    def __init__(self, db_path: Path, llm):
        db = RawDatabase(db_path)
        super().__init__(db, llm, example_count=0)
        rules = RULES.format(cities=", ".join(f"'{raw}'" for raw in sorted(db.profile.cities)))
        system = re.sub(r"# Görünümler\n.*?(?=# Veri hakkında)", lambda _: TABLES, self._system, flags=re.DOTALL)
        self._system = re.sub(r"# Hesap kuralları\n.*?(?=# Sonuç biçimi)", lambda _: rules, system, flags=re.DOTALL)

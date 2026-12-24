"""Aynı şemada, farklı verili bir test veritabanı üretir.

Geliştirme veritabanında rastlanmayan ama şemanın izin verdiği durumları bilerek içerir.
Kurallardan birini atlayan bir sorgu burada farklı bir sonuç verir (bkz. tests/test_eval.py).

    python eval/make_shadow_db.py --source data/ecommerce_dev.db --out eval/shadow.db
"""

from __future__ import annotations

import argparse
import random
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

CITIES = {
    "İstanbul": ["İstanbul", "ISTANBUL", "istanbul", "İSTANBUL ", "Istanbul"],
    "Ankara": ["Ankara", "ANKARA", " Ankara"],
    "İzmir": ["İzmir", "IZMIR", "izmir ", "Izmir"],
    "Şanlıurfa": ["Şanlıurfa", "Sanliurfa", "ŞANLIURFA"],
    "Eskişehir": ["Eskişehir", "ESKISEHIR", "eskişehir"],
    "Kocaeli": ["Kocaeli", "KOCAELİ"],
    "Muğla": ["Mugla", "Muğla"],
}
FIRST = "Elif Selin Mert Ece Burak Zeynep Hakan İrem Can Derya Kerem Buse Tolga Fatma Ahmet".split()
LAST = "Koç Öztürk Kara Şahin Yılmaz Çelik Demir Aslan Güneş Doğan Kaya Aydın".split()
REASONS = ["Beden uymadı", "Ürün hasarlı geldi", "Vazgeçtim", "Geç teslim edildi", "Yanlış ürün gönderildi"]
COUPONS = {None: 0.0, "KASIM20": 0.20, "YAZ30": 0.30, "HOSGELDIN10": 0.10}
TURKEY = timedelta(hours=3)


def build(source: Path, target: Path, seed: int = 11) -> None:
    rng = random.Random(seed)
    target.unlink(missing_ok=True)
    old = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    new = sqlite3.connect(target)
    for (ddl,) in old.execute("SELECT sql FROM sqlite_master WHERE type = 'table'"):
        new.execute(ddl)
    _catalog(old, new, rng)
    customers = _customers(new, rng)
    _orders(new, rng, customers)
    new.commit()
    new.close()
    old.close()


def _catalog(old: sqlite3.Connection, new: sqlite3.Connection, rng: random.Random) -> None:
    new.executemany("INSERT INTO categories VALUES (?, ?, ?)", old.execute("SELECT * FROM categories"))
    # Üç düzeyli dal: Elektronik > Telefon > Telefon Kılıfı
    phone = old.execute("SELECT category_id FROM categories WHERE name = 'Telefon'").fetchone()[0]
    new.execute("INSERT INTO categories VALUES (90, 'Telefon Kılıfı', ?)", (phone,))
    for product_id, name, category_id, price, _active, description in old.execute("SELECT * FROM products"):
        if name.startswith("Telefon Kılıfı"):
            category_id = 90
        if name == "Çaydanlık Mini":
            name = "ÇAYDANLIK Mini"
        price = round(price * rng.uniform(0.6, 1.5), 2)
        active = int(rng.random() > 0.15)
        new.execute("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)", (product_id, name, category_id, price, active, description))


def _customers(new: sqlite3.Connection, rng: random.Random) -> list[tuple[int, datetime]]:
    """Sipariş verecek müşterileri kayıt tarihleriyle döner."""
    customers = []
    for customer_id in range(1, 321):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        city = rng.choice(CITIES[rng.choice(list(CITIES))]) if rng.random() > 0.06 else rng.choice([None, ""])
        signup = datetime(2023, 1, 1) + timedelta(days=rng.randrange(1050))
        deleted = int(rng.random() < 0.12)
        email = f"user{customer_id}@example.com"
        new.execute("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)", (customer_id, name, email, city, f"{signup:%Y-%m-%d}", deleted))
        if rng.random() > 0.2:  # her beş müşteriden biri hiç sipariş vermemiş
            customers.append((customer_id, signup))
    return customers


def _orders(new: sqlite3.Connection, rng: random.Random, customers: list[tuple[int, datetime]]) -> None:
    # Kimliği 40'ın katı olan ürünler hiç satılmaz.
    prices = new.execute("SELECT product_id, list_price FROM products WHERE product_id % 40 <> 0").fetchall()
    item_id = return_id = 0
    for order_id in range(1, 2201):
        local = datetime(2025, 1, 1) + timedelta(seconds=rng.randrange(365 * 86_400))
        if order_id % 9 == 0:  # ayın ilk gününün ilk saatleri: UTC'ye göre önceki ay (Ocak için önceki yıl)
            local = datetime(2025, rng.randint(1, 12), 1, rng.randint(0, 2), rng.randint(0, 59))
        if order_id > 2190:  # Türkiye saatine göre 2026
            local = datetime(2026, 1, 1, rng.randint(0, 2), rng.randint(0, 59))
        customer_id = rng.choice([known for known, signup in customers if signup < local])
        status = rng.choices(["delivered", "shipped", "pending", "cancelled"], [80, 5, 3, 12])[0]
        coupon = rng.choices(list(COUPONS), [70, 10, 10, 10])[0]
        fee = rng.choice([0.0, 39.9, 59.9])
        new.execute(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)",
            (order_id, customer_id, f"{local - TURKEY:%Y-%m-%d %H:%M:%S}", status, coupon, fee),
        )
        for product_id, list_price in rng.sample(prices, rng.randint(1, 4)):
            item_id += 1
            quantity = rng.randint(1, 4)
            unit_price = round(list_price * rng.uniform(0.8, 1.0), 2)
            discount = round(quantity * unit_price * COUPONS[coupon], 2)
            new.execute(
                "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)",
                (item_id, order_id, product_id, quantity, unit_price, discount),
            )
            if rng.random() > (0.12 if status in ("delivered", "cancelled") else 0.0):
                continue
            # Aynı satır birden çok kez kısmen iade edilebilir; iptal edilen siparişte de iade kaydı olabilir.
            for _ in range(quantity if rng.random() < 0.6 else 1):
                return_id += 1
                day = local + timedelta(days=rng.randint(2, 25))
                refund = round((quantity * unit_price - discount) / quantity, 2)
                new.execute(
                    "INSERT INTO returns VALUES (?, ?, ?, ?, ?, ?)",
                    (return_id, item_id, f"{day:%Y-%m-%d}", 1, rng.choice(REASONS), refund),
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, required=True, help="şema ve ürün kataloğunun alınacağı veritabanı")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=11)
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    build(options.source, options.out, options.seed)
    print(f"Yazıldı: {options.out}")

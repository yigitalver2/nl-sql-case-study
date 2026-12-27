"""Aynı şemaya sahip, verisi değiştirilmiş bir veritabanı kopyası üretir.

Kaynak veritabanı değiştirilmez; önce kopyalanır, değişiklikler kopyada yapılır.
Aynı seed her zaman aynı çıktıyı üretir.

    python -m evaluation.make_variant_db --src ecommerce_dev.db --out variant.db --seed 7

Yapılan değişiklikler:
  - Bazı siparişler ay ve yıl sınırlarına taşınır (UTC'de bir ay, Türkiye
    saatinde sonraki ay): 31 Aralık gecesi → TR'de 2026, 31 Aralık 2024 gecesi
    → TR'de 2025.
  - Bazı şehirler yeni yazım varyantlarıyla değiştirilir.
  - Bazı müşteriler silinmiş, bazı ürünler pasif yapılır.
  - İadesi olmayan bazı teslim edilmiş siparişler iptal edilir.
  - Bazı satırların birim fiyatı değiştirilir.
  - Bir yaprak kategorinin altına yeni bir alt kategori eklenir ve ürünlerinin
    bir kısmı oraya taşınır (3. seviye).
"""

from __future__ import annotations

import argparse
import random
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

CITY_VARIANTS = (
    lambda c: c.upper(),
    lambda c: c.lower(),
    lambda c: f"  {c}",
    lambda c: f"{c} ",
    lambda c: c.replace("İ", "I").replace("ş", "s").replace("ı", "i").replace("ğ", "g"),
)


def _boundary_timestamps(rng: random.Random, n: int) -> list[str]:
    """UTC'de bir ayın son günü 21:00-23:59 arası (TR'de sonraki ayın ilk günü)."""
    stamps = ["2025-12-31 22:10:00", "2024-12-31 21:30:00"]
    for _ in range(n - len(stamps)):
        month = rng.randint(1, 11)
        first_of_next = datetime(2025, month + 1, 1)
        last_day = first_of_next - timedelta(days=1)
        ts = last_day.replace(hour=rng.randint(21, 23), minute=rng.randint(0, 59))
        stamps.append(ts.strftime("%Y-%m-%d %H:%M:%S"))
    return stamps


def _ids(conn: sqlite3.Connection, sql: str) -> list[int]:
    return [r[0] for r in conn.execute(sql)]


def _shift_orders_to_boundaries(conn, rng) -> int:
    order_ids = _ids(conn, "SELECT order_id FROM orders ORDER BY order_id")
    chosen = rng.sample(order_ids, 40)
    for oid, ts in zip(chosen, _boundary_timestamps(rng, len(chosen))):
        conn.execute("UPDATE orders SET order_ts = ? WHERE order_id = ?", (ts, oid))
    return len(chosen)


def _respell_cities(conn, rng) -> int:
    rows = conn.execute("SELECT customer_id, city FROM customers WHERE city IS NOT NULL").fetchall()
    chosen = rng.sample(rows, 40)
    for cid, city in chosen:
        new_city = rng.choice(CITY_VARIANTS)(city.strip())
        conn.execute("UPDATE customers SET city = ? WHERE customer_id = ?", (new_city, cid))
    return len(chosen)


def _delete_customers(conn, rng) -> int:
    ids = _ids(conn, "SELECT customer_id FROM customers WHERE is_deleted = 0 ORDER BY customer_id")
    chosen = rng.sample(ids, 15)
    conn.executemany("UPDATE customers SET is_deleted = 1 WHERE customer_id = ?", [(i,) for i in chosen])
    return len(chosen)


def _deactivate_products(conn, rng) -> int:
    ids = _ids(conn, "SELECT product_id FROM products WHERE is_active = 1 ORDER BY product_id")
    chosen = rng.sample(ids, 6)
    conn.executemany("UPDATE products SET is_active = 0 WHERE product_id = ?", [(i,) for i in chosen])
    return len(chosen)


def _cancel_orders(conn, rng) -> int:
    ids = _ids(
        conn,
        """SELECT o.order_id FROM orders o WHERE o.status = 'delivered' AND NOT EXISTS (
               SELECT 1 FROM returns r JOIN order_items oi ON oi.order_item_id = r.order_item_id
               WHERE oi.order_id = o.order_id) ORDER BY o.order_id""",
    )
    chosen = rng.sample(ids, 60)
    conn.executemany("UPDATE orders SET status = 'cancelled' WHERE order_id = ?", [(i,) for i in chosen])
    return len(chosen)


def _reprice_lines(conn, rng) -> int:
    ids = _ids(
        conn,
        """SELECT order_item_id FROM order_items oi WHERE NOT EXISTS (
               SELECT 1 FROM returns r WHERE r.order_item_id = oi.order_item_id) ORDER BY order_item_id""",
    )
    chosen = rng.sample(ids, len(ids) // 5)
    for iid in chosen:
        factor = rng.uniform(0.8, 1.2)
        conn.execute(
            "UPDATE order_items SET unit_price = ROUND(unit_price * ?, 2) WHERE order_item_id = ?",
            (factor, iid),
        )
    return len(chosen)


def _add_third_level_category(conn, rng) -> str:
    leaves = conn.execute(
        """SELECT c.category_id, c.name FROM categories c
           WHERE c.parent_id IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM categories ch WHERE ch.parent_id = c.category_id)
             AND (SELECT COUNT(*) FROM products p WHERE p.category_id = c.category_id) >= 4
           ORDER BY c.category_id"""
    ).fetchall()
    parent_id, parent_name = rng.choice(leaves)
    new_id = conn.execute("SELECT MAX(category_id) + 1 FROM categories").fetchone()[0]
    new_name = f"{parent_name} Özel"
    conn.execute("INSERT INTO categories VALUES (?, ?, ?)", (new_id, new_name, parent_id))
    products = _ids(
        conn, f"SELECT product_id FROM products WHERE category_id = {int(parent_id)} ORDER BY product_id"
    )
    for pid in products[: len(products) // 2]:
        conn.execute("UPDATE products SET category_id = ? WHERE product_id = ?", (new_id, pid))
    return new_name


def make_variant(src: str | Path, out: str | Path, seed: int = 7, force: bool = False) -> dict:
    src, out = Path(src).resolve(), Path(out).resolve()
    if src == out:
        raise ValueError("Output path must differ from source path")
    if out.exists() and not force:
        raise FileExistsError(f"{out} already exists (use --force to overwrite)")

    shutil.copyfile(src, out)
    rng = random.Random(seed)
    conn = sqlite3.connect(out)
    try:
        summary = {
            "orders_moved_to_boundaries": _shift_orders_to_boundaries(conn, rng),
            "cities_respelled": _respell_cities(conn, rng),
            "customers_deleted": _delete_customers(conn, rng),
            "products_deactivated": _deactivate_products(conn, rng),
            "orders_cancelled": _cancel_orders(conn, rng),
            "lines_repriced": _reprice_lines(conn, rng),
            "new_category": _add_third_level_category(conn, rng),
        }
        conn.commit()
    finally:
        conn.close()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a same-schema database with altered data.")
    parser.add_argument("--src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    summary = make_variant(args.src, args.out, args.seed, args.force)
    for key, value in summary.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import re
import sqlite3
from typing import Any


def query_order(db: sqlite3.Connection, order_id: str, user_id: int) -> dict[str, Any] | None:
    if not re.fullmatch(r"SG\d{11}", order_id, re.I):
        return None
    row = db.execute("SELECT o.*,p.title FROM orders o JOIN products p ON p.sku_id=o.sku_id WHERE o.order_id=? AND o.user_id=?", (order_id.upper(), user_id)).fetchone()
    return dict(row) if row else None


def query_logistics(db: sqlite3.Connection, order_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM logistics WHERE order_id=?", (order_id.upper(),)).fetchone()
    return dict(row) if row else None

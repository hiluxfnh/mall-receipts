"""Data layer and business rules for MallReceipts.

Every function that touches tenant data takes the tenant id as an argument and
puts it in the WHERE clause. The tenant id always comes from the verified API
token (see server.py), never from the request body.
"""
import hashlib
import os
import sqlite3
from datetime import datetime, timezone

TAX_PERCENT = int(os.environ.get("MALL_TAX_PERCENT", "10"))
CURRENCY = os.environ.get("MALL_CURRENCY", "USD")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    monthly_receipt_limit INTEGER NOT NULL CHECK (monthly_receipt_limit >= 0)
);
CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    plan TEXT NOT NULL REFERENCES plans(code)
);
CREATE TABLE IF NOT EXISTS api_tokens (
    token_hash TEXT PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id)
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    discount_percent INTEGER NOT NULL DEFAULT 0 CHECK (discount_percent BETWEEN 0 AND 100),
    UNIQUE (tenant_id, sku)
);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    receipt_no INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    subtotal_cents INTEGER NOT NULL,
    item_discount_cents INTEGER NOT NULL,
    extra_discount_percent INTEGER NOT NULL,
    extra_discount_cents INTEGER NOT NULL,
    tax_percent INTEGER NOT NULL,
    tax_cents INTEGER NOT NULL,
    total_cents INTEGER NOT NULL,
    UNIQUE (tenant_id, receipt_no)
);
CREATE INDEX IF NOT EXISTS receipts_tenant_month ON receipts (tenant_id, created_at);
CREATE TABLE IF NOT EXISTS receipt_items (
    id INTEGER PRIMARY KEY,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    discount_percent INTEGER NOT NULL,
    line_total_cents INTEGER NOT NULL
);
"""


class ApiError(Exception):
    def __init__(self, status, code, message, extra=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


def db_path():
    return os.environ.get("MALL_DB", "/data/mall.sqlite")


def now():
    return datetime.now(timezone.utc)


def connect():
    db = sqlite3.connect(db_path(), timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")
    return db


def init_db():
    db = connect()
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    finally:
        db.close()


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def tenant_for_token(db, token):
    row = db.execute(
        "SELECT t.id, t.name, t.plan FROM api_tokens k JOIN tenants t ON t.id = k.tenant_id "
        "WHERE k.token_hash = ?",
        (hash_token(token),),
    ).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- plans / usage

def usage(db, tenant):
    plan = db.execute(
        "SELECT code, name, monthly_receipt_limit FROM plans WHERE code = ?", (tenant["plan"],)
    ).fetchone()
    month = now().strftime("%Y-%m")
    used = db.execute(
        "SELECT COUNT(*) FROM receipts WHERE tenant_id = ? AND substr(created_at, 1, 7) = ?",
        (tenant["id"], month),
    ).fetchone()[0]
    return {
        "shop": tenant["name"],
        "plan": plan["code"],
        "monthly_receipt_limit": plan["monthly_receipt_limit"],
        "receipts_this_month": used,
        "month": month,
    }


# ---------------------------------------------------------------- validation

def _int(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(422, "invalid_field", f"{field} must be a whole number")
    if value < low or value > high:
        raise ApiError(422, "invalid_field", f"{field} must be between {low} and {high}")
    return value


def _text(value, field, max_len):
    if not isinstance(value, str) or not value.strip():
        raise ApiError(422, "invalid_field", f"{field} must be a non-empty text")
    value = value.strip()
    if len(value) > max_len:
        raise ApiError(422, "invalid_field", f"{field} is longer than {max_len} characters")
    return value


# ---------------------------------------------------------------- products

def add_product(db, tenant_id, data):
    if not isinstance(data, dict):
        raise ApiError(400, "bad_request", "JSON object expected")
    sku = _text(data.get("sku"), "sku", 40)
    name = _text(data.get("name"), "name", 100)
    price = _int(data.get("price_cents"), "price_cents", 0, 10_000_000)
    discount = _int(data.get("discount_percent", 0), "discount_percent", 0, 100)
    try:
        cur = db.execute(
            "INSERT INTO products (tenant_id, sku, name, price_cents, discount_percent) VALUES (?,?,?,?,?)",
            (tenant_id, sku, name, price, discount),
        )
    except sqlite3.IntegrityError:
        raise ApiError(409, "duplicate_sku", f"A product with SKU {sku} already exists")
    return {"id": cur.lastrowid, "sku": sku, "name": name, "price_cents": price, "discount_percent": discount}


def list_products(db, tenant_id):
    rows = db.execute(
        "SELECT id, sku, name, price_cents, discount_percent FROM products WHERE tenant_id = ? ORDER BY sku",
        (tenant_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- receipts

def _pct(amount, percent):
    # integer percentage, rounded half up (money is always kept in cents)
    return (amount * percent + 50) // 100


def _validate_receipt(data):
    if not isinstance(data, dict):
        raise ApiError(400, "bad_request", "JSON object expected")
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        raise ApiError(422, "invalid_field", "items must be a list of 1 to 50 lines")
    lines = []
    for n, line in enumerate(items, 1):
        if not isinstance(line, dict):
            raise ApiError(422, "invalid_field", f"items[{n}] must be an object")
        sku = _text(line.get("sku"), f"items[{n}].sku", 40)
        qty = _int(line.get("qty"), f"items[{n}].qty", 1, 1000)
        lines.append((sku, qty))
    extra = _int(data.get("extra_discount_percent", 0), "extra_discount_percent", 0, 30)
    return lines, extra


def create_receipt(db, tenant, data):
    lines, extra = _validate_receipt(data)
    # BEGIN IMMEDIATE takes the write lock first, so two requests cannot both
    # read "4 of 5 used" and both insert the fifth/sixth receipt.
    db.execute("BEGIN IMMEDIATE")
    try:
        u = usage(db, tenant)
        if u["receipts_this_month"] >= u["monthly_receipt_limit"]:
            raise ApiError(
                429,
                "plan_limit_reached",
                f"The {u['plan']} plan allows {u['monthly_receipt_limit']} receipts per month. "
                "Upgrade the plan to create more.",
                {"plan": u["plan"], "limit": u["monthly_receipt_limit"], "used": u["receipts_this_month"]},
            )
        prices = {
            r["sku"]: r
            for r in db.execute(
                "SELECT sku, name, price_cents, discount_percent FROM products WHERE tenant_id = ?",
                (tenant["id"],),
            )
        }
        built = []
        subtotal = item_discount = net_total = 0
        for sku, qty in lines:
            p = prices.get(sku)
            if p is None:
                raise ApiError(422, "unknown_sku", f"Unknown product SKU: {sku}")
            gross = p["price_cents"] * qty
            disc = _pct(gross, p["discount_percent"])
            built.append((sku, p["name"], qty, p["price_cents"], p["discount_percent"], gross - disc))
            subtotal += gross
            item_discount += disc
            net_total += gross - disc
        extra_cents = _pct(net_total, extra)
        taxable = net_total - extra_cents
        tax = _pct(taxable, TAX_PERCENT)
        total = taxable + tax
        receipt_no = db.execute(
            "SELECT COALESCE(MAX(receipt_no), 0) + 1 FROM receipts WHERE tenant_id = ?", (tenant["id"],)
        ).fetchone()[0]
        cur = db.execute(
            "INSERT INTO receipts (tenant_id, receipt_no, created_at, subtotal_cents, item_discount_cents, "
            "extra_discount_percent, extra_discount_cents, tax_percent, tax_cents, total_cents) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (tenant["id"], receipt_no, now().strftime("%Y-%m-%dT%H:%M:%SZ"), subtotal, item_discount,
             extra, extra_cents, TAX_PERCENT, tax, total),
        )
        rid = cur.lastrowid
        db.executemany(
            "INSERT INTO receipt_items (receipt_id, tenant_id, sku, name, qty, unit_price_cents, "
            "discount_percent, line_total_cents) VALUES (?,?,?,?,?,?,?,?)",
            [(rid, tenant["id"], *b) for b in built],
        )
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    return get_receipt(db, tenant, rid)


def get_receipt(db, tenant, receipt_id):
    """Tenant-scoped read. A receipt of another shop looks exactly like a missing one."""
    r = db.execute("SELECT * FROM receipts WHERE id = ? AND tenant_id = ?", (receipt_id, tenant["id"])).fetchone()
    if r is None:
        raise ApiError(404, "not_found", "Receipt not found")
    items = db.execute(
        "SELECT sku, name, qty, unit_price_cents, discount_percent, line_total_cents "
        "FROM receipt_items WHERE receipt_id = ? AND tenant_id = ? ORDER BY id",
        (r["id"], tenant["id"]),
    ).fetchall()
    return {
        "id": r["id"],
        "receipt_no": r["receipt_no"],
        "shop": tenant["name"],
        "created_at": r["created_at"],
        "currency": CURRENCY,
        "items": [dict(i) for i in items],
        "subtotal_cents": r["subtotal_cents"],
        "item_discount_cents": r["item_discount_cents"],
        "extra_discount_percent": r["extra_discount_percent"],
        "extra_discount_cents": r["extra_discount_cents"],
        "tax_percent": r["tax_percent"],
        "tax_cents": r["tax_cents"],
        "total_cents": r["total_cents"],
    }


def list_receipts(db, tenant):
    rows = db.execute(
        "SELECT id, receipt_no, created_at, total_cents FROM receipts WHERE tenant_id = ? "
        "ORDER BY id DESC LIMIT 50",
        (tenant["id"],),
    ).fetchall()
    return [dict(r) for r in rows]


def money(cents):
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def render_text(rc):
    w = 46
    out = ["=" * w, rc["shop"].upper().center(w), "Mall Receipts".center(w), "=" * w,
           f"Receipt No: {rc['receipt_no']:06d}".ljust(24) + rc["created_at"].replace("T", " ").replace("Z", " UTC").rjust(w - 24),
           "-" * w, f"{'Item':<20}{'Qty':>4}{'Price':>9}{'Total':>13}", "-" * w]
    for i in rc["items"]:
        out.append(f"{i['name'][:20]:<20}{i['qty']:>4}{money(i['unit_price_cents']):>9}{money(i['line_total_cents']):>13}")
        if i["discount_percent"]:
            out.append(f"  {i['discount_percent']}% product discount applied")
    out.append("-" * w)
    out.append(f"{'Subtotal':<30}{money(rc['subtotal_cents']):>16}")
    if rc["item_discount_cents"]:
        out.append(f"{'Product discounts':<30}{money(-rc['item_discount_cents']):>16}")
    if rc["extra_discount_percent"]:
        out.append(f"{('Extra discount ' + str(rc['extra_discount_percent']) + '%'):<30}{money(-rc['extra_discount_cents']):>16}")
    out.append(f"{('Tax ' + str(rc['tax_percent']) + '%'):<30}{money(rc['tax_cents']):>16}")
    out.append("=" * w)
    out.append(f"{'TOTAL (' + rc['currency'] + ')':<30}{money(rc['total_cents']):>16}")
    out.append("=" * w)
    out.append("Thank you for shopping with us".center(w))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- seeding (test data only)

DEMO_TENANTS = [
    ("Alpha Fashion", "basic", "alpha-test-token-001"),
    ("Beta Electronics", "premium", "beta-test-token-002"),
]


def seed(reset=False):
    init_db()
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR REPLACE INTO plans (code, name, monthly_receipt_limit) VALUES ('basic', 'Basic', 5)")
        db.execute("INSERT OR REPLACE INTO plans (code, name, monthly_receipt_limit) VALUES ('premium', 'Premium', 20)")
        for name, plan, token in DEMO_TENANTS:
            row = db.execute("SELECT id FROM tenants WHERE name = ?", (name,)).fetchone()
            if row is None:
                tid = db.execute("INSERT INTO tenants (name, plan) VALUES (?, ?)", (name, plan)).lastrowid
            else:
                tid = row["id"]
                db.execute("UPDATE tenants SET plan = ? WHERE id = ?", (plan, tid))
            db.execute("INSERT OR REPLACE INTO api_tokens (token_hash, tenant_id) VALUES (?, ?)", (hash_token(token), tid))
        if reset:
            db.execute("DELETE FROM receipt_items")
            db.execute("DELETE FROM receipts")
            db.execute("DELETE FROM products")
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()

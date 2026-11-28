import io
import os
import re
import sys
import json
import time
import hmac
import uuid
import random
import sqlite3
import secrets
import urllib.parse
import urllib.request

from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for, session,
    flash, jsonify, abort, g, Response,
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

try:
    from flask_login import LoginManager, UserMixin, login_user, logout_user
    FLASK_LOGIN = True
except ImportError:  # optional dependency; session auth still works
    FLASK_LOGIN = False

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(path):
    """Load KEY=VALUE lines from a local .env without overriding real env vars."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except FileNotFoundError:
        pass


_load_env_file(os.path.join(APP_DIR, ".env"))
DB_PATH = os.environ.get("PANGA_DB", os.path.join(APP_DIR, "store.db"))
UPLOAD_DIR = os.environ.get("PANGA_UPLOADS", os.path.join(APP_DIR, "static", "uploads"))

ADMIN_USERNAME = os.environ.get("PANGA_ADMIN_USER", "admin")
ADMIN_EMAIL = os.environ.get("PANGA_ADMIN_EMAIL", "admin@pangani.com")
ADMIN_PASSWORD = (
    os.environ.get("PANGA_ADMIN_PASSWORD")
    or os.environ.get("ADMIN_PASSWORD")
    or "PanganiAdmin2026!"
)
ADMIN_PASSWORD_SET = bool(os.environ.get("PANGA_ADMIN_PASSWORD") or os.environ.get("ADMIN_PASSWORD"))

# ---- account verification (email / SMS) --------------------------------
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
SMTP_HOST = os.environ.get("PANGA_SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("PANGA_SMTP_PORT", "587") or 587)
SMTP_USER = os.environ.get("PANGA_SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("PANGA_SMTP_PASS", "")
MAIL_FROM = os.environ.get("PANGA_MAIL_FROM", SMTP_USER or "no-reply@pangani.store")
MAIL_REPLY_TO = os.environ.get("PANGA_REPLY_TO", "support@pangani.store")
AT_USERNAME = os.environ.get("AT_USERNAME", "").strip()
AT_API_KEY = os.environ.get("AT_API_KEY", "").strip()
AT_SENDER = os.environ.get("AT_SENDER", "").strip()

EMAIL_READY = bool(RESEND_API_KEY or (SMTP_HOST and SMTP_USER))
SMS_READY = bool(AT_USERNAME and AT_API_KEY)
VERIFY_CHANNEL = "email" if EMAIL_READY else "sms" if SMS_READY else "none"
REQUIRE_VERIFICATION = os.environ.get("PANGA_REQUIRE_VERIFICATION", "1") == "1"
DEV_SHOW_CODE = os.environ.get("PANGA_DEV_SHOW_CODE", "0") == "1"
CODE_TTL_MS = 10 * 60 * 1000
MAX_CODE_ATTEMPTS = 5

SHIPPING_FEE = 200
FREE_SHIPPING_OVER = 5000
PAGE_SIZE = 12

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

IMAGE_SIGNATURES = {
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"],
    "jpeg": [b"\xff\xd8\xff"],
    "gif": [b"GIF87a", b"GIF89a"],
    "webp": [b"RIFF"],
}

ORDER_STATUSES = ["placed", "processing", "packed", "shipped", "delivered", "cancelled"]

app = Flask(__name__)
app.secret_key = os.environ.get("PANGA_SECRET", "pangani-vape-dev-secret-change-me")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

if FLASK_LOGIN:
    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.session_protection = "basic"

    class ShopUser(UserMixin):
        def __init__(self, row):
            self.id = str(row["id"])
            self.name = row["name"]
            self.email = row["email"]

    @login_manager.user_loader
    def load_user(user_id):
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return None
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT id, name, email FROM users WHERE id = ?", (uid,)
            ).fetchone()
        except Exception:
            row = None
        conn.close()
        return ShopUser(row) if row else None


# ================================================================ database
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))


class PgConnection:
    """Thin adapter so the rest of the app can keep using conn.execute()."""

    def __init__(self, raw):
        self.raw = raw
        self.lastrowid = None

    def execute(self, sql, params=()):
        from psycopg2.extras import RealDictCursor

        sql = sql.replace("?", "%s")
        if re.search(r"INSERT\s+OR\s+IGNORE", sql, re.I):
            sql = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", sql, flags=re.I)
            if "ON CONFLICT" not in sql.upper():
                sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        if " LIKE " in sql:
            sql = sql.replace(" LIKE ", " ILIKE ")
        cur = self.raw.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, params)
        return cur

    def executescript(self, script):
        script = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        script = re.sub(
            r"\b(created_at|updated_at|flash_ends_at|expires_at|verify_expires)\s+INTEGER",
            r"\1 BIGINT",
            script,
        )
        script = re.sub(r"\bREAL\b", "DOUBLE PRECISION", script)
        cur = self.raw.cursor()
        cur.execute(script)
        return cur

    def executemany(self, sql, seq):
        from psycopg2.extras import RealDictCursor

        cur = self.raw.cursor(cursor_factory=RealDictCursor)
        cur.executemany(sql.replace("?", "%s"), seq)
        return cur

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            self.raw.rollback()
        else:
            self.raw.commit()


def get_db():
    if IS_POSTGRES:
        import psycopg2

        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = False
        return PgConnection(conn)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def insert_id(conn, sql, params=()):
    """Return the id of a freshly inserted row on either backend."""
    if IS_POSTGRES:
        row = conn.execute(sql + " RETURNING id", params).fetchone()
        return row["id"]
    cur = conn.execute(sql, params)
    return cur.lastrowid


def now_ms():
    return int(time.time() * 1000)


def normalise_phone(raw, default_country="254"):
    """Return an E.164 number without the plus sign, or "" when unusable.

    Numbers written in local Kenyan form (07xx / 01xx / 7xx / 1xx) are
    expanded with the default country code. Anything already international
    is kept as it is, so customers in other countries verify fine.
    """
    text = (raw or "").strip()
    has_plus = text.startswith("+") or text.startswith("00")
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]

    if not has_plus:
        if digits.startswith(default_country) and len(digits) == len(default_country) + 9:
            return digits
        if digits.startswith("0") and len(digits) == 10:
            digits = default_country + digits[1:]
        elif digits.startswith(("7", "1")) and len(digits) == 9:
            digits = default_country + digits

    # E.164 allows 8 to 15 digits; national trunk zeros are stripped.
    digits = digits.lstrip("0")
    if 8 <= len(digits) <= 15:
        return digits
    return ""


def build_verification_email(code, name=""):
    """Return (subject, plain_text, html) for the verification email."""
    subject = "{} is your Pangani verification code".format(code)
    greeting = "Hi {},".format(name.split()[0]) if name else "Hi,"
    text = (
        "{greeting}\n\n"
        "Your verification code is {code}\n\n"
        "Enter it on the verification page to activate your account. "
        "It expires in 10 minutes.\n\n"
        "If you did not create an account, ignore this email.\n\n"
        "Pangani & Kilimani Vape Stores\n"
        "WhatsApp / calls: +254 791 563 876\n"
    ).format(greeting=greeting, code=code)

    html = """<!DOCTYPE html>
<html><body style="margin:0;padding:0;background:#050505;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"
       style="background:#050505;padding:32px 12px;">
  <tr><td align="center">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
           style="max-width:520px;background:#121212;border:1px solid #2a2a2a;
                  border-radius:14px;padding:32px 28px;
                  font-family:Inter,Helvetica,Arial,sans-serif;">
      <tr><td style="padding-bottom:18px;">
        <div style="font-size:12px;letter-spacing:0.28em;color:#8a8578;
                    text-transform:uppercase;">Pangani &amp; Kilimani</div>
        <div style="font-size:11px;letter-spacing:0.18em;color:#d4af37;
                    text-transform:uppercase;padding-top:4px;">Vape Stores</div>
      </td></tr>
      <tr><td style="color:#f2efe6;font-size:16px;line-height:1.6;
                     padding-bottom:10px;">{greeting}</td></tr>
      <tr><td style="color:#a8a49a;font-size:14px;line-height:1.6;
                     padding-bottom:22px;">
        Use the code below to verify your account.
      </td></tr>
      <tr><td align="center" style="padding-bottom:22px;">
        <div style="display:inline-block;padding:16px 28px;border:1px solid #d4af37;
                    border-radius:12px;background:#0b0b0b;color:#d4af37;
                    font-size:34px;font-weight:700;letter-spacing:0.34em;
                    font-family:'Courier New',monospace;">{code}</div>
      </td></tr>
      <tr><td style="color:#a8a49a;font-size:13px;line-height:1.7;
                     padding-bottom:6px;">
        The code expires in <strong style="color:#f2efe6;">10 minutes</strong>
        and can be used once.
      </td></tr>
      <tr><td style="color:#7d796f;font-size:12px;line-height:1.7;
                     padding-bottom:20px;">
        If you did not create this account, ignore this email — nothing happens.
      </td></tr>
      <tr><td style="border-top:1px solid #242424;padding-top:18px;
                     color:#8a8578;font-size:12px;line-height:1.7;">
        Need help? WhatsApp or call
        <a href="https://wa.me/254791563876"
           style="color:#d4af37;text-decoration:none;">+254 791 563 876</a>.
      </td></tr>
    </table>
  </td></tr>
</table>
</body></html>""".format(greeting=greeting, code=code)
    return subject, text, html


def _smtp_send(to, subject, text, html):
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr, formatdate, make_msgid

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = formataddr(("Pangani & Kilimani Vape Stores", MAIL_FROM))
    msg["To"] = to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=MAIL_FROM.split("@")[-1] or "pangani.store")
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    if SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=25)
    else:
        smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=25)
    try:
        smtp.ehlo()
        if SMTP_PORT != 465:
            smtp.starttls()
            smtp.ehlo()
        smtp.login(SMTP_USER, SMTP_PASS)
        smtp.sendmail(MAIL_FROM, [to], msg.as_string())
    finally:
        try:
            smtp.quit()
        except Exception:
            pass


def _resend_send(to, subject, text, html):
    payload = json.dumps({
        "from": "Pangani & Kilimani Vape Stores <{}>".format(MAIL_FROM),
        "to": [to],
        "subject": subject,
        "text": text,
        "html": html,
        "reply_to": MAIL_REPLY_TO,
    }).encode()
    req = urllib.request.Request(
        "https://api.resend.com/emails", data=payload,
        headers={"Authorization": "Bearer " + RESEND_API_KEY,
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        if not 200 <= resp.status < 300:
            raise RuntimeError("Resend returned {}".format(resp.status))


def send_verification_code(channel, destination, code, name=""):
    """Deliver a 6-digit code. Returns (ok, error_message)."""
    if channel == "sms":
        if not SMS_READY:
            print("[verify] SMS provider not configured; code not sent to +{}".format(destination))
            return False, "SMS delivery is not configured"
        body = "Pangani & Kilimani: your code is {}. Valid 10 minutes.".format(code)
        data = urllib.parse.urlencode({
            "username": AT_USERNAME, "to": "+" + destination,
            "message": body, **({"from": AT_SENDER} if AT_SENDER else {}),
        }).encode()
        req = urllib.request.Request(
            "https://api.africastalking.com/version1/messaging", data=data,
            headers={"apiKey": AT_API_KEY, "Accept": "application/json",
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return 200 <= resp.status < 300, ""
        except Exception as exc:
            return False, str(exc)

    subject, text, html = build_verification_email(code, name)

    if RESEND_API_KEY:
        try:
            _resend_send(destination, subject, text, html)
            return True, ""
        except Exception as exc:
            return False, str(exc)

    if SMTP_HOST and SMTP_USER:
        try:
            _smtp_send(destination, subject, text, html)
            return True, ""
        except Exception as exc:
            return False, str(exc)

    print("[verify] No email provider configured; code not sent to {}".format(destination))
    return False, "Email delivery is not configured"


def issue_verification(conn, user_id, name, email, phone, channel=None):
    """Create and send a fresh code. Returns (ok, error, channel)."""
    channel = channel or VERIFY_CHANNEL
    code = "{:06d}".format(secrets.randbelow(1000000))
    conn.execute(
        "UPDATE users SET verify_code = ?, verify_channel = ?, verify_expires = ?, "
        "verify_attempts = 0 WHERE id = ?",
        (code, channel, now_ms() + CODE_TTL_MS, user_id),
    )
    conn.commit()
    destination = phone if channel == "sms" else email
    ok, err = send_verification_code(channel, destination, code, name)
    return ok, err, channel


def slugify(text):
    text = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").lower()).strip("-")
    return text or uuid.uuid4().hex[:8]


SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    slug       TEXT UNIQUE NOT NULL,
    parent_id  INTEGER,
    icon       TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS products (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    slug             TEXT,
    brand            TEXT,
    category_id      INTEGER,
    price            REAL NOT NULL,
    sale_price       REAL,
    compare_at_price REAL,
    effective_price  REAL NOT NULL DEFAULT 0,
    discount_pct     INTEGER NOT NULL DEFAULT 0,
    description      TEXT,
    specs            TEXT,
    image            TEXT,
    stock            INTEGER NOT NULL DEFAULT 0,
    rating_avg       REAL NOT NULL DEFAULT 0,
    rating_count     INTEGER NOT NULL DEFAULT 0,
    sold_count       INTEGER NOT NULL DEFAULT 0,
    is_featured      INTEGER NOT NULL DEFAULT 0,
    is_flash         INTEGER NOT NULL DEFAULT 0,
    flash_price      REAL,
    flash_ends_at    INTEGER NOT NULL DEFAULT 0,
    flash_stock      INTEGER NOT NULL DEFAULT 0,
    created_at       INTEGER NOT NULL DEFAULT 0,
    updated_at       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS admins (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    email    TEXT,
    is_admin INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL,
    email          TEXT UNIQUE NOT NULL,
    password       TEXT NOT NULL,
    phone          TEXT,
    phone_norm     TEXT,
    email_verified INTEGER NOT NULL DEFAULT 0,
    phone_verified INTEGER NOT NULL DEFAULT 0,
    verify_code    TEXT,
    verify_channel TEXT,
    verify_expires INTEGER,
    verify_attempts INTEGER NOT NULL DEFAULT 0,
    created_at     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS addresses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    label      TEXT,
    full_name  TEXT NOT NULL,
    phone      TEXT NOT NULL,
    county     TEXT,
    city       TEXT,
    street     TEXT,
    is_default INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS product_variants (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    label      TEXT NOT NULL,
    price      REAL NOT NULL,
    stock      INTEGER NOT NULL DEFAULT 0,
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cart_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER,
    session_key   TEXT,
    product_id    INTEGER NOT NULL,
    variant_id    INTEGER,
    variant_label TEXT,
    qty           INTEGER NOT NULL DEFAULT 1,
    created_at    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    code           TEXT UNIQUE NOT NULL,
    user_id        INTEGER,
    email          TEXT NOT NULL,
    full_name      TEXT NOT NULL,
    phone          TEXT NOT NULL,
    county         TEXT,
    city           TEXT,
    street         TEXT,
    subtotal       REAL NOT NULL DEFAULT 0,
    shipping       REAL NOT NULL DEFAULT 0,
    discount       REAL NOT NULL DEFAULT 0,
    total          REAL NOT NULL DEFAULT 0,
    payment_method TEXT NOT NULL DEFAULT 'cod',
    status         TEXT NOT NULL DEFAULT 'placed',
    note           TEXT,
    created_at     INTEGER NOT NULL DEFAULT 0,
    updated_at     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS order_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,
    product_id INTEGER,
    name       TEXT NOT NULL,
    image      TEXT,
    unit_price REAL NOT NULL,
    qty        INTEGER NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS order_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,
    status     TEXT NOT NULL,
    note       TEXT,
    created_at INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS wishlist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE (user_id, product_id)
);

CREATE TABLE IF NOT EXISTS reviews (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    user_id    INTEGER,
    author     TEXT NOT NULL,
    rating     INTEGER NOT NULL,
    title      TEXT,
    body       TEXT,
    created_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS coupons (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT UNIQUE NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'percent',
    value        REAL NOT NULL,
    min_subtotal REAL NOT NULL DEFAULT 0,
    active       INTEGER NOT NULL DEFAULT 1,
    expires_at   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS newsletter (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT UNIQUE NOT NULL,
    created_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS price_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    old_price  REAL,
    new_price  REAL,
    changed_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def ensure_admin_columns(conn):
    """Add email / is_admin to admins created by older versions."""
    if IS_POSTGRES:
        conn.execute("ALTER TABLE admins ADD COLUMN IF NOT EXISTS email TEXT")
        conn.execute("ALTER TABLE admins ADD COLUMN IF NOT EXISTS is_admin INTEGER NOT NULL DEFAULT 1")
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(admins)")}
    if "email" not in cols:
        conn.execute("ALTER TABLE admins ADD COLUMN email TEXT")
    if "is_admin" not in cols:
        conn.execute("ALTER TABLE admins ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 1")


def ensure_user_columns(conn):
    """Add verification columns to older users tables."""
    wanted = [
        ("phone_norm", "TEXT"),
        ("email_verified", "INTEGER NOT NULL DEFAULT 0"),
        ("phone_verified", "INTEGER NOT NULL DEFAULT 0"),
        ("verify_code", "TEXT"),
        ("verify_channel", "TEXT"),
        ("verify_expires", "INTEGER"),
        ("verify_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ]
    if IS_POSTGRES:
        added = False
        for name, ddl in wanted:
            row = conn.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'users' AND column_name = ?", (name,)
            ).fetchone()
            if not row:
                conn.execute("ALTER TABLE users ADD COLUMN {} {}".format(name, ddl))
                added = True
        if added:
            conn.execute("UPDATE users SET email_verified = 1, phone_verified = 1")
        # Milliseconds do not fit in 32-bit INTEGER.
        conn.execute("ALTER TABLE users ALTER COLUMN verify_expires TYPE BIGINT")
        return

    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
    added = False
    for name, ddl in wanted:
        if name not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN {} {}".format(name, ddl))
            added = True
    if added:
        # Existing customers keep ordering; only new sign-ups must verify.
        conn.execute("UPDATE users SET email_verified = 1, phone_verified = 1")


def ensure_media_table(conn):
    """Uploads live in the database so they survive an ephemeral disk."""
    if IS_POSTGRES:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS media ("
            "key TEXT PRIMARY KEY, mime TEXT, data BYTEA, created_at BIGINT)"
        )
    else:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS media ("
            "key TEXT PRIMARY KEY, mime TEXT, data BLOB, created_at INTEGER)"
        )


def ensure_variant_columns(conn):
    """Add is_active / variant columns to databases created before variants."""
    if IS_POSTGRES:
        conn.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS is_active INTEGER NOT NULL DEFAULT 1")
        conn.execute("ALTER TABLE cart_items ADD COLUMN IF NOT EXISTS variant_id INTEGER")
        conn.execute("ALTER TABLE cart_items ADD COLUMN IF NOT EXISTS variant_label TEXT")
        return

    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(products)")}
    if "is_active" not in pcols:
        conn.execute("ALTER TABLE products ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
    ccols = {r["name"] for r in conn.execute("PRAGMA table_info(cart_items)")}
    if "variant_id" not in ccols:
        conn.execute("ALTER TABLE cart_items ADD COLUMN variant_id INTEGER")
    if "variant_label" not in ccols:
        conn.execute("ALTER TABLE cart_items ADD COLUMN variant_label TEXT")


# ================================================================ flavour families
# One listing per device line. Every flavour becomes a variant with its own price,
# so the grid stops repeating the same photo ten times.
FAMILY_RULES = [
    (r"^Elf ?[Bb]ar BC5000", "Elf Bar BC5000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "The device that put Elf Bar on the map in Nairobi. 5000 puffs, mesh coil, Type-C charging. Every flavour below is in stock at the price shown."),
    (r"^Elf ?[Bb]ar BC10000", "Elf Bar BC10000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "10000 puffs with a battery and juice display. The bigger BC, for people done with 5000-puff devices."),
    (r"^Elf ?[Bb]ar TE6000", "Elf Bar TE6000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "6000 puffs, dual mesh, slim body. The quiet workhorse of the Elf Bar range."),
    (r"^Elf ?[Bb]ar 600\b", "Elf Bar 600", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "The original 600-puff Elf Bar. Small, cheap, no charging — the way most people try a flavour first."),
    (r"^Elf ?[Bb]ar Ice King Pro 40000", "Elf Bar Ice King Pro 40000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "40000 puffs, dual mesh, five cooling levels and a full smart screen. The flagship of the Ice King line."),
    (r"^Elf ?[Bb]ar Ice King 30000", "Elf Bar Ice King 30000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "30000 puffs with a smart screen and adjustable cooling. Kenya's most requested high-capacity device."),
    (r"^Elf ?[Bb]ar Trio", "Elf Bar Trio 40000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "Three pods rotating in one body — 40000 puffs total. Switch flavour without carrying a second device."),
    (r"^Elf ?[Bb]ar Raya D3 Pro 30000", "Elf Bar Raya D3 Pro 30000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "30000 puffs, LED display, refined mouthpiece. The Pro version of the Raya D3."),
    (r"^Elf ?[Bb]ar Raya D3 25000", "Elf Bar Raya D3 25000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "25000 puffs with an LED display. A step up from the BC range in capacity and finish."),
    (r"^Elf ?[Bb]ar E-Shisha", "Elf Bar E-Shisha 16000", "Elf Bar", "disposable-vapes", "images/elfbar.jpg",
     "Shisha-style flavours in a 16000-puff device. Paan, rose and the tastes you actually find in Nairobi lounges."),

    (r"^Lost Mary MT15000", "Lost Mary MT15000", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "15000 puffs with juice and battery on screen. The MT body is the one most Lost Mary buyers pick."),
    (r"^Lost Mary MT35000", "Lost Mary MT35000", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "35000 puffs with normal and turbo modes plus a colour screen. The biggest MT."),
    (r"^Lost Mary BM15000", "Lost Mary BM15000", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "15000 puffs in the slimmer BM body. Pocketable, rechargeable, screen-equipped."),
    (r"^Lost Mary BM5000", "Lost Mary BM5000", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "The 5000-puff Lost Mary that started the following here. Compact, smooth draw, no screen."),
    (r"^Lost Mary BM600", "Lost Mary BM600", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "600 puffs, tiny body, big flavour. The cheapest way into the Lost Mary range."),
    (r"^Lost Mary QM600", "Lost Mary QM600", "Lost Mary", "disposable-vapes", "images/lostmary.jpg",
     "600 puffs in a square shell. Same draw as the BM600, different shape in the hand."),

    (r"^Vuse Go 5000", "Vuse Go 5000", "Vuse", "disposable-vapes", "images/vuse.jpg",
     "5000 puffs from the brand British American Tobacco built. Widely stocked, consistent, no surprises."),
    (r"^Vuse Go 8000", "Vuse Go 8000", "Vuse", "disposable-vapes", "images/vuse.jpg",
     "8000 puffs, rechargeable, with a screen. The bigger Vuse Go."),

    (r"^SKE Crystal Plus 6000", "SKE Crystal Plus 6000", "SKE", "disposable-vapes", "images/onyx.jpg",
     "6000 puffs with a rechargeable battery and a crystal-clear shell. The Plus is the one people reorder."),
    (r"^SKE Crystal Bar 600", "SKE Crystal Bar 600", "SKE", "disposable-vapes", "images/onyx.jpg",
     "The 600-puff Crystal Bar — the device that made SKE famous in Kenya."),
    (r"^SKE Crystal 6000", "SKE Crystal 6000", "SKE", "disposable-vapes", "images/onyx.jpg",
     "6000 puffs in the classic Crystal shell. Mesh coil, Type-C, no fuss."),
    (r"^Crystal Prime 7000", "Crystal Prime 7000", "Crystal", "disposable-vapes", "images/onyx.jpg",
     "7000 puffs, mesh coil, rechargeable. The Prime sits between the 6000 and the high-capacity devices."),

    (r"^Hayati Pro Max 4000", "Hayati Pro Max 4000", "Hayati", "disposable-vapes", "images/onyx.jpg",
     "4000 puffs with a mesh coil and a proper mouthpiece. Hayati's most popular Kenyan seller."),
    (r"^Hayati Pro Ultra 15000", "Hayati Pro Ultra 15000", "Hayati", "disposable-vapes", "images/onyx.jpg",
     "15000 puffs, dual mesh, screen. The Ultra is the Hayati for heavy vapers."),
    (r"^Geek Bar Pulse X 25000", "Geek Bar Pulse X 25000", "Geek Bar", "disposable-vapes", "images/onyx.jpg",
     "25000 puffs with a full-colour screen and dual mesh. The X is the top of the Pulse line."),
    (r"^Geek Bar Pulse 15000", "Geek Bar Pulse 15000", "Geek Bar", "disposable-vapes", "images/onyx.jpg",
     "15000 puffs, animated screen, two vaping modes. The device that made Geek Bar a household name."),
    (r"^Oxbar G8000", "Oxbar G8000", "Oxbar", "disposable-vapes", "images/onyx.jpg",
     "8000 puffs, mesh coil, rechargeable. Oxbar's mid-range workhorse."),
    (r"^Oxbar Magic Maze", "Oxbar Magic Maze 12000", "Oxbar", "disposable-vapes", "images/onyx.jpg",
     "12000 puffs with a screen and adjustable airflow. The Maze range is the one with the wilder flavours."),
    (r"^RandM Tornado 9000", "RandM Tornado 9000", "RandM", "disposable-vapes", "images/vape_disposable.jpg",
     "9000 puffs, RGB lights, mesh coil. Loud, cheap and everywhere in Nairobi."),
    (r"^RandM Tornado 12000", "RandM Tornado 12000", "RandM", "disposable-vapes", "images/vape_disposable.jpg",
     "12000 puffs with lights and a screen. The bigger Tornado."),
    (r"^IVG 2400", "IVG 2400", "IVG", "disposable-vapes", "images/vape_disposable.jpg",
     "Four pods rotating in one device, 2400 puffs total. The TPD-compliant IVG that still sells here."),

    (r"^Velo ", "Velo Nicotine Pouches", "Velo", "nicotine-pouches", "images/pouch_velo.jpg",
     "Tobacco-free nicotine pouches that sit under the lip. No smoke, no vapour, no smell. Strength is marked in dots — 3 is gentle, 6 is strong."),
    (r"^Zyn ", "Zyn Nicotine Pouches", "Zyn", "nicotine-pouches", "images/pouch_zyn.jpg",
     "The international standard in nicotine pouches. Slim, discreet, four-dot strength."),
    (r"^Pablo ", "Pablo Nicotine Pouches", "Pablo", "nicotine-pouches", "images/pouch_pablo.jpg",
     "High-strength pouches. Not a beginner tin — start with a lower dot rating if you are new to pouches."),
    (r"^Garant ", "Garant Nicotine Pouches", "Garant", "nicotine-pouches", "images/pouch_garant.jpg",
     "The bold end of the pouch shelf. Extreme strength, strong flavours, 20 pouches a tin."),

    (r"^Nasty Juice", "Nasty Juice", "Nasty Juice", "e-liquids", "images/nasty_juice.jpg",
     "Malaysian liquids with a cult following in Kenya. 60ml shortfills, thick flavour, no subtlety."),
    (r"^Dinner Lady", "Dinner Lady", "Dinner Lady", "e-liquids", "images/midnight_tobacco.jpg",
     "The British bakery-style liquids. Lemon Tart is the one that built the brand."),
    (r"^IVG (?!2400)", "IVG E-Liquid", "IVG", "e-liquids", "images/mango_ice.jpg",
     "60ml shortfills from one of the UK's biggest liquid houses. Fruit-forward and consistent."),
    (r"^Vampire Vape", "Vampire Vape", "Vampire Vape", "e-liquids", "images/midnight_tobacco.jpg",
     "Heisenberg, Pinkman, Black Jack — the UK classics that never really left the shelf."),
    (r"^Pod Salt", "Pod Salt", "Pod Salt", "e-liquids", "images/mango_ice.jpg",
     "20mg salt nicotine in 10ml bottles. Smooth on the throat, made for low-wattage pods."),
]

# Rows whose leftover name is not a flavour.
GENERIC_LABELS = {
    "Elf Bar BC5000 5000 Puffs": "Classic Mixed",
    "Lost Mary BM5000 Disposable": "Classic Mixed",
    "Nasty Juice 60ml": "Original 60ml",
}


def prune_merged_rows(conn):
    """Delete re-seeded rows that belong to an already consolidated family."""
    keepers = {}
    for r in conn.execute("SELECT DISTINCT product_id FROM product_variants").fetchall():
        keepers[r["product_id"]] = True
    if not keepers:
        return 0
    rows = conn.execute("SELECT id, name FROM products").fetchall()
    kept_names = {(r["name"] or "").split(" \u2014 ")[0] for r in rows if r["id"] in keepers}
    removed = 0
    for r in rows:
        if r["id"] in keepers:
            continue
        for pattern, fam, _b, _s, _i, _d in FAMILY_RULES:
            if fam in kept_names and re.match(pattern, r["name"] or ""):
                refs = conn.execute(
                    "SELECT (SELECT COUNT(*) FROM cart_items WHERE product_id = ?) + "
                    "(SELECT COUNT(*) FROM order_items WHERE product_id = ?) + "
                    "(SELECT COUNT(*) FROM reviews WHERE product_id = ?) AS c",
                    (r["id"], r["id"], r["id"])).fetchone()["c"]
                if not refs:
                    conn.execute("DELETE FROM products WHERE id = ?", (r["id"],))
                    removed += 1
                break
    return removed



# Brand-specific art for vape lines that used to share one generic photo.
BRAND_IMAGES = {
    "Tugboat": "images/brand_tugboat.jpg",
    "Happy Bar": "images/brand_happybar.jpg",
    "Solo Bar": "images/brand_solobar.jpg",
    "Yuoto": "images/brand_yuoto.jpg",
    "Vapengin": "images/brand_vapengin.jpg",
    "AAOK": "images/brand_aaok.jpg",
    "KK Energy": "images/brand_kk.jpg",
    "Vapeman": "images/brand_vapeman.jpg",
    "RandM": "images/brand_randm.jpg",
    "Vozol": "images/brand_vozol.jpg",
    "Al Fakher": "images/brand_alfakher.jpg",
    "Wotofo": "images/brand_wotofo.jpg",
    "Elux": "images/brand_elux.jpg",
    "Nasty Bar": "images/brand_nastybar.jpg",
    "Smok": "images/brand_smok.jpg",
    "Uwell": "images/brand_uwell.jpg",
    "Vaporesso": "images/brand_vaporesso.jpg",
    "Aspire": "images/brand_aspire.jpg",
    "Innokin": "images/brand_innokin.jpg",
    "Lost Vape": "images/brand_lostvape.jpg",
    "RELX": "images/brand_relx.jpg",
    "Voopoo": "images/brand_voopoo.jpg",
    "Geekvape": "images/brand_geekvape.jpg",
    "SKE": "images/brand_ske.jpg",
    "Hayati": "images/brand_hayati.jpg",
    "Geek Bar": "images/brand_geekbar.jpg",
    "Oxbar": "images/brand_oxbar.jpg",
    "Crystal": "images/brand_crystal.jpg",
}

LIQUID_IMAGES = {
    "Pod Salt": "images/liq_podsalt.jpg",
    "IVG": "images/liq_ivg.jpg",
    "Nasty Juice": "images/liq_nasty.jpg",
    "Just Juice": "images/liq_justjuice.jpg",
    "Ultimate Puff": "images/liq_ultimate.jpg",
    "Naked 100": "images/liq_naked.jpg",
    "Dinner Lady": "images/liq_dinnerlady.jpg",
    "Vampire Vape": "images/liq_vampire.jpg",
    "Doozy Vape Co": "images/liq_doozy.jpg",
    "Twelve Monkeys": "images/liq_twelve.jpg",
    "Zeus Juice": "images/liq_zeus.jpg",
    "Riot Squad": "images/liq_riot.jpg",
    "Elfliq": "images/liq_elfliq.jpg",
    "Maryliq": "images/liq_maryliq.jpg",
    "Ohm Brew": "images/liq_ohmbrew.jpg",
    "Bar Juice": "images/liq_barjuice.jpg",
    "Reymont": "images/liq_reymont.jpg",
}

VAPE_SLUGS = ("disposable-vapes", "pod-systems", "coils-accessories")


def apply_brand_images(conn):
    """Give each vape brand its own card art instead of the shared generic shot."""
    for brand, image in BRAND_IMAGES.items():
        conn.execute(
            "UPDATE products SET image = ? WHERE brand = ? AND image IN "
            "('images/vape_disposable.jpg', 'images/vape_pod.jpg', 'images/vape_mod.jpg', "
            "'images/onyx.jpg', 'images/vape_tank.jpg')",
            (image, brand),
        )
    liquid_cat = conn.execute(
        "SELECT id FROM categories WHERE slug = 'e-liquids'").fetchone()
    if liquid_cat:
        for brand, image in LIQUID_IMAGES.items():
            conn.execute(
                "UPDATE products SET image = ? WHERE brand = ? AND category_id = ?",
                (image, brand, liquid_cat["id"]),
            )


def consolidate_catalogue(conn):
    """Collapse each flavour family into one listing with priced variants."""
    prune_merged_rows(conn)
    cats = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM categories").fetchall()}
    rows = conn.execute("SELECT * FROM products").fetchall()
    made = 0

    for pattern, name, brand, slug, image, intro in FAMILY_RULES:
        if slug not in cats:
            continue
        rx = re.compile(pattern)
        members = [r for r in rows if rx.match(r["name"] or "")]
        if len(members) < 2:
            continue

        keeper = min(members, key=lambda r: r["id"])
        already = conn.execute(
            "SELECT COUNT(*) AS c FROM product_variants WHERE product_id = ?", (keeper["id"],)
        ).fetchone()["c"]
        if already:
            continue

        priced = []
        for m in members:
            eff = float(m["effective_price"] or m["price"] or 0)
            if m["is_flash"] and m["flash_price"] and int(m["flash_ends_at"] or 0) > now_ms():
                eff = min(eff, float(m["flash_price"]))
            label = GENERIC_LABELS.get(m["name"]) or rx.sub("", m["name"]).strip() or "Original"
            label = re.sub(r"\s+", " ", label)
            priced.append((label, round(eff, 2), int(m["stock"] or 0), m["id"]))

        priced.sort(key=lambda t: (t[1], t[0]))
        for i, (label, price, stock, _pid) in enumerate(priced):
            conn.execute(
                "INSERT INTO product_variants (product_id, label, price, stock, sort, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (keeper["id"], label, price, stock, i, now_ms()),
            )

        lo = min(t[1] for t in priced)
        hi = max(t[1] for t in priced)
        display = max(hi, round(lo * 1.25)) if hi <= lo else hi
        total = sum(t[2] for t in priced)
        lines = "\n".join(
            "{}{} — KSh {:,}".format(label, " (sold out)" if stock <= 0 else "", int(round(price)))
            for label, price, stock, _pid in priced
        )
        desc = (
            intro
            + "\n\nFlavours in stock (price each):\n"
            + lines
            + "\n\nPick your flavour above before adding to cart, "
              "or message us on WhatsApp and we will set it up for you."
        )

        conn.execute(
            "UPDATE products SET name = ?, brand = ?, category_id = ?, image = ?, "
            "price = ?, effective_price = ?, compare_at_price = ?, stock = ?, description = ?, "
            "is_active = 1, sold_count = ? WHERE id = ?",
            ("{} — {} Flavours".format(name, len(priced)), brand, cats[slug], image,
             display, lo, display, total, desc,
             sum(int(m["sold_count"] or 0) for m in members), keeper["id"]),
        )
        for m in members:
            if m["id"] != keeper["id"]:
                conn.execute("UPDATE products SET is_active = 0 WHERE id = ?", (m["id"],))
        made += 1

    return made


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    conn = get_db()
    if IS_POSTGRES:
        # Serialise schema creation so parallel gunicorn workers cannot race
        # on CREATE TABLE / sequence creation. Released when conn closes.
        conn.execute("SELECT pg_advisory_lock(918273644)")
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('catalog_version', '1')")

    ensure_admin_columns(conn)
    ensure_user_columns(conn)
    ensure_variant_columns(conn)
    ensure_media_table(conn)
    admin = conn.execute("SELECT * FROM admins WHERE username = ?", (ADMIN_USERNAME,)).fetchone()
    if admin is None:
        admin = conn.execute("SELECT * FROM admins WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
    if admin is None:
        conn.execute(
            "INSERT INTO admins (username, password, email, is_admin) VALUES (?, ?, ?, 1)",
            (ADMIN_USERNAME, generate_password_hash(ADMIN_PASSWORD), ADMIN_EMAIL),
        )
    else:
        fields = ["email = ?", "is_admin = 1"]
        params = [ADMIN_EMAIL]
        if ADMIN_PASSWORD_SET:
            fields.append("password = ?")
            params.append(generate_password_hash(ADMIN_PASSWORD))
        params.append(admin["id"])
        conn.execute(
            "UPDATE admins SET {} WHERE id = ?".format(", ".join(fields)), tuple(params)
        )

    seed_categories(conn)  # idempotent: adds any new categories

    inserted, changed = ensure_catalog(conn)
    conn.execute(
        "DELETE FROM categories WHERE slug = 'vapes-liquids' "
        "AND NOT EXISTS (SELECT 1 FROM products WHERE category_id = categories.id)"
    )
    if inserted:
        seed_promos(conn)
    elif changed:
        bump_version(conn)
    consolidate_catalogue(conn)
    apply_brand_images(conn)
    conn.commit()
    conn.close()


def migrate(conn):
    if IS_POSTGRES:
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)")}
    additions = [
        ("slug", "TEXT"), ("brand", "TEXT"), ("category_id", "INTEGER"),
        ("effective_price", "REAL NOT NULL DEFAULT 0"), ("discount_pct", "INTEGER NOT NULL DEFAULT 0"),
        ("specs", "TEXT"), ("image", "TEXT"), ("stock", "INTEGER NOT NULL DEFAULT 0"),
        ("rating_avg", "REAL NOT NULL DEFAULT 0"), ("rating_count", "INTEGER NOT NULL DEFAULT 0"),
        ("sold_count", "INTEGER NOT NULL DEFAULT 0"), ("is_featured", "INTEGER NOT NULL DEFAULT 0"),
        ("is_flash", "INTEGER NOT NULL DEFAULT 0"), ("flash_price", "REAL"),
        ("flash_ends_at", "INTEGER NOT NULL DEFAULT 0"), ("flash_stock", "INTEGER NOT NULL DEFAULT 0"),
        ("created_at", "INTEGER NOT NULL DEFAULT 0"), ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ("sale_price", "REAL"), ("compare_at_price", "REAL"),
    ]
    for name, ddl in additions:
        if name not in cols:
            conn.execute("ALTER TABLE products ADD COLUMN {} {}".format(name, ddl))
    conn.execute("UPDATE products SET effective_price = COALESCE(sale_price, price) WHERE effective_price = 0")


DEFAULT_CATEGORIES = [
    ("Disposable Vapes", "disposable-vapes", "device"),
    ("Pod Systems", "pod-systems", "device"),
    ("E-Liquids", "e-liquids", "device"),
    ("Coils & Accessories", "coils-accessories", "device"),
    ("Nicotine Pouches", "nicotine-pouches", "device"),
    ("Phones & Tablets", "phones-tablets", "phone"),
    ("Electronics & Audio", "electronics-audio", "tv"),
    ("Computing", "computing", "laptop"),
    ("Home & Office", "home-office", "home"),
    ("Appliances", "appliances", "fridge"),
    ("Health & Beauty", "health-beauty", "beauty"),
    ("Fashion", "fashion", "shirt"),
    ("Gaming", "gaming", "game"),
    ("Supermarket", "supermarket", "basket"),
    ("Baby Products", "baby-products", "baby"),
    ("Sports & Outdoors", "sports-outdoors", "ball"),
]


def seed_categories(conn):
    for i, (name, slug, icon) in enumerate(DEFAULT_CATEGORIES):
        conn.execute(
            "INSERT OR IGNORE INTO categories (name, slug, icon, sort_order) VALUES (?, ?, ?, ?)",
            (name, slug, icon, i),
        )


def bump_version(conn):
    conn.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'catalog_version'")


def catalog_version(conn):
    row = conn.execute("SELECT value FROM meta WHERE key = 'catalog_version'").fetchone()
    return int(row["value"]) if row else 1


# ================================================================ pricing / view model
def pricing_fields(price, sale_price):
    price = float(price or 0)
    sale = float(sale_price) if sale_price not in (None, "", 0) else None
    if sale is not None and 0 <= sale < price:
        effective = sale
        discount = int(round((1 - sale / price) * 100)) if price > 0 else 0
    else:
        effective = price
        discount = 0
    return effective, discount


def decorate(row):
    p = dict(row)
    base = float(p.get("price") or 0)
    effective = float(p.get("effective_price") or 0) or base

    compare = p.get("compare_at_price")
    compare = float(compare) if compare else None
    if compare is None and effective < base:
        compare = base

    flash_active = False
    fp = p.get("flash_price")
    if p.get("is_flash") and fp and int(p.get("flash_ends_at") or 0) > now_ms():
        fp = float(fp)
        if fp < effective:
            effective = fp
            flash_active = True
            compare = compare or base

    discount = int(round((1 - effective / base) * 100)) if base > 0 and effective < base else 0

    stock = int(p.get("stock") or 0)
    p["base_price"] = base
    p["effective_price"] = effective
    p["compare_at_price"] = compare if compare and compare > effective else None
    p["discount_pct"] = discount
    p["flash_active"] = flash_active
    p["on_sale"] = effective < base
    p["stock"] = stock
    p["in_stock"] = stock > 0
    p["low_stock"] = 0 < stock <= 5
    p["sold_out"] = stock <= 0
    p["rating_avg"] = float(p.get("rating_avg") or 0)
    p["rating_count"] = int(p.get("rating_count") or 0)
    return p


def fetch_products(conn, where="", params=(), order="p.id DESC", limit=None, offset=0):
    sql = "SELECT p.*, c.name AS category_name, c.slug AS category_slug FROM products p " \
          "LEFT JOIN categories c ON c.id = p.category_id"
    if where:
        sql += " WHERE (" + where + ") AND p.is_active = 1"
    else:
        sql += " WHERE p.is_active = 1"
    sql += " ORDER BY " + order
    if limit:
        sql += " LIMIT ? OFFSET ?"
        params = tuple(params) + (limit, offset)
    return [decorate(r) for r in conn.execute(sql, params).fetchall()]


def get_product(conn, product_id):
    row = conn.execute(
        "SELECT p.*, c.name AS category_name, c.slug AS category_slug FROM products p "
        "LEFT JOIN categories c ON c.id = p.category_id WHERE p.id = ?", (product_id,)
    ).fetchone()
    return decorate(row) if row else None


def get_categories(conn):
    return conn.execute("SELECT * FROM categories ORDER BY sort_order, name").fetchall()


# ================================================================ csrf
def csrf_token():
    token = session.get("_csrf")
    if not token:
        token = secrets.token_hex(16)
        session["_csrf"] = token
    return token


def check_csrf():
    sent = request.form.get("csrf_token", "")
    real = session.get("_csrf", "")
    return bool(sent) and bool(real) and hmac.compare_digest(sent, real)


def safe_next(value, fallback):
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return fallback


AGE_RESTRICTED = {"vapes-liquids"}


# ================================================================ auth helpers
def current_user():
    if "user_id" not in session:
        return None
    if getattr(g, "_user", "unset") == "unset":
        conn = get_db()
        g._user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        conn.close()
    return g._user


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            flash("Sign in to continue.", "error")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("logged_in"):
            flash("Please sign in to continue.", "error")
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


def session_key():
    if "cart_key" not in session:
        session["cart_key"] = uuid.uuid4().hex
    return session["cart_key"]


# ================================================================ cart
def cart_rows(conn):
    user = current_user()
    if user:
        rows = conn.execute(
            "SELECT ci.id AS item_id, ci.qty, ci.variant_label, "
            "v.price AS variant_price, p.* FROM cart_items ci "
            "JOIN products p ON p.id = ci.product_id "
            "LEFT JOIN product_variants v ON v.id = ci.variant_id "
            "WHERE ci.user_id = ? ORDER BY ci.id DESC",
            (user["id"],),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT ci.id AS item_id, ci.qty, ci.variant_label, "
            "v.price AS variant_price, p.* FROM cart_items ci "
            "JOIN products p ON p.id = ci.product_id "
            "LEFT JOIN product_variants v ON v.id = ci.variant_id "
            "WHERE ci.session_key = ? ORDER BY ci.id DESC",
            (session_key(),),
        ).fetchall()
    items = []
    for r in rows:
        p = decorate(r)
        p["item_id"] = r["item_id"]
        p["qty"] = int(r["qty"])
        if r["variant_price"] is not None:
            p["effective_price"] = round(float(r["variant_price"]), 2)
        p["variant_label"] = r["variant_label"]
        p["line_total"] = round(p["effective_price"] * p["qty"], 2)
        items.append(p)
    return items


def cart_totals(items):
    subtotal = round(sum(i["line_total"] for i in items), 2)
    shipping = 0 if subtotal == 0 or subtotal >= FREE_SHIPPING_OVER else SHIPPING_FEE
    discount = 0.0
    coupon = session.get("coupon")
    if coupon and subtotal >= coupon.get("min", 0):
        if coupon.get("kind") == "percent":
            discount = round(subtotal * coupon["value"] / 100, 2)
        else:
            discount = min(float(coupon["value"]), subtotal)
    total = round(subtotal + shipping - discount, 2)
    return {
        "subtotal": subtotal, "shipping": shipping, "discount": discount,
        "total": max(total, 0), "free_shipping": subtotal >= FREE_SHIPPING_OVER,
        "remaining_for_free": max(FREE_SHIPPING_OVER - subtotal, 0),
        "coupon": coupon,
    }


def cart_count(conn):
    user = current_user()
    if user:
        row = conn.execute("SELECT COALESCE(SUM(qty),0) AS c FROM cart_items WHERE user_id = ?", (user["id"],)).fetchone()
    else:
        row = conn.execute("SELECT COALESCE(SUM(qty),0) AS c FROM cart_items WHERE session_key = ?", (session_key(),)).fetchone()
    return int(row["c"] or 0)


def merge_guest_cart(conn, user_id):
    key = session.get("cart_key")
    if not key:
        return
    guest = conn.execute("SELECT * FROM cart_items WHERE session_key = ?", (key,)).fetchall()
    for row in guest:
        existing = conn.execute(
            "SELECT * FROM cart_items WHERE user_id = ? AND product_id = ?",
            (user_id, row["product_id"]),
        ).fetchone()
        if existing:
            conn.execute("UPDATE cart_items SET qty = qty + ? WHERE id = ?", (row["qty"], existing["id"]))
            conn.execute("DELETE FROM cart_items WHERE id = ?", (row["id"],))
        else:
            conn.execute("UPDATE cart_items SET user_id = ?, session_key = NULL WHERE id = ?", (user_id, row["id"]))
    conn.commit()


# ================================================================ template filters / globals
@app.route("/art/<name>.svg")
def product_art(name):
    title = re.sub(r"[^A-Za-z0-9 ]", "", name).strip() or "Pangani"
    return Response(make_svg(title, title), mimetype="image/svg+xml")


@app.template_global()
def product_img(value):
    """Resolve a product image to a static URL.

    Accepts a row, a dict, or a bare filename. Seeded photos live in
    static/images/, admin uploads in static/uploads/.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        img = value
    else:
        try:
            img = value["image"]
        except (KeyError, TypeError, IndexError):
            img = ""
    img = (img or "").strip()
    if not img:
        return ""
    if img.startswith(("http://", "https://", "/")):
        return img
    if img.startswith("media:"):
        return url_for("media_file", key=img.split(":", 1)[1])
    if img.startswith("images/"):
        return url_for("static", filename=img)
    if img.endswith(".svg") and not os.path.exists(os.path.join(UPLOAD_DIR, img)):
        # Generated art is not version-controlled; rebuild it on demand so a
        # redeploy with an ephemeral disk never shows broken images.
        return url_for("product_art", name=img[:-4])
    return url_for("static", filename="uploads/" + img)


@app.template_filter("money")
def money(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "KSh —"
    if value == int(value):
        return "KSh {:,.0f}".format(value)
    return "KSh {:,.2f}".format(value)


@app.template_filter("dt")
def dt(value):
    try:
        return time.strftime("%d %b %Y, %H:%M", time.localtime(int(value) / 1000))
    except (TypeError, ValueError, OSError):
        return "—"


@app.template_filter("dshort")
def dshort(value):
    try:
        return time.strftime("%d %b %Y", time.localtime(int(value) / 1000))
    except (TypeError, ValueError, OSError):
        return "—"


@app.context_processor
def inject_globals():
    conn = get_db()
    cats = get_categories(conn)
    count = cart_count(conn)
    conn.close()
    user = current_user()
    return {
        "csrf_token": csrf_token(),
        "year": time.strftime("%Y"),
        "nav_categories": cats,
        "cart_count": count,
        "me": user,
        "ship_fee": SHIPPING_FEE,
        "free_over": FREE_SHIPPING_OVER,
        "statuses": ORDER_STATUSES,
        "now_ms": now_ms(),
        "canonical": request.url_root.rstrip("/") + request.path,
        "site_root": request.url_root.rstrip("/"),
        "google_verification": os.environ.get("GOOGLE_SITE_VERIFICATION", ""),
    }


# ================================================================ storefront
@app.route("/")
def index():
    conn = get_db()
    flash_products = fetch_products(
        conn,
        "p.is_flash = 1 AND p.flash_ends_at > ? AND p.stock > 0",
        (now_ms(),),
        order="p.flash_ends_at ASC",
        limit=10,
    )
    top = fetch_products(conn, "p.stock > 0", order="p.sold_count DESC, p.id DESC", limit=10)
    new = fetch_products(conn, "p.stock > 0", order="p.id DESC", limit=10)
    featured = fetch_products(conn, "p.is_featured = 1 AND p.stock > 0", order="p.id DESC", limit=8)
    categories = get_categories(conn)
    flash_end = min([p["flash_ends_at"] for p in flash_products], default=0)
    recently = []
    ids = session.get("recent", [])
    if ids:
        rows = conn.execute(
            "SELECT p.* FROM products p WHERE p.id IN ({})".format(",".join("?" * len(ids))), ids
        ).fetchall()
        by_id = {r["id"]: decorate(r) for r in rows}
        recently = [by_id[i] for i in ids if i in by_id][:6]
    conn.close()
    return render_template(
        "index.html", flash_products=flash_products, top=top, new=new,
        featured=featured, categories=categories, flash_end=flash_end, recently=recently,
    )


@app.route("/c/<slug>")
def category(slug):
    conn = get_db()
    cat = conn.execute("SELECT * FROM categories WHERE slug = ?", (slug,)).fetchone()
    if not cat:
        conn.close()
        abort(404)
    if cat["slug"] in AGE_RESTRICTED and not session.get("age_ok"):
        conn.close()
        return render_template("age_gate.html", cat=cat, next_url=request.path)
    products, total, page, pages, filters = listing(conn, category_id=cat["id"])
    cats = get_categories(conn)
    brands = [r["brand"] for r in conn.execute(
        "SELECT DISTINCT brand FROM products WHERE category_id = ? AND brand IS NOT NULL ORDER BY brand",
        (cat["id"],)).fetchall()]
    conn.close()
    return render_template(
        "listing.html", products=products, total=total, page=page, pages=pages,
        filters=filters, cat=cat, brands=brands, categories=cats, title=cat["name"],
        base_url=url_for("category", slug=slug),
    )


@app.route("/search")
def search():
    q = request.args.get("q", "").strip()
    conn = get_db()
    products, total, page, pages, filters = listing(conn, q=q)
    brands = [r["brand"] for r in conn.execute(
        "SELECT DISTINCT brand FROM products WHERE brand IS NOT NULL ORDER BY brand").fetchall()]
    cats = get_categories(conn)
    conn.close()
    return render_template(
        "listing.html", products=products, total=total, page=page, pages=pages,
        filters=filters, cat=None, brands=brands, categories=cats,
        title='Results for "{}"'.format(q) if q else "All Products",
        base_url=url_for("search"), query=q,
    )


def listing(conn, category_id=None, q=None):
    where = ["1=1"]
    params = []
    if category_id:
        where.append("p.category_id = ?")
        params.append(category_id)
    if q:
        where.append("(p.name LIKE ? OR p.brand LIKE ? OR p.description LIKE ?)")
        like = "%" + q + "%"
        params += [like, like, like]

    brands = request.args.getlist("brand")
    if brands:
        where.append("p.brand IN ({})".format(",".join("?" * len(brands))))
        params += brands

    try:
        min_price = float(request.args.get("min", "") or 0)
    except ValueError:
        min_price = 0
    try:
        max_price = float(request.args.get("max", "") or 0)
    except ValueError:
        max_price = 0
    if min_price:
        where.append("p.effective_price >= ?")
        params.append(min_price)
    if max_price:
        where.append("p.effective_price <= ?")
        params.append(max_price)

    min_rating = request.args.get("rating", type=float) or 0
    if min_rating:
        where.append("p.rating_avg >= ?")
        params.append(min_rating)

    min_disc = request.args.get("discount", type=int) or 0
    if min_disc:
        where.append("p.discount_pct >= ?")
        params.append(min_disc)

    sort = request.args.get("sort", "popularity")
    order = {
        "popularity": "p.sold_count DESC, p.id DESC",
        "newest": "p.id DESC",
        "price_asc": "p.effective_price ASC",
        "price_desc": "p.effective_price DESC",
        "rating": "p.rating_avg DESC, p.rating_count DESC",
        "discount": "p.discount_pct DESC",
    }.get(sort, "p.sold_count DESC")

    where_sql = " AND ".join(where)
    total = conn.execute("SELECT COUNT(*) AS c FROM products p WHERE " + where_sql, tuple(params)).fetchone()["c"]
    page = max(request.args.get("page", type=int) or 1, 1)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    page = min(page, pages)
    products = fetch_products(conn, where_sql, tuple(params), order=order,
                              limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    filters = {
        "brands": brands, "min": request.args.get("min", ""), "max": request.args.get("max", ""),
        "rating": min_rating, "discount": min_disc, "sort": sort, "q": q or "",
    }
    return products, total, page, pages, filters


@app.route("/product/<int:product_id>")
def product_detail(product_id):
    conn = get_db()
    p = get_product(conn, product_id)
    if not p or not int(p.get("is_active") or 0):
        conn.close()
        abort(404)

    if p["category_slug"] in AGE_RESTRICTED and not session.get("age_ok"):
        conn.close()
        return render_template("age_gate.html", cat={"name": p["category_name"]}, next_url=request.path)

    recent = [i for i in session.get("recent", []) if i != product_id]
    session["recent"] = [product_id] + recent[:7]

    reviews = conn.execute(
        "SELECT * FROM reviews WHERE product_id = ? ORDER BY id DESC LIMIT 20", (product_id,)
    ).fetchall()
    dist = {i: 0 for i in range(1, 6)}
    for r in conn.execute(
        "SELECT rating, COUNT(*) AS c FROM reviews WHERE product_id = ? GROUP BY rating", (product_id,)
    ).fetchall():
        dist[r["rating"]] = r["c"]

    related = fetch_products(
        conn, "p.category_id = ? AND p.id != ? AND p.stock > 0",
        (p["category_id"], product_id), order="p.sold_count DESC", limit=6,
    )
    wishlisted = False
    if current_user():
        wishlisted = conn.execute(
            "SELECT 1 FROM wishlist WHERE user_id = ? AND product_id = ?",
            (current_user()["id"], product_id),
        ).fetchone() is not None
    specs = []
    if p.get("specs"):
        try:
            specs = list(json.loads(p["specs"]).items())
        except (ValueError, AttributeError):
            specs = []
    variants = conn.execute(
        "SELECT * FROM product_variants WHERE product_id = ? ORDER BY sort, id", (product_id,)
    ).fetchall()
    conn.close()
    return render_template(
        "product.html", p=p, reviews=reviews, dist=dist, related=related,
        wishlisted=wishlisted, specs=specs, variants=variants,
    )


@app.route("/media/<key>")
def media_file(key):
    conn = get_db()
    row = conn.execute("SELECT mime, data FROM media WHERE key = ?", (key,)).fetchone()
    conn.close()
    if not row:
        abort(404)
    resp = app.response_class(bytes(row["data"]), mimetype=row["mime"] or "image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@app.route("/robots.txt")
def robots_txt():
    root = request.url_root.rstrip("/")
    body = "User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /cart\n" \
           "Disallow: /checkout\nDisallow: /account\n\nSitemap: {}/sitemap.xml\n".format(root)
    return app.response_class(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    conn = get_db()
    root = request.url_root.rstrip("/")
    urls = [(root + "/", "1.0", "daily")]
    for c in conn.execute("SELECT slug FROM categories ORDER BY id").fetchall():
        urls.append((root + "/c/" + c["slug"], "0.8", "daily"))
    for r in conn.execute(
        "SELECT id, updated_at FROM products WHERE is_active = 1 ORDER BY id"
    ).fetchall():
        urls.append((root + "/product/" + str(r["id"]), "0.7", "weekly"))
    for path in ("/flash-sales", "/track"):
        urls.append((root + path, "0.4", "weekly"))
    conn.close()

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, prio, freq in urls:
        out.append("<url><loc>{}</loc><changefreq>{}</changefreq><priority>{}</priority></url>"
                   .format(loc, freq, prio))
    out.append("</urlset>")
    return app.response_class("\n".join(out), mimetype="application/xml")


@app.route("/flash-sales")
def flash_sales():
    conn = get_db()
    products = fetch_products(conn, "p.is_flash = 1", order="p.flash_ends_at ASC")
    ends = [p["flash_ends_at"] for p in products if p["flash_ends_at"] > now_ms()]
    conn.close()
    return render_template("flash.html", products=products, flash_end=min(ends) if ends else 0)


@app.route("/age-confirm", methods=["POST"])
def age_confirm():
    if not check_csrf():
        abort(400)
    if request.form.get("confirm") == "yes":
        session["age_ok"] = True
        return redirect(safe_next(request.form.get("next"), url_for("index")))
    return redirect(url_for("index"))


# ================================================================ auth
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        if not check_csrf():
            flash("Session expired. Try again.", "error")
            return redirect(url_for("register"))
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        phone_norm = normalise_phone(phone)

        errors = []
        if len(name) < 2:
            errors.append("Enter your full name.")
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            errors.append("Enter a valid email address.")
        if not phone_norm:
            errors.append("Enter a valid Kenyan phone number.")
        if len(password) < 6:
            errors.append("Password must be at least 6 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")

        conn = get_db()
        if not errors and conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            errors.append("That email is already registered.")
        if not errors and conn.execute("SELECT 1 FROM users WHERE phone_norm = ?", (phone_norm,)).fetchone():
            errors.append("That phone number already has an account.")

        if errors:
            conn.close()
            for e in errors:
                flash(e, "error")
            return render_template("auth_register.html", form=request.form), 400

        user_id = insert_id(
            conn,
            "INSERT INTO users (name, email, password, phone, phone_norm, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, email, generate_password_hash(password), phone, phone_norm, now_ms()),
        )
        conn.commit()
        session["user_id"] = user_id
        if FLASK_LOGIN:
            login_user(ShopUser({"id": user_id, "name": name, "email": email}))
        merge_guest_cart(conn, user_id)
        ok, err, channel = issue_verification(conn, user_id, name, email, phone_norm)
        conn.close()
        if not ok:
            flash("Account created, but we could not send the code: {}".format(err), "error")
        else:
            flash("We sent a 6-digit code to your {}.".format(
                "phone" if channel == "sms" else "email"), "success")
        return redirect(url_for("verify_account"))
    return render_template("auth_register.html", form={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not check_csrf():
            flash("Session expired. Try again.", "error")
            return redirect(url_for("login"))
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if row and check_password_hash(row["password"], password):
            session["user_id"] = row["id"]
            if FLASK_LOGIN:
                login_user(ShopUser(row))
            merge_guest_cart(conn, row["id"])
            conn.close()
            flash("Welcome back.", "success")
            nxt = request.args.get("next") or request.form.get("next") or url_for("index")
            return redirect(safe_next(nxt, url_for("index")))
        conn.close()
        flash("Invalid email or password.", "error")
        return redirect(url_for("login", next=request.args.get("next", "")))
    return render_template("auth_login.html", next=request.args.get("next", ""))


@app.route("/logout")
def logout():
    session.pop("user_id", None)
    if FLASK_LOGIN:
        logout_user()
    flash("Signed out.", "success")
    return redirect(url_for("index"))


# ================================================================ verification
def mask_email(value):
    local, _, domain = (value or "").partition("@")
    if not domain:
        return value or ""
    return "{}***@{}".format(local[:2], domain)


def mask_phone(value):
    value = value or ""
    return "+{}***{}".format(value[:5], value[-2:]) if len(value) > 7 else value


@app.route("/verify", methods=["GET", "POST"])
def verify_account():
    user = current_user()
    if not user:
        flash("Sign in to verify your account.", "error")
        return redirect(url_for("login", next="/verify"))

    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    error = None

    if request.method == "POST":
        if not check_csrf():
            error = "Session expired. Try again."
        elif row["email_verified"] and row["phone_verified"]:
            conn.close()
            return redirect(url_for("account"))
        else:
            code = request.form.get("code", "").strip()
            if not row["verify_code"]:
                error = "No active code. Tap resend."
            elif int(row["verify_expires"] or 0) < now_ms():
                error = "That code has expired. Tap resend."
            elif int(row["verify_attempts"] or 0) >= MAX_CODE_ATTEMPTS:
                error = "Too many wrong attempts. Tap resend."
            elif not hmac.compare_digest(code, row["verify_code"]):
                conn.execute(
                    "UPDATE users SET verify_attempts = verify_attempts + 1 WHERE id = ?",
                    (row["id"],))
                conn.commit()
                error = "That code is not correct."
            else:
                conn.execute(
                    "UPDATE users SET email_verified = 1, phone_verified = 1, "
                    "verify_code = NULL, verify_expires = NULL, verify_attempts = 0 WHERE id = ?",
                    (row["id"],))
                conn.commit()
                conn.close()
                flash("Account verified. You can shop now.", "success")
                nxt = session.pop("verify_next", None) or url_for("account")
                return redirect(safe_next(nxt, url_for("account")))

    channel = row["verify_channel"] or VERIFY_CHANNEL
    destination = row["phone_norm"] if channel == "sms" else row["email"]
    masked = mask_phone(destination) if channel == "sms" else mask_email(destination)
    conn.close()
    return render_template(
        "verify.html", user=row, error=error, channel=channel,
        masked=masked, configured=EMAIL_READY or SMS_READY,
    )


@app.route("/verify/resend", methods=["POST"])
def verify_resend():
    user = current_user()
    if not user:
        return redirect(url_for("login", next="/verify"))
    if not check_csrf():
        flash("Session expired. Try again.", "error")
        return redirect(url_for("verify_account"))
    last = session.get("verify_sent_at", 0)
    if now_ms() - last < 60000:
        flash("Wait a minute before requesting another code.", "error")
        return redirect(url_for("verify_account"))

    conn = get_db()
    ok, err, channel = issue_verification(
        conn, user["id"], user["name"], user["email"],
        user["phone_norm"] or normalise_phone(user["phone"]),
    )
    conn.close()
    session["verify_sent_at"] = now_ms()
    if ok:
        flash("New code sent to your {}.".format("phone" if channel == "sms" else "email"), "success")
    else:
        flash("Could not send the code: {}".format(err), "error")
    return redirect(url_for("verify_account"))


# ================================================================ cart
@app.route("/cart")
def cart():
    conn = get_db()
    items = cart_rows(conn)
    totals = cart_totals(items)
    conn.close()
    return render_template("cart.html", items=items, totals=totals)


@app.route("/cart/add/<int:product_id>", methods=["POST"])
def cart_add(product_id):
    if not check_csrf():
        flash("Session expired. Try again.", "error")
        return redirect(url_for("cart"))
    qty = max(request.form.get("qty", type=int) or 1, 1)
    variant_id = request.form.get("variant_id", type=int)
    conn = get_db()
    p = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not p or p["stock"] <= 0:
        conn.close()
        flash("That item is out of stock.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    variant_label = None
    stock_left = p["stock"]
    if variant_id:
        v = conn.execute(
            "SELECT * FROM product_variants WHERE id = ? AND product_id = ?",
            (variant_id, product_id)).fetchone()
        if not v:
            conn.close()
            flash("That flavour is no longer available.", "error")
            return redirect(url_for("product_detail", product_id=product_id))
        variant_label = v["label"]
        stock_left = v["stock"]
        if stock_left <= 0:
            conn.close()
            flash("That flavour just sold out. Pick another.", "error")
            return redirect(url_for("product_detail", product_id=product_id))
    elif p["stock"] <= 0:
        conn.close()
        flash("That item is out of stock.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    user = current_user()
    if user:
        existing = conn.execute(
            "SELECT * FROM cart_items WHERE user_id = ? AND product_id = ? "
            "AND (variant_id IS ? OR variant_id = ?)",
            (user["id"], product_id, variant_id, variant_id)).fetchone()
        if existing:
            conn.execute("UPDATE cart_items SET qty = MIN(qty + ?, ?) WHERE id = ?",
                         (qty, stock_left, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO cart_items (user_id, product_id, variant_id, variant_label, qty, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user["id"], product_id, variant_id, variant_label,
                 min(qty, stock_left), now_ms()))
    else:
        key = session_key()
        existing = conn.execute(
            "SELECT * FROM cart_items WHERE session_key = ? AND product_id = ? "
            "AND (variant_id IS ? OR variant_id = ?)",
            (key, product_id, variant_id, variant_id)).fetchone()
        if existing:
            conn.execute("UPDATE cart_items SET qty = MIN(qty + ?, ?) WHERE id = ?",
                         (qty, stock_left, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO cart_items (session_key, product_id, variant_id, variant_label, qty, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, product_id, variant_id, variant_label,
                 min(qty, stock_left), now_ms()))
    conn.commit()
    conn.close()
    flash("Added to cart.", "success")
    return redirect(safe_next(request.form.get("next"), url_for("cart")))


@app.route("/cart/update/<int:item_id>", methods=["POST"])
def cart_update(item_id):
    if not check_csrf():
        abort(400)
    qty = request.form.get("qty", type=int) or 0
    conn = get_db()
    row = conn.execute(
        "SELECT ci.*, p.stock FROM cart_items ci JOIN products p ON p.id = ci.product_id WHERE ci.id = ?",
        (item_id,)).fetchone()
    if row:
        if qty <= 0:
            conn.execute("DELETE FROM cart_items WHERE id = ?", (item_id,))
        else:
            conn.execute("UPDATE cart_items SET qty = ? WHERE id = ?", (min(qty, row["stock"]), item_id))
        conn.commit()
    conn.close()
    return redirect(url_for("cart"))


@app.route("/cart/remove/<int:item_id>", methods=["POST"])
def cart_remove(item_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    conn.execute("DELETE FROM cart_items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    flash("Item removed.", "success")
    return redirect(url_for("cart"))


@app.route("/cart/coupon", methods=["POST"])
def cart_coupon():
    if not check_csrf():
        abort(400)
    code = request.form.get("code", "").strip().upper()
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM coupons WHERE code = ? AND active = 1 AND (expires_at = 0 OR expires_at > ?)",
        (code, now_ms())).fetchone()
    conn.close()
    if not row:
        flash("That code is not valid.", "error")
        session.pop("coupon", None)
    else:
        session["coupon"] = {"code": row["code"], "kind": row["kind"],
                             "value": row["value"], "min": row["min_subtotal"]}
        flash("Coupon {} applied.".format(row["code"]), "success")
    return redirect(url_for("cart"))


@app.route("/cart/coupon/remove", methods=["POST"])
def cart_coupon_remove():
    session.pop("coupon", None)
    return redirect(url_for("cart"))


# ================================================================ checkout
@app.route("/checkout", methods=["GET", "POST"])
def checkout():
    conn = get_db()
    items = cart_rows(conn)
    if not items:
        conn.close()
        flash("Your cart is empty.", "error")
        return redirect(url_for("cart"))
    totals = cart_totals(items)
    user = current_user()
    if REQUIRE_VERIFICATION and not user:
        conn.close()
        flash("Sign in and verify your account to place an order.", "error")
        return redirect(url_for("login", next="/checkout"))
    if REQUIRE_VERIFICATION and user and not user["phone_verified"]:
        conn.close()
        session["verify_next"] = "/checkout"
        flash("Verify your account to place an order.", "error")
        return redirect(url_for("verify_account"))
    addresses = []
    if user:
        addresses = conn.execute(
            "SELECT * FROM addresses WHERE user_id = ? ORDER BY is_default DESC, id DESC",
            (user["id"],)).fetchall()

    if request.method == "POST":
        if not check_csrf():
            conn.close()
            flash("Session expired. Try again.", "error")
            return redirect(url_for("checkout"))

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        county = request.form.get("county", "").strip()
        city = request.form.get("city", "").strip()
        street = request.form.get("street", "").strip()
        payment = request.form.get("payment", "cod")
        note = request.form.get("note", "").strip()
        save_addr = request.form.get("save_address") == "on"

        errors = []
        if len(full_name) < 2:
            errors.append("Enter the recipient's full name.")
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            errors.append("Enter a valid email address.")
        if not re.match(r"^(\+?254|0)?[17]\d{8}$", phone.replace(" ", "")):
            errors.append("Enter a valid Kenyan phone number.")
        if not street:
            errors.append("Enter your delivery address.")
        if payment not in ("cod", "mpesa", "card"):
            payment = "cod"

        if errors:
            for e in errors:
                flash(e, "error")
            conn.close()
            return render_template(
                "checkout.html", items=items, totals=totals, addresses=addresses,
                form=request.form, user=user), 400

        # stock check + decrement inside one transaction
        try:
            for item in items:
                cur = conn.execute(
                    "UPDATE products SET stock = stock - ?, sold_count = sold_count + ?, updated_at = ? "
                    "WHERE id = ? AND stock >= ?",
                    (item["qty"], item["qty"], now_ms(), item["id"], item["qty"]))
                if cur.rowcount == 0:
                    raise ValueError(item["name"])
        except ValueError as exc:
            conn.rollback()
            conn.close()
            flash('"{}" just sold out. Adjust your cart.'.format(exc), "error")
            return redirect(url_for("cart"))

        code = "PNG-" + "".join(random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        order_id = insert_id(
            conn,
            "INSERT INTO orders (code, user_id, email, full_name, phone, county, city, street, "
            "subtotal, shipping, discount, total, payment_method, status, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'placed', ?, ?, ?)",
            (code, user["id"] if user else None, email, full_name, phone, county, city, street,
             totals["subtotal"], totals["shipping"], totals["discount"], totals["total"],
             payment, note, now_ms(), now_ms()))

        for item in items:
            conn.execute(
                "INSERT INTO order_items (order_id, product_id, name, image, unit_price, qty) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (order_id, item["id"],
                 item["name"] + (" (" + item["variant_label"] + ")" if item.get("variant_label") else ""),
                 item["image"], item["effective_price"], item["qty"]))

        conn.execute(
            "INSERT INTO order_events (order_id, status, note, created_at) VALUES (?, 'placed', ?, ?)",
            (order_id, "Order received", now_ms()))

        if save_addr and user:
            conn.execute(
                "INSERT INTO addresses (user_id, label, full_name, phone, county, city, street, is_default) "
                "VALUES (?, 'Home', ?, ?, ?, ?, ?, 1)",
                (user["id"], full_name, phone, county, city, street))

        # clear cart
        if user:
            conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
        else:
            conn.execute("DELETE FROM cart_items WHERE session_key = ?", (session_key(),))

        session.pop("coupon", None)
        bump_version(conn)
        conn.commit()
        conn.close()
        return redirect(url_for("order_view", code=code))

    conn.close()
    return render_template(
        "checkout.html", items=items, totals=totals, addresses=addresses,
        form={}, user=user)


@app.route("/order/<code>")
def order_view(code):
    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE code = ?", (code,)).fetchone()
    if not order:
        conn.close()
        abort(404)
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order["id"],)).fetchall()
    events = conn.execute(
        "SELECT * FROM order_events WHERE order_id = ? ORDER BY id ASC", (order["id"],)).fetchall()
    conn.close()
    return render_template("order.html", order=order, items=items, events=events, confirmation=True)


@app.route("/track", methods=["GET", "POST"])
def track():
    order = None
    items = []
    events = []
    if request.method == "POST":
        code = request.form.get("code", "").strip().upper()
        email = request.form.get("email", "").strip().lower()
        conn = get_db()
        order = conn.execute(
            "SELECT * FROM orders WHERE code = ? AND email = ?", (code, email)).fetchone()
        if order:
            items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order["id"],)).fetchall()
            events = conn.execute(
                "SELECT * FROM order_events WHERE order_id = ? ORDER BY id ASC", (order["id"],)).fetchall()
        conn.close()
        if not order:
            flash("No order found for that code and email.", "error")
    return render_template("track.html", order=order, items=items, events=events)


# ================================================================ account
@app.route("/account")
@login_required
def account():
    conn = get_db()
    user = current_user()
    orders = conn.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 5", (user["id"],)).fetchall()
    wishlist = conn.execute(
        "SELECT p.* FROM wishlist w JOIN products p ON p.id = w.product_id "
        "WHERE w.user_id = ? ORDER BY w.id DESC", (user["id"],)).fetchall()
    conn.close()
    return render_template("account.html", orders=orders,
                           wishlist=[decorate(r) for r in wishlist], active="overview")


@app.route("/account/orders")
@login_required
def account_orders():
    conn = get_db()
    orders = conn.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC", (current_user()["id"],)).fetchall()
    conn.close()
    return render_template("account_orders.html", orders=orders, active="orders")


@app.route("/account/addresses", methods=["GET", "POST"])
@login_required
def account_addresses():
    conn = get_db()
    user = current_user()
    if request.method == "POST":
        if not check_csrf():
            abort(400)
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip()
        county = request.form.get("county", "").strip()
        city = request.form.get("city", "").strip()
        street = request.form.get("street", "").strip()
        if full_name and phone and street:
            conn.execute(
                "INSERT INTO addresses (user_id, label, full_name, phone, county, city, street) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user["id"], request.form.get("label", "Home"), full_name, phone, county, city, street))
            conn.commit()
            flash("Address saved.", "success")
        else:
            flash("Name, phone and street are required.", "error")
    rows = conn.execute(
        "SELECT * FROM addresses WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
    conn.close()
    return render_template("account_addresses.html", addresses=rows, active="addresses")


@app.route("/account/addresses/delete/<int:address_id>", methods=["POST"])
@login_required
def address_delete(address_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    conn.execute("DELETE FROM addresses WHERE id = ? AND user_id = ?",
                 (address_id, current_user()["id"]))
    conn.commit()
    conn.close()
    flash("Address removed.", "success")
    return redirect(url_for("account_addresses"))


@app.route("/account/wishlist")
@login_required
def account_wishlist():
    conn = get_db()
    rows = conn.execute(
        "SELECT p.* FROM wishlist w JOIN products p ON p.id = w.product_id "
        "WHERE w.user_id = ? ORDER BY w.id DESC", (current_user()["id"],)).fetchall()
    conn.close()
    return render_template("account_wishlist.html", products=[decorate(r) for r in rows], active="wishlist")


@app.route("/account/reviews")
@login_required
def account_reviews():
    conn = get_db()
    rows = conn.execute(
        "SELECT r.*, p.name AS product_name, p.image AS product_image FROM reviews r "
        "JOIN products p ON p.id = r.product_id WHERE r.user_id = ? ORDER BY r.id DESC",
        (current_user()["id"],)).fetchall()
    conn.close()
    return render_template("account_reviews.html", reviews=rows, active="reviews")


@app.route("/wishlist/toggle/<int:product_id>", methods=["POST"])
def wishlist_toggle(product_id):
    if not current_user():
        flash("Sign in to save items.", "error")
        return redirect(url_for("login", next=url_for("product_detail", product_id=product_id)))
    if not check_csrf():
        abort(400)
    conn = get_db()
    uid = current_user()["id"]
    existing = conn.execute(
        "SELECT 1 FROM wishlist WHERE user_id = ? AND product_id = ?", (uid, product_id)).fetchone()
    if existing:
        conn.execute("DELETE FROM wishlist WHERE user_id = ? AND product_id = ?", (uid, product_id))
        flash("Removed from wishlist.", "success")
    else:
        conn.execute("INSERT INTO wishlist (user_id, product_id, created_at) VALUES (?, ?, ?)",
                     (uid, product_id, now_ms()))
        flash("Saved to wishlist.", "success")
    conn.commit()
    conn.close()
    return redirect(safe_next(request.form.get("next"), url_for("product_detail", product_id=product_id)))


@app.route("/review/<int:product_id>", methods=["POST"])
def review_add(product_id):
    if not current_user():
        flash("Sign in to write a review.", "error")
        return redirect(url_for("login", next=url_for("product_detail", product_id=product_id)))
    if not check_csrf():
        abort(400)
    rating = request.form.get("rating", type=int) or 0
    title = request.form.get("title", "").strip()[:120]
    body = request.form.get("body", "").strip()[:1000]
    if rating not in (1, 2, 3, 4, 5):
        flash("Choose a rating from 1 to 5.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    conn = get_db()
    uid = current_user()["id"]
    existing = conn.execute(
        "SELECT 1 FROM reviews WHERE product_id = ? AND user_id = ?", (product_id, uid)).fetchone()
    if existing:
        flash("You already reviewed this product.", "error")
        conn.close()
        return redirect(url_for("product_detail", product_id=product_id))

    conn.execute(
        "INSERT INTO reviews (product_id, user_id, author, rating, title, body, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (product_id, uid, current_user()["name"], rating, title, body, now_ms()))
    agg = conn.execute(
        "SELECT AVG(rating) AS a, COUNT(*) AS c FROM reviews WHERE product_id = ?", (product_id,)).fetchone()
    conn.execute("UPDATE products SET rating_avg = ?, rating_count = ? WHERE id = ?",
                 (round(agg["a"], 2), agg["c"], product_id))
    conn.commit()
    conn.close()
    flash("Review published. Thank you.", "success")
    return redirect(url_for("product_detail", product_id=product_id))


@app.route("/newsletter", methods=["POST"])
def newsletter():
    if not check_csrf():
        abort(400)
    email = request.form.get("email", "").strip().lower()
    if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        conn = get_db()
        conn.execute("INSERT OR IGNORE INTO newsletter (email, created_at) VALUES (?, ?)", (email, now_ms()))
        conn.commit()
        conn.close()
        flash("You're on the list.", "success")
    return redirect(safe_next(request.form.get("next"), url_for("index")))


# ================================================================ api
@app.route("/api/products")
def api_products():
    conn = get_db()
    rows = fetch_products(conn, "", (), order="p.id DESC")
    version = catalog_version(conn)
    conn.close()
    payload = []
    for p in rows:
        payload.append({
            "id": p["id"], "name": p["name"], "slug": p["slug"],
            "price": p["price"], "effective_price": p["effective_price"],
            "compare_at_price": p["compare_at_price"], "on_sale": p["on_sale"],
            "discount_pct": p["discount_pct"], "stock": p["stock"],
            "in_stock": p["in_stock"], "low_stock": p["low_stock"],
            "sold_out": p["sold_out"], "flash_active": p["flash_active"],
            "flash_ends_at": p["flash_ends_at"], "rating_avg": p["rating_avg"],
            "rating_count": p["rating_count"], "updated_at": p["updated_at"],
        })
    resp = jsonify({"version": version, "products": payload})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/cart/count")
def api_cart_count():
    conn = get_db()
    count = cart_count(conn)
    conn.close()
    return jsonify({"count": count})


# ================================================================ uploads
def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def is_real_image(stream):
    header = stream.read(16)
    stream.seek(0)
    for ext, signatures in IMAGE_SIGNATURES.items():
        if ext == "webp":
            if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
                return True
            continue
        for sig in signatures:
            if header.startswith(sig):
                return True
    return False


def save_image(file_storage, conn=None):
    """Store an uploaded image. Returns a media key, a filename, or None."""
    if not file_storage or file_storage.filename == "":
        return None
    filename = secure_filename(file_storage.filename)
    if not filename or not allowed_file(filename):
        return None
    if not is_real_image(file_storage.stream):
        return None

    if PIL_AVAILABLE:
        try:
            file_storage.stream.seek(0)
            probe = Image.open(file_storage.stream)
            probe.verify()
            file_storage.stream.seek(0)
            img = Image.open(file_storage.stream).convert("RGB")
            img.thumbnail((1400, 1400))
            key = uuid.uuid4().hex
            if conn is not None:
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=86, optimize=True)
                conn.execute(
                    "INSERT INTO media (key, mime, data, created_at) VALUES (?, ?, ?, ?)",
                    (key, "image/jpeg", buf.getvalue(), now_ms()))
                return "media:" + key
            stored = "{}.jpg".format(key)
            img.save(os.path.join(UPLOAD_DIR, stored), "JPEG", quality=86, optimize=True)
            return stored
        except Exception:
            return None

    ext = filename.rsplit(".", 1)[1].lower()
    stored = "{}.{}".format(uuid.uuid4().hex, ext)
    file_storage.stream.seek(0)
    if conn is not None:
        data = file_storage.stream.read()
        key = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO media (key, mime, data, created_at) VALUES (?, ?, ?, ?)",
            (key, "image/" + ext, data, now_ms()))
        return "media:" + key
    file_storage.save(os.path.join(UPLOAD_DIR, stored))
    return stored


def delete_image(name):
    if not name:
        return
    path = os.path.join(UPLOAD_DIR, name)
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


# ================================================================ admin auth
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    captcha_question = None
    if request.method == "POST":
        if not check_csrf():
            error = "Session expired. Try again."
        elif not check_captcha(request.form.get("captcha", "").strip()):
            error = "Incorrect CAPTCHA answer. Try again."
        else:
            login = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            conn = get_db()
            row = conn.execute(
                "SELECT * FROM admins WHERE username = ? OR LOWER(email) = ?",
                (login, login.lower()),
            ).fetchone()
            conn.close()
            if row and check_password_hash(row["password"], password):
                session["logged_in"] = True
                session["admin_name"] = row["username"]
                return redirect(url_for("admin"))
            error = "Invalid credentials."
    if not session.get("logged_in"):
        captcha_question = new_captcha()
    return render_template("admin/login.html", captcha_question=captcha_question, error=error)


@app.route("/admin/logout")
def admin_logout():
    session.pop("logged_in", None)
    flash("Signed out of admin.", "success")
    return redirect(url_for("index"))


def new_captcha():
    a, b = random.randint(2, 9), random.randint(2, 9)
    session["captcha_answer"] = a + b
    return "{} + {} = ?".format(a, b)


def check_captcha(value):
    expected = session.pop("captcha_answer", None)
    if expected is None:
        return False
    try:
        return int(value) == expected
    except (TypeError, ValueError):
        return False


# ================================================================ admin
@app.route("/admin")
@admin_required
def admin():
    conn = get_db()
    stats = {
        "products": conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"],
        "orders": conn.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"],
        "customers": conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"],
        "revenue": conn.execute(
            "SELECT COALESCE(SUM(total),0) AS s FROM orders WHERE status != 'cancelled'").fetchone()["s"],
        "low_stock": conn.execute("SELECT COUNT(*) AS c FROM products WHERE stock <= 5").fetchone()["c"],
        "pending": conn.execute(
            "SELECT COUNT(*) AS c FROM orders WHERE status IN ('placed','processing')").fetchone()["c"],
    }
    recent_orders = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 8").fetchall()
    low_stock = fetch_products(conn, "p.stock <= 5", (), order="p.stock ASC", limit=6)
    top = fetch_products(conn, "", (), order="p.sold_count DESC", limit=5)
    conn.close()
    return render_template("admin/dashboard.html", stats=stats, recent_orders=recent_orders,
                           low_stock=low_stock, top=top, active="dashboard")


@app.route("/admin/products")
@admin_required
def admin_products():
    conn = get_db()
    q = request.args.get("q", "").strip()
    if q:
        products = fetch_products(conn, "(p.name LIKE ? OR p.brand LIKE ?)", ("%" + q + "%",) * 2)
    else:
        products = fetch_products(conn, "", (), order="p.id DESC")
    conn.close()
    return render_template("admin/products.html", products=products, q=q, active="products")


@app.route("/admin/products/new", methods=["GET", "POST"])
@admin_required
def admin_product_new():
    if request.method == "POST":
        ok, message = save_product_form(None)
        flash(message, "success" if ok else "error")
        if ok:
            return redirect(url_for("admin_products"))
    conn = get_db()
    cats = get_categories(conn)
    conn.close()
    return render_template("admin/product_form.html", p=None, categories=cats,
                           active="products", history=[], variant_text="")


@app.route("/admin/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_product_edit(product_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not row:
        conn.close()
        abort(404)
    if request.method == "POST":
        ok, message = save_product_form(product_id)
        flash(message, "success" if ok else "error")
        if ok:
            conn.close()
            return redirect(url_for("admin_products"))
    history = conn.execute(
        "SELECT * FROM price_history WHERE product_id = ? ORDER BY id DESC LIMIT 10",
        (product_id,)).fetchall()
    cats = get_categories(conn)
    variants = conn.execute(
        "SELECT * FROM product_variants WHERE product_id = ? ORDER BY sort, id",
        (product_id,)).fetchall()
    variant_text = "\n".join(
        "{} | {} | {}".format(v["label"], int(round(v["price"])), v["stock"]) for v in variants)
    conn.close()
    return render_template("admin/product_form.html", p=decorate(row), categories=cats,
                           active="products", history=history,
                           variant_text=variant_text)


def save_product_form(product_id):
    if not check_csrf():
        return False, "Session expired. Try again."
    name = request.form.get("name", "").strip()
    if not name:
        return False, "Product name is required."
    try:
        price = float(request.form.get("price") or 0)
    except ValueError:
        return False, "Price must be a number."
    if price <= 0:
        return False, "Price must be greater than zero."
    sale_raw = request.form.get("sale_price", "").strip()
    sale = float(sale_raw) if sale_raw else None
    if sale is not None and sale >= price:
        return False, "Sale price must be lower than the price."
    try:
        stock = int(request.form.get("stock") or 0)
    except ValueError:
        return False, "Stock must be a whole number."
    effective, discount = pricing_fields(price, sale)

    conn = get_db()
    data = dict(
        name=name,
        slug=slugify(name) + "-" + uuid.uuid4().hex[:4],
        brand=request.form.get("brand", "").strip() or None,
        category_id=request.form.get("category_id", type=int) or None,
        price=price,
        sale_price=sale,
        compare_at_price=float(request.form.get("compare_at_price") or 0) or None,
        effective_price=effective,
        discount_pct=discount,
        description=request.form.get("description", "").strip(),
        specs=request.form.get("specs", "").strip() or None,
        stock=stock,
        is_featured=1 if request.form.get("is_featured") == "on" else 0,
        updated_at=now_ms(),
    )
    image = save_image(request.files.get("image"), conn)
    image_url = request.form.get("image_url", "").strip()
    if not image and image_url.startswith(("http://", "https://")):
        image = image_url

    variant_rows = parse_variant_lines(request.form.get("variants", ""))

    if product_id:
        old = conn.execute("SELECT price, image FROM products WHERE id = ?", (product_id,)).fetchone()
        if image:
            old_img = old["image"] or ""
            if old_img.startswith("media:"):
                conn.execute("DELETE FROM media WHERE key = ?", (old_img.split(":", 1)[1],))
            else:
                delete_image(old_img)
            data["image"] = image
        sets = ", ".join("{} = ?".format(k) for k in data)
        conn.execute("UPDATE products SET {} WHERE id = ?".format(sets),
                     tuple(data.values()) + (product_id,))
        if old["price"] != price:
            conn.execute(
                "INSERT INTO price_history (product_id, old_price, new_price, changed_at) VALUES (?, ?, ?, ?)",
                (product_id, old["price"], price, now_ms()))
        if variant_rows:
            conn.execute("DELETE FROM product_variants WHERE product_id = ?", (product_id,))
            for i, (label, vprice, vstock) in enumerate(variant_rows):
                conn.execute(
                    "INSERT INTO product_variants (product_id, label, price, stock, sort, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (product_id, label, vprice, vstock, i, now_ms()))
            low = min(v[1] for v in variant_rows)
            high = max(v[1] for v in variant_rows)
            conn.execute(
                "UPDATE products SET effective_price = ?, compare_at_price = ? WHERE id = ?",
                (low, max(high, low), product_id))
    else:
        data["image"] = image
        data["created_at"] = now_ms()
        keys = ", ".join(data.keys())
        marks = ", ".join("?" * len(data))
        new_id = insert_id(
            conn,
            "INSERT INTO products ({}) VALUES ({})".format(keys, marks),
            tuple(data.values()))
        if variant_rows:
            for i, (label, vprice, vstock) in enumerate(variant_rows):
                conn.execute(
                    "INSERT INTO product_variants (product_id, label, price, stock, sort, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (new_id, label, vprice, vstock, i, now_ms()))
            low = min(v[1] for v in variant_rows)
            high = max(v[1] for v in variant_rows)
            conn.execute(
                "UPDATE products SET effective_price = ?, compare_at_price = ? WHERE id = ?",
                (low, max(high, low), new_id))

    bump_version(conn)
    conn.commit()
    conn.close()
    return True, "Product saved."


def parse_variant_lines(raw):
    """Parse 'Flavour | 2500 | 12' lines from the admin form."""
    out = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        label = parts[0]
        try:
            price = float(parts[1].replace(",", ""))
        except ValueError:
            continue
        try:
            stock = int(parts[2]) if len(parts) > 2 and parts[2] else 0
        except ValueError:
            stock = 0
        if label and price > 0:
            out.append((label, price, max(stock, 0)))
    return out


@app.route("/admin/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def admin_product_delete(product_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    row = conn.execute("SELECT image FROM products WHERE id = ?", (product_id,)).fetchone()
    if row:
        img = row["image"] or ""
        if img.startswith("media:"):
            conn.execute("DELETE FROM media WHERE key = ?", (img.split(":", 1)[1],))
        else:
            delete_image(img)
        conn.execute("DELETE FROM product_variants WHERE product_id = ?", (product_id,))
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        bump_version(conn)
        conn.commit()
        flash("Product removed.", "success")
    conn.close()
    return redirect(url_for("admin_products"))


@app.route("/admin/orders")
@admin_required
def admin_orders():
    conn = get_db()
    status = request.args.get("status", "")
    if status and status in ORDER_STATUSES:
        orders = conn.execute("SELECT * FROM orders WHERE status = ? ORDER BY id DESC", (status,)).fetchall()
    else:
        orders = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("admin/orders.html", orders=orders, status=status, active="orders")


@app.route("/admin/orders/<int:order_id>", methods=["GET", "POST"])
@admin_required
def admin_order(order_id):
    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        conn.close()
        abort(404)
    if request.method == "POST":
        if not check_csrf():
            abort(400)
        status = request.form.get("status", "")
        note = request.form.get("note", "").strip()
        if status in ORDER_STATUSES and status != order["status"]:
            conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                         (status, now_ms(), order_id))
            conn.execute("INSERT INTO order_events (order_id, status, note, created_at) VALUES (?, ?, ?, ?)",
                         (order_id, status, note or "Status updated", now_ms()))
            conn.commit()
            flash("Order marked {}.".format(status), "success")
        return redirect(url_for("admin_order", order_id=order_id))
    items = conn.execute("SELECT * FROM order_items WHERE order_id = ?", (order_id,)).fetchall()
    events = conn.execute("SELECT * FROM order_events WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()
    conn.close()
    return render_template("admin/order_detail.html", order=order, items=items,
                           events=events, active="orders")


@app.route("/admin/categories", methods=["GET", "POST"])
@admin_required
def admin_categories():
    conn = get_db()
    if request.method == "POST":
        if not check_csrf():
            abort(400)
        name = request.form.get("name", "").strip()
        if name:
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, slug, icon, sort_order) VALUES (?, ?, ?, ?)",
                (name, slugify(name), request.form.get("icon", "tag"), 99))
            conn.commit()
            flash("Category added.", "success")
    cats = conn.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM products p WHERE p.category_id = c.id) AS product_count "
        "FROM categories c ORDER BY c.sort_order, c.name").fetchall()
    conn.close()
    return render_template("admin/categories.html", categories=cats, active="categories")


@app.route("/admin/categories/<int:category_id>/delete", methods=["POST"])
@admin_required
def admin_category_delete(category_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    conn.execute("UPDATE products SET category_id = NULL WHERE category_id = ?", (category_id,))
    conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    conn.commit()
    conn.close()
    flash("Category removed.", "success")
    return redirect(url_for("admin_categories"))


@app.route("/admin/customers")
@admin_required
def admin_customers():
    conn = get_db()
    users = conn.execute(
        "SELECT u.*, (SELECT COUNT(*) FROM orders o WHERE o.user_id = u.id) AS order_count, "
        "(SELECT COALESCE(SUM(total),0) FROM orders o WHERE o.user_id = u.id) AS spent "
        "FROM users u ORDER BY u.id DESC").fetchall()
    conn.close()
    return render_template("admin/customers.html", users=users, active="customers")


@app.route("/admin/customers/<int:user_id>/verify", methods=["POST"])
@admin_required
def admin_verify_customer(user_id):
    if not check_csrf():
        flash("Session expired. Try again.", "error")
        return redirect(url_for("admin_customers"))
    conn = get_db()
    conn.execute(
        "UPDATE users SET email_verified = 1, phone_verified = 1, verify_code = NULL, "
        "verify_expires = NULL, verify_attempts = 0 WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    flash("Customer verified.", "success")
    return redirect(url_for("admin_customers"))


@app.route("/admin/reviews")
@admin_required
def admin_reviews():
    conn = get_db()
    reviews = conn.execute(
        "SELECT r.*, p.name AS product_name FROM reviews r JOIN products p ON p.id = r.product_id "
        "ORDER BY r.id DESC").fetchall()
    conn.close()
    return render_template("admin/reviews.html", reviews=reviews, active="reviews")


@app.route("/admin/reviews/<int:review_id>/delete", methods=["POST"])
@admin_required
def admin_review_delete(review_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    row = conn.execute("SELECT product_id FROM reviews WHERE id = ?", (review_id,)).fetchone()
    if row:
        conn.execute("DELETE FROM reviews WHERE id = ?", (review_id,))
        agg = conn.execute("SELECT AVG(rating) AS a, COUNT(*) AS c FROM reviews WHERE product_id = ?",
                           (row["product_id"],)).fetchone()
        conn.execute("UPDATE products SET rating_avg = ?, rating_count = ? WHERE id = ?",
                     (round(agg["a"] or 0, 2), agg["c"], row["product_id"]))
        conn.commit()
        flash("Review deleted.", "success")
    conn.close()
    return redirect(url_for("admin_reviews"))


@app.route("/admin/coupons", methods=["GET", "POST"])
@admin_required
def admin_coupons():
    conn = get_db()
    if request.method == "POST":
        if not check_csrf():
            abort(400)
        code = request.form.get("code", "").strip().upper()
        kind = request.form.get("kind", "percent")
        try:
            value = float(request.form.get("value") or 0)
            minimum = float(request.form.get("min_subtotal") or 0)
        except ValueError:
            value, minimum = 0, 0
        if code and value > 0:
            conn.execute(
                "INSERT INTO coupons (code, kind, value, min_subtotal, active, expires_at) "
                "VALUES (?, ?, ?, ?, 1, 0) "
                "ON CONFLICT (code) DO UPDATE SET kind = excluded.kind, value = excluded.value, "
                "min_subtotal = excluded.min_subtotal, active = excluded.active, "
                "expires_at = excluded.expires_at",
                (code, kind, value, minimum))
            conn.commit()
            flash("Coupon saved.", "success")
        else:
            flash("Code and value are required.", "error")
    rows = conn.execute("SELECT * FROM coupons ORDER BY id DESC").fetchall()
    conn.close()
    return render_template("admin/coupons.html", coupons=rows, active="coupons")


@app.route("/admin/coupons/<int:coupon_id>/toggle", methods=["POST"])
@admin_required
def admin_coupon_toggle(coupon_id):
    if not check_csrf():
        abort(400)
    conn = get_db()
    conn.execute("UPDATE coupons SET active = 1 - active WHERE id = ?", (coupon_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("admin_coupons"))


# ================================================================ seed demo
def make_svg(name, seed_text):
    hue = sum(ord(c) for c in seed_text) % 360
    initials = "".join(w[0] for w in name.split()[:2]).upper() or "P"
    return """<svg xmlns="http://www.w3.org/2000/svg" width="600" height="750" viewBox="0 0 600 750">
<defs>
<linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="hsl({hue},18%,12%)"/>
<stop offset="1" stop-color="hsl({hue2},22%,6%)"/>
</linearGradient>
<radialGradient id="r" cx="0.3" cy="0.15" r="0.8">
<stop offset="0" stop-color="#d4af37" stop-opacity="0.20"/>
<stop offset="1" stop-color="#d4af37" stop-opacity="0"/>
</radialGradient>
</defs>
<rect width="600" height="750" fill="url(#g)"/>
<rect width="600" height="750" fill="url(#r)"/>
<g stroke="#d4af37" stroke-opacity="0.06" stroke-width="1">
<path d="M-100 600 L700 100"/><path d="M-100 680 L700 180"/><path d="M-100 520 L700 20"/>
</g>
<circle cx="300" cy="330" r="118" fill="none" stroke="#d4af37" stroke-opacity="0.28" stroke-width="1.5"/>
<text x="300" y="365" text-anchor="middle" font-family="Inter,Arial,sans-serif"
font-size="96" font-weight="600" fill="#d4af37" fill-opacity="0.85">{initials}</text>
<text x="300" y="640" text-anchor="middle" font-family="Inter,Arial,sans-serif"
font-size="17" letter-spacing="6" fill="#8a8578">PANGANI</text>
</svg>""".format(hue=hue, hue2=(hue + 24) % 360, initials=initials)


SEED_PRODUCTS = [
    # name, brand, category slug, price, sale, stock, rating, reviews, sold, featured
    ("Aurora Pod Kit 900mAh", "Aurora", "pod-systems", 4200, 3600, 24, 4.6, 218, 940, 1),
    ("Midnight Tobacco 30ml", "Pangani House", "e-liquids", 1800, 1650, 60, 4.4, 133, 610, 0),
    ("Gold Series Mesh Coils (5pk)", "Aurora", "coils-accessories", 1200, 999, 8, 4.2, 76, 320, 0),
    ("Onyx Disposable 6000 Puffs", "Onyx", "disposable-vapes", 900, 750, 0, 4.0, 54, 480, 0),
    ("Vapour Craft RTA 24mm", "Vapour Craft", "coils-accessories", 5600, 4900, 11, 4.7, 41, 160, 1),
    ("Mango Ice 30ml", "Pangani House", "e-liquids", 1800, 1500, 40, 4.5, 92, 520, 0),

    ("Samsung Galaxy A17 128GB", "Samsung", "phones-tablets", 21800, 19999, 14, 4.4, 1204, 3100, 1),
    ("Tecno Spark 30C 128GB", "Tecno", "phones-tablets", 15999, 14299, 22, 4.2, 866, 2400, 0),
    ("Infinix Hot 60i 256GB", "Infinix", "phones-tablets", 24999, 22499, 9, 4.3, 402, 1180, 0),
    ("Redmi A5 64GB", "Xiaomi", "phones-tablets", 10999, 9499, 31, 4.1, 2310, 5200, 0),
    ("Apple iPhone 16 128GB", "Apple", "phones-tablets", 129999, 119999, 5, 4.8, 322, 640, 1),
    ("Oraimo 20000mAh Power Bank", "Oraimo", "phones-tablets", 3499, 2799, 48, 4.5, 1890, 4100, 0),

    ("Vision Plus 43\" QLED Smart TV", "Vision Plus", "electronics-audio", 29999, 24999, 7, 4.3, 611, 980, 1),
    ("Hisense 2.1CH Soundbar 140W", "Hisense", "electronics-audio", 12800, 9999, 12, 4.2, 340, 720, 0),
    ("JBL Go 4 Bluetooth Speaker", "JBL", "electronics-audio", 6800, 5999, 19, 4.6, 512, 1300, 0),
    ("Amtec 32\" Android TV", "Amtec", "electronics-audio", 13999, 11999, 15, 4.0, 288, 640, 0),
    ("Sony WH-CH520 Headphones", "Sony", "electronics-audio", 8900, 7499, 10, 4.5, 431, 880, 0),

    ("HP 15 Core i5 8GB/512GB", "HP", "computing", 72999, 64999, 6, 4.4, 218, 410, 1),
    ("Lenovo IdeaPad Slim 3", "Lenovo", "computing", 58999, 52999, 8, 4.3, 176, 330, 0),
    ("Logitech M185 Wireless Mouse", "Logitech", "computing", 1899, 1499, 64, 4.6, 1420, 3600, 0),
    ("Sandisk 128GB Flash Drive", "Sandisk", "computing", 1599, 1199, 90, 4.5, 2100, 5400, 0),
    ("Dell 24\" IPS Monitor", "Dell", "computing", 18999, 16999, 11, 4.4, 302, 610, 0),

    ("3-Tier Shoe Rack Organiser", "CYFAZA", "home-office", 2499, 1899, 26, 4.1, 388, 940, 0),
    ("Stainless Steel Dish Rack", "RahaLife", "home-office", 3299, 2599, 18, 4.2, 210, 520, 0),
    ("2L Vacuum Flask", "Sundabest", "home-office", 1799, 1399, 44, 4.3, 701, 1700, 0),
    ("Non-Stick Cookware Set 5pc", "Ramtons", "home-office", 8900, 7499, 9, 4.0, 143, 280, 0),

    ("Von 136L Double Door Fridge", "Von", "appliances", 43999, 36999, 5, 4.3, 1470, 2100, 1),
    ("Hisense 7.5kg Twin Tub Washer", "Hisense", "appliances", 31999, 27999, 4, 4.4, 1735, 1900, 0),
    ("Ramtons Digital Microwave 20L", "Ramtons", "appliances", 14999, 12499, 10, 4.3, 1898, 2400, 0),
    ("Sonar 2L Electric Kettle", "Sonar", "appliances", 2199, 1799, 52, 4.2, 4408, 6200, 0),

    ("Nivea UV Face Sunscreen SPF50", "Nivea", "health-beauty", 1499, 1199, 37, 4.4, 9771, 12000, 1),
    ("Garnier Vitamin C Serum 30ml", "Garnier", "health-beauty", 1750, 1399, 28, 4.3, 6993, 8100, 0),
    ("Maybelline Matte Lipstick", "Maybelline", "health-beauty", 1199, 899, 45, 4.2, 1203, 2600, 0),

    ("Cotton Checked Boxers 6pc", "Fashion", "fashion", 1299, 999, 33, 3.9, 8773, 9400, 0),
    ("Men's Slim Fit Chinos", "Fashion", "fashion", 2499, 1899, 21, 4.0, 640, 1500, 0),
    ("Women's Canvas Tote Bag", "Fashion", "fashion", 1999, 1499, 17, 4.2, 388, 820, 0),

    ("PS5 DualSense Controller", "Sony", "gaming", 12999, 11499, 6, 4.7, 512, 780, 1),
    ("Gaming Headset RGB 7.1", "Generic", "gaming", 4599, 3499, 14, 4.1, 298, 640, 0),

    ("Rice 5kg Premium Pishori", "Pangani Pantry", "supermarket", 899, 749, 80, 4.4, 1120, 3400, 0),
    ("Cooking Oil 3L Sunflower", "Fresh Fri", "supermarket", 1099, 899, 60, 4.3, 860, 2100, 0),

    ("Pampers Pants Junior 66pc", "Pampers", "baby-products", 1899, 1599, 25, 4.5, 899, 1800, 0),
    ("Baby Stroller Foldable", "Generic", "baby-products", 8999, 7499, 7, 4.1, 210, 380, 0),

    ("Adjustable Dumbbell Set 20kg", "Generic", "sports-outdoors", 7499, 5999, 9, 4.3, 340, 520, 0),
    ("Yoga Mat 6mm Non-Slip", "Generic", "sports-outdoors", 1599, 1199, 40, 4.2, 610, 1400, 0),

    # ---- local photography line-up -------------------------------------
    ("Elf Bar BC5000 5000 Puffs", "Elf Bar", "disposable-vapes", 3200, 2800, 36, 4.7, 642, 2100, 1),
    ("Vuse Go 5000 Disposable", "Vuse", "disposable-vapes", 2600, 2300, 42, 4.5, 388, 1500, 0),
    ("RELX Essential Pod Kit", "RELX", "pod-systems", 4200, 3500, 18, 4.6, 254, 720, 1),
    ("Lost Mary BM5000 Disposable", "Lost Mary", "disposable-vapes", 2900, 2600, 30, 4.6, 411, 1300, 0),
    ("Nasty Juice 60ml", "Nasty Juice", "e-liquids", 2400, 2200, 48, 4.5, 336, 1100, 0),
    ("Tecno Spark 20 256GB", "Tecno", "phones-tablets", 19999, 18999, 16, 4.3, 742, 1900, 1),
    ("Redmi Note 13 128GB", "Xiaomi", "phones-tablets", 26999, 24999, 12, 4.5, 1108, 2600, 1),
    ("JBL Go 3 Portable Speaker", "JBL", "electronics-audio", 6500, 5999, 22, 4.6, 588, 1450, 0),
    ("Wireless Earbuds Pro", "Generic", "electronics-audio", 3499, 2999, 54, 4.2, 921, 3100, 0),
    ("Men's Casual Sneakers", "Fashion", "fashion", 3999, 3499, 27, 4.1, 268, 640, 0),
    ("Women's Leather Handbag", "Fashion", "fashion", 5500, 4999, 15, 4.4, 190, 420, 1),
    ("Ramtons Blender 1.5L", "Ramtons", "appliances", 4999, 4299, 20, 4.3, 512, 980, 0),
    ("Bruhm 32-inch Smart TV", "Bruhm", "electronics-audio", 21999, 18999, 8, 4.2, 344, 610, 1),
    ("65W Multi-Port Fast Charger", "Generic", "electronics-audio", 1899, 1499, 64, 4.4, 1032, 2800, 0),
    ("Smart Watch Fit 2", "Generic", "electronics-audio", 4999, 4499, 33, 4.1, 476, 1100, 0),
    ("Signature Perfume 100ml", "Signature", "health-beauty", 7500, 6500, 21, 4.5, 302, 560, 0),
    # ---- vape brands + flavours ----------------------------------------
    ("Elf Bar BC5000 Blue Razz Ice", "Elf Bar", "disposable-vapes", 2800, 2500, 40, 4.7, 512, 1800, 1),
    ("Elf Bar BC5000 Watermelon Ice", "Elf Bar", "disposable-vapes", 2800, 2500, 38, 4.6, 470, 1600, 0),
    ("Elf Bar BC5000 Strawberry Kiwi", "Elf Bar", "disposable-vapes", 2800, 2500, 34, 4.5, 402, 1400, 0),
    ("Vuse Go 5000 Mint Ice", "Vuse", "disposable-vapes", 2300, 2100, 45, 4.4, 288, 900, 0),
    ("Vuse Go 5000 Blueberry", "Vuse", "disposable-vapes", 2300, 2100, 41, 4.4, 264, 850, 0),
    ("Lost Mary BM5000 Cherry Cola", "Lost Mary", "disposable-vapes", 2600, 2400, 33, 4.5, 311, 1000, 0),
    ("Lost Mary BM5000 Peach Mango", "Lost Mary", "disposable-vapes", 2600, 2400, 36, 4.6, 342, 1150, 0),
    ("Crystal Bar 600 Blue Fusion", "Crystal Bar", "disposable-vapes", 1500, 1300, 60, 4.3, 588, 2400, 0),
    ("SKE Crystal 6000 Watermelon", "SKE", "disposable-vapes", 2700, 2500, 28, 4.5, 219, 700, 0),
    ("Hayati Pro Max 4000 Pink Lemonade", "Hayati", "disposable-vapes", 2400, 2200, 31, 4.4, 186, 620, 0),
    ("Geek Bar Pulse 15000 Sour Apple", "Geek Bar", "disposable-vapes", 3200, 2999, 22, 4.6, 401, 980, 1),
    ("Oxbar G8000 Grape Ice", "Oxbar", "disposable-vapes", 2900, 2700, 26, 4.3, 174, 540, 0),
    ("RELX Pods Mango (2pc)", "RELX", "pod-systems", 1200, 1100, 70, 4.4, 265, 1300, 0),
    ("Juul Device Kit", "JUUL", "pod-systems", 4500, 3999, 14, 4.2, 198, 480, 0),
    ("Uwell Caliburn A3 Pod Kit", "Uwell", "pod-systems", 3800, 3500, 17, 4.6, 142, 390, 0),
    ("Nasty Juice Cushman Mango 60ml", "Nasty Juice", "e-liquids", 2300, 2100, 44, 4.6, 322, 1200, 0),
    ("Dinner Lady Lemon Tart 60ml", "Dinner Lady", "e-liquids", 2400, 2200, 37, 4.5, 287, 940, 0),
    ("IVG Blue Raspberry 60ml", "IVG", "e-liquids", 2200, 2000, 52, 4.4, 351, 1500, 0),
    ("Vampire Vape Heisenberg 60ml", "Vampire Vape", "e-liquids", 2300, 2100, 48, 4.5, 298, 1100, 0),
    ("Pod Salt Mango Ice 20mg", "Pod Salt", "e-liquids", 1800, 1600, 58, 4.4, 412, 1900, 0),
    ("Replacement Pod Cartridge (4pk)", "RELX", "coils-accessories", 1500, 1300, 64, 4.3, 208, 860, 0),
]


# Every seeded product points at a real photo in static/images/.
SEED_IMAGES = {
    'Aurora Pod Kit 900mAh': "images/aurora_pod.jpg",
    'Midnight Tobacco 30ml': "images/midnight_tobacco.jpg",
    'Gold Series Mesh Coils (5pk)': "images/mesh_coils.jpg",
    'Onyx Disposable 6000 Puffs': "images/onyx.jpg",
    'Vapour Craft RTA 24mm': "images/rta.jpg",
    'Mango Ice 30ml': "images/mango_ice.jpg",
    'Samsung Galaxy A17 128GB': "images/samsung_a17.jpg",
    'Tecno Spark 30C 128GB': "images/tecno_spark30.jpg",
    'Infinix Hot 60i 256GB': "images/infinix.jpg",
    'Redmi A5 64GB': "images/redmi_a5.jpg",
    'Apple iPhone 16 128GB': "images/iphone16.jpg",
    'Oraimo 20000mAh Power Bank': "images/oraimo.jpg",
    'Vision Plus 43" QLED Smart TV': "images/vision_tv.jpg",
    'Hisense 2.1CH Soundbar 140W': "images/soundbar.jpg",
    'JBL Go 4 Bluetooth Speaker': "images/jbl_go.jpg",
    'Amtec 32" Android TV': "images/amtec_tv.jpg",
    'Sony WH-CH520 Headphones': "images/sony_headphones.jpg",
    'HP 15 Core i5 8GB/512GB': "images/hp_laptop.jpg",
    'Lenovo IdeaPad Slim 3': "images/lenovo.jpg",
    'Logitech M185 Wireless Mouse': "images/mouse.jpg",
    'Sandisk 128GB Flash Drive': "images/flashdrive.jpg",
    'Dell 24" IPS Monitor': "images/monitor.jpg",
    '3-Tier Shoe Rack Organiser': "images/shoe_rack.jpg",
    'Stainless Steel Dish Rack': "images/dish_rack.jpg",
    '2L Vacuum Flask': "images/flask.jpg",
    'Non-Stick Cookware Set 5pc': "images/cookware.jpg",
    'Von 136L Double Door Fridge': "images/fridge.jpg",
    'Hisense 7.5kg Twin Tub Washer': "images/washer.jpg",
    'Ramtons Digital Microwave 20L': "images/microwave.jpg",
    'Sonar 2L Electric Kettle': "images/kettle.jpg",
    'Nivea UV Face Sunscreen SPF50': "images/sunscreen.jpg",
    'Garnier Vitamin C Serum 30ml': "images/serum.jpg",
    'Maybelline Matte Lipstick': "images/lipstick.jpg",
    'Cotton Checked Boxers 6pc': "images/boxers.jpg",
    "Men's Slim Fit Chinos": "images/chinos.jpg",
    "Women's Canvas Tote Bag": "images/tote.jpg",
    'PS5 DualSense Controller': "images/dualsense.jpg",
    'Gaming Headset RGB 7.1': "images/headset.jpg",
    'Rice 5kg Premium Pishori': "images/rice.jpg",
    'Cooking Oil 3L Sunflower': "images/cooking_oil.jpg",
    'Pampers Pants Junior 66pc': "images/diapers.jpg",
    'Baby Stroller Foldable': "images/stroller.jpg",
    'Adjustable Dumbbell Set 20kg': "images/dumbbell.jpg",
    'Yoga Mat 6mm Non-Slip': "images/yoga_mat.jpg",
    'Elf Bar BC5000 5000 Puffs': "images/elfbar.jpg",
    'Vuse Go 5000 Disposable': "images/vuse.jpg",
    'RELX Essential Pod Kit': "images/relx.jpg",
    'Lost Mary BM5000 Disposable': "images/lostmary.jpg",
    'Nasty Juice 60ml': "images/nasty_juice.jpg",
    'Tecno Spark 20 256GB': "images/tecno.jpg",
    'Redmi Note 13 128GB': "images/redmi.jpg",
    'JBL Go 3 Portable Speaker': "images/jbl.jpg",
    'Wireless Earbuds Pro': "images/earbuds.jpg",
    "Men's Casual Sneakers": "images/sneakers.jpg",
    "Women's Leather Handbag": "images/handbag.jpg",
    'Ramtons Blender 1.5L': "images/blender.jpg",
    'Bruhm 32-inch Smart TV': "images/tv.jpg",
    '65W Multi-Port Fast Charger': "images/charger.jpg",
    'Smart Watch Fit 2': "images/watch.jpg",
    'Signature Perfume 100ml': "images/perfume.jpg",
    'Elf Bar BC5000 Blue Razz Ice': "images/elfbar.jpg",
    'Elf Bar BC5000 Watermelon Ice': "images/elfbar.jpg",
    'Elf Bar BC5000 Strawberry Kiwi': "images/elfbar.jpg",
    'Vuse Go 5000 Mint Ice': "images/vuse.jpg",
    'Vuse Go 5000 Blueberry': "images/vuse.jpg",
    'Lost Mary BM5000 Cherry Cola': "images/lostmary.jpg",
    'Lost Mary BM5000 Peach Mango': "images/lostmary.jpg",
    'Crystal Bar 600 Blue Fusion': "images/onyx.jpg",
    'SKE Crystal 6000 Watermelon': "images/onyx.jpg",
    'Hayati Pro Max 4000 Pink Lemonade': "images/onyx.jpg",
    'Geek Bar Pulse 15000 Sour Apple': "images/onyx.jpg",
    'Oxbar G8000 Grape Ice': "images/onyx.jpg",
    'RELX Pods Mango (2pc)': "images/relx.jpg",
    'Juul Device Kit': "images/aurora_pod.jpg",
    'Uwell Caliburn A3 Pod Kit': "images/rta.jpg",
    'Nasty Juice Cushman Mango 60ml': "images/nasty_juice.jpg",
    'Dinner Lady Lemon Tart 60ml': "images/midnight_tobacco.jpg",
    'IVG Blue Raspberry 60ml': "images/midnight_tobacco.jpg",
    'Vampire Vape Heisenberg 60ml': "images/mango_ice.jpg",
    'Pod Salt Mango Ice 20mg': "images/mango_ice.jpg",
    'Replacement Pod Cartridge (4pk)': "images/relx.jpg",
}


# ---- expanded Nairobi catalogue (vapes, hardware, consoles, tablets) ----
# (name, brand, category, price, sale, stock, rating, reviews, sold, featured, image, description)
NEW_PRODUCTS = [
    ('Elf Bar BC10000 Strawberry Ice', 'Elf Bar', 'disposable-vapes', 3200, 2899, 36, 4.7, 388, 1420, 1,
     'elfbar.jpg',
     'Ten thousand puffs of cold strawberry with a menthol finish. Type-C rechargeable, mesh coil, 18ml of 20mg salt nic. The one people buy twice.'),
    ('Elf Bar TE6000 Blue Razz', 'Elf Bar', 'disposable-vapes', 2600, 2399, 44, 4.6, 301, 1100, 0,
     'elfbar.jpg',
     'Blue raspberry sour candy, sharp on the inhale and sweet on the way out. 6000 puffs, draw-activated, no buttons to think about.'),
    ('Lost Mary MO20000 Pink Lemonade', 'Lost Mary', 'disposable-vapes', 3600, 3299, 26, 4.7, 244, 860, 1,
     'lostmary.jpg',
     'Twenty thousand puffs with a screen and adjustable airflow. Pink lemonade tastes like a cold glass at a Kilimani brunch, fizz and all.'),
    ('Lost Mary BM600 Triple Mango', 'Lost Mary', 'disposable-vapes', 1800, 1600, 58, 4.5, 412, 2100, 0,
     'lostmary.jpg',
     'Three mango varieties layered into one pull. Compact, pocketable, and the flavour holds right down to the last puff.'),
    ('Vuse Go 8000 Berry Ice', 'Vuse', 'disposable-vapes', 2900, 2699, 40, 4.4, 268, 980, 0,
     'vuse.jpg',
     'Mixed berries over crushed ice. 8000 puffs, USB-C, ceramic coil that keeps the taste clean instead of burnt.'),
    ('SKE Crystal Plus 6000 Blue Razz', 'SKE', 'disposable-vapes', 2800, 2599, 34, 4.5, 229, 760, 0,
     'onyx.jpg',
     'Crystal-clear shell, blue raspberry inside. 6000 puffs, dual mesh, and a hit that stays consistent to the end.'),
    ('SKE Crystal Bar 600 Menthol', 'SKE', 'disposable-vapes', 1500, 1350, 64, 4.3, 540, 2600, 0,
     'onyx.jpg',
     'Straight menthol, no fruit, no sweetness. The one for people who still miss a cold cigarette.'),
    ('Hayati Pro Ultra 15000 Watermelon', 'Hayati', 'disposable-vapes', 3400, 3099, 30, 4.6, 198, 640, 0,
     'onyx.jpg',
     'Fifteen thousand puffs, dual mesh coil, watermelon that tastes like the real fruit cut open. Screen shows battery and juice.'),
    ('Geek Bar Pulse X 25000 Blue Razz Ice', 'Geek Bar', 'disposable-vapes', 3900, 3599, 22, 4.7, 356, 1020, 1,
     'onyx.jpg',
     'Twenty-five thousand puffs with a full colour screen and two power modes. Blue razz ice, louder in pulse mode.'),
    ('Oxbar Magic Maze 12000 Cherry', 'Oxbar', 'disposable-vapes', 3300, 2999, 28, 4.4, 167, 520, 0,
     'onyx.jpg',
     'Glossy cherry with a sour edge. 12000 puffs, adjustable airflow, and a display that actually tells you something useful.'),
    ('RandM Tornado 9000 Cool Mint', 'RandM', 'disposable-vapes', 2700, 2450, 38, 4.3, 212, 780, 0,
     'vape_disposable.jpg',
     'Cool mint with a hard throat hit. 9000 puffs, RGB light strip, Type-C. Built for people who like their vape cold.'),
    ('RandM Tornado 12000 Grape', 'RandM', 'disposable-vapes', 3100, 2850, 32, 4.4, 188, 610, 0,
     'vape_disposable.jpg',
     'Dark grape soda, sweet and heavy. 12000 puffs and a battery indicator so it never dies mid-outing.'),
    ('Elux Legend 3500 Strawberry Watermelon', 'Elux', 'disposable-vapes', 2200, 1999, 48, 4.5, 326, 1450, 0,
     'vape_disposable.jpg',
     'The classic combination done right — ripe strawberry, cold watermelon. 3500 puffs in a slim body.'),
    ('Crystal Prime 7000 Blueberry Cherry', 'Crystal', 'disposable-vapes', 2900, 2650, 34, 4.4, 241, 830, 0,
     'onyx.jpg',
     'Blueberry first, cherry underneath. 7000 puffs, rechargeable, with a shell you can see through.'),
    ('IVG 2400 Blue Raspberry', 'IVG', 'disposable-vapes', 2500, 2299, 42, 4.4, 279, 990, 0,
     'vape_disposable.jpg',
     'Four pods in one body — rotate the mouthpiece for a fresh 600 puffs. Blue raspberry, UK-made liquid.'),
    ('IVG 2400 Lemon Lime', 'IVG', 'disposable-vapes', 2500, 2299, 40, 4.4, 264, 940, 0,
     'vape_disposable.jpg',
     'Lemon and lime, sharp and clean. The four-pod rotation means you are never carrying a dead device.'),
    ('Elf Bar 600 Apple Peach', 'Elf Bar', 'disposable-vapes', 1300, 1150, 70, 4.3, 498, 2800, 0,
     'elfbar.jpg',
     'Orchard apple with a peach softness behind it. 600 puffs, the size that disappears into a pocket.'),
    ('Lost Mary QM600 Cola', 'Lost Mary', 'disposable-vapes', 1400, 1250, 66, 4.2, 432, 2200, 0,
     'lostmary.jpg',
     'Cola with ice, exactly like the bottle. 600 puffs, draw-activated, no setup.'),
    ('Vozol Gear 10000 Mango', 'Vozol', 'disposable-vapes', 3000, 2750, 30, 4.5, 201, 700, 0,
     'vape_disposable.jpg',
     'Ripe mango, no candy sweetness. 10000 puffs, mesh coil, and a body that does not leak in a bag.'),
    ('Al Fakher Crown Bar 8000 Mint', 'Al Fakher', 'disposable-vapes', 2800, 2550, 32, 4.4, 176, 580, 0,
     'vape_disposable.jpg',
     'From the shisha house to a pocket device. Clean mint, 8000 puffs, and the draw is smooth rather than sharp.'),
    ('Nasty Bar 8500 Slow Blow', 'Nasty Bar', 'disposable-vapes', 2900, 2699, 28, 4.6, 214, 690, 0,
     'nasty_juice.jpg',
     'The Slow Blow flavour in disposable form — pineapple, lime, a little something sour. 8500 puffs.'),
    ('Wotofo Nexbar 10000 Kiwi Passion', 'Wotofo', 'disposable-vapes', 2950, 2699, 26, 4.4, 158, 510, 0,
     'vape_disposable.jpg',
     'Kiwi and passion fruit, tart and tropical. 10000 puffs with adjustable airflow at the base.'),
    ('Uwell Caliburn Bar 6000 Peach Ice', 'Uwell', 'disposable-vapes', 2800, 2550, 34, 4.5, 192, 620, 0,
     'vape_pod.jpg',
     'Peach with an ice finish, from the people who make the Caliburn pods. 6000 puffs, smooth draw.'),
    ('Smok Novo Bar 6000 Blueberry', 'Smok', 'disposable-vapes', 2700, 2499, 36, 4.3, 183, 600, 0,
     'vape_disposable.jpg',
     'Blueberry with a soft exhale. 6000 puffs, mesh coil, and a battery you can actually recharge.'),
    ('Vaporesso Xros 3 Kit', 'Vaporesso', 'pod-systems', 4200, 3799, 18, 4.6, 231, 540, 1,
     'vape_pod.jpg',
     '1000mAh, adjustable airflow, and the pods do not leak. The starter kit we hand to people who want to stop buying disposables.'),
    ('Voopoo Argus P1 Kit', 'Voopoo', 'pod-systems', 4500, 3999, 15, 4.5, 187, 430, 0,
     'vape_mod.jpg',
     'Zinc alloy body, 800mAh, fast charge. Variable wattage in a device smaller than a lighter.'),
    ('Smok Nord 5 Kit', 'Smok', 'pod-systems', 4300, 3899, 16, 4.4, 203, 470, 0,
     'vape_mod.jpg',
     '2000mAh, 80W, takes the RPM 3 coils. Big vapour from a pod device, with a screen to match.'),
    ('Uwell Caliburn G3 Kit', 'Uwell', 'pod-systems', 4100, 3699, 20, 4.7, 268, 610, 1,
     'vape_pod.jpg',
     "The Caliburn line's best draw yet. 900mAh, 25W, and pods that taste the same on day ten as day one."),
    ('Aspire Vilter Pro Kit', 'Aspire', 'pod-systems', 3900, 3499, 17, 4.3, 142, 380, 0,
     'vape_pod.jpg',
     'Made to feel like a cigarette in the hand. Tight draw, 500mAh, and a filter-style mouthpiece.'),
    ('Innokin Klypse Kit', 'Innokin', 'pod-systems', 3600, 3299, 22, 4.3, 136, 340, 0,
     'vape_pod.jpg',
     'Magnetic pod, 700mAh, and a cap that keeps pocket lint out. Simple, reliable, no screen.'),
    ('Geekvape Wenax Q Kit', 'Geekvape', 'pod-systems', 4000, 3599, 18, 4.5, 164, 410, 0,
     'vape_mod.jpg',
     '1000mAh with a crisp OLED display. Adjustable wattage from 5 to 25W and a genuinely leak-resistant pod.'),
    ('RELX Infinity 2 Device', 'RELX', 'pod-systems', 3800, 3499, 24, 4.4, 221, 660, 0,
     'relx.jpg',
     'The Infinity 2 body with dual charging and a smoother draw. Pairs with the whole RELX pod range.'),
    ('Juul 2 Device Kit', 'JUUL', 'pod-systems', 4200, 3899, 12, 4.2, 178, 520, 0,
     'aurora_pod.jpg',
     'The device that started the pod era. Slim, buttonless, and the pods click in with a magnet.'),
    ('Lost Vape Ursa Nano Pro', 'Lost Vape', 'pod-systems', 4400, 3999, 14, 4.5, 152, 360, 0,
     'vape_pod.jpg',
     '900mAh, 25W, and a body that feels more expensive than it is. Adjustable airflow on the pod itself.'),
    ('Nasty Juice Bad Blood 60ml', 'Nasty Juice', 'e-liquids', 2300, 2100, 46, 4.6, 312, 1180, 0,
     'nasty_juice.jpg',
     'Blackcurrant and a hint of menthol, the way Nasty does fruit. 60ml shortfill, 70VG, add a nic shot if you want 3mg.'),
    ('Nasty Juice Wicked Haze 60ml', 'Nasty Juice', 'e-liquids', 2300, 2100, 42, 4.5, 289, 1020, 0,
     'nasty_juice.jpg',
     'Blackcurrant, lemonade and a low mint. Sharp, cold, and one of the most requested bottles we stock.'),
    ('Dinner Lady Strawberry Macaroon 60ml', 'Dinner Lady', 'e-liquids', 2400, 2199, 38, 4.5, 254, 860, 0,
     'midnight_tobacco.jpg',
     'Strawberry jam and almond macaroon. Dessert liquid done with restraint — sweet without coating your mouth.'),
    ('Dinner Lady Cola Shades 60ml', 'Dinner Lady', 'e-liquids', 2400, 2199, 36, 4.4, 231, 780, 0,
     'midnight_tobacco.jpg',
     'Cola bottles and ice. Tastes like the sweets from a Nairobi duka, in the best way.'),
    ('IVG Strawberry Sensation 60ml', 'IVG', 'e-liquids', 2200, 1999, 50, 4.4, 298, 1240, 0,
     'mango_ice.jpg',
     'Strawberry with a cool exhale. 70VG, smooth enough for sub-ohm tanks and pods alike.'),
    ('IVG Fresh Mint 60ml', 'IVG', 'e-liquids', 2200, 1999, 48, 4.3, 266, 1080, 0,
     'mango_ice.jpg',
     'Straight mint, no fruit. The bottle people buy when nothing else tastes right.'),
    ('Vampire Vape Pinkman 60ml', 'Vampire Vape', 'e-liquids', 2300, 2099, 44, 4.6, 307, 1120, 0,
     'midnight_tobacco.jpg',
     'Mixed berries with a citrus bite. The best-selling liquid in the Vampire range for a reason.'),
    ('Vampire Vape Black Jack 60ml', 'Vampire Vape', 'e-liquids', 2300, 2099, 40, 4.3, 198, 720, 0,
     'midnight_tobacco.jpg',
     'Aniseed and menthol, sharp and old-school. Not for everyone — perfect for the people it is for.'),
    ('Pod Salt Blue Raspberry 20mg', 'Pod Salt', 'e-liquids', 1800, 1650, 56, 4.5, 341, 1420, 0,
     'mango_ice.jpg',
     '20mg salt nicotine in a 10ml bottle. Blue raspberry, smooth on the throat, made for pod devices.'),
    ('Pod Salt Watermelon 20mg', 'Pod Salt', 'e-liquids', 1800, 1650, 54, 4.4, 318, 1340, 0,
     'mango_ice.jpg',
     'Watermelon salt nic at 20mg. Clean, cold, and the bottle that converts cigarette smokers fastest.'),
    ('Riot Squad Cherry Cola 60ml', 'Riot Squad', 'e-liquids', 2400, 2199, 34, 4.4, 187, 640, 0,
     'nasty_juice.jpg',
     'Cherry cola with a fizz that somehow survives vaping. 60ml shortfill, 70VG.'),
    ('Bar Juice 5000 Blue Razz 10ml', 'Bar Juice', 'e-liquids', 1200, 1050, 60, 4.4, 402, 2100, 0,
     'mango_ice.jpg',
     'The flavour of a blue razz disposable, in a 10ml salt bottle. Cheaper per puff and no plastic waste.'),
    ('Elfliq Blueberry 10ml', 'Elfliq', 'e-liquids', 1100, 999, 62, 4.5, 376, 1980, 0,
     'midnight_tobacco.jpg',
     "Elf Bar's own liquid line. Blueberry at 20mg salt, for refilling pods instead of buying disposables."),
    ('Maryliq Cherry Ice 10ml', 'Maryliq', 'e-liquids', 1100, 999, 58, 4.4, 298, 1540, 0,
     'mango_ice.jpg',
     "Lost Mary's liquid, cherry and ice. 10ml, 20mg salt, works in any pod."),
    ('Uwell Caliburn G3 Pods (4pk)', 'Uwell', 'coils-accessories', 1600, 1450, 52, 4.6, 241, 980, 0,
     'vape_pod.jpg',
     'Four replacement pods for the Caliburn G3 and G3 Pro. 0.6 and 0.9 ohm options, top fill.'),
    ('Vaporesso Xros Pods (4pk)', 'Vaporesso', 'coils-accessories', 1600, 1450, 48, 4.5, 214, 860, 0,
     'vape_pod.jpg',
     'Replacement pods for the whole Xros family. Mesh coil, leak-resistant, four in the box.'),
    ('Smok Nord 5 Coils (5pk)', 'Smok', 'coils-accessories', 1800, 1600, 44, 4.4, 178, 720, 0,
     'mesh_coils.jpg',
     'RPM 3 coils for the Nord 5 and RPM 5. Five pack, 0.15 and 0.23 ohm.'),
    ('Geekvape B Series Coils (5pk)', 'Geekvape', 'coils-accessories', 1700, 1550, 46, 4.4, 162, 660, 0,
     'mesh_coils.jpg',
     'B series mesh coils for Aegis and Wenax devices. Five pack, 0.3 and 0.6 ohm.'),
    ('18650 Battery 3000mAh (Pair)', 'Molicel', 'coils-accessories', 2200, 1950, 38, 4.6, 203, 590, 0,
     'battery_18650.jpg',
     'Two matched 18650 cells, 3000mAh, 20A continuous. Genuine cells only — we do not sell rewraps.'),
    ('21700 Battery 4000mAh', 'Molicel', 'coils-accessories', 1500, 1350, 42, 4.5, 176, 520, 0,
     'battery_18650.jpg',
     'Single 21700 cell for the bigger mods. 4000mAh, 30A, tested before it leaves the shop.'),
    ('Dual Bay Battery Charger', 'Nitecore', 'coils-accessories', 1900, 1700, 36, 4.5, 158, 470, 0,
     'charger_bay.jpg',
     'Two-bay charger with independent channels and overcharge protection. Charge at home, not through the device.'),
    ('Vape Carry Case', 'Pangani', 'coils-accessories', 1200, 1050, 50, 4.2, 134, 420, 0,
     'vape_box.jpg',
     'Hard shell case with elastic loops for a device, two bottles and spare pods. Fits a jacket pocket.'),
    ('Vape Lanyard', 'Pangani', 'coils-accessories', 500, 399, 72, 4.1, 188, 880, 0,
     'vape_box.jpg',
     'Silicone lanyard that holds a pod device at chest height. Stops the drop-and-scramble.'),
    ('Cotton Bacon Prime', 'Wick', 'coils-accessories', 900, 799, 58, 4.6, 212, 760, 0,
     'mesh_coils.jpg',
     'The wicking cotton builders ask for by name. Clean taste from the first pull, no break-in period.'),
    ('Prebuilt Alien Coils (10pk)', 'Pangani', 'coils-accessories', 1300, 1150, 46, 4.4, 146, 540, 0,
     'vape_atomizer2.jpg',
     'Ten hand-wrapped alien coils, 0.3 ohm. For rebuildables only — check your build before you fire.'),
    ('Coil Building Tool Kit', 'Pangani', 'coils-accessories', 2000, 1799, 32, 4.4, 128, 380, 0,
     'vape_tank.jpg',
     'Coiling rod, ceramic tweezers, ohm reader, wire cutters and screwdrivers in one pouch.'),
    ('PS5 Slim Disc Console', 'Sony', 'gaming', 78000, 72999, 6, 4.8, 412, 320, 1,
     'ps5.jpg',
     '1TB Slim with the disc drive. One DualSense in the box, 4K at 120Hz, and the exclusives people actually buy a console for.'),
    ('PS5 Digital Edition', 'Sony', 'gaming', 68000, 63999, 5, 4.7, 286, 240, 0,
     'ps5_digital.jpg',
     'Same console, no disc drive, cheaper entry. 1TB SSD, one DualSense, all-digital library.'),
    ('Nintendo Switch OLED', 'Nintendo', 'gaming', 52000, 48999, 8, 4.8, 318, 260, 1,
     'switch_oled.jpg',
     'Seven-inch OLED screen, wide adjustable stand, 64GB internal. Handheld, tabletop or docked to the TV.'),
    ('Nintendo Switch Lite', 'Nintendo', 'gaming', 34000, 31999, 10, 4.6, 254, 310, 0,
     'switch_oled.jpg',
     'Handheld only, lighter, cheaper. The one for the commute and the kids.'),
    ('DualSense Edge Controller', 'Sony', 'gaming', 24000, 21999, 7, 4.6, 168, 180, 0,
     'dualsense.jpg',
     'Pro controller with swappable stick modules, back paddles and per-game profiles. For people who care about the difference.'),
    ('Xbox Wireless Controller', 'Microsoft', 'gaming', 8500, 7699, 16, 4.6, 342, 640, 0,
     'xbox_controller.jpg',
     'Works with Xbox, PC and phones over Bluetooth. Textured grips, hybrid D-pad, USB-C.'),
    ('Xbox Elite Series 2 Controller', 'Microsoft', 'gaming', 22000, 19999, 6, 4.7, 146, 190, 0,
     'xbox_controller.jpg',
     'Adjustable tension sticks, four paddles, 40-hour battery, carried in its own case. The tournament pick.'),
    ('DualSense Charging Station', 'Sony', 'gaming', 4500, 3999, 18, 4.5, 182, 420, 0,
     'dualsense.jpg',
     'Docks two DualSense controllers at once. No cables across the floor, both charged when you sit down.'),
    ('Pulse Elite Headset', 'Sony', 'gaming', 18000, 16499, 9, 4.5, 134, 210, 0,
     'headset.jpg',
     "PlayStation's planar magnetic headset. 3D audio, retractable boom mic, 30-hour battery."),
    ('Switch Pro Controller', 'Nintendo', 'gaming', 9500, 8799, 12, 4.7, 226, 380, 0,
     'switch_pro.jpg',
     'The proper controller for the Switch. Motion controls, HD rumble, 40-hour battery, USB-C.'),
    ('PS5 Media Remote', 'Sony', 'gaming', 3500, 2999, 14, 4.3, 118, 260, 0,
     'ps5.jpg',
     'Backlit buttons, Bluetooth, and a dedicated app row. For the PS5 that doubles as the living-room media box.'),
    ('iPad 10th Gen 64GB', 'Apple', 'phones-tablets', 52000, 47999, 9, 4.7, 264, 340, 1,
     'ipad.jpg',
     '10.9-inch Liquid Retina, A14 Bionic, USB-C and a landscape front camera. The everyday iPad that does everything.'),
    ('iPad Air 11-inch M2 128GB', 'Apple', 'phones-tablets', 98000, 92999, 6, 4.8, 198, 180, 1,
     'ipad_air.jpg',
     'M2 chip, 11-inch Liquid Retina, Apple Pencil Pro support. Laptop power in a slab you can hold in one hand.'),
    ('iPad Pro 11-inch M4 256GB', 'Apple', 'phones-tablets', 145000, 137999, 4, 4.8, 142, 120, 0,
     'ipad_pro.jpg',
     'Ultra Retina XDR, M4, ProMotion and the thinnest body Apple has made. The one for editing and drawing.'),
    ('iPad mini 6 64GB', 'Apple', 'phones-tablets', 62000, 57999, 7, 4.6, 176, 260, 0,
     'ipad_mini.jpg',
     '8.3-inch, A15, fits in a jacket pocket. The iPad people carry when they already own a laptop.'),
    ('iPad 9th Gen 64GB', 'Apple', 'phones-tablets', 42000, 38999, 11, 4.5, 298, 410, 0,
     'ipad.jpg',
     'The value iPad. 10.2-inch Retina, A13, headphone jack, all the apps that matter.'),
    ('Apple Pencil (USB-C)', 'Apple', 'phones-tablets', 14500, 13499, 20, 4.6, 186, 380, 0,
     'apple_pencil.jpg',
     'Magnetic attach, USB-C charging, pixel-perfect precision and tilt. Pairs with the current iPad range.'),
    ('Apple Pencil Pro', 'Apple', 'phones-tablets', 19500, 17999, 12, 4.7, 132, 210, 0,
     'apple_pencil.jpg',
     'Squeeze, barrel roll and haptic feedback. Built for the M2 Air and M4 Pro.'),
    ('Magic Keyboard for iPad Air', 'Apple', 'phones-tablets', 32000, 29999, 8, 4.5, 124, 160, 0,
     'magic_keyboard.jpg',
     'Floating cantilever, backlit keys, trackpad. Turns the Air into something you can write a report on.'),
    ('Samsung Galaxy Tab A9+ 128GB', 'Samsung', 'phones-tablets', 34000, 30999, 10, 4.4, 214, 320, 0,
     'galaxy_tab.jpg',
     '11-inch 90Hz screen, quad speakers, 7040mAh. The Android tablet for streaming and light work.'),
    ('Lenovo Tab M11 128GB', 'Lenovo', 'phones-tablets', 26000, 23999, 13, 4.3, 168, 290, 0,
     'lenovo_tab.jpg',
     '11-inch display, Helio G88, pen support in the box. The value pick for students.'),
]

SEED_DESCRIPTIONS = {}
for _n, _b, _c, _p, _s, _st, _r, _rc, _sd, _f, _img, _d in NEW_PRODUCTS:
    SEED_PRODUCTS.append((_n, _b, _c, _p, _s, _st, _r, _rc, _sd, _f))
    SEED_IMAGES[_n] = "images/" + _img
    SEED_DESCRIPTIONS[_n] = _d


# ---- Nairobi market wave 2: high-capacity disposables, pouches, kits ----
NEW_PRODUCTS_2 = [
    ('Elf Bar Ice King 30000 Grape Ice', 'Elf Bar', 'disposable-vapes', 3000, 2750, 40, 4.7, 342, 1240, 1,
     'elfbar.jpg',
     'Thirty thousand puffs with a smart screen and five cooling levels. Grape ice is the one that leaves the shelf first in Nairobi.'),
    ('Elf Bar Ice King 30000 Strawberry Kiwi Ice', 'Elf Bar', 'disposable-vapes', 3000, 2750, 36, 4.6, 298, 1080, 0,
     'elfbar.jpg',
     'Strawberry and kiwi over ice, the flavour everyone asks for by name. 30000 puffs, dual mesh, adjustable cooling.'),
    ('Elf Bar Ice King 30000 Miami Mint', 'Elf Bar', 'disposable-vapes', 3000, 2750, 38, 4.6, 276, 940, 0,
     'elfbar.jpg',
     'Miami Mint — cool, clean, a little sweet. The menthol pick in the Ice King range.'),
    ('Elf Bar Ice King 30000 Cherry Pomegranate Cranberry', 'Elf Bar', 'disposable-vapes', 3000, 2750, 30, 4.5, 214, 720, 0,
     'elfbar.jpg',
     'Three dark fruits in one pull. Tart cherry, pomegranate depth, cranberry on the finish. Not a sweet vape.'),
    ('Elf Bar Ice King Pro 40000 Double Mango', 'Elf Bar', 'disposable-vapes', 3500, 3199, 28, 4.7, 312, 980, 1,
     'elfbar.jpg',
     'Forty thousand puffs, dual mesh, 5-level cooling control and a smart screen. Double mango tastes like two varieties layered.'),
    ('Elf Bar Ice King Pro 40000 Grape Ice', 'Elf Bar', 'disposable-vapes', 3500, 3199, 26, 4.6, 268, 820, 0,
     'elfbar.jpg',
     'The 40K flagship in grape ice. Weeks of use in one device, with juice and battery readout so it never surprises you.'),
    ('Elf Bar Trio Sour 40000 Blue Razz Ice', 'Elf Bar', 'disposable-vapes', 3500, 3199, 24, 4.6, 232, 640, 0,
     'elfbar.jpg',
     'Three pods rotating in one body, 40000 puffs total. Blue razz ice with the sour edge turned up.'),
    ('Elf Bar Trio Sweet 40000 Watermelon Bubblegum', 'Elf Bar', 'disposable-vapes', 3500, 3199, 24, 4.5, 206, 580, 0,
     'elfbar.jpg',
     'Watermelon bubblegum, the sweet side of the Trio range. Rotate the mouthpiece for a fresh pod.'),
    ('Elf Bar Raya D3 25000 Strawberry Grape', 'Elf Bar', 'disposable-vapes', 3000, 2750, 34, 4.6, 254, 860, 0,
     'elfbar.jpg',
     '25000 puffs with an LED display and a proper mouthpiece. Strawberry and grape, cold on the exhale.'),
    ('Elf Bar Raya D3 Pro 30000 Coffee', 'Elf Bar', 'disposable-vapes', 2500, 2299, 30, 4.4, 188, 620, 0,
     'elfbar.jpg',
     'Coffee done properly — roasted, not sugary. For people who want something other than fruit.'),
    ('Elf Bar Raya D3 Pro 30000 Lychee Juicy Peach', 'Elf Bar', 'disposable-vapes', 2500, 2299, 32, 4.5, 196, 680, 0,
     'elfbar.jpg',
     'Lychee and peach, floral and sweet. One of the most requested flavours in the D3 Pro line.'),
    ('Elf Bar E-Shisha 16000 Paan Rose', 'Elf Bar', 'disposable-vapes', 1900, 1699, 44, 4.5, 286, 1180, 0,
     'elfbar.jpg',
     'Paan and rose, the shisha flavour that sells out. 16000 puffs and a genuinely different taste to everything else.'),
    ('Elfbar EW9000 Starter Kit', 'Elf Bar', 'pod-systems', 2800, 2599, 22, 4.5, 174, 540, 0,
     'vape_pod.jpg',
     'Refillable pod kit with a screen and adjustable wattage. Cheaper per puff than disposables once you are past the first week.'),
    ('Elfbar EW9000 Replacement Pod', 'Elf Bar', 'coils-accessories', 1950, 1799, 40, 4.4, 148, 620, 0,
     'vape_pod.jpg',
     'Replacement pod for the EW9000 kit. Mesh coil, top fill, clicks in without tools.'),
    ('Lost Mary MT15000 Berry Burst', 'Lost Mary', 'disposable-vapes', 2499, 2299, 42, 4.6, 298, 1120, 0,
     'lostmary.jpg',
     'Mixed berries, cold finish. 15000 puffs, rechargeable, with juice and battery on the screen.'),
    ('Lost Mary MT15000 Summer Grape', 'Lost Mary', 'disposable-vapes', 2499, 2299, 40, 4.5, 264, 960, 0,
     'lostmary.jpg',
     'Grape with a summer sweetness rather than the usual candy hit. 15000 puffs.'),
    ('Lost Mary MT15000 Citrus Sunrise', 'Lost Mary', 'disposable-vapes', 2499, 2299, 36, 4.4, 221, 780, 0,
     'lostmary.jpg',
     'Orange, lemon and a little grapefruit. Sharp morning vape, 15000 puffs.'),
    ('Lost Mary MT35000 Miami Mint', 'Lost Mary', 'disposable-vapes', 3000, 2750, 26, 4.7, 238, 720, 1,
     'lostmary.jpg',
     '35000 puffs with normal and turbo modes. Miami mint is the top seller in the whole Lost Mary range.'),
    ('Lost Mary MT35000 Watermelon Bubblegum', 'Lost Mary', 'disposable-vapes', 3000, 2750, 24, 4.6, 212, 640, 0,
     'lostmary.jpg',
     'Watermelon and bubblegum, sweet and cold. Turbo mode pushes the flavour harder.'),
    ('Lost Mary MT35000 Cola Ice', 'Lost Mary', 'disposable-vapes', 3000, 2750, 24, 4.5, 186, 560, 0,
     'lostmary.jpg',
     'Cola with ice, exactly like the bottle. 35000 puffs and a screen that tells you what is left.'),
    ('Lost Mary BM15000 Grape Ice', 'Lost Mary', 'disposable-vapes', 2500, 2299, 38, 4.5, 244, 880, 0,
     'lostmary.jpg',
     'The BM15000 body, grape ice inside. Slimmer than the MT and easier to pocket.'),
    ('Lost Mary BM15000 Lemon Tea', 'Lost Mary', 'disposable-vapes', 2500, 2299, 34, 4.4, 198, 700, 0,
     'lostmary.jpg',
     'Iced lemon tea, the Kenyan favourite in vape form. 15000 puffs.'),
    ('Lost Mary BM15000 Double Mango', 'Lost Mary', 'disposable-vapes', 2500, 2299, 36, 4.6, 232, 820, 0,
     'lostmary.jpg',
     'Two mango varieties layered. Sweet without the candy aftertaste.'),
    ('Tugboat Master 10000 2%', 'Tugboat', 'disposable-vapes', 2500, 2299, 40, 4.4, 208, 760, 0,
     'vape_disposable.jpg',
     '10000 puffs at 2% nicotine — the strength most Kenyan smokers actually want. Reliable, no screen, no fuss.'),
    ('Tugboat T12000', 'Tugboat', 'disposable-vapes', 2700, 2499, 34, 4.4, 186, 640, 0,
     'vape_disposable.jpg',
     '12000 puffs with a mesh coil and Type-C. Mid-range price, high-capacity performance.'),
    ('Tugboat Evo Pro 15000', 'Tugboat', 'disposable-vapes', 2900, 2650, 30, 4.5, 172, 580, 0,
     'vape_disposable.jpg',
     '15000 puffs, adjustable airflow, screen. The best puff-to-shilling ratio in the Tugboat line.'),
    ('Tugboat Pulse 20000', 'Tugboat', 'disposable-vapes', 3200, 2950, 26, 4.5, 158, 490, 0,
     'vape_disposable.jpg',
     '20000 puffs with dual mesh and a display. Built for people who are done buying a device every week.'),
    ('Happy Bar 3000 Puffs', 'Happy Bar', 'disposable-vapes', 1600, 1450, 60, 4.2, 412, 2200, 0,
     'vape_disposable.jpg',
     'The cheapest honest disposable we stock. 3000 puffs, 15 flavours, non-rechargeable and simple.'),
    ('Happy Bar Plus 5000 Puffs', 'Happy Bar', 'disposable-vapes', 1950, 1799, 52, 4.3, 336, 1540, 0,
     'vape_disposable.jpg',
     '5000 puffs with a rechargeable battery. The step up from the 3000 without doubling the price.'),
    ('Happy Bar 8000 Puffs Rechargeable', 'Happy Bar', 'disposable-vapes', 2700, 2499, 38, 4.4, 264, 980, 0,
     'vape_disposable.jpg',
     '8000 puffs, Type-C, mesh coil. The sweet spot in the Happy Bar range.'),
    ('Happy Bar Plus 12000 Puffs', 'Happy Bar', 'disposable-vapes', 2750, 2550, 34, 4.4, 228, 820, 0,
     'vape_disposable.jpg',
     '12000 puffs at a price most shops charge for 8000. Screen shows battery and juice.'),
    ('Solo Bar 50000 Puffs', 'Solo Bar', 'disposable-vapes', 3500, 3199, 18, 4.6, 192, 420, 1,
     'vape_disposable.jpg',
     'Fifty thousand puffs, dual mesh, screen. The biggest capacity on the shelf and still under 4000 bob.'),
    ('Yuoto XXL 2500 Puffs', 'Yuoto', 'disposable-vapes', 1600, 1450, 58, 4.1, 364, 1860, 0,
     'vape_disposable.jpg',
     'The classic budget disposable. 2500 puffs, small body, flavours that taste like the label.'),
    ('Yuoto Thanos 2 10000 Mint Ice', 'Yuoto', 'disposable-vapes', 2000, 1850, 42, 4.4, 286, 1080, 0,
     'vape_disposable.jpg',
     '10000 puffs with a screen, rechargeable, mint ice. One of the best-value high-capacity devices in Nairobi.'),
    ('Vapengin Jupiter 10000', 'Vapengin', 'disposable-vapes', 2750, 2500, 30, 4.3, 168, 560, 0,
     'vape_disposable.jpg',
     '10000 puffs, mesh coil, rechargeable. Also sold as Nimmbox in some shops — same device, same pods.'),
    ('Pynepod 20000 Puffs', 'Pynepod', 'disposable-vapes', 2900, 2650, 26, 4.4, 154, 480, 0,
     'vape_pod.jpg',
     '20000 puffs with adjustable airflow and a display. Quietly one of the best draws in its price band.'),
    ('AAOK 12000 Puffs', 'AAOK', 'disposable-vapes', 2800, 2599, 32, 4.3, 162, 540, 0,
     'vape_disposable.jpg',
     '12000 puffs, dual mesh, Type-C. A workhorse device that does not try to be clever.'),
    ('KK Energy 10000 Puffs', 'KK Energy', 'disposable-vapes', 2700, 2499, 34, 4.2, 148, 500, 0,
     'vape_disposable.jpg',
     '10000 puffs with an energy-drink edge in the flavour line. Popular with the night-shift crowd.'),
    ('Vapeman Solo X 1500 Puffs', 'Vapeman', 'disposable-vapes', 1600, 1450, 56, 4.0, 324, 1640, 0,
     'vape_disposable.jpg',
     '1500 puffs, pen-slim, no charging. The cheapest way to try a flavour before committing.'),
    ('Oxbar Tri-Fusion 45000 Puffs', 'Oxbar', 'disposable-vapes', 3750, 3450, 16, 4.6, 176, 380, 1,
     'onyx.jpg',
     '45000 puffs across three flavour chambers you switch between. The most device you can buy for under 4000.'),
    ('Oxbar G-Turbo 36000 Puffs', 'Oxbar', 'disposable-vapes', 3450, 3199, 18, 4.5, 164, 360, 0,
     'onyx.jpg',
     '36000 puffs with turbo mode and a full colour screen. For people who vape heavily and hate recharging.'),
    ('Solobar 40000 Puffs', 'Solobar', 'disposable-vapes', 3400, 3150, 20, 4.5, 158, 340, 0,
     'vape_disposable.jpg',
     '40000 puffs, dual mesh, smart screen. The Solo Bar flagship in a body that still fits a cupholder.'),
    ('Uwell Caliburn G4 Pro Pod Kit', 'Uwell', 'pod-systems', 5500, 4999, 14, 4.8, 186, 380, 1,
     'vape_pod.jpg',
     'The newest Caliburn. 1800mAh, 35W max, adjustable airflow and the draw that made the line famous.'),
    ('Voopoo Argus Pro 2 Kit', 'Voopoo', 'pod-systems', 6500, 5999, 10, 4.7, 162, 300, 1,
     'vape_mod.jpg',
     '80W, 2000mAh, IP68 rated. A pod device that behaves like a mod and survives a Nairobi downpour.'),
    ('Voopoo Argus P2 Kit', 'Voopoo', 'pod-systems', 4500, 4100, 16, 4.5, 148, 340, 0,
     'vape_mod.jpg',
     '1100mAh, 30W, zinc alloy. The smaller Argus for people who want pocketable without losing power.'),
    ('Geekvape Aegis Hero Q Kit', 'Geekvape', 'pod-systems', 4200, 3850, 18, 4.5, 138, 320, 0,
     'vape_mod.jpg',
     'Shockproof, waterproof, 1300mAh. The one that survives being dropped on a matatu floor.'),
    ('Vaporesso Luxe X Pro Kit', 'Vaporesso', 'pod-systems', 4800, 4399, 15, 4.5, 152, 290, 0,
     'vape_mod.jpg',
     '1500mAh, 40W, adjustable airflow and a bright screen. Pods are cross-compatible with the Luxe X range.'),
    ('Smok RPM 5 Pro Kit', 'Smok', 'pod-systems', 4600, 4199, 14, 4.4, 146, 280, 0,
     'vape_mod.jpg',
     '2000mAh, 80W, takes the whole RPM 5 coil range. Big clouds from a small body.'),
    ('Uwell Crown X Kit', 'Uwell', 'pod-systems', 5200, 4799, 12, 4.5, 132, 240, 0,
     'vape_tank.jpg',
     '1200mAh with a proper tank feel and 60W ceiling. For vapers moving up from pods.'),
    ('Aspire Cyber X Kit', 'Aspire', 'pod-systems', 3800, 3499, 20, 4.3, 124, 300, 0,
     'vape_pod.jpg',
     '1000mAh, 25W, magnetic pods. Compact, cheap to run, and the coils last.'),
    ('Doozy Vape Co 100ml Shortfill', 'Doozy Vape Co', 'e-liquids', 2800, 2499, 30, 4.5, 164, 520, 0,
     'nasty_juice.jpg',
     "100ml shortfill, room for two nic shots. Doozy's fruit range is the one UK import people keep asking for."),
    ('Ultimate Puff Salts 30ml', 'Ultimate Puff', 'e-liquids', 1800, 1650, 38, 4.4, 178, 640, 0,
     'mango_ice.jpg',
     '30ml salt nicotine in a squeeze bottle. Strong flavour, smooth throat, made for pods.'),
    ('Reymont E-Liquid 30ml 60mg', 'Reymont', 'e-liquids', 1500, 1350, 34, 4.3, 142, 480, 0,
     'midnight_tobacco.jpg',
     '60mg salt in 30ml — for heavy smokers switching over. Use a low-wattage pod, not a sub-ohm tank.'),
    ('Naked 100 Lava Flow 60ml', 'Naked 100', 'e-liquids', 2600, 2399, 28, 4.6, 186, 560, 0,
     'mango_ice.jpg',
     'Strawberry, pineapple and coconut. The liquid that made Naked 100 famous, in a 60ml shortfill.'),
    ('Twelve Monkeys Kanzi 60ml', 'Twelve Monkeys', 'e-liquids', 2700, 2450, 26, 4.6, 172, 480, 0,
     'nasty_juice.jpg',
     'Kiwi, strawberry and watermelon. A Canadian classic that still tastes better than most copies.'),
    ('Ohm Brew Salts 10ml', 'Ohm Brew', 'e-liquids', 1200, 1099, 44, 4.3, 158, 620, 0,
     'midnight_tobacco.jpg',
     '10ml salt bottle, UK-made. The cheap way to refill a pod without losing flavour.'),
    ('Just Juice Mango 60ml', 'Just Juice', 'e-liquids', 2400, 2199, 32, 4.4, 148, 520, 0,
     'mango_ice.jpg',
     'Straight mango, no ice, no candy. 70VG, good in tanks and pods alike.'),
    ('Zeus Juice The Black 60ml', 'Zeus Juice', 'e-liquids', 2500, 2299, 28, 4.4, 136, 440, 0,
     'nasty_juice.jpg',
     'Blackcurrant and aniseed, dark and sharp. One of the most divisive and most reordered bottles we carry.'),
    ('Velo Ice Cool 6 Dot', 'Velo', 'nicotine-pouches', 1200, 1099, 40, 4.5, 268, 980, 0,
     'pouch_velo.jpg',
     'Six-dot strength, cooling menthol. Tobacco-free pouches that sit under the lip — no smoke, no vape, no smell.'),
    ('Velo Freezing Peppermint', 'Velo', 'nicotine-pouches', 1400, 1299, 32, 4.5, 214, 720, 0,
     'pouch_velo.jpg',
     'Peppermint with a hard freeze. The strongest mint in the Velo line.'),
    ('Velo Jade Green 5 Dot', 'Velo', 'nicotine-pouches', 600, 549, 54, 4.3, 298, 1420, 0,
     'pouch_velo.jpg',
     'Five-dot strength, fresh mint profile. The everyday tin.'),
    ('Velo Emerald Yellow 3 Dot', 'Velo', 'nicotine-pouches', 450, 399, 62, 4.2, 342, 1860, 0,
     'pouch_velo.jpg',
     'Three-dot strength, citrus. The entry point for people stepping down from cigarettes.'),
    ('Velo Indigo Blue 3 Dot', 'Velo', 'nicotine-pouches', 450, 399, 60, 4.2, 316, 1720, 0,
     'pouch_velo.jpg',
     'Three-dot, berry and mint. Discreet enough for a desk drawer.'),
    ('Zyn Cool Mint 4 Dot', 'Zyn', 'nicotine-pouches', 500, 449, 48, 4.4, 286, 1240, 0,
     'pouch_zyn.jpg',
     'The international standard. Cool mint, four-dot strength, slim pouches that do not bulge.'),
    ('Zyn Vivid Green 4 Dot', 'Zyn', 'nicotine-pouches', 500, 449, 44, 4.3, 248, 1080, 0,
     'pouch_zyn.jpg',
     "Vivid Green — citrus and mint, four-dot. Zyn's most popular flavour worldwide."),
    ('Pablo Exclusive Frosted Mint', 'Pablo', 'nicotine-pouches', 1350, 1199, 28, 4.6, 192, 620, 0,
     'pouch_pablo.jpg',
     'Strong. Genuinely strong. Frosted mint at the top of the strength range — not a beginner tin.'),
    ('Pablo Exclusive Grape Ice', 'Pablo', 'nicotine-pouches', 1350, 1199, 26, 4.5, 178, 560, 0,
     'pouch_pablo.jpg',
     'Grape ice at high strength. Same kick, better taste than plain mint.'),
    ('Garant Extreme Freeze', 'Garant', 'nicotine-pouches', 1350, 1199, 30, 4.5, 186, 600, 0,
     'pouch_garant.jpg',
     'The icy one people talk about. Extreme strength, freezing finish, 20 pouches a tin.'),
    ('Garant Cherry Extreme', 'Garant', 'nicotine-pouches', 1400, 1250, 28, 4.4, 164, 520, 0,
     'pouch_garant.jpg',
     'Cherry with the Garant kick behind it. Sweet on the front, serious on the finish.'),
    ('Garant Mango Lime', 'Garant', 'nicotine-pouches', 1350, 1199, 26, 4.4, 158, 480, 0,
     'pouch_garant.jpg',
     'Mango and lime, tropical rather than minty. Extreme strength.'),
    ('Iceberg Mint', 'Iceberg', 'nicotine-pouches', 1000, 899, 36, 4.3, 172, 640, 0,
     'pouch_pablo.jpg',
     'Cold mint, mid-strength, priced for daily use. Popular with people who vape at home and pouch at work.'),
    ('Calm Cool Mint', 'Calm', 'nicotine-pouches', 1000, 899, 38, 4.2, 148, 580, 0,
     'pouch_velo.jpg',
     'Cool mint at a gentler strength. The tin for people who want the habit without the head rush.'),
    ('Caliburn G4 Pods (4pk)', 'Uwell', 'coils-accessories', 1700, 1550, 46, 4.6, 182, 660, 0,
     'vape_pod.jpg',
     'Four pods for the Caliburn G4 and G4 Pro. Mesh, top fill, 0.4 and 0.8 ohm.'),
    ('Argus Pro 2 Pods (2pk)', 'Voopoo', 'coils-accessories', 1500, 1350, 42, 4.5, 148, 540, 0,
     'vape_pod.jpg',
     'Two replacement pods for the Argus Pro 2. Leak-resistant, magnetic fit.'),
    ('510 Drip Tip Set', 'Pangani', 'coils-accessories', 600, 499, 64, 4.1, 132, 720, 0,
     'vape_tank.jpg',
     'Five 510 drip tips in different bores. Changes the draw more than people expect.'),
    ('Vape Cleaning Kit', 'Pangani', 'coils-accessories', 800, 699, 56, 4.2, 118, 640, 0,
     'vape_box.jpg',
     'Brushes, wipes and a pick for cleaning tanks and pod contacts. Keeps flavour from going stale.'),
]

for _n, _b, _c, _p, _s, _st, _r, _rc, _sd, _f, _img, _d in NEW_PRODUCTS_2:
    SEED_PRODUCTS.append((_n, _b, _c, _p, _s, _st, _r, _rc, _sd, _f))
    SEED_IMAGES[_n] = "images/" + _img
    SEED_DESCRIPTIONS[_n] = _d


def make_svg(name, seed_text):
    hue = sum(ord(c) for c in seed_text) % 360
    initials = "".join(w[0] for w in name.split()[:2]).upper() or "P"
    return """<svg xmlns="http://www.w3.org/2000/svg" width="600" height="750" viewBox="0 0 600 750">
<defs>
<linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="hsl({hue},18%,12%)"/>
<stop offset="1" stop-color="hsl({hue2},22%,6%)"/>
</linearGradient>
<radialGradient id="r" cx="0.3" cy="0.15" r="0.8">
<stop offset="0" stop-color="#d4af37" stop-opacity="0.20"/>
<stop offset="1" stop-color="#d4af37" stop-opacity="0"/>
</radialGradient>
</defs>
<rect width="600" height="750" fill="url(#g)"/>
<rect width="600" height="750" fill="url(#r)"/>
<g stroke="#d4af37" stroke-opacity="0.06" stroke-width="1">
<path d="M-100 600 L700 100"/><path d="M-100 680 L700 180"/><path d="M-100 520 L700 20"/>
</g>
<circle cx="300" cy="330" r="118" fill="none" stroke="#d4af37" stroke-opacity="0.28" stroke-width="1.5"/>
<text x="300" y="365" text-anchor="middle" font-family="Inter,Arial,sans-serif"
font-size="96" font-weight="600" fill="#d4af37" fill-opacity="0.85">{initials}</text>
<text x="300" y="640" text-anchor="middle" font-family="Inter,Arial,sans-serif"
font-size="17" letter-spacing="6" fill="#8a8578">PANGANI</text>
</svg>""".format(hue=hue, hue2=(hue + 24) % 360, initials=initials)




def seed_promos(conn):
    rows = conn.execute("SELECT id, price FROM products ORDER BY id LIMIT 4").fetchall()
    for r in rows:
        conn.execute(
            "UPDATE products SET is_flash = 1, flash_price = ?, flash_ends_at = ?, flash_stock = 10 WHERE id = ?",
            (round(r["price"] * 0.72, 0), now_ms() + 8 * 3600 * 1000, r["id"]))
    conn.execute(
        "INSERT OR IGNORE INTO coupons (code, kind, value, min_subtotal, active, expires_at) "
        "VALUES ('PANGA10', 'percent', 10, 2000, 1, 0)")
    conn.execute(
        "INSERT OR IGNORE INTO coupons (code, kind, value, min_subtotal, active, expires_at) "
        "VALUES ('FREESHIP', 'flat', 200, 0, 1, 0)")
    bump_version(conn)


def ensure_catalog(conn):
    """Reconcile the database with SEED_PRODUCTS.

    Adds products that do not exist yet, attaches a real photo when the row
    still carries generated SVG art, and moves vapes into the new
    sub-categories. Returns (inserted, changed).
    """
    cats = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM categories").fetchall()}
    old_vape = cats.get("vapes-liquids")
    inserted = changed = 0

    # Families already collapsed into one listing must not be re-seeded.
    merged = set()
    for r in conn.execute(
        "SELECT name FROM products WHERE id IN (SELECT DISTINCT product_id FROM product_variants)"
    ).fetchall():
        merged.add((r["name"] or "").split(" \u2014 ")[0])

    def family_name(product_name):
        for pattern, fam, _b, _s, _i, _d in FAMILY_RULES:
            if re.match(pattern, product_name or ""):
                return fam
        return None

    for name, brand, cslug, price, sale, stock, rating, rcount, sold, featured in SEED_PRODUCTS:
        fam = family_name(name)
        if fam and fam in merged:
            continue
        row = conn.execute(
            "SELECT id, image, category_id FROM products WHERE name = ?", (name,)
        ).fetchone()
        img = SEED_IMAGES.get(name)

        if row is None:
            effective, discount = pricing_fields(price, sale)
            fname = img
            if not fname:
                fname = uuid.uuid4().hex + ".svg"
                with open(os.path.join(UPLOAD_DIR, fname), "w") as fh:
                    fh.write(make_svg(name, name))
            conn.execute(
                "INSERT INTO products (name, slug, brand, category_id, price, sale_price, "
                "compare_at_price, effective_price, discount_pct, description, specs, image, stock, "
                "rating_avg, rating_count, sold_count, is_featured, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, slugify(name) + "-" + uuid.uuid4().hex[:4], brand, cats.get(cslug),
                 price, sale, price if sale else None, effective, discount,
                 SEED_DESCRIPTIONS.get(name)
                 or "{} - genuine stock, checked before dispatch. Ships from Nairobi within 24 hours.".format(name),
                 json.dumps({"Brand": brand, "Warranty": "12 months", "Condition": "New"}),
                 fname, stock, rating, rcount, sold, featured, now_ms(), now_ms()))
            inserted += 1
            changed += 1
            continue

        fields, params = [], []
        current = row["image"] or ""
        if img and (not current or current.endswith(".svg")):
            fields.append("image = ?")
            params.append(img)
        target = cats.get(cslug)
        if target and (
            row["category_id"] is None
            or (old_vape and row["category_id"] == old_vape and cslug != "vapes-liquids")
        ):
            fields.append("category_id = ?")
            params.append(target)
        if fields:
            fields.append("updated_at = ?")
            params.append(now_ms())
            params.append(row["id"])
            conn.execute(
                "UPDATE products SET {} WHERE id = ?".format(", ".join(fields)), tuple(params)
            )
            changed += 1

    return inserted, changed


def seed_demo(force=False):
    """Reconcile the catalogue once, under a lock so workers cannot race."""
    conn = get_db()
    try:
        if IS_POSTGRES:
            conn.execute("SELECT pg_advisory_xact_lock(918273645)")
        else:
            conn.execute("BEGIN IMMEDIATE")
        inserted, changed = ensure_catalog(conn)
        if inserted or force:
            seed_promos(conn)
        elif changed:
            bump_version(conn)
        conn.commit()
        print("Catalogue ready: {} products ({} added).".format(len(SEED_PRODUCTS), inserted))
    finally:
        conn.close()


# ================================================================ errors
@app.errorhandler(413)
def too_large(_):
    flash("That image is too large. Maximum size is 5 MB.", "error")
    return redirect(request.referrer or url_for("admin_products"))


@app.errorhandler(404)
def not_found(_):
    return render_template("404.html"), 404


if __name__ == "__main__":
    init_db()
    if "--seed" in sys.argv:
        seed_demo(force=True)
    print("Pillow: {}".format("on" if PIL_AVAILABLE else "off"))
    app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)

import asyncio
import asyncio
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from html import escape
from pathlib import Path
from typing import Any, Callable, Coroutine

import httpx
from dotenv import load_dotenv
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
TWIBOOST_API_URL = os.getenv("TWIBOOST_API_URL", "https://twiboost.com/api/v2").strip()
TWIBOOST_API_KEY = os.getenv("TWIBOOST_API_KEY", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
DB_PATH = BASE_DIR / os.getenv("DB_PATH", "orders.sqlite3")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
MAX_SERVICE_RESULTS = int(os.getenv("MAX_SERVICE_RESULTS", "15") or 15)
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "30") or 30)
CATALOG_LIMIT = int(os.getenv("CATALOG_LIMIT", "20") or 20)
PAYMENT_CARD_NUMBER = os.getenv("PAYMENT_CARD_NUMBER", "").strip()
PAYMENT_CARD_HOLDER = os.getenv("PAYMENT_CARD_HOLDER", "").strip()
PAYMENT_BANK_NAME = os.getenv("PAYMENT_BANK_NAME", "").strip()
PAYMENT_CURRENCY = os.getenv("PAYMENT_CURRENCY", "RUB").strip()
PAYMENT_EXTRA_TEXT = os.getenv("PAYMENT_EXTRA_TEXT", "").strip()
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_PAY_BASE_URL = os.getenv("CRYPTO_PAY_BASE_URL", "https://pay.crypt.bot/api").strip().rstrip("/")
CRYPTO_PAY_FIAT = os.getenv("CRYPTO_PAY_FIAT", "RUB").strip()
CRYPTO_PAY_ACCEPTED_ASSETS = os.getenv("CRYPTO_PAY_ACCEPTED_ASSETS", "").strip()

LOT_WIZARD_KEY = "lot_wizard"
BUY_LOT_KEY = "buy_lot_id"
PROMPT_KEY = "prompt_state"
WALLET_TOPUP_KEY = "wallet_topup"
SHOP_APPEARANCE_KEY = "shop_appearance"
BULK_IMPORT_KEY = "bulk_import"
BULK_IMPORT_MARKUP = 0.5
BULK_MARKUP_SETTING_KEY = "bulk_import_markup"


def parse_user_ids(raw_value: str) -> set[int]:
    user_ids: set[int] = set()
    for item in raw_value.split(","):
        item = item.strip()
        if not item:
            continue
        user_ids.add(int(item))
    return user_ids


ADMIN_USER_IDS = parse_user_ids(os.getenv("ALLOWED_USER_IDS", ""))
if OWNER_ID:
    ADMIN_USER_IDS.add(OWNER_ID)


logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    handlers=[
        logging.FileHandler(BASE_DIR / "bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("twiboost_shop_bot")


class TwiboostAPIError(Exception):
    pass


@dataclass
class Lot:
    id: int
    emoji: str
    title: str
    subtitle: str
    category_id: int | None
    subcategory_id: int | None
    description: str
    photo_file_id: str
    service_id: int
    quantity: int
    price: float
    is_active: bool
    created_at: str
    updated_at: str


@dataclass
class SavedOrder:
    id: int
    user_id: int
    username: str
    lot_id: int | None
    service_id: int
    link: str
    quantity: int
    twiboost_order_id: int
    created_at: str
    status_json: str


@dataclass
class PaymentRequest:
    id: int
    user_id: int
    username: str
    lot_id: int
    link: str
    quantity: int
    amount: float
    proof_file_id: str
    proof_type: str
    invoice_id: int | None
    invoice_url: str
    invoice_status: str
    status: str
    admin_id: int | None
    twiboost_order_id: int | None
    local_order_id: int | None
    created_at: str
    updated_at: str


@dataclass
class WalletTopUp:
    id: int
    user_id: int
    username: str
    amount: float
    method: str
    proof_file_id: str
    proof_type: str
    invoice_id: int | None
    invoice_url: str
    invoice_status: str
    status: str
    admin_id: int | None
    created_at: str
    updated_at: str


@dataclass
class CatalogCategory:
    id: int
    name: str


@dataclass
class CatalogSubcategory:
    id: int
    category_id: int
    name: str


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._init_db()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    lot_id INTEGER,
                    service_id INTEGER NOT NULL,
                    link TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    twiboost_order_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    status_json TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    emoji TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    subtitle TEXT NOT NULL DEFAULT '',
                    category_id INTEGER,
                    subcategory_id INTEGER,
                    description TEXT NOT NULL DEFAULT '',
                    photo_file_id TEXT NOT NULL DEFAULT '',
                    service_id INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    price REAL NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS catalog_categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS catalog_subcategories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    UNIQUE(category_id, name)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shop_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_wallets (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    balance REAL NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wallet_topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    amount REAL NOT NULL,
                    method TEXT NOT NULL DEFAULT 'card',
                    proof_file_id TEXT NOT NULL DEFAULT '',
                    proof_type TEXT NOT NULL DEFAULT '',
                    invoice_id INTEGER,
                    invoice_url TEXT NOT NULL DEFAULT '',
                    invoice_status TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    admin_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS payment_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    lot_id INTEGER NOT NULL,
                    link TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    amount REAL NOT NULL,
                    proof_file_id TEXT NOT NULL,
                    proof_type TEXT NOT NULL DEFAULT 'photo',
                    invoice_id INTEGER,
                    invoice_url TEXT NOT NULL DEFAULT '',
                    invoice_status TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    admin_id INTEGER,
                    twiboost_order_id INTEGER,
                    local_order_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            order_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()
            }
            if "lot_id" not in order_columns:
                conn.execute("ALTER TABLE orders ADD COLUMN lot_id INTEGER")
            lot_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(lots)").fetchall()
            }
            if "emoji" not in lot_columns:
                conn.execute("ALTER TABLE lots ADD COLUMN emoji TEXT NOT NULL DEFAULT ''")
            if "subtitle" not in lot_columns:
                conn.execute("ALTER TABLE lots ADD COLUMN subtitle TEXT NOT NULL DEFAULT ''")
            if "category_id" not in lot_columns:
                conn.execute("ALTER TABLE lots ADD COLUMN category_id INTEGER")
            if "subcategory_id" not in lot_columns:
                conn.execute("ALTER TABLE lots ADD COLUMN subcategory_id INTEGER")
            if "price" not in lot_columns:
                conn.execute("ALTER TABLE lots ADD COLUMN price REAL NOT NULL DEFAULT 0")
            payment_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(payment_requests)").fetchall()
            }
            if "quantity" not in payment_columns:
                conn.execute("ALTER TABLE payment_requests ADD COLUMN quantity INTEGER NOT NULL DEFAULT 0")
            if "invoice_id" not in payment_columns:
                conn.execute("ALTER TABLE payment_requests ADD COLUMN invoice_id INTEGER")
            if "invoice_url" not in payment_columns:
                conn.execute("ALTER TABLE payment_requests ADD COLUMN invoice_url TEXT NOT NULL DEFAULT ''")
            if "invoice_status" not in payment_columns:
                conn.execute("ALTER TABLE payment_requests ADD COLUMN invoice_status TEXT NOT NULL DEFAULT ''")

    def create_lot(
        self,
        title: str,
        subtitle: str,
        description: str,
        photo_file_id: str,
        service_id: int,
        quantity: int,
        price: float,
        emoji: str = "",
        category_id: int | None = None,
        subcategory_id: int | None = None,
    ) -> int:
        timestamp = datetime.utcnow().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO lots (
                    emoji, title, subtitle, category_id, subcategory_id, description, photo_file_id, service_id, quantity, price,
                    is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    emoji,
                    title,
                    subtitle,
                    category_id,
                    subcategory_id,
                    description,
                    photo_file_id,
                    service_id,
                    quantity,
                    price,
                    timestamp,
                    timestamp,
                ),
            )
            return int(cursor.lastrowid)

    def create_category(self, name: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute("INSERT INTO catalog_categories (name) VALUES (?)", (name,))
            return int(cursor.lastrowid)

    def list_categories(self) -> list[CatalogCategory]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM catalog_categories ORDER BY name COLLATE NOCASE").fetchall()
        return [CatalogCategory(id=int(row["id"]), name=str(row["name"])) for row in rows]

    def get_category(self, category_id: int) -> CatalogCategory | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM catalog_categories WHERE id = ?", (category_id,)).fetchone()
        if not row:
            return None
        return CatalogCategory(id=int(row["id"]), name=str(row["name"]))

    def create_subcategory(self, category_id: int, name: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO catalog_subcategories (category_id, name) VALUES (?, ?)",
                (category_id, name),
            )
            return int(cursor.lastrowid)

    def list_subcategories(self, category_id: int) -> list[CatalogSubcategory]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM catalog_subcategories WHERE category_id = ? ORDER BY name COLLATE NOCASE",
                (category_id,),
            ).fetchall()
        return [
            CatalogSubcategory(id=int(row["id"]), category_id=int(row["category_id"]), name=str(row["name"]))
            for row in rows
        ]

    def get_subcategory(self, subcategory_id: int) -> CatalogSubcategory | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM catalog_subcategories WHERE id = ?", (subcategory_id,)).fetchone()
        if not row:
            return None
        return CatalogSubcategory(id=int(row["id"]), category_id=int(row["category_id"]), name=str(row["name"]))

    def find_category_by_name(self, name: str) -> CatalogCategory | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM catalog_categories WHERE lower(name) = lower(?)",
                (name,),
            ).fetchone()
        if not row:
            return None
        return CatalogCategory(id=int(row["id"]), name=str(row["name"]))

    def find_subcategory_by_name(self, category_id: int, name: str) -> CatalogSubcategory | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM catalog_subcategories
                WHERE category_id = ? AND lower(name) = lower(?)
                """,
                (category_id, name),
            ).fetchone()
        if not row:
            return None
        return CatalogSubcategory(id=int(row["id"]), category_id=int(row["category_id"]), name=str(row["name"]))

    def get_lot_by_service_id(self, service_id: int) -> Lot | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM lots WHERE service_id = ? ORDER BY id DESC LIMIT 1", (service_id,)).fetchone()
        return self._row_to_lot(row) if row else None

    def update_lot_price(self, lot_id: int, price: float) -> None:
        updated_at = datetime.utcnow().isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE lots SET price = ?, updated_at = ? WHERE id = ?",
                (price, updated_at, lot_id),
            )

    def get_setting(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM shop_settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO shop_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_user_balance(self, user_id: int) -> float:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT balance FROM user_wallets WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return float(row["balance"] or 0) if row else 0.0

    def set_user_wallet(self, user_id: int, username: str, balance: float) -> None:
        updated_at = datetime.utcnow().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO user_wallets (user_id, username, balance, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    balance = excluded.balance,
                    updated_at = excluded.updated_at
                """,
                (user_id, username, balance, updated_at),
            )

    def adjust_user_balance(self, user_id: int, username: str, delta: float) -> float:
        current = self.get_user_balance(user_id)
        new_balance = round(current + delta, 2)
        if new_balance < -0.0001:
            raise ValueError("Недостаточно средств на балансе.")
        self.set_user_wallet(user_id, username, max(new_balance, 0.0))
        return max(new_balance, 0.0)

    def get_lot(self, lot_id: int) -> Lot | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
        return self._row_to_lot(row) if row else None

    def list_lots(
        self,
        active_only: bool = True,
        limit: int = CATALOG_LIMIT,
        category_id: int | None = None,
        subcategory_id: int | None = None,
    ) -> list[Lot]:
        query = "SELECT * FROM lots"
        params: list[Any] = []
        conditions: list[str] = []
        if active_only:
            conditions.append("is_active = 1")
        if category_id is not None:
            conditions.append("category_id = ?")
            params.append(category_id)
        if subcategory_id is not None:
            conditions.append("subcategory_id = ?")
            params.append(subcategory_id)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_lot(row) for row in rows]

    def delete_lot(self, lot_id: int) -> bool:
        with self.connect() as conn:
            cursor = conn.execute("DELETE FROM lots WHERE id = ?", (lot_id,))
        return cursor.rowcount > 0

    def create_payment_request(
        self,
        user_id: int,
        username: str,
        lot_id: int,
        link: str,
        quantity: int,
        amount: float,
        proof_file_id: str,
        proof_type: str,
        invoice_id: int | None = None,
        invoice_url: str = "",
        invoice_status: str = "",
        status: str = "pending",
    ) -> int:
        timestamp = datetime.utcnow().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO payment_requests (
                    user_id, username, lot_id, link, quantity, amount, proof_file_id, proof_type,
                    invoice_id, invoice_url, invoice_status, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    username,
                    lot_id,
                    link,
                    quantity,
                    amount,
                    proof_file_id,
                    proof_type,
                    invoice_id,
                    invoice_url,
                    invoice_status,
                    status,
                    timestamp,
                    timestamp,
                ),
            )
            return int(cursor.lastrowid)

    def get_payment_request(self, payment_request_id: int) -> PaymentRequest | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM payment_requests WHERE id = ?",
                (payment_request_id,),
            ).fetchone()
        return self._row_to_payment_request(row) if row else None

    def create_wallet_topup(
        self,
        user_id: int,
        username: str,
        amount: float,
        method: str,
        proof_file_id: str = "",
        proof_type: str = "",
        invoice_id: int | None = None,
        invoice_url: str = "",
        invoice_status: str = "",
        status: str = "pending",
    ) -> int:
        timestamp = datetime.utcnow().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO wallet_topups (
                    user_id, username, amount, method, proof_file_id, proof_type,
                    invoice_id, invoice_url, invoice_status, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    username,
                    amount,
                    method,
                    proof_file_id,
                    proof_type,
                    invoice_id,
                    invoice_url,
                    invoice_status,
                    status,
                    timestamp,
                    timestamp,
                ),
            )
            return int(cursor.lastrowid)

    def get_wallet_topup(self, topup_id: int) -> WalletTopUp | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM wallet_topups WHERE id = ?",
                (topup_id,),
            ).fetchone()
        return self._row_to_wallet_topup(row) if row else None

    def list_wallet_topups(self, status: str, limit: int = 20) -> list[WalletTopUp]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM wallet_topups
                WHERE status = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        return [self._row_to_wallet_topup(row) for row in rows]

    def list_active_wallet_topups(self, limit: int = 100) -> list[WalletTopUp]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM wallet_topups
                WHERE invoice_id IS NOT NULL AND status IN ('invoice_active', 'invoice_paid')
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_wallet_topup(row) for row in rows]

    def update_wallet_topup_status(
        self,
        topup_id: int,
        status: str,
        admin_id: int | None = None,
        invoice_status: str | None = None,
    ) -> None:
        updated_at = datetime.utcnow().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE wallet_topups
                SET status = ?, admin_id = ?, invoice_status = COALESCE(?, invoice_status), updated_at = ?
                WHERE id = ?
                """,
                (status, admin_id, invoice_status, updated_at, topup_id),
            )

    def list_payment_requests(self, status: str = "pending", limit: int = 20) -> list[PaymentRequest]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM payment_requests
                WHERE status = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        return [self._row_to_payment_request(row) for row in rows]

    def list_active_crypto_payment_requests(self, limit: int = 100) -> list[PaymentRequest]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM payment_requests
                WHERE invoice_id IS NOT NULL AND status IN ('invoice_active', 'invoice_paid')
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_payment_request(row) for row in rows]

    def update_payment_request_status(
        self,
        payment_request_id: int,
        status: str,
        admin_id: int | None = None,
        twiboost_order_id: int | None = None,
        local_order_id: int | None = None,
        invoice_status: str | None = None,
    ) -> None:
        updated_at = datetime.utcnow().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE payment_requests
                SET status = ?, admin_id = ?, twiboost_order_id = ?, local_order_id = ?,
                    invoice_status = COALESCE(?, invoice_status), updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    admin_id,
                    twiboost_order_id,
                    local_order_id,
                    invoice_status,
                    updated_at,
                    payment_request_id,
                ),
            )

    def save_order(
        self,
        user_id: int,
        username: str,
        lot_id: int | None,
        service_id: int,
        link: str,
        quantity: int,
        twiboost_order_id: int,
        status_payload: dict[str, Any] | None = None,
    ) -> int:
        created_at = datetime.utcnow().isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, lot_id, service_id, link, quantity,
                    twiboost_order_id, created_at, status_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    username,
                    lot_id,
                    service_id,
                    link,
                    quantity,
                    twiboost_order_id,
                    created_at,
                    json.dumps(status_payload or {}, ensure_ascii=False),
                ),
            )
            return int(cursor.lastrowid)

    def update_status(self, twiboost_order_id: int, status_payload: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE orders SET status_json = ? WHERE twiboost_order_id = ?",
                (json.dumps(status_payload, ensure_ascii=False), twiboost_order_id),
            )

    def list_recent_orders(self, user_id: int | None = None, limit: int = 10) -> list[SavedOrder]:
        query = "SELECT * FROM orders"
        params: list[Any] = []
        if user_id is not None:
            query += " WHERE user_id = ?"
            params.append(user_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_order(row) for row in rows]

    @staticmethod
    def _row_to_lot(row: sqlite3.Row) -> Lot:
        return Lot(
            id=int(row["id"]),
            emoji=str(row["emoji"] or ""),
            title=str(row["title"]),
            subtitle=str(row["subtitle"] or ""),
            category_id=int(row["category_id"]) if row["category_id"] is not None else None,
            subcategory_id=int(row["subcategory_id"]) if row["subcategory_id"] is not None else None,
            description=str(row["description"] or ""),
            photo_file_id=str(row["photo_file_id"] or ""),
            service_id=int(row["service_id"]),
            quantity=int(row["quantity"]),
            price=float(row["price"] or 0),
            is_active=bool(row["is_active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_order(row: sqlite3.Row) -> SavedOrder:
        return SavedOrder(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            username=str(row["username"] or ""),
            lot_id=int(row["lot_id"]) if row["lot_id"] is not None else None,
            service_id=int(row["service_id"]),
            link=str(row["link"]),
            quantity=int(row["quantity"]),
            twiboost_order_id=int(row["twiboost_order_id"]),
            created_at=str(row["created_at"]),
            status_json=str(row["status_json"] or ""),
        )

    @staticmethod
    def _row_to_payment_request(row: sqlite3.Row) -> PaymentRequest:
        return PaymentRequest(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            username=str(row["username"] or ""),
            lot_id=int(row["lot_id"]),
            link=str(row["link"]),
            quantity=int(row["quantity"] or 0),
            amount=float(row["amount"] or 0),
            proof_file_id=str(row["proof_file_id"] or ""),
            proof_type=str(row["proof_type"] or "photo"),
            invoice_id=int(row["invoice_id"]) if row["invoice_id"] is not None else None,
            invoice_url=str(row["invoice_url"] or ""),
            invoice_status=str(row["invoice_status"] or ""),
            status=str(row["status"] or "pending"),
            admin_id=int(row["admin_id"]) if row["admin_id"] is not None else None,
            twiboost_order_id=int(row["twiboost_order_id"]) if row["twiboost_order_id"] is not None else None,
            local_order_id=int(row["local_order_id"]) if row["local_order_id"] is not None else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_wallet_topup(row: sqlite3.Row) -> WalletTopUp:
        return WalletTopUp(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            username=str(row["username"] or ""),
            amount=float(row["amount"] or 0),
            method=str(row["method"] or "card"),
            proof_file_id=str(row["proof_file_id"] or ""),
            proof_type=str(row["proof_type"] or ""),
            invoice_id=int(row["invoice_id"]) if row["invoice_id"] is not None else None,
            invoice_url=str(row["invoice_url"] or ""),
            invoice_status=str(row["invoice_status"] or ""),
            status=str(row["status"] or "pending"),
            admin_id=int(row["admin_id"]) if row["admin_id"] is not None else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )


class TwiboostClient:
    def __init__(self, api_url: str, api_key: str, timeout: float) -> None:
        self.api_url = api_url
        self.api_key = api_key
        self.timeout = timeout

    async def _request(self, action: str, **params: Any) -> Any:
        payload = {"key": self.api_key, "action": action}
        payload.update(params)
        headers = {"User-Agent": "TwiboostShopTelegramBot/1.0"}

        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.get(self.api_url, params=payload, headers=headers)
            response.raise_for_status()

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise TwiboostAPIError("API вернуло не JSON. Проверьте URL API и ключ.") from exc

        if isinstance(data, dict) and data.get("error"):
            raise TwiboostAPIError(str(data["error"]))
        return data

    async def get_balance(self) -> dict[str, Any]:
        data = await self._request("balance")
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ на запрос баланса.")
        return data

    async def get_services(self) -> list[dict[str, Any]]:
        data = await self._request("services")
        if not isinstance(data, list):
            raise TwiboostAPIError("Некорректный ответ на запрос списка услуг.")
        return data

    async def create_order(self, service_id: int, link: str, quantity: int) -> dict[str, Any]:
        data = await self._request("add", service=service_id, link=link, quantity=quantity)
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ при создании заказа.")
        return data

    async def get_order_status(self, order_id: int) -> dict[str, Any]:
        data = await self._request("status", order=order_id)
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ при запросе статуса.")
        return data

    async def get_orders_status(self, order_ids: list[int]) -> dict[str, Any]:
        data = await self._request(
            "status",
            orders=",".join(str(order_id) for order_id in order_ids),
        )
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ при запросе статусов заказов.")
        return data

    async def refill_order(self, order_id: int) -> dict[str, Any]:
        data = await self._request("refill", order=order_id)
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ при создании рефилла.")
        return data

    async def cancel_order(self, order_id: int) -> dict[str, Any]:
        data = await self._request("cancel", order=order_id)
        if not isinstance(data, dict):
            raise TwiboostAPIError("Некорректный ответ при отмене заказа.")
        return data


class CryptoPayClient:
    def __init__(self, token: str, base_url: str, timeout: float) -> None:
        self.token = token
        self.base_url = base_url
        self.timeout = timeout

    async def _request(self, method: str, **params: Any) -> Any:
        if not self.token:
            raise TwiboostAPIError("CRYPTO_PAY_TOKEN не задан.")

        headers = {
            "Crypto-Pay-API-Token": self.token,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.post(
                f"{self.base_url}/{method}",
                json=params,
                headers=headers,
            )

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            response.raise_for_status()
            raise TwiboostAPIError("Crypto Pay API вернул не JSON.") from exc

        if response.is_error:
            error_text = data.get("error", {}).get("name") or data.get("error") or response.text
            raise TwiboostAPIError(f"Crypto Pay HTTP {response.status_code}: {error_text}")

        if not data.get("ok"):
            error_text = data.get("error", {}).get("name") or data.get("error") or "Unknown Crypto Pay error"
            raise TwiboostAPIError(f"Crypto Pay API error: {error_text}")
        return data.get("result")

    async def create_invoice(
        self,
        amount: float,
        description: str,
        payload: str,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "currency_type": "fiat",
            "fiat": CRYPTO_PAY_FIAT,
            "amount": f"{amount:.2f}",
            "description": description,
            "payload": payload,
            "allow_comments": False,
            "allow_anonymous": True,
        }
        if CRYPTO_PAY_ACCEPTED_ASSETS:
            params["accepted_assets"] = CRYPTO_PAY_ACCEPTED_ASSETS
        result = await self._request("createInvoice", **params)
        if not isinstance(result, dict):
            raise TwiboostAPIError("Некорректный ответ при создании crypto invoice.")
        return result

    async def get_invoices(self, invoice_ids: list[int]) -> list[dict[str, Any]]:
        result = await self._request("getInvoices", invoice_ids=",".join(str(item) for item in invoice_ids))
        items = result.get("items") if isinstance(result, dict) else None
        if not isinstance(items, list):
            raise TwiboostAPIError("Некорректный ответ при запросе crypto invoices.")
        return items


db = Database(DB_PATH)
twiboost = TwiboostClient(TWIBOOST_API_URL, TWIBOOST_API_KEY, REQUEST_TIMEOUT)
crypto_pay = CryptoPayClient(CRYPTO_PAY_TOKEN, CRYPTO_PAY_BASE_URL, REQUEST_TIMEOUT)

HandlerFunc = Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, None]]


def escape_html(value: Any) -> str:
    return escape(str(value))


def split_long_message(text: str, limit: int = 3500) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines():
        projected = current_len + len(line) + 1
        if projected > limit and current:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line) + 1
        else:
            current.append(line)
            current_len = projected
    if current:
        chunks.append("\n".join(current))
    return chunks


def truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def format_money(amount: float) -> str:
    formatted = f"{amount:.2f}"
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted


def parse_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return default


def get_bulk_markup() -> float:
    return parse_float(db.get_setting(BULK_MARKUP_SETTING_KEY, str(BULK_IMPORT_MARKUP)), BULK_IMPORT_MARKUP)


def calculate_amount(lot: Lot, quantity: int) -> float:
    return round(lot.price * quantity, 2)


def card_payment_ready() -> bool:
    return bool(PAYMENT_CARD_NUMBER)


def crypto_payment_ready() -> bool:
    return bool(CRYPTO_PAY_TOKEN)


def payment_details_ready() -> bool:
    return card_payment_ready() or crypto_payment_ready()


def is_admin(user_id: int | None) -> bool:
    return user_id is not None and user_id in ADMIN_USER_IDS


def admin_only(handler: HandlerFunc) -> HandlerFunc:
    @wraps(handler)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if not is_admin(user.id if user else None):
            if update.effective_message is not None:
                await update.effective_message.reply_text(
                    "Эта команда доступна только админу."
                )
            return
        await handler(update, context)

    return wrapped


async def reply_html(
    update: Update,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if update.effective_message is None:
        return
    chunks = split_long_message(text)
    for index, chunk in enumerate(chunks):
        markup = reply_markup if index == len(chunks) - 1 else None
        await update.effective_message.reply_text(
            chunk,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )


def parse_services_query(args: list[str]) -> str:
    return " ".join(args).strip().lower()


def filter_services(services: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    if not query:
        return services
    if query.isdigit():
        return [service for service in services if str(service.get("service")) == query]

    filtered = []
    for service in services:
        haystack = " ".join(
            [
                str(service.get("service", "")),
                str(service.get("name", "")),
                str(service.get("category", "")),
                str(service.get("type", "")),
            ]
        ).lower()
        if query in haystack:
            filtered.append(service)
    return filtered


def format_service(service: dict[str, Any]) -> str:
    service_id = escape_html(service.get("service", ""))
    name = escape_html(service.get("name", ""))
    category = escape_html(service.get("category", ""))
    min_value = escape_html(service.get("min", ""))
    max_value = escape_html(service.get("max", ""))
    rate = escape_html(service.get("rate", ""))
    order_type = escape_html(service.get("type", ""))
    refill = "yes" if bool(service.get("refill")) else "no"
    cancel = "yes" if bool(service.get("cancel")) else "no"
    return (
        f"<b>ID:</b> <code>{service_id}</code>\n"
        f"<b>Название:</b> {name}\n"
        f"<b>Тип:</b> <code>{order_type}</code>\n"
        f"<b>Категория:</b> {category}\n"
        f"<b>Цена за 1000:</b> <code>{rate}</code>\n"
        f"<b>Мин/Макс:</b> <code>{min_value}</code> / <code>{max_value}</code>\n"
        f"<b>Refill:</b> <code>{refill}</code>\n"
        f"<b>Cancel:</b> <code>{cancel}</code>"
    )


PLATFORM_ALIASES: list[tuple[str, str]] = [
    ("telegram premium", "Telegram Premium"),
    ("telegram", "Telegram"),
    ("tiktok", "TikTok"),
    ("youtube", "YouTube"),
    ("instagram", "Instagram"),
    ("twitter", "Twitter"),
    ("facebook", "Facebook"),
    ("vk", "VK"),
    ("vkontakte", "VK"),
    ("twitch", "Twitch"),
    ("discord", "Discord"),
    ("spotify", "Spotify"),
    ("kick", "Kick"),
    ("threads", "Threads"),
    ("linkedin", "LinkedIn"),
    ("reddit", "Reddit"),
    ("pinterest", "Pinterest"),
    ("soundcloud", "SoundCloud"),
]

PLATFORM_EMOJI: dict[str, str] = {
    "Telegram": "✈️",
    "Telegram Premium": "⭐",
    "TikTok": "🎵",
    "YouTube": "▶️",
    "Instagram": "📸",
    "Twitter": "𝕏",
    "Facebook": "📘",
    "VK": "🟦",
    "Twitch": "🟪",
    "Discord": "🎮",
    "Spotify": "🎧",
    "Kick": "🟢",
    "Threads": "🧵",
    "LinkedIn": "💼",
    "Reddit": "👽",
    "Pinterest": "📌",
    "SoundCloud": "☁️",
}


def detect_twiboost_platform(service: dict[str, Any]) -> str:
    sources = [
        str(service.get("category", "")).strip(),
        str(service.get("name", "")).strip(),
    ]
    haystack = " ".join(part.lower() for part in sources if part)
    for alias, display in PLATFORM_ALIASES:
        if alias in haystack:
            return display

    first_source = next((item for item in sources if item), "")
    if not first_source:
        return "Other"

    token = first_source.split("/")[0].split("|")[0].split(" - ")[0].split(":")[0].strip()
    if not token:
        return "Other"
    if len(token.split()) > 3:
        token = " ".join(token.split()[:3])
    return token


def detect_twiboost_subgroup(service: dict[str, Any], platform_name: str) -> str:
    raw_category = str(service.get("category", "")).strip()
    if raw_category:
        return raw_category
    raw_name = str(service.get("name", "")).strip()
    if not raw_name:
        return platform_name
    parts = [part.strip() for part in raw_name.replace("|", " - ").split(" - ") if part.strip()]
    if len(parts) > 1:
        return parts[0]
    return platform_name


def build_twiboost_import_tree(services: list[dict[str, Any]]) -> list[dict[str, Any]]:
    platform_map: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for service in services:
        platform_name = detect_twiboost_platform(service)
        subgroup_name = detect_twiboost_subgroup(service, platform_name)
        platform_map.setdefault(platform_name, {}).setdefault(subgroup_name, []).append(service)

    tree: list[dict[str, Any]] = []
    for platform_name in sorted(platform_map, key=str.casefold):
        groups = []
        for subgroup_name in sorted(platform_map[platform_name], key=str.casefold):
            groups.append(
                {
                    "name": subgroup_name,
                    "services": sorted(
                        platform_map[platform_name][subgroup_name],
                        key=lambda item: str(item.get("name", "")).casefold(),
                    ),
                }
            )
        tree.append({"name": platform_name, "groups": groups})
    return tree


def bulk_platforms_markup(tree: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = []
    for index, platform in enumerate(tree):
        count = sum(len(group["services"]) for group in platform["groups"])
        rows.append(
            [
                InlineKeyboardButton(
                    f"{platform['name']} ({count})",
                    callback_data=f"bulk_platform:{index}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("Назад", callback_data="menu:admin")])
    return InlineKeyboardMarkup(rows)


def bulk_groups_markup(platform_index: int, platform: dict[str, Any]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("Добавить всё", callback_data=f"bulk_all:{platform_index}")]]
    for group_index, group in enumerate(platform["groups"]):
        rows.append(
            [
                InlineKeyboardButton(
                    f"{group['name']} ({len(group['services'])})",
                    callback_data=f"bulk_group:{platform_index}:{group_index}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("Назад к соцсетям", callback_data="menu:bulk_import")])
    return InlineKeyboardMarkup(rows)


def ensure_catalog_category(name: str) -> CatalogCategory:
    category = db.find_category_by_name(name)
    if category:
        return category
    category_id = db.create_category(name)
    return db.get_category(category_id) or CatalogCategory(id=category_id, name=name)


def ensure_catalog_subcategory(category_id: int, name: str) -> CatalogSubcategory:
    subcategory = db.find_subcategory_by_name(category_id, name)
    if subcategory:
        return subcategory
    subcategory_id = db.create_subcategory(category_id, name)
    return db.get_subcategory(subcategory_id) or CatalogSubcategory(id=subcategory_id, category_id=category_id, name=name)


def build_imported_lot_description(service: dict[str, Any]) -> str:
    parts: list[str] = []
    service_type = str(service.get("type", "")).strip()
    min_value = service.get("min")
    max_value = service.get("max")
    if service_type:
        parts.append(f"Тип: {service_type}")
    if min_value not in (None, "") or max_value not in (None, ""):
        parts.append(f"Мин/макс: {min_value} / {max_value}")
    category = str(service.get("category", "")).strip()
    if category:
        parts.append(category)
    return "\n".join(parts)


def import_twiboost_group(platform_name: str, subgroup_name: str, services: list[dict[str, Any]]) -> tuple[int, int]:
    category = ensure_catalog_category(platform_name)
    subcategory = ensure_catalog_subcategory(category.id, subgroup_name)
    imported = 0
    skipped = 0
    emoji = PLATFORM_EMOJI.get(platform_name, "")
    markup = get_bulk_markup()

    for service in services:
        service_id = int(service.get("service") or 0)
        if service_id <= 0:
            skipped += 1
            continue
        if db.get_lot_by_service_id(service_id):
            skipped += 1
            continue

        min_quantity = int(service.get("min") or 1)
        base_rate = parse_float(service.get("rate"), 0.0) / 1000
        price_per_unit = round(max(base_rate + markup, 0.01), 2)

        db.create_lot(
            title=str(service.get("name") or f"Услуга {service_id}").strip(),
            subtitle="",
            description=build_imported_lot_description(service),
            photo_file_id="",
            service_id=service_id,
            quantity=max(min_quantity, 1),
            price=price_per_unit,
            emoji=emoji,
            category_id=category.id,
            subcategory_id=subcategory.id,
        )
        imported += 1

    return imported, skipped


def import_twiboost_platform(platform_name: str, groups: list[dict[str, Any]]) -> tuple[int, int]:
    imported = 0
    skipped = 0
    for group in groups:
        group_imported, group_skipped = import_twiboost_group(
            platform_name,
            str(group.get("name") or platform_name),
            list(group.get("services") or []),
        )
        imported += group_imported
        skipped += group_skipped
    return imported, skipped


def import_twiboost_tree(tree: list[dict[str, Any]]) -> tuple[int, int]:
    imported = 0
    skipped = 0
    for platform in tree:
        platform_imported, platform_skipped = import_twiboost_platform(
            str(platform.get("name") or "Other"),
            list(platform.get("groups") or []),
        )
        imported += platform_imported
        skipped += platform_skipped
    return imported, skipped


async def update_all_lot_prices_from_markup(markup: float) -> tuple[int, int]:
    services = await twiboost.get_services()
    rate_by_service_id: dict[int, float] = {}
    for service in services:
        service_id = int(service.get("service") or 0)
        if service_id <= 0:
            continue
        rate_by_service_id[service_id] = parse_float(service.get("rate"), 0.0) / 1000

    updated = 0
    skipped = 0
    for lot in db.list_lots(active_only=False, limit=10000):
        base_rate = rate_by_service_id.get(lot.service_id)
        if base_rate is None:
            skipped += 1
            continue
        db.update_lot_price(lot.id, round(max(base_rate + markup, 0.01), 2))
        updated += 1
    return updated, skipped


def parse_order_args(args: list[str]) -> tuple[int, str, int]:
    if len(args) < 3:
        raise ValueError("Использование: /order <service_id> <link> <quantity>")
    service_id = int(args[0])
    link = args[1].strip()
    quantity = int(args[2])
    if not link:
        raise ValueError("Ссылка не должна быть пустой.")
    if quantity <= 0:
        raise ValueError("Количество должно быть больше нуля.")
    return service_id, link, quantity


def parse_order_id_arg(args: list[str], usage: str) -> int:
    if not args:
        raise ValueError(usage)
    return int(args[0])


def parse_order_ids_arg(args: list[str]) -> list[int]:
    if not args:
        raise ValueError("Использование: /statuses <id1,id2,id3>")
    raw_ids = " ".join(args).replace(" ", "")
    if not raw_ids:
        raise ValueError("Передайте хотя бы один ID заказа.")
    result = []
    for item in raw_ids.split(","):
        if not item:
            continue
        result.append(int(item))
    if not result:
        raise ValueError("Передайте хотя бы один ID заказа.")
    return result


def format_status(order_id: int, payload: dict[str, Any]) -> str:
    fields = [
        ("Заказ", order_id),
        ("Статус", payload.get("status", "неизвестно")),
        ("Старт", payload.get("start_count", "нет данных")),
        ("Остаток", payload.get("remains", "нет данных")),
        ("Валюта", payload.get("currency", "нет данных")),
    ]
    return "\n".join(
        f"<b>{escape_html(title)}:</b> <code>{escape_html(value)}</code>"
        for title, value in fields
    )


def format_multi_status(payload: dict[str, Any]) -> str:
    blocks = []
    for order_id, order_data in payload.items():
        if isinstance(order_data, dict):
            blocks.append(format_status(int(order_id), order_data))
        else:
            blocks.append(
                f"<b>Заказ:</b> <code>{escape_html(order_id)}</code>\n"
                f"<b>Ошибка:</b> <code>{escape_html(order_data)}</code>"
            )
    return "\n\n".join(blocks)


def build_lot_text(lot: Lot) -> str:
    description = escape_html(lot.description) if lot.description else "Без описания"
    return (
        f"<b>Лот #{lot.id}</b>\n"
        f"<b>Название:</b> {escape_html(lot.title)}\n"
        f"<b>Описание:</b> {description}\n"
        f"<b>ID услуги:</b> <code>{lot.service_id}</code>\n"
        f"<b>Мин. количество:</b> <code>{lot.quantity}</code>\n"
        f"<b>Цена за 1 шт:</b> <code>{format_money(lot.price)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
        f"<b>Покупатель сам выбирает количество.</b>"
    )


def lot_markup(lot_id: int, admin_view: bool = False) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("Купить", callback_data=f"buy:{lot_id}")],
        [InlineKeyboardButton("Каталог", callback_data="menu:catalog")],
    ]
    if admin_view:
        buttons.append(
            [
                InlineKeyboardButton("Удалить лот", callback_data=f"admin_delete:{lot_id}"),
                InlineKeyboardButton("Админ-панель", callback_data="menu:admin"),
            ]
        )
    return InlineKeyboardMarkup(buttons)


def main_menu_markup(is_admin_user: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("Каталог", callback_data="menu:catalog"),
            InlineKeyboardButton("Мои заказы", callback_data="menu:myorders"),
        ],
    ]
    if is_admin_user:
        rows.append([InlineKeyboardButton("Админ-панель", callback_data="menu:admin")])
    return InlineKeyboardMarkup(rows)


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
            ],
            [
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
            ],
            [
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
                InlineKeyboardButton("Платежи", callback_data="menu:payments"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


def order_tools_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Статус заказа", callback_data="prompt:status_single"),
                InlineKeyboardButton("Несколько статусов", callback_data="prompt:statuses_multi"),
            ],
            [
                InlineKeyboardButton("Рефилл", callback_data="prompt:refill"),
                InlineKeyboardButton("Отменить заказ", callback_data="prompt:cancelorder"),
            ],
            [InlineKeyboardButton("Назад", callback_data="menu:admin")],
        ]
    )


def cancel_only_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Отмена", callback_data="state:cancel")]]
    )


def photo_step_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Пропустить фото", callback_data="wizard:skip_photo")],
            [InlineKeyboardButton("Отмена", callback_data="state:cancel")],
        ]
    )


def buy_flow_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Отмена", callback_data="state:cancel")],
            [InlineKeyboardButton("Каталог", callback_data="menu:catalog")],
        ]
    )


def payment_method_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Карта", callback_data="paymethod:card"),
                InlineKeyboardButton("Crypto Bot", callback_data="paymethod:crypto"),
            ],
            [InlineKeyboardButton("Отмена", callback_data="state:cancel")],
            [InlineKeyboardButton("Каталог", callback_data="menu:catalog")],
        ]
    )


def payment_request_markup(payment_request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Подтвердить оплату", callback_data=f"payment_approve:{payment_request_id}"),
            ],
            [
                InlineKeyboardButton("Отклонить", callback_data=f"payment_reject:{payment_request_id}"),
                InlineKeyboardButton("Админ-панель", callback_data="menu:admin"),
            ],
        ]
    )


def crypto_invoice_markup(payment_request_id: int, invoice_url: str) -> InlineKeyboardMarkup:
    rows = []
    if invoice_url:
        rows.append([InlineKeyboardButton("Оплатить", url=invoice_url)])
    rows.append([InlineKeyboardButton("Проверить оплату", callback_data=f"checkpay:{payment_request_id}")])
    rows.append([InlineKeyboardButton("Отмена", callback_data="state:cancel")])
    return InlineKeyboardMarkup(rows)


def build_lot_text(lot: Lot) -> str:
    title = f"{lot.emoji} {lot.title}".strip()
    description = escape_html(lot.description) if lot.description else "Без описания"
    return (
        f"<b>✨ Лот #{lot.id}</b>\n"
        f"<b>Название:</b> {escape_html(title)}\n"
        f"<b>Описание:</b> {description}\n"
        f"<b>ID услуги:</b> <code>{lot.service_id}</code>\n"
        f"<b>Мин. количество:</b> <code>{lot.quantity}</code>\n"
        f"<b>Цена за 1 шт:</b> <code>{format_money(lot.price)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
        "<b>Покупатель сам выбирает количество.</b>"
    )


def main_menu_markup(is_admin_user: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("Каталог", callback_data="menu:catalog"),
            InlineKeyboardButton("Мои заказы", callback_data="menu:myorders"),
        ],
        [
            InlineKeyboardButton("🔎 Проверить статус", callback_data="user:status"),
            InlineKeyboardButton("💰 Кошелек", callback_data="menu:wallet"),
        ],
    ]
    if is_admin_user:
        rows.append([InlineKeyboardButton("Админ-панель", callback_data="menu:admin")])
    return InlineKeyboardMarkup(rows)


def payment_method_markup(include_balance: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if include_balance:
        rows.append([InlineKeyboardButton("💰 Оплатить с баланса", callback_data="paymethod:wallet")])
    rows.append(
        [
            InlineKeyboardButton("💳 Карта", callback_data="paymethod:card"),
            InlineKeyboardButton("Crypto Bot", callback_data="paymethod:crypto"),
        ]
    )
    rows.append([InlineKeyboardButton("Отмена", callback_data="state:cancel")])
    rows.append([InlineKeyboardButton("Каталог", callback_data="menu:catalog")])
    return InlineKeyboardMarkup(rows)


def wallet_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Пополнить", callback_data="wallet:topup")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="menu:main")],
        ]
    )


def topup_method_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💳 Карта", callback_data="topupmethod:card"),
                InlineKeyboardButton("Crypto Bot", callback_data="topupmethod:crypto"),
            ],
            [InlineKeyboardButton("Отмена", callback_data="state:cancel")],
        ]
    )


def wallet_topup_request_markup(topup_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Зачислить", callback_data=f"topup_approve:{topup_id}")],
            [
                InlineKeyboardButton("❌ Отклонить", callback_data=f"topup_reject:{topup_id}"),
                InlineKeyboardButton("Админ-панель", callback_data="menu:admin"),
            ],
        ]
    )


def crypto_topup_markup(topup_id: int, invoice_url: str) -> InlineKeyboardMarkup:
    rows = []
    if invoice_url:
        rows.append([InlineKeyboardButton("Оплатить", url=invoice_url)])
    rows.append([InlineKeyboardButton("Проверить оплату", callback_data=f"checktopup:{topup_id}")])
    rows.append([InlineKeyboardButton("Отмена", callback_data="state:cancel")])
    return InlineKeyboardMarkup(rows)


async def send_lot_card(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    lot: Lot,
    admin_view: bool = False,
) -> None:
    text = build_lot_text(lot)
    reply_markup = lot_markup(lot.id, admin_view=admin_view)

    if lot.photo_file_id:
        short_caption = truncate_text(
            f"Лот #{lot.id}\n{lot.title}\nУслуга: {lot.service_id}\nЦена за 1: {format_money(lot.price)} {PAYMENT_CURRENCY}",
            900,
        )
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=lot.photo_file_id,
            caption=short_caption,
            reply_markup=reply_markup,
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
        )
        return

    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )


def clear_lot_wizard(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(LOT_WIZARD_KEY, None)


def clear_pending_buy(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(BUY_LOT_KEY, None)


def clear_wallet_topup(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(WALLET_TOPUP_KEY, None)


def clear_shop_appearance(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(SHOP_APPEARANCE_KEY, None)


def clear_bulk_import(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(BULK_IMPORT_KEY, None)


def clear_prompt_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop(PROMPT_KEY, None)


def set_prompt_state(context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    context.user_data[PROMPT_KEY] = {"action": action}


def get_display_username(user: Any) -> str:
    if user is None:
        return ""
    return getattr(user, "username", "") or getattr(user, "full_name", "") or ""


def build_wallet_text(user_id: int, balance: float) -> str:
    return (
        "💰 <b>Кошелек</b>\n"
        f"<b>Ваш ID:</b> <code>{user_id}</code>\n"
        f"<b>Баланс:</b> <code>{format_money(balance)} {escape_html(PAYMENT_CURRENCY)}</code>\n\n"
        "Пополните баланс и оплачивайте заказы прямо с него."
    )


def appearance_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Фото витрины", callback_data="appearance:photo"),
                InlineKeyboardButton("Стикер витрины", callback_data="appearance:sticker"),
            ],
            [
                InlineKeyboardButton("Удалить фото", callback_data="appearance_delete:photo"),
                InlineKeyboardButton("Удалить стикер", callback_data="appearance_delete:sticker"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


def categories_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Добавить раздел", callback_data="catalog_admin:add_category")],
            [InlineKeyboardButton("Добавить подраздел", callback_data="catalog_admin:add_subcategory")],
            [InlineKeyboardButton("Назад", callback_data="menu:admin")],
        ]
    )


def category_picker_markup(prefix: str, categories: list[CatalogCategory]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(category.name, callback_data=f"{prefix}:{category.id}")] for category in categories]
    rows.append([InlineKeyboardButton("Отмена", callback_data="state:cancel")])
    return InlineKeyboardMarkup(rows)


def subcategory_picker_markup(prefix: str, subcategories: list[CatalogSubcategory]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(item.name, callback_data=f"{prefix}:{item.id}")] for item in subcategories]
    rows.append([InlineKeyboardButton("Отмена", callback_data="state:cancel")])
    return InlineKeyboardMarkup(rows)


def catalog_sections_markup(categories: list[CatalogCategory]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(category.name, callback_data=f"catalog_section:{category.id}")] for category in categories]
    rows.append([InlineKeyboardButton("Главное меню", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)


def catalog_subsections_markup(category_id: int, subcategories: list[CatalogSubcategory]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(item.name, callback_data=f"catalog_subsection:{category_id}:{item.id}")] for item in subcategories]
    rows.append([InlineKeyboardButton("Назад к разделам", callback_data="menu:catalog")])
    return InlineKeyboardMarkup(rows)


async def open_bulk_import_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = await twiboost.get_services()
    tree = build_twiboost_import_tree(services)
    if not tree:
        clear_bulk_import(context)
        await reply_html(update, "Не удалось получить группы из Twiboost.", reply_markup=admin_menu_markup())
        return
    context.user_data[BULK_IMPORT_KEY] = {"tree": tree}
    await reply_html(
        update,
        (
            "<b>Добавить много</b>\n"
            "1. Выберите соцсеть.\n"
            "2. Потом выберите подраздел из Twiboost.\n"
            f"3. Бот импортирует все услуги из выбранной группы с наценкой <code>{format_money(get_bulk_markup())}</code> за 1 шт."
        ),
        reply_markup=bulk_platforms_markup(tree),
    )


async def send_shop_showcase(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    caption: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    media_type = db.get_setting("shop_media_type", "")
    file_id = db.get_setting("shop_media_file_id", "")
    if not media_type or not file_id:
        return False
    if media_type == "photo":
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=caption or "",
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
        return True
    if media_type == "sticker":
        await context.bot.send_sticker(chat_id=chat_id, sticker=file_id)
        if caption:
            await context.bot.send_message(
                chat_id=chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        return True
    return False


def build_payment_request_text(payment_request: PaymentRequest, lot: Lot | None) -> str:
    lot_title = lot.title if lot else f"Лот #{payment_request.lot_id}"
    username = f"@{payment_request.username}" if payment_request.username else "без username"
    return (
        f"<b>Заявка на оплату #{payment_request.id}</b>\n"
        f"<b>Покупатель:</b> <code>{payment_request.user_id}</code> {escape_html(username)}\n"
        f"<b>Лот:</b> <code>{payment_request.lot_id}</code> {escape_html(lot_title)}\n"
        f"<b>Количество:</b> <code>{payment_request.quantity}</code>\n"
        f"<b>Сумма:</b> <code>{format_money(payment_request.amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
        f"<b>Ссылка:</b> <code>{escape_html(payment_request.link)}</code>\n"
        f"<b>Invoice ID:</b> <code>{escape_html(payment_request.invoice_id or '-')}</code>\n"
        f"<b>Invoice Status:</b> <code>{escape_html(payment_request.invoice_status or '-')}</code>\n"
        f"<b>Статус:</b> <code>{escape_html(payment_request.status)}</code>"
    )


async def notify_admins_about_payment(
    context: ContextTypes.DEFAULT_TYPE,
    payment_request: PaymentRequest,
    lot: Lot | None,
) -> None:
    text = build_payment_request_text(payment_request, lot)
    for admin_id in ADMIN_USER_IDS:
        if payment_request.proof_type == "photo":
            await context.bot.send_photo(
                chat_id=admin_id,
                photo=payment_request.proof_file_id,
                caption=truncate_text(
                    f"Оплата #{payment_request.id}\nЛот {payment_request.lot_id}\n"
                    f"Количество: {payment_request.quantity}\n"
                    f"Сумма: {format_money(payment_request.amount)} {PAYMENT_CURRENCY}",
                    900,
                ),
                reply_markup=payment_request_markup(payment_request.id),
            )
            await context.bot.send_message(
                chat_id=admin_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )


def build_topup_text(topup: WalletTopUp) -> str:
    username = f"@{topup.username}" if topup.username else "без username"
    return (
        f"<b>Пополнение #{topup.id}</b>\n"
        f"<b>Пользователь:</b> <code>{topup.user_id}</code> {escape_html(username)}\n"
        f"<b>Сумма:</b> <code>{format_money(topup.amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
        f"<b>Способ:</b> <code>{escape_html(topup.method)}</code>\n"
        f"<b>Invoice ID:</b> <code>{escape_html(topup.invoice_id or '-')}</code>\n"
        f"<b>Invoice Status:</b> <code>{escape_html(topup.invoice_status or '-')}</code>\n"
        f"<b>Статус:</b> <code>{escape_html(topup.status)}</code>"
    )


async def notify_admins_about_topup(
    context: ContextTypes.DEFAULT_TYPE,
    topup: WalletTopUp,
) -> None:
    text = build_topup_text(topup)
    for admin_id in ADMIN_USER_IDS:
        if topup.proof_type == "photo":
            await context.bot.send_photo(
                chat_id=admin_id,
                photo=topup.proof_file_id,
                caption=truncate_text(
                    f"Пополнение #{topup.id}\nСумма: {format_money(topup.amount)} {PAYMENT_CURRENCY}",
                    900,
                ),
                reply_markup=wallet_topup_request_markup(topup.id),
            )
        elif topup.proof_file_id:
            await context.bot.send_document(
                chat_id=admin_id,
                document=topup.proof_file_id,
                caption=truncate_text(
                    f"Пополнение #{topup.id}\nСумма: {format_money(topup.amount)} {PAYMENT_CURRENCY}",
                    900,
                ),
                reply_markup=wallet_topup_request_markup(topup.id),
            )
        else:
            await context.bot.send_message(
                chat_id=admin_id,
                text=f"Новое пополнение #{topup.id}",
                reply_markup=wallet_topup_request_markup(topup.id),
            )
        await context.bot.send_message(chat_id=admin_id, text=text, parse_mode=ParseMode.HTML)


async def fulfill_lot_order(
    context_or_app: ContextTypes.DEFAULT_TYPE | Application,
    user_id: int,
    username: str,
    lot: Lot,
    link: str,
    quantity: int,
) -> int:
    response = await twiboost.create_order(lot.service_id, link, quantity)
    order_id = response.get("order") or response.get("id")
    if not order_id:
        raise TwiboostAPIError(f"API не вернуло ID заказа: {response}")
    db.save_order(
        user_id=user_id,
        username=username,
        lot_id=lot.id,
        service_id=lot.service_id,
        link=link,
        quantity=quantity,
        twiboost_order_id=int(order_id),
        status_payload=response,
    )
    return int(order_id)
    """
        else:
            await context.bot.send_document(
                chat_id=admin_id,
                document=payment_request.proof_file_id,
                caption=truncate_text(
                    f"Оплата #{payment_request.id}\nЛот {payment_request.lot_id}\n"
                    f"Количество: {payment_request.quantity}\n"
                    f"Сумма: {format_money(payment_request.amount)} {PAYMENT_CURRENCY}",
                    900,
                ),
                reply_markup=payment_request_markup(payment_request.id),
            )
            await context.bot.send_message(
                chat_id=admin_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )


    """

async def start_card_payment(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    lot: Lot,
    buy_state: dict[str, Any],
) -> None:
    quantity = int(buy_state.get("quantity", 0))
    amount = float(buy_state.get("amount", 0))
    link = str(buy_state.get("link", "")).strip()
    if quantity <= 0 or amount <= 0 or not link:
        clear_pending_buy(context)
        await reply_html(update, "Покупка сброшена. Нажмите Купить еще раз.")
        return

    buy_state["step"] = "proof"
    payment_lines = [
        f"<b>Лот:</b> <code>{lot.id}</code>",
        f"<b>Количество:</b> <code>{quantity}</code>",
        f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>",
        f"<b>Карта:</b> <code>{escape_html(PAYMENT_CARD_NUMBER)}</code>",
    ]
    if PAYMENT_BANK_NAME:
        payment_lines.append(f"<b>Банк:</b> <code>{escape_html(PAYMENT_BANK_NAME)}</code>")
    payment_lines.append("")
    payment_lines.append("После оплаты отправьте скриншот одним сообщением.")
    await reply_html(update, "\n".join(payment_lines), reply_markup=buy_flow_markup())


async def start_crypto_payment(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    lot: Lot,
    buy_state: dict[str, Any],
) -> None:
    quantity = int(buy_state.get("quantity", 0))
    amount = float(buy_state.get("amount", 0))
    link = str(buy_state.get("link", "")).strip()
    user = update.effective_user
    if quantity <= 0 or amount <= 0 or not link:
        clear_pending_buy(context)
        await reply_html(update, "Покупка сброшена. Нажмите Купить еще раз.")
        return

    description = f"{lot.title} x {quantity}"
    payload = f"lot:{lot.id}:user:{user.id if user else 0}"
    invoice = await crypto_pay.create_invoice(
        amount=amount,
        description=description,
        payload=payload,
    )
    payment_request_id = db.create_payment_request(
        user_id=user.id if user else 0,
        username=user.username if user else "",
        lot_id=lot.id,
        link=link,
        quantity=quantity,
        amount=amount,
        proof_file_id="",
        proof_type="crypto_invoice",
        invoice_id=int(invoice.get("invoice_id")) if invoice.get("invoice_id") is not None else None,
        invoice_url=str(invoice.get("bot_invoice_url") or ""),
        invoice_status=str(invoice.get("status") or "active"),
        status="invoice_active",
    )
    clear_pending_buy(context)
    await reply_html(
        update,
        (
            f"<b>Счет создан.</b>\n"
            f"<b>Лот:</b> <code>{lot.id}</code>\n"
            f"<b>Количество:</b> <code>{quantity}</code>\n"
            f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(CRYPTO_PAY_FIAT)}</code>\n"
            "Оплатите счет через кнопку ниже. После оплаты заказ создастся автоматически."
        ),
        reply_markup=crypto_invoice_markup(
            payment_request_id,
            str(invoice.get("bot_invoice_url") or ""),
        ),
    )


async def start_wallet_payment(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    lot: Lot,
    buy_state: dict[str, Any],
) -> None:
    quantity = int(buy_state.get("quantity", 0))
    amount = float(buy_state.get("amount", 0))
    link = str(buy_state.get("link", "")).strip()
    user = update.effective_user
    if user is None or quantity <= 0 or amount <= 0 or not link:
        clear_pending_buy(context)
        await reply_html(update, "Покупка сброшена. Нажмите Купить еще раз.")
        return

    balance = db.get_user_balance(user.id)
    if balance + 1e-9 < amount:
        await reply_html(
            update,
            (
                "На балансе недостаточно средств.\n"
                f"Сейчас: <code>{format_money(balance)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
                f"Нужно: <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>"
            ),
            reply_markup=payment_method_markup(include_balance=False),
        )
        return

    db.adjust_user_balance(user.id, get_display_username(user), -amount)
    order_id = await fulfill_lot_order(
        context,
        user.id,
        get_display_username(user),
        lot,
        link,
        quantity,
    )
    clear_pending_buy(context)
    new_balance = db.get_user_balance(user.id)
    await reply_html(
        update,
        (
            "✅ <b>Заказ оплачен с баланса.</b>\n"
            f"<b>ID:</b> <code>{order_id}</code>\n"
            f"<b>Списано:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
            f"<b>Остаток:</b> <code>{format_money(new_balance)} {escape_html(PAYMENT_CURRENCY)}</code>"
        ),
        reply_markup=main_menu_markup(is_admin(user.id)),
    )


async def wallet_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None:
        return
    balance = db.get_user_balance(user.id)
    await reply_html(update, build_wallet_text(user.id, balance), reply_markup=wallet_menu_markup())


async def begin_wallet_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_prompt_state(context)
    clear_pending_buy(context)
    context.user_data[WALLET_TOPUP_KEY] = {"step": "amount"}
    await reply_html(
        update,
        (
            "💰 <b>Пополнение баланса</b>\n"
            "Отправьте сумму пополнения одним сообщением.\n"
            "Пример: <code>300</code> или <code>499.90</code>"
        ),
        reply_markup=cancel_only_markup(),
    )


async def begin_buy_flow(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    lot_id: int,
) -> None:
    lot = db.get_lot(lot_id)
    if not lot or not lot.is_active:
        await reply_html(update, "Лот не найден.")
        return
    if not payment_details_ready():
        await reply_html(update, "Оплата пока не настроена администратором.")
        return

    clear_prompt_state(context)
    context.user_data[BUY_LOT_KEY] = {"lot_id": lot_id, "step": "quantity"}
    await reply_html(
        update,
        (
            f"Вы выбрали лот <code>{lot.id}</code>.\n"
            f"Название: <b>{escape_html(lot.title)}</b>\n"
            f"Мин. количество: <code>{lot.quantity}</code>\n"
            f"Цена за 1 шт: <code>{format_money(lot.price)} {escape_html(PAYMENT_CURRENCY)}</code>\n\n"
            "Отправьте нужное количество одним сообщением."
        ),
        reply_markup=buy_flow_markup(),
    )


@admin_only
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_html(
        update,
        (
            "<b>Админ-панель</b>\n"
            "Основные действия вынесены на кнопки ниже.\n\n"
            "Команды тоже остаются рабочими:\n"
            "/addlot, /managelots, /services, /balance, /order,\n"
            "/status, /statuses, /refill, /cancelorder, /cancel"
        ),
        reply_markup=admin_menu_markup(),
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    is_admin_user = is_admin(update.effective_user.id if update.effective_user else None)
    text = (
        "Выберите действие через кнопки ниже."
    )
    if is_admin_user:
        text += "\n\nДля админа доступна отдельная кнопочная панель."
    await reply_html(update, text, reply_markup=main_menu_markup(is_admin_user))


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_command(update, context)


@admin_only
async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    balance = await twiboost.get_balance()
    await reply_html(
        update,
        (
            f"<b>Баланс:</b> <code>{escape_html(balance.get('balance', '0'))}</code>\n"
            f"<b>Валюта:</b> <code>{escape_html(balance.get('currency', 'RUB'))}</code>"
        ),
    )


@admin_only
async def services_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = parse_services_query(context.args)
    services = await twiboost.get_services()
    filtered = filter_services(services, query)

    if not filtered:
        await reply_html(update, "Ничего не найдено. Попробуйте другой ID или часть названия.")
        return

    shown = filtered[:MAX_SERVICE_RESULTS]
    blocks = [format_service(service) for service in shown]
    prefix = f"<b>Найдено:</b> <code>{len(filtered)}</code>"
    if len(filtered) > len(shown):
        prefix += f"\n<b>Показано:</b> <code>{len(shown)}</code> из <code>{len(filtered)}</code>"
    if query:
        prefix += f"\n<b>Фильтр:</b> <code>{escape_html(query)}</code>"
    await reply_html(update, prefix + "\n\n" + "\n\n".join(blocks))


@admin_only
async def order_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    service_id, link, quantity = parse_order_args(context.args)
    response = await twiboost.create_order(service_id, link, quantity)
    order_id = response.get("order") or response.get("id")
    if not order_id:
        raise TwiboostAPIError(f"API не вернуло ID заказа: {response}")

    user = update.effective_user
    local_id = db.save_order(
        user_id=user.id if user else 0,
        username=user.username or "",
        lot_id=None,
        service_id=service_id,
        link=link,
        quantity=quantity,
        twiboost_order_id=int(order_id),
        status_payload=response,
    )
    await reply_html(
        update,
        (
            "<b>Заказ создан.</b>\n"
            f"<b>Локальный ID:</b> <code>{local_id}</code>\n"
            f"<b>ID:</b> <code>{escape_html(order_id)}</code>\n"
            f"<b>Услуга:</b> <code>{service_id}</code>\n"
            f"<b>Ссылка:</b> <code>{escape_html(link)}</code>\n"
            f"<b>Количество:</b> <code>{quantity}</code>"
        ),
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    order_id = parse_order_id_arg(context.args, "Использование: /status <order_id>")
    status_payload = await twiboost.get_order_status(order_id)
    db.update_status(order_id, status_payload)
    await reply_html(update, format_status(order_id, status_payload))


@admin_only
async def statuses_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    order_ids = parse_order_ids_arg(context.args)
    statuses_payload = await twiboost.get_orders_status(order_ids)
    for order_id in order_ids:
        order_data = statuses_payload.get(str(order_id))
        if isinstance(order_data, dict):
            db.update_status(order_id, order_data)
    await reply_html(update, format_multi_status(statuses_payload))


@admin_only
async def refill_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    order_id = parse_order_id_arg(context.args, "Использование: /refill <order_id>")
    refill_payload = await twiboost.refill_order(order_id)
    refill_id = refill_payload.get("refill")
    await reply_html(
        update,
        (
            f"<b>Рефилл создан.</b>\n"
            f"<b>Заказ:</b> <code>{order_id}</code>\n"
            f"<b>Refill:</b> <code>{escape_html(refill_id)}</code>"
        ),
    )


@admin_only
async def cancelorder_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    order_id = parse_order_id_arg(
        context.args,
        "Использование: /cancelorder <order_id>",
    )
    cancel_payload = await twiboost.cancel_order(order_id)
    await reply_html(
        update,
        (
            f"<b>Отмена заказа отправлена.</b>\n"
            f"<b>Заказ:</b> <code>{order_id}</code>\n"
            f"<b>Ответ API:</b> <code>{escape_html(cancel_payload.get('ok', False))}</code>"
        ),
    )


async def myorders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    orders = db.list_recent_orders(user.id if user else None)
    if not orders:
        await reply_html(
            update,
            "Локально сохраненных заказов пока нет.",
            reply_markup=main_menu_markup(is_admin(user.id if user else None)),
        )
        return

    blocks = []
    for order in orders:
        lot_part = f"<b>Лот:</b> <code>{order.lot_id}</code>\n" if order.lot_id else ""
        blocks.append(
            (
                f"{lot_part}"
                f"<b>Локальный ID:</b> <code>{order.id}</code>\n"
                f"<b>ID:</b> <code>{order.twiboost_order_id}</code>\n"
                f"<b>Услуга:</b> <code>{order.service_id}</code>\n"
                f"<b>Количество:</b> <code>{order.quantity}</code>\n"
                f"<b>Ссылка:</b> <code>{escape_html(order.link)}</code>\n"
                f"<b>Создан:</b> <code>{escape_html(order.created_at)}</code>"
            )
        )
    await reply_html(
        update,
        "\n\n".join(blocks),
        reply_markup=main_menu_markup(is_admin(user.id if user else None)),
    )


async def wallet_overview_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await wallet_command(update, context)


async def catalog_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lots = db.list_lots(active_only=True, limit=CATALOG_LIMIT)
    if not lots:
        await reply_html(
            update,
            "Лоты пока не добавлены.",
            reply_markup=main_menu_markup(
                is_admin(update.effective_user.id if update.effective_user else None)
            ),
        )
        return

    await reply_html(
        update,
        f"<b>Активных лотов:</b> <code>{len(lots)}</code>",
        reply_markup=main_menu_markup(
            is_admin(update.effective_user.id if update.effective_user else None)
        ),
    )
    for lot in lots:
        await send_lot_card(
            context,
            update.effective_chat.id,
            lot,
            admin_view=is_admin(update.effective_user.id if update.effective_user else None),
        )


async def lot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        raise ValueError("Использование: /lot <lot_id>")
    lot = db.get_lot(int(context.args[0]))
    if not lot:
        await reply_html(update, "Лот не найден.")
        return
    await send_lot_card(
        context,
        update.effective_chat.id,
        lot,
        admin_view=is_admin(update.effective_user.id if update.effective_user else None),
    )


async def buy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        raise ValueError("Использование: /buy <lot_id>")
    await begin_buy_flow(update, context, int(context.args[0]))


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Добавить много", callback_data="menu:bulk_import"),
            ],
            [
                InlineKeyboardButton("Добавить весь сайт", callback_data="menu:bulk_import_all"),
            ],
            [
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
            ],
            [
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
            ],
            [
                InlineKeyboardButton("Разделы", callback_data="menu:catalog_admin"),
                InlineKeyboardButton("Оформление", callback_data="menu:appearance"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


@admin_only
async def addlot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_pending_buy(context)
    clear_prompt_state(context)
    context.user_data[LOT_WIZARD_KEY] = {"step": "title"}
    await reply_html(
        update,
        (
            "Создание лота.\n"
            "Шаг 1/6: отправьте <b>название</b> лота.\n"
            "Для отмены используйте /cancel."
        ),
        reply_markup=cancel_only_markup(),
    )


@admin_only
async def managelots_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lots = db.list_lots(active_only=False, limit=CATALOG_LIMIT)
    if not lots:
        await reply_html(update, "Лотов пока нет.")
        return

    for lot in lots:
        await send_lot_card(context, update.effective_chat.id, lot, admin_view=True)


@admin_only
async def payments_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    payments = db.list_payment_requests(status="pending", limit=20)
    payments += db.list_payment_requests(status="invoice_active", limit=20)
    if not payments:
        await reply_html(
            update,
            "Новых заявок на оплату нет.",
            reply_markup=admin_menu_markup(),
        )
        return

    await reply_html(
        update,
        f"<b>Заявок на оплату:</b> <code>{len(payments)}</code>",
        reply_markup=admin_menu_markup(),
    )
    for payment in payments:
        lot = db.get_lot(payment.lot_id)
        caption = truncate_text(
            f"Оплата #{payment.id}\nЛот {payment.lot_id}\nКоличество: {payment.quantity}\n"
            f"Сумма: {format_money(payment.amount)} {PAYMENT_CURRENCY}",
            900,
        )
        if payment.proof_type == "photo":
            await context.bot.send_photo(
                chat_id=update.effective_chat.id,
                photo=payment.proof_file_id,
                caption=caption,
                reply_markup=payment_request_markup(payment.id),
            )
        else:
            await context.bot.send_document(
                chat_id=update.effective_chat.id,
                document=payment.proof_file_id,
                caption=caption,
                reply_markup=payment_request_markup(payment.id),
            )
        await reply_html(update, build_payment_request_text(payment, lot))


@admin_only
async def deletelot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        raise ValueError("Использование: /deletelot <lot_id>")
    lot_id = int(context.args[0])
    if not db.delete_lot(lot_id):
        await reply_html(update, "Лот не найден.")
        return
    await reply_html(update, f"Лот <code>{lot_id}</code> удален.")


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    had_state = False
    if LOT_WIZARD_KEY in context.user_data:
        clear_lot_wizard(context)
        had_state = True
    if BUY_LOT_KEY in context.user_data:
        clear_pending_buy(context)
        had_state = True
    if PROMPT_KEY in context.user_data:
        clear_prompt_state(context)
        had_state = True
    if had_state:
        await reply_html(
            update,
            "Текущий ввод отменен.",
            reply_markup=main_menu_markup(
                is_admin(update.effective_user.id if update.effective_user else None)
            ),
        )
    else:
        await reply_html(
            update,
            "Активных действий нет.",
            reply_markup=main_menu_markup(
                is_admin(update.effective_user.id if update.effective_user else None)
            ),
        )


async def begin_prompt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    action: str,
    text: str,
) -> None:
    clear_lot_wizard(context)
    clear_pending_buy(context)
    set_prompt_state(context, action)
    await reply_html(update, text, reply_markup=cancel_only_markup())


async def handle_prompt_text_legacy(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    prompt_state: dict[str, Any],
) -> None:
    if update.message is None or not update.message.text:
        return

    action = prompt_state.get("action")
    text = update.message.text.strip()

    if action == "services_query":
        clear_prompt_state(context)
        services = await twiboost.get_services()
        filtered = filter_services(services, text.lower())
        if not filtered:
            await reply_html(update, "Ничего не найдено.", reply_markup=admin_menu_markup())
            return
        shown = filtered[:MAX_SERVICE_RESULTS]
        blocks = [format_service(service) for service in shown]
        prefix = f"<b>Найдено:</b> <code>{len(filtered)}</code>"
        if len(filtered) > len(shown):
            prefix += f"\n<b>Показано:</b> <code>{len(shown)}</code> из <code>{len(filtered)}</code>"
        await reply_html(
            update,
            prefix + "\n\n" + "\n\n".join(blocks),
            reply_markup=admin_menu_markup(),
        )
        return

    if action == "status_single":
        clear_prompt_state(context)
        order_id = int(text)
        status_payload = await twiboost.get_order_status(order_id)
        db.update_status(order_id, status_payload)
        await reply_html(update, format_status(order_id, status_payload), reply_markup=order_tools_markup())
        return

    if action == "statuses_multi":
        clear_prompt_state(context)
        order_ids = parse_order_ids_arg([text])
        statuses_payload = await twiboost.get_orders_status(order_ids)
        for order_id in order_ids:
            order_data = statuses_payload.get(str(order_id))
            if isinstance(order_data, dict):
                db.update_status(order_id, order_data)
        await reply_html(update, format_multi_status(statuses_payload), reply_markup=order_tools_markup())
        return

    if action == "refill":
        clear_prompt_state(context)
        order_id = int(text)
        refill_payload = await twiboost.refill_order(order_id)
        await reply_html(
            update,
            (
                f"<b>Рефилл создан.</b>\n"
                f"<b>Заказ:</b> <code>{order_id}</code>\n"
                f"<b>Refill:</b> <code>{escape_html(refill_payload.get('refill'))}</code>"
            ),
            reply_markup=order_tools_markup(),
        )
        return

    if action == "cancelorder":
        clear_prompt_state(context)
        order_id = int(text)
        cancel_payload = await twiboost.cancel_order(order_id)
        await reply_html(
            update,
            (
                f"<b>Отмена заказа отправлена.</b>\n"
                f"<b>Заказ:</b> <code>{order_id}</code>\n"
                f"<b>Ответ API:</b> <code>{escape_html(cancel_payload.get('ok', False))}</code>"
            ),
            reply_markup=order_tools_markup(),
        )
        return


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return

    await query.answer()
    data = query.data or ""

    if data == "menu:main":
        await start_command(update, context)
        return

    if data == "menu:catalog":
        await catalog_command(update, context)
        return

    if data == "menu:myorders":
        await myorders_command(update, context)
        return

    if data == "menu:wallet":
        await wallet_command(update, context)
        return

    if data == "menu:admin":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await admin_command(update, context)
        return

    if data == "menu:addlot":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await addlot_command(update, context)
        return

    if data == "menu:managelots":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await managelots_command(update, context)
        return

    if data == "menu:balance":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await balance_command(update, context)
        return

    if data == "menu:orders":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await reply_html(
            update,
            "<b>Инструменты заказов</b>\nВыберите действие:",
            reply_markup=order_tools_markup(),
        )
        return

    if data == "menu:payments":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await payments_command(update, context)
        return

    if data == "prompt:services_query":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "services_query",
            "Введите ID услуги, категорию или часть названия для поиска.",
        )
        return

    if data == "prompt:status_single":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "status_single",
            "Введите ID заказа для проверки статуса.",
        )
        return

    if data == "prompt:statuses_multi":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "statuses_multi",
            "Введите несколько ID через запятую. Пример: <code>101,102,103</code>",
        )
        return

    if data == "prompt:refill":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "refill",
            "Введите ID заказа для рефилла.",
        )
        return

    if data == "prompt:cancelorder":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "cancelorder",
            "Введите ID заказа для отмены.",
        )
        return

    if data == "wizard:skip_photo":
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        wizard = context.user_data.get(LOT_WIZARD_KEY)
        if not wizard or wizard.get("step") != "photo":
            await query.answer("Сейчас фото не ожидается", show_alert=True)
            return
        wizard["photo_file_id"] = ""
        wizard["step"] = "service_id"
        await reply_html(
            update,
            "Шаг 4/6: отправьте ID услуги Twiboost.",
            reply_markup=cancel_only_markup(),
        )
        return

    if data == "state:cancel":
        clear_lot_wizard(context)
        clear_pending_buy(context)
        clear_prompt_state(context)
        await reply_html(
            update,
            "Текущее действие отменено.",
            reply_markup=main_menu_markup(is_admin(query.from_user.id)),
        )
        return

    if data.startswith("paymethod:"):
        buy_state = context.user_data.get(BUY_LOT_KEY)
        if not isinstance(buy_state, dict):
            await query.answer("Покупка не найдена", show_alert=True)
            return
        lot_id = int(buy_state.get("lot_id", 0))
        lot = db.get_lot(lot_id)
        if not lot:
            clear_pending_buy(context)
            await query.message.reply_text("Лот не найден.")
            return
        method = data.split(":", 1)[1]
        if method == "card":
            if not card_payment_ready():
                await query.answer("Оплата картой не настроена", show_alert=True)
                return
            await start_card_payment(update, context, lot, buy_state)
            return
        if method == "crypto":
            if not crypto_payment_ready():
                await query.answer("Crypto Bot не настроен", show_alert=True)
                return
            await start_crypto_payment(update, context, lot, buy_state)
            return

    if data.startswith("checkpay:"):
        payment_request_id = int(data.split(":", 1)[1])
        payment_request = db.get_payment_request(payment_request_id)
        if payment_request is None or payment_request.user_id != query.from_user.id:
            if not is_admin(query.from_user.id):
                await query.answer("Счет не найден", show_alert=True)
                return
        invoice_status, refreshed = await refresh_crypto_payment_request(context, payment_request_id)
        if refreshed is None:
            await query.message.reply_text("Счет не найден.")
            return
        if refreshed.status == "approved":
            await query.message.reply_text("Оплата уже подтверждена. Заказ создан.")
            return
        if invoice_status == "paid":
            await query.message.reply_text("Оплата найдена. Заказ создается автоматически.")
            return
        if invoice_status in {"expired", "invalid"}:
            await query.message.reply_text("Счет больше не активен. Создайте новый заказ.")
            return
        await query.message.reply_text(
            "Оплата еще не подтверждена сетью. Попробуйте снова через несколько секунд.",
            reply_markup=crypto_invoice_markup(
                payment_request_id,
                refreshed.invoice_url,
            ),
        )
        return

    if data.startswith("buy:"):
        lot_id = int(data.split(":", 1)[1])
        await begin_buy_flow(update, context, lot_id)
        return

    if data.startswith("admin_delete:"):
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        lot_id = int(data.split(":", 1)[1])
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "Подтвердить удаление",
                        callback_data=f"admin_delete_confirm:{lot_id}",
                    )
                ],
                [InlineKeyboardButton("Отмена", callback_data="admin_delete_cancel:0")],
            ]
        )
        await query.message.reply_text(f"Удалить лот #{lot_id}?", reply_markup=keyboard)
        return

    if data.startswith("admin_delete_confirm:"):
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        lot_id = int(data.split(":", 1)[1])
        deleted = db.delete_lot(lot_id)
        await query.message.reply_text(
            f"Лот #{lot_id} удален." if deleted else "Лот уже удален или не найден."
        )
        return

    if data.startswith("admin_delete_cancel:"):
        await query.message.reply_text("Удаление отменено.")
        return

    if data.startswith("payment_approve:"):
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        payment_request_id = int(data.split(":", 1)[1])
        payment_request = db.get_payment_request(payment_request_id)
        if not payment_request or payment_request.status != "pending":
            await query.message.reply_text("Заявка уже обработана или не найдена.")
            return
        lot = db.get_lot(payment_request.lot_id)
        if not lot:
            await query.message.reply_text("Лот не найден, заказ создать нельзя.")
            return
        response = await twiboost.create_order(lot.service_id, payment_request.link, payment_request.quantity)
        order_id = response.get("order") or response.get("id")
        if not order_id:
            raise TwiboostAPIError(f"API не вернуло ID заказа: {response}")
        local_order_id = db.save_order(
            user_id=payment_request.user_id,
            username=payment_request.username,
            lot_id=lot.id,
            service_id=lot.service_id,
            link=payment_request.link,
            quantity=payment_request.quantity,
            twiboost_order_id=int(order_id),
            status_payload=response,
        )
        db.update_payment_request_status(
            payment_request_id,
            status="approved",
            admin_id=query.from_user.id,
            twiboost_order_id=int(order_id),
            local_order_id=local_order_id,
        )
        await query.message.reply_text(
            f"Оплата #{payment_request_id} подтверждена. Заказ #{order_id} создан."
        )
        await context.bot.send_message(
            chat_id=payment_request.user_id,
            text=(
                f"Оплата подтверждена.\n"
                f"Ваш заказ создан.\n"
                f"Lot: {lot.title}\n"
                f"ID: {order_id}\n"
                f"Quantity: {payment_request.quantity}"
            ),
        )
        return

    if data.startswith("payment_reject:"):
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        payment_request_id = int(data.split(":", 1)[1])
        payment_request = db.get_payment_request(payment_request_id)
        if not payment_request or payment_request.status != "pending":
            await query.message.reply_text("Заявка уже обработана или не найдена.")
            return
        db.update_payment_request_status(
            payment_request_id,
            status="rejected",
            admin_id=query.from_user.id,
        )
        await query.message.reply_text(f"Оплата #{payment_request_id} отклонена.")
        await context.bot.send_message(
            chat_id=payment_request.user_id,
            text="Оплата не подтверждена администратором. Если нужно, отправьте новый скриншот оплаты.",
        )
        return


async def handle_buy_message_legacy(update: Update, context: ContextTypes.DEFAULT_TYPE, lot_id: int) -> None:
    if update.message is None or not update.message.text:
        return

    buy_state = context.user_data.get(BUY_LOT_KEY)
    if not isinstance(buy_state, dict):
        clear_pending_buy(context)
        return

    lot = db.get_lot(lot_id)
    if not lot:
        clear_pending_buy(context)
        await reply_html(update, "Лот не найден.")
        return

    step = buy_state.get("step")
    text = update.message.text.strip()

    if step == "quantity":
        if not text.isdigit() or int(text) <= 0:
            await reply_html(update, "Количество должно быть положительным числом.", reply_markup=buy_flow_markup())
            return
        quantity = int(text)
        if quantity < lot.quantity:
            await reply_html(
                update,
                f"Минимальное количество для этого лота: <code>{lot.quantity}</code>.",
                reply_markup=buy_flow_markup(),
            )
            return
        amount = calculate_amount(lot, quantity)
        buy_state["quantity"] = quantity
        buy_state["amount"] = amount
        buy_state["step"] = "link"
        await reply_html(
            update,
            (
                f"<b>Количество:</b> <code>{quantity}</code>\n"
                f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n\n"
                "Теперь отправьте ссылку для заказа."
            ),
            reply_markup=buy_flow_markup(),
        )
        return

    if step == "link":
        quantity = int(buy_state.get("quantity", 0))
        amount = float(buy_state.get("amount", 0))
        if quantity <= 0:
            clear_pending_buy(context)
            await reply_html(update, "Сессия покупки сброшена. Нажмите Купить ещё раз.")
            return
        buy_state["link"] = text
        if CRYPTO_PAY_TOKEN:
            description = f"{lot.title} x {quantity}"
            payload = f"lot:{lot.id}:user:{update.effective_user.id if update.effective_user else 0}"
            invoice = await crypto_pay.create_invoice(
                amount=amount,
                description=description,
                payload=payload,
            )
            payment_request_id = db.create_payment_request(
                user_id=update.effective_user.id if update.effective_user else 0,
                username=update.effective_user.username if update.effective_user else "",
                lot_id=lot.id,
                link=text,
                quantity=quantity,
                amount=amount,
                proof_file_id="",
                proof_type="crypto_invoice",
                invoice_id=int(invoice.get("invoice_id")) if invoice.get("invoice_id") is not None else None,
                invoice_url=str(invoice.get("bot_invoice_url") or ""),
                invoice_status=str(invoice.get("status") or "active"),
                status="invoice_active",
            )
            clear_pending_buy(context)
            await reply_html(
                update,
                (
                    f"<b>Счет создан.</b>\n"
                    f"<b>Лот:</b> <code>{lot.id}</code>\n"
                    f"<b>Количество:</b> <code>{quantity}</code>\n"
                    f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(CRYPTO_PAY_FIAT)}</code>\n"
                    "Оплатите счет через кнопку ниже. После оплаты заказ создастся автоматически."
                ),
                reply_markup=crypto_invoice_markup(
                    payment_request_id,
                    str(invoice.get("bot_invoice_url") or ""),
                ),
            )
            return

        buy_state["step"] = "proof"
        payment_lines = [
            f"<b>Лот:</b> <code>{lot.id}</code>",
            f"<b>Количество:</b> <code>{quantity}</code>",
            f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>",
            f"<b>Карта:</b> <code>{escape_html(PAYMENT_CARD_NUMBER)}</code>",
        ]
        if PAYMENT_CARD_HOLDER:
            payment_lines.append(f"<b>Получатель:</b> <code>{escape_html(PAYMENT_CARD_HOLDER)}</code>")
        if PAYMENT_BANK_NAME:
            payment_lines.append(f"<b>Банк:</b> <code>{escape_html(PAYMENT_BANK_NAME)}</code>")
        if PAYMENT_EXTRA_TEXT:
            payment_lines.append(f"<b>Комментарий:</b> {escape_html(PAYMENT_EXTRA_TEXT)}")
        payment_lines.append("")
        payment_lines.append("После оплаты отправьте скриншот одним сообщением.")
        await reply_html(update, "\n".join(payment_lines), reply_markup=buy_flow_markup())


async def handle_buy_message(update: Update, context: ContextTypes.DEFAULT_TYPE, lot_id: int) -> None:
    if update.message is None or not update.message.text:
        return

    buy_state = context.user_data.get(BUY_LOT_KEY)
    if not isinstance(buy_state, dict):
        clear_pending_buy(context)
        return

    lot = db.get_lot(lot_id)
    if not lot:
        clear_pending_buy(context)
        await reply_html(update, "Лот не найден.")
        return

    step = buy_state.get("step")
    text = update.message.text.strip()

    if step == "quantity":
        if not text.isdigit() or int(text) <= 0:
            await reply_html(update, "Количество должно быть положительным числом.", reply_markup=buy_flow_markup())
            return
        quantity = int(text)
        if quantity < lot.quantity:
            await reply_html(
                update,
                f"Минимальное количество для этого лота: <code>{lot.quantity}</code>.",
                reply_markup=buy_flow_markup(),
            )
            return
        amount = calculate_amount(lot, quantity)
        buy_state["quantity"] = quantity
        buy_state["amount"] = amount
        buy_state["step"] = "link"
        await reply_html(
            update,
            (
                f"<b>Количество:</b> <code>{quantity}</code>\n"
                f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n\n"
                "Теперь отправьте ссылку для заказа."
            ),
            reply_markup=buy_flow_markup(),
        )
        return

    if step == "link":
        if int(buy_state.get("quantity", 0)) <= 0:
            clear_pending_buy(context)
            await reply_html(update, "Сессия покупки сброшена. Нажмите Купить еще раз.")
            return
        buy_state["link"] = text

        if include_balance and (card_payment_ready() or crypto_payment_ready()):
            buy_state["step"] = "payment_method"
            await reply_html(
                update,
                (
                    "<b>Выберите способ оплаты.</b>\n"
                    "Можно оплатить с внутреннего баланса или внешним способом."
                ),
                reply_markup=payment_method_markup(include_balance=True),
            )
            return

        if card_payment_ready() and crypto_payment_ready():
            buy_state["step"] = "payment_method"
            await reply_html(
                update,
                (
                    "<b>Выберите способ оплаты.</b>\n"
                    "После выбора бот покажет реквизиты карты или создаст crypto-счет."
                ),
                reply_markup=payment_method_markup(),
            )
            return

        if crypto_payment_ready():
            await start_crypto_payment(update, context, lot, buy_state)
            return

        if card_payment_ready():
            await start_card_payment(update, context, lot, buy_state)
            return

        clear_pending_buy(context)
        await reply_html(update, "Оплата пока не настроена администратором.")


async def handle_lot_wizard_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    wizard: dict[str, Any],
) -> None:
    if update.message is None or not update.message.text:
        return

    text = update.message.text.strip()
    step = wizard.get("step")

    if step == "title":
        wizard["title"] = text
        wizard["step"] = "subtitle"
        await reply_html(
            update,
            "Шаг 2/6: отправьте описание лота.",
            reply_markup=cancel_only_markup(),
        )
        return

    if step == "description":
        wizard["description"] = text
        wizard["step"] = "photo"
        await reply_html(
            update,
            "Шаг 3/6: отправьте фото лота или напишите <code>skip</code>, если фото не нужно.",
            reply_markup=photo_step_markup(),
        )
        return

    if step == "photo":
        if text.lower() != "skip":
            await reply_html(
                update,
                "Отправьте фото или нажмите кнопку пропуска.",
                reply_markup=photo_step_markup(),
            )
            return
        wizard["photo_file_id"] = ""
        wizard["step"] = "service_id"
        await reply_html(
            update,
            "Шаг 4/5: отправьте ID услуги Twiboost.",
            reply_markup=cancel_only_markup(),
        )
        return

    if step == "service_id":
        if not text.isdigit():
            await reply_html(
                update,
                "ID услуги должен быть числом.",
                reply_markup=cancel_only_markup(),
            )
            return
        wizard["service_id"] = int(text)
        wizard["step"] = "quantity"
        await reply_html(
            update,
            "Шаг 5/6: отправьте минимальное количество для этого лота.",
            reply_markup=cancel_only_markup(),
        )
        return

    if step == "quantity":
        if not text.isdigit() or int(text) <= 0:
            await reply_html(
                update,
                "Количество должно быть положительным числом.",
                reply_markup=cancel_only_markup(),
            )
            return
        wizard["quantity"] = int(text)
        wizard["step"] = "price"
        await reply_html(
            update,
            "Шаг 6/6: отправьте цену за 1 штуку. Пример: <code>1.5</code> или <code>2</code>",
            reply_markup=cancel_only_markup(),
        )
        return

    if step == "price":
        normalized = text.replace(",", ".")
        try:
            price = float(normalized)
        except ValueError:
            await reply_html(
                update,
                "Цена должна быть числом. Пример: <code>150</code> или <code>150.50</code>",
                reply_markup=cancel_only_markup(),
            )
            return
        if price <= 0:
            await reply_html(
                update,
                "Цена должна быть больше нуля.",
                reply_markup=cancel_only_markup(),
            )
            return
        wizard["price"] = price
        lot_id = db.create_lot(
            title=wizard["title"],
            description=wizard["description"],
            photo_file_id=wizard.get("photo_file_id", ""),
            service_id=wizard["service_id"],
            quantity=wizard["quantity"],
            price=wizard["price"],
        )
        clear_lot_wizard(context)
        lot = db.get_lot(lot_id)
        await reply_html(
            update,
            f"Лот <code>{lot_id}</code> создан.",
            reply_markup=admin_menu_markup(),
        )
        if lot:
            await send_lot_card(context, update.effective_chat.id, lot, admin_view=True)


async def handle_lot_wizard_photo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    wizard: dict[str, Any],
) -> None:
    if update.message is None or not update.message.photo:
        return
    if wizard.get("step") != "photo":
        await reply_html(update, "Сейчас фото не ожидается.")
        return

    wizard["photo_file_id"] = update.message.photo[-1].file_id
    wizard["step"] = "service_id"
    await reply_html(
        update,
        "Шаг 4/6: отправьте ID услуги Twiboost.",
        reply_markup=cancel_only_markup(),
    )


async def handle_wallet_topup_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    topup_state: dict[str, Any],
) -> None:
    if update.message is None or not update.message.text:
        return
    user = update.effective_user
    if user is None:
        return

    text = update.message.text.strip().replace(",", ".")
    step = topup_state.get("step")

    if step == "amount":
        try:
            amount = float(text)
        except ValueError:
            await reply_html(update, "Сумма должна быть числом.", reply_markup=cancel_only_markup())
            return
        if amount <= 0:
            await reply_html(update, "Сумма должна быть больше нуля.", reply_markup=cancel_only_markup())
            return
        topup_state["amount"] = round(amount, 2)
        topup_state["step"] = "method"
        await reply_html(
            update,
            (
                f"<b>Сумма пополнения:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
                "Выберите способ оплаты."
            ),
            reply_markup=topup_method_markup(),
        )


async def handle_wallet_topup_proof(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    proof_file_id: str,
    proof_type: str,
) -> None:
    topup_state = context.user_data.get(WALLET_TOPUP_KEY)
    if not isinstance(topup_state, dict) or topup_state.get("step") != "proof":
        await reply_html(update, "Сейчас скрин пополнения не ожидается.")
        return
    user = update.effective_user
    if user is None:
        return
    amount = float(topup_state.get("amount", 0))
    if amount <= 0:
        clear_wallet_topup(context)
        await reply_html(update, "Пополнение сброшено. Начните заново.")
        return
    topup_id = db.create_wallet_topup(
        user_id=user.id,
        username=get_display_username(user),
        amount=amount,
        method="card",
        proof_file_id=proof_file_id,
        proof_type=proof_type,
        status="pending",
    )
    clear_wallet_topup(context)
    topup = db.get_wallet_topup(topup_id)
    if topup:
        await notify_admins_about_topup(context, topup)
    await reply_html(
        update,
        (
            "🧾 <b>Заявка на пополнение отправлена администратору.</b>\n"
            f"<b>Номер:</b> <code>{topup_id}</code>\n"
            f"<b>Сумма:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>"
        ),
        reply_markup=wallet_menu_markup(),
    )


async def handle_payment_proof(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    proof_file_id: str,
    proof_type: str,
) -> None:
    buy_state = context.user_data.get(BUY_LOT_KEY)
    if not isinstance(buy_state, dict) or buy_state.get("step") != "proof":
        await reply_html(update, "Сейчас скрин оплаты не ожидается.")
        return

    lot_id = int(buy_state.get("lot_id", 0))
    lot = db.get_lot(lot_id)
    if not lot:
        clear_pending_buy(context)
        await reply_html(update, "Лот не найден.")
        return

    user = update.effective_user
    quantity = int(buy_state.get("quantity", 0))
    amount = float(buy_state.get("amount", 0))
    link = str(buy_state.get("link", "")).strip()
    if quantity <= 0 or amount <= 0 or not link:
        clear_pending_buy(context)
        await reply_html(update, "Покупка сброшена. Нажмите Купить еще раз.")
        return

    payment_request_id = db.create_payment_request(
        user_id=user.id if user else 0,
        username=user.username or "",
        lot_id=lot.id,
        link=link,
        quantity=quantity,
        amount=amount,
        proof_file_id=proof_file_id,
        proof_type=proof_type,
    )
    clear_pending_buy(context)
    payment_request = db.get_payment_request(payment_request_id)
    if payment_request:
        await notify_admins_about_payment(context, payment_request, lot)

    await reply_html(
        update,
        (
            "<b>Скрин оплаты отправлен админу.</b>\n"
            f"<b>Заявка:</b> <code>{payment_request_id}</code>\n"
            f"<b>Количество:</b> <code>{quantity}</code>\n"
            f"<b>Сумма:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n"
            "После подтверждения заказ создастся автоматически."
        ),
        reply_markup=main_menu_markup(is_admin(user.id if user else None)),
    )


async def fulfill_paid_payment_request(
    bot_owner: ContextTypes.DEFAULT_TYPE | Application,
    payment_request: PaymentRequest,
    invoice_status: str = "paid",
) -> bool:
    if payment_request.status == "approved":
        return True

    lot = db.get_lot(payment_request.lot_id)
    if not lot:
        db.update_payment_request_status(
            payment_request.id,
            status="failed",
            invoice_status=invoice_status,
        )
        return False

    response = await twiboost.create_order(
        lot.service_id,
        payment_request.link,
        payment_request.quantity,
    )
    order_id = response.get("order") or response.get("id")
    if not order_id:
        raise TwiboostAPIError(f"API не вернуло ID заказа: {response}")

    local_order_id = db.save_order(
        user_id=payment_request.user_id,
        username=payment_request.username,
        lot_id=lot.id,
        service_id=lot.service_id,
        link=payment_request.link,
        quantity=payment_request.quantity,
        twiboost_order_id=int(order_id),
        status_payload=response,
    )
    db.update_payment_request_status(
        payment_request.id,
        status="approved",
        twiboost_order_id=int(order_id),
        local_order_id=local_order_id,
        invoice_status=invoice_status,
    )
    bot = bot_owner.bot
    await bot.send_message(
        chat_id=payment_request.user_id,
        text=(
            "Оплата подтверждена.\n"
            f"Ваш заказ создан.\n"
            f"ID: {order_id}\n"
            f"Количество: {payment_request.quantity}"
        ),
    )
    return True


async def fulfill_paid_wallet_topup(
    bot_owner: ContextTypes.DEFAULT_TYPE | Application,
    topup: WalletTopUp,
    invoice_status: str = "paid",
) -> bool:
    if topup.status == "approved":
        return True
    db.adjust_user_balance(topup.user_id, topup.username, topup.amount)
    db.update_wallet_topup_status(topup.id, status="approved", invoice_status=invoice_status)
    bot = bot_owner.bot
    await bot.send_message(
        chat_id=topup.user_id,
        text=(
            "💰 Пополнение зачислено.\n"
            f"Сумма: {format_money(topup.amount)} {PAYMENT_CURRENCY}\n"
            f"Новый баланс: {format_money(db.get_user_balance(topup.user_id))} {PAYMENT_CURRENCY}"
        ),
    )
    return True


async def refresh_crypto_payment_request(
    bot_owner: ContextTypes.DEFAULT_TYPE | Application,
    payment_request_id: int,
) -> tuple[str, PaymentRequest | None]:
    payment_request = db.get_payment_request(payment_request_id)
    if not payment_request or payment_request.invoice_id is None:
        return "missing", payment_request

    invoices = await crypto_pay.get_invoices([payment_request.invoice_id])
    if not invoices:
        return "missing", payment_request

    invoice = invoices[0]
    invoice_status = str(invoice.get("status") or "")
    payment_request = db.get_payment_request(payment_request_id)
    if payment_request is None:
        return invoice_status, None

    if invoice_status == "paid":
        await fulfill_paid_payment_request(bot_owner, payment_request, invoice_status=invoice_status)
    elif invoice_status in {"expired", "invalid"}:
        db.update_payment_request_status(
            payment_request.id,
            status="invoice_expired",
            invoice_status=invoice_status,
        )
    else:
        db.update_payment_request_status(
            payment_request.id,
            status="invoice_active",
            invoice_status=invoice_status,
        )
    return invoice_status, db.get_payment_request(payment_request_id)


async def refresh_crypto_topup(
    bot_owner: ContextTypes.DEFAULT_TYPE | Application,
    topup_id: int,
) -> tuple[str, WalletTopUp | None]:
    topup = db.get_wallet_topup(topup_id)
    if not topup or topup.invoice_id is None:
        return "missing", topup

    invoices = await crypto_pay.get_invoices([topup.invoice_id])
    if not invoices:
        return "missing", topup

    invoice = invoices[0]
    invoice_status = str(invoice.get("status") or "")
    topup = db.get_wallet_topup(topup_id)
    if topup is None:
        return invoice_status, None

    if invoice_status == "paid":
        await fulfill_paid_wallet_topup(bot_owner, topup, invoice_status=invoice_status)
    elif invoice_status in {"expired", "invalid"}:
        db.update_wallet_topup_status(topup.id, status="invoice_expired", invoice_status=invoice_status)
    else:
        db.update_wallet_topup_status(topup.id, status="invoice_active", invoice_status=invoice_status)
    return invoice_status, db.get_wallet_topup(topup_id)


async def crypto_payment_poller(application: Application) -> None:
    while True:
        try:
            await asyncio.sleep(20)
            if not CRYPTO_PAY_TOKEN:
                continue
            active_requests = db.list_active_crypto_payment_requests(limit=100)
            if not active_requests:
                continue
            for payment_request in active_requests:
                try:
                    await refresh_crypto_payment_request(application, payment_request.id)
                except Exception:
                    logger.exception("Failed to refresh crypto payment %s", payment_request.id)
            for topup in db.list_active_wallet_topups(limit=100):
                try:
                    await refresh_crypto_topup(application, topup.id)
                except Exception:
                    logger.exception("Failed to refresh wallet topup %s", topup.id)
        except asyncio.CancelledError:
            break


async def handle_buy_message_v2(update: Update, context: ContextTypes.DEFAULT_TYPE, lot_id: int) -> None:
    if update.message is None or not update.message.text:
        return

    buy_state = context.user_data.get(BUY_LOT_KEY)
    if not isinstance(buy_state, dict):
        clear_pending_buy(context)
        return

    lot = db.get_lot(lot_id)
    if not lot:
        clear_pending_buy(context)
        await reply_html(update, "Лот не найден.")
        return

    step = buy_state.get("step")
    text = update.message.text.strip()

    if step == "quantity":
        if not text.isdigit() or int(text) <= 0:
            await reply_html(update, "Количество должно быть положительным числом.", reply_markup=buy_flow_markup())
            return
        quantity = int(text)
        if quantity < lot.quantity:
            await reply_html(
                update,
                f"Минимальное количество для этого лота: <code>{lot.quantity}</code>.",
                reply_markup=buy_flow_markup(),
            )
            return
        amount = calculate_amount(lot, quantity)
        buy_state["quantity"] = quantity
        buy_state["amount"] = amount
        buy_state["step"] = "link"
        await reply_html(
            update,
            (
                f"<b>Количество:</b> <code>{quantity}</code>\n"
                f"<b>К оплате:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>\n\n"
                "Теперь отправьте ссылку для заказа."
            ),
            reply_markup=buy_flow_markup(),
        )
        return

    if step == "link":
        user = update.effective_user
        if int(buy_state.get("quantity", 0)) <= 0 or user is None:
            clear_pending_buy(context)
            await reply_html(update, "Сессия покупки сброшена. Нажмите Купить еще раз.")
            return
        buy_state["link"] = text
        amount = float(buy_state.get("amount", 0))
        include_balance = db.get_user_balance(user.id) + 1e-9 >= amount

        if card_payment_ready() and crypto_payment_ready():
            buy_state["step"] = "payment_method"
            await reply_html(
                update,
                (
                    "<b>Выберите способ оплаты.</b>\n"
                    "Можно оплатить картой, через Crypto Bot или с внутреннего баланса."
                ),
                reply_markup=payment_method_markup(include_balance=include_balance),
            )
            return

        if include_balance:
            await start_wallet_payment(update, context, lot, buy_state)
            return
        if crypto_payment_ready():
            await start_crypto_payment(update, context, lot, buy_state)
            return
        if card_payment_ready():
            await start_card_payment(update, context, lot, buy_state)
            return

        clear_pending_buy(context)
        await reply_html(update, "Оплата пока не настроена администратором.")


async def payments_command_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await payments_command(update, context)
    topups = db.list_wallet_topups(status="pending", limit=20) + db.list_wallet_topups(status="invoice_active", limit=20)
    if not topups:
        return
    await reply_html(update, f"<b>Пополнений:</b> <code>{len(topups)}</code>", reply_markup=admin_menu_markup())
    for topup in topups:
        caption = truncate_text(
            f"Пополнение #{topup.id}\nСумма: {format_money(topup.amount)} {PAYMENT_CURRENCY}",
            900,
        )
        if topup.proof_type == "photo":
            await context.bot.send_photo(
                chat_id=update.effective_chat.id,
                photo=topup.proof_file_id,
                caption=caption,
                reply_markup=wallet_topup_request_markup(topup.id),
            )
        elif topup.proof_file_id:
            await context.bot.send_document(
                chat_id=update.effective_chat.id,
                document=topup.proof_file_id,
                caption=caption,
                reply_markup=wallet_topup_request_markup(topup.id),
            )
        await reply_html(update, build_topup_text(topup))


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
            ],
            [
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
            ],
            [InlineKeyboardButton("Заказы", callback_data="menu:orders")],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


@admin_only
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_html(
        update,
        "<b>Админ-панель</b>\nВыберите действие через кнопки ниже.",
        reply_markup=admin_menu_markup(),
    )


async def callback_handler_v3_base(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    data = query.data or ""

    if data == "user:status":
        await query.answer()
        await begin_prompt(
            update,
            context,
            "status_single",
            "Введите ID заказа, чтобы проверить, пришли ли рефералы или другое выполнение.",
        )
        return

    if data == "wallet:topup":
        await query.answer()
        await begin_wallet_topup(update, context)
        return

    if data == "menu:appearance":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await reply_html(
            update,
            "<b>Оформление витрины</b>\nВыберите, что будет показываться в старте и каталоге.",
            reply_markup=appearance_menu_markup(),
        )
        return

    if data.startswith("appearance:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        media_kind = data.split(":", 1)[1]
        context.user_data[SHOP_APPEARANCE_KEY] = {"step": "media", "media_kind": media_kind}
        if media_kind == "photo":
            await reply_html(update, "Отправьте фото магазина одним сообщением.", reply_markup=cancel_only_markup())
        else:
            await reply_html(update, "Отправьте стикер магазина одним сообщением.", reply_markup=cancel_only_markup())
        return

    if data == "menu:catalog_admin":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await reply_html(update, "<b>Разделы каталога</b>\nУправляйте разделами и подразделами.", reply_markup=categories_menu_markup())
        return

    if data == "menu:bulk_import":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await open_bulk_import_menu(update, context)
        return

    if data == "menu:bulk_import_all":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        services = await twiboost.get_services()
        tree = build_twiboost_import_tree(services)
        imported, skipped = import_twiboost_tree(tree)
        clear_bulk_import(context)
        total = imported + skipped
        await reply_html(
            update,
            (
                "<b>Полный импорт сайта завершен</b>\n"
                f"<b>Всего услуг:</b> <code>{total}</code>\n"
                f"<b>Добавлено:</b> <code>{imported}</code>\n"
                f"<b>Пропущено:</b> <code>{skipped}</code>\n"
                f"<b>Наценка:</b> <code>{format_money(get_bulk_markup())}</code> за 1 шт.\n\n"
                "Разделы и подразделы были созданы автоматически, а существующие использованы повторно."
            ),
            reply_markup=admin_menu_markup(),
        )
        return

    if data == "menu:bulk_markup":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(
            update,
            context,
            "bulk_markup_value",
            (
                "<b>Наценка для лотов</b>\n"
                f"<b>Сейчас:</b> <code>{format_money(get_bulk_markup())}</code> за 1 шт.\n\n"
                "Введите новое значение, например <code>0.05</code>."
            ),
        )
        return

    if data.startswith("bulk_platform:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        bulk_state = context.user_data.get(BULK_IMPORT_KEY)
        tree = bulk_state.get("tree") if isinstance(bulk_state, dict) else None
        if not isinstance(tree, list):
            await open_bulk_import_menu(update, context)
            return
        platform_index = int(data.split(":", 1)[1])
        if platform_index < 0 or platform_index >= len(tree):
            await query.answer("Раздел не найден", show_alert=True)
            return
        platform = tree[platform_index]
        await reply_html(
            update,
            f"<b>{escape_html(platform['name'])}</b>\nВыберите подраздел Twiboost для массового импорта.",
            reply_markup=bulk_groups_markup(platform_index, platform),
        )
        return

    if data.startswith("bulk_group:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        bulk_state = context.user_data.get(BULK_IMPORT_KEY)
        tree = bulk_state.get("tree") if isinstance(bulk_state, dict) else None
        if not isinstance(tree, list):
            await open_bulk_import_menu(update, context)
            return
        _, platform_raw, group_raw = data.split(":")
        platform_index = int(platform_raw)
        group_index = int(group_raw)
        if platform_index < 0 or platform_index >= len(tree):
            await query.answer("Раздел не найден", show_alert=True)
            return
        platform = tree[platform_index]
        groups = platform.get("groups") or []
        if group_index < 0 or group_index >= len(groups):
            await query.answer("Подраздел не найден", show_alert=True)
            return
        group = groups[group_index]
        imported, skipped = import_twiboost_group(platform["name"], group["name"], group["services"])
        clear_bulk_import(context)
        await reply_html(
            update,
            (
                "<b>Импорт завершен</b>\n"
                f"<b>Раздел:</b> {escape_html(platform['name'])}\n"
                f"<b>Подраздел:</b> {escape_html(group['name'])}\n"
                f"<b>Добавлено:</b> <code>{imported}</code>\n"
                f"<b>Пропущено:</b> <code>{skipped}</code>\n"
                f"<b>Наценка:</b> <code>{format_money(get_bulk_markup())}</code> за 1 шт."
            ),
            reply_markup=admin_menu_markup(),
        )
        return

    if data.startswith("bulk_all:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        bulk_state = context.user_data.get(BULK_IMPORT_KEY)
        tree = bulk_state.get("tree") if isinstance(bulk_state, dict) else None
        if not isinstance(tree, list):
            await open_bulk_import_menu(update, context)
            return
        platform_index = int(data.split(":", 1)[1])
        if platform_index < 0 or platform_index >= len(tree):
            await query.answer("Раздел не найден", show_alert=True)
            return
        platform = tree[platform_index]
        imported, skipped = import_twiboost_platform(platform["name"], list(platform.get("groups") or []))
        clear_bulk_import(context)
        total = imported + skipped
        await reply_html(
            update,
            (
                "<b>Полный импорт завершен</b>\n"
                f"<b>Раздел:</b> {escape_html(platform['name'])}\n"
                f"<b>Всего услуг:</b> <code>{total}</code>\n"
                f"<b>Добавлено:</b> <code>{imported}</code>\n"
                f"<b>Пропущено:</b> <code>{skipped}</code>\n"
                f"<b>Наценка:</b> <code>{format_money(get_bulk_markup())}</code> за 1 шт."
            ),
            reply_markup=admin_menu_markup(),
        )
        return

    if data == "catalog_admin:add_category":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await begin_prompt(update, context, "catalog_add_category", "Введите название нового раздела. Например: <code>TikTok</code>")
        return

    if data == "catalog_admin:add_subcategory":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        categories = db.list_categories()
        if not categories:
            await reply_html(update, "Сначала создайте раздел.", reply_markup=admin_menu_markup())
            return
        context.user_data[PROMPT_KEY] = {"action": "catalog_pick_parent"}
        await reply_html(update, "Выберите раздел для нового подраздела.", reply_markup=category_picker_markup("catalog_parent", categories))
        return

    if data.startswith("catalog_parent:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        category_id = int(data.split(":", 1)[1])
        context.user_data[PROMPT_KEY] = {"action": "catalog_add_subcategory", "category_id": category_id}
        category = db.get_category(category_id)
        await reply_html(update, f"Введите название подраздела для раздела <b>{escape_html(category.name if category else '')}</b>.", reply_markup=cancel_only_markup())
        return

    if data.startswith("lotwizard_category:"):
        await query.answer()
        wizard = context.user_data.get(LOT_WIZARD_KEY)
        if not isinstance(wizard, dict):
            return
        category_id = int(data.split(":", 1)[1])
        wizard["category_id"] = category_id
        subcategories = db.list_subcategories(category_id)
        if subcategories:
            wizard["step"] = "subcategory"
            await reply_html(update, "Выберите подраздел для лота.", reply_markup=subcategory_picker_markup("lotwizard_subcategory", subcategories))
            return
        wizard["subcategory_id"] = None
        await finalize_lot_creation(update, context, wizard)
        return

    if data.startswith("lotwizard_subcategory:"):
        await query.answer()
        wizard = context.user_data.get(LOT_WIZARD_KEY)
        if not isinstance(wizard, dict):
            return
        wizard["subcategory_id"] = int(data.split(":", 1)[1])
        await finalize_lot_creation(update, context, wizard)
        return

    if data.startswith("catalog_section:"):
        await query.answer()
        category_id = int(data.split(":", 1)[1])
        subcategories = db.list_subcategories(category_id)
        if subcategories:
            await reply_html(update, "<b>Выберите подраздел.</b>", reply_markup=catalog_subsections_markup(category_id, subcategories))
            return
        lots = db.list_lots(active_only=True, limit=CATALOG_LIMIT, category_id=category_id)
        if not lots:
            await reply_html(update, "В этом разделе пока нет лотов.", reply_markup=catalog_sections_markup(db.list_categories()))
            return
        for lot in lots:
            await send_lot_card(context, update.effective_chat.id, lot, admin_view=is_admin(query.from_user.id))
        return

    if data.startswith("catalog_subsection:"):
        await query.answer()
        parts = data.split(":")
        category_id = int(parts[1])
        subcategory_id = int(parts[2])
        lots = db.list_lots(active_only=True, limit=CATALOG_LIMIT, category_id=category_id, subcategory_id=subcategory_id)
        if not lots:
            await reply_html(update, "В этом подразделе пока нет лотов.", reply_markup=catalog_subsections_markup(category_id, db.list_subcategories(category_id)))
            return
        for lot in lots:
            await send_lot_card(context, update.effective_chat.id, lot, admin_view=is_admin(query.from_user.id))
        return

    if data.startswith("topupmethod:"):
        await query.answer()
        topup_state = context.user_data.get(WALLET_TOPUP_KEY)
        if not isinstance(topup_state, dict):
            await query.answer("Пополнение не найдено", show_alert=True)
            return
        amount = float(topup_state.get("amount", 0))
        if amount <= 0:
            clear_wallet_topup(context)
            await query.message.reply_text("Пополнение сброшено. Начните заново.")
            return
        method = data.split(":", 1)[1]
        if method == "card":
            if not card_payment_ready():
                await query.answer("Оплата картой не настроена", show_alert=True)
                return
            topup_state["step"] = "proof"
            lines = [
                "💰 <b>Пополнение баланса</b>",
                f"<b>Сумма:</b> <code>{format_money(amount)} {escape_html(PAYMENT_CURRENCY)}</code>",
                f"<b>Карта:</b> <code>{escape_html(PAYMENT_CARD_NUMBER)}</code>",
            ]
            if PAYMENT_BANK_NAME:
                lines.append(f"<b>Банк:</b> <code>{escape_html(PAYMENT_BANK_NAME)}</code>")
            lines.append("")
            lines.append("После оплаты отправьте скриншот одним сообщением.")
            await reply_html(update, "\n".join(lines), reply_markup=cancel_only_markup())
            return
        if method == "crypto":
            if not crypto_payment_ready():
                await query.answer("Crypto Bot не настроен", show_alert=True)
                return
            invoice = await crypto_pay.create_invoice(
                amount=amount,
                description=f"Пополнение баланса {amount:.2f} {PAYMENT_CURRENCY}",
                payload=f"wallet_topup:user:{query.from_user.id}",
            )
            topup_id = db.create_wallet_topup(
                user_id=query.from_user.id,
                username=get_display_username(query.from_user),
                amount=amount,
                method="crypto",
                invoice_id=int(invoice.get("invoice_id")) if invoice.get("invoice_id") is not None else None,
                invoice_url=str(invoice.get("bot_invoice_url") or ""),
                invoice_status=str(invoice.get("status") or "active"),
                status="invoice_active",
            )
            clear_wallet_topup(context)
            await reply_html(
                update,
                (
                    "💰 <b>Счет на пополнение создан.</b>\n"
                    f"<b>Сумма:</b> <code>{format_money(amount)} {escape_html(CRYPTO_PAY_FIAT)}</code>"
                ),
                reply_markup=crypto_topup_markup(topup_id, str(invoice.get("bot_invoice_url") or "")),
            )
            return

    if data.startswith("paymethod:wallet"):
        await query.answer()
        buy_state = context.user_data.get(BUY_LOT_KEY)
        if not isinstance(buy_state, dict):
            await query.answer("Покупка не найдена", show_alert=True)
            return
        lot = db.get_lot(int(buy_state.get("lot_id", 0)))
        if not lot:
            clear_pending_buy(context)
            await query.message.reply_text("Лот не найден.")
            return
        await start_wallet_payment(update, context, lot, buy_state)
        return

    if data.startswith("checktopup:"):
        await query.answer()
        topup_id = int(data.split(":", 1)[1])
        topup = db.get_wallet_topup(topup_id)
        if topup is None or topup.user_id != query.from_user.id:
            if not is_admin(query.from_user.id):
                await query.answer("Счет не найден", show_alert=True)
                return
        invoice_status, refreshed = await refresh_crypto_topup(context, topup_id)
        if refreshed is None:
            await query.message.reply_text("Счет не найден.")
            return
        if refreshed.status == "approved":
            await query.message.reply_text("Пополнение уже зачислено.")
            return
        if invoice_status == "paid":
            await query.message.reply_text("Оплата найдена. Баланс будет зачислен автоматически.")
            return
        if invoice_status in {"expired", "invalid"}:
            await query.message.reply_text("Счет больше не активен. Создайте новое пополнение.")
            return
        await query.message.reply_text(
            "Оплата еще не подтверждена сетью. Попробуйте снова через несколько секунд.",
            reply_markup=crypto_topup_markup(topup_id, refreshed.invoice_url),
        )
        return

    if data.startswith("topup_approve:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        topup_id = int(data.split(":", 1)[1])
        topup = db.get_wallet_topup(topup_id)
        if not topup or topup.status not in {"pending", "invoice_active"}:
            await query.message.reply_text("Заявка уже обработана или не найдена.")
            return
        db.adjust_user_balance(topup.user_id, topup.username, topup.amount)
        db.update_wallet_topup_status(topup_id, status="approved", admin_id=query.from_user.id)
        await query.message.reply_text(f"Пополнение #{topup_id} зачислено.")
        await context.bot.send_message(
            chat_id=topup.user_id,
            text=(
                "💰 Пополнение подтверждено.\n"
                f"Сумма: {format_money(topup.amount)} {PAYMENT_CURRENCY}\n"
                f"Баланс: {format_money(db.get_user_balance(topup.user_id))} {PAYMENT_CURRENCY}"
            ),
        )
        return

    if data.startswith("topup_reject:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        topup_id = int(data.split(":", 1)[1])
        topup = db.get_wallet_topup(topup_id)
        if not topup or topup.status not in {"pending", "invoice_active"}:
            await query.message.reply_text("Заявка уже обработана или не найдена.")
            return
        db.update_wallet_topup_status(topup_id, status="rejected", admin_id=query.from_user.id)
        await query.message.reply_text(f"Пополнение #{topup_id} отклонено.")
        await context.bot.send_message(chat_id=topup.user_id, text="Пополнение было отклонено администратором.")
        return

    if data == "menu:payments":
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        await admin_command(update, context)
        return

    if data == "state:cancel":
        clear_wallet_topup(context)

    await callback_handler(update, context)


async def text_message_handler_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message is None or update.effective_message.text is None:
        return
    wizard = context.user_data.get(LOT_WIZARD_KEY)
    if wizard and is_admin(update.effective_user.id if update.effective_user else None):
        await handle_lot_wizard_text_v2(update, context, wizard)
        return
    topup_state = context.user_data.get(WALLET_TOPUP_KEY)
    if isinstance(topup_state, dict):
        await handle_wallet_topup_text(update, context, topup_state)
        return
    pending_buy = context.user_data.get(BUY_LOT_KEY)
    if isinstance(pending_buy, dict):
        await handle_buy_message_v2(update, context, int(pending_buy.get("lot_id", 0)))
        return
    await text_message_handler(update, context)


async def handle_prompt_text(update: Update, context: ContextTypes.DEFAULT_TYPE, prompt_state: dict[str, Any]) -> None:
    action = prompt_state.get("action")
    if update.message is None or not update.message.text:
        return
    text = update.message.text.strip()

    if action == "bulk_markup_value":
        normalized = text.replace(",", ".")
        try:
            markup = float(normalized)
        except ValueError:
            await reply_html(update, "Наценка должна быть числом. Пример: <code>0.05</code>.", reply_markup=cancel_only_markup())
            return
        if markup < 0:
            await reply_html(update, "Наценка не может быть меньше нуля.", reply_markup=cancel_only_markup())
            return
        clear_prompt_state(context)
        db.set_setting(BULK_MARKUP_SETTING_KEY, str(markup))
        updated, skipped = await update_all_lot_prices_from_markup(markup)
        await reply_html(
            update,
            (
                "<b>Наценка обновлена</b>\n"
                f"<b>Новое значение:</b> <code>{format_money(markup)}</code> за 1 шт.\n"
                f"<b>Пересчитано лотов:</b> <code>{updated}</code>\n"
                f"<b>Без пересчета:</b> <code>{skipped}</code>"
            ),
            reply_markup=admin_menu_markup(),
        )
        return

    if action == "catalog_add_category":
        clear_prompt_state(context)
        category_id = db.create_category(text)
        await reply_html(update, f"Раздел <code>{category_id}</code> создан: <b>{escape_html(text)}</b>", reply_markup=categories_menu_markup())
        return

    if action == "catalog_add_subcategory":
        clear_prompt_state(context)
        category_id = int(prompt_state.get("category_id", 0))
        category = db.get_category(category_id)
        if not category:
            await reply_html(update, "Раздел не найден.", reply_markup=categories_menu_markup())
            return
        subcategory_id = db.create_subcategory(category_id, text)
        await reply_html(
            update,
            f"Подраздел <code>{subcategory_id}</code> создан в <b>{escape_html(category.name)}</b>: <b>{escape_html(text)}</b>",
            reply_markup=categories_menu_markup(),
        )
        return

    await handle_prompt_text_legacy(update, context, prompt_state)


async def photo_message_handler_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    appearance_state = context.user_data.get(SHOP_APPEARANCE_KEY)
    if isinstance(appearance_state, dict) and appearance_state.get("media_kind") == "photo":
        db.set_setting("shop_media_type", "photo")
        db.set_setting("shop_media_file_id", update.message.photo[-1].file_id)
        clear_shop_appearance(context)
        await reply_html(update, "Фото витрины сохранено.", reply_markup=admin_menu_markup())
        return
    wizard = context.user_data.get(LOT_WIZARD_KEY)
    if wizard and is_admin(update.effective_user.id if update.effective_user else None):
        await handle_lot_wizard_photo_v2(update, context, wizard)
        return
    topup_state = context.user_data.get(WALLET_TOPUP_KEY)
    if isinstance(topup_state, dict):
        await handle_wallet_topup_proof(update, context, update.message.photo[-1].file_id, "photo")
        return
    await photo_message_handler(update, context)


async def document_message_handler_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.message.document is None:
        return
    topup_state = context.user_data.get(WALLET_TOPUP_KEY)
    if isinstance(topup_state, dict):
        await handle_wallet_topup_proof(update, context, update.message.document.file_id, "document")
        return
    await document_message_handler(update, context)


async def sticker_message_handler_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.message.sticker is None:
        return
    appearance_state = context.user_data.get(SHOP_APPEARANCE_KEY)
    if isinstance(appearance_state, dict) and appearance_state.get("media_kind") == "sticker":
        db.set_setting("shop_media_type", "sticker")
        db.set_setting("shop_media_file_id", update.message.sticker.file_id)
        clear_shop_appearance(context)
        await reply_html(update, "Стикер витрины сохранен.", reply_markup=admin_menu_markup())


async def callback_handler_v2(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    data = query.data or ""

    if data.startswith("appearance_delete:"):
        await query.answer()
        if not is_admin(query.from_user.id):
            await query.answer("Недостаточно прав", show_alert=True)
            return
        media_kind = data.split(":", 1)[1]
        current_type = db.get_setting("shop_media_type", "")
        if current_type == media_kind:
            db.set_setting("shop_media_type", "")
            db.set_setting("shop_media_file_id", "")
            await reply_html(update, "Витрина очищена.", reply_markup=appearance_menu_markup())
        else:
            await reply_html(update, "Сейчас такой витрины нет.", reply_markup=appearance_menu_markup())
        return

    await callback_handler_v3_base(update, context)


def appearance_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Фото витрины", callback_data="appearance:photo"),
                InlineKeyboardButton("Стикер витрины", callback_data="appearance:sticker"),
            ],
            [
                InlineKeyboardButton("Удалить фото", callback_data="appearance_delete:photo"),
                InlineKeyboardButton("Удалить стикер", callback_data="appearance_delete:sticker"),
            ],
            [InlineKeyboardButton("Назад", callback_data="menu:admin")],
        ]
    )


def build_lot_text(lot: Lot) -> str:
    title = f"{lot.emoji} {lot.title}".strip()
    subtitle_line = f"{escape_html(lot.subtitle)}\n" if lot.subtitle else ""
    return (
        f"<b>{escape_html(title)}</b>\n"
        f"{subtitle_line}"
        f"<b>Цена:</b> <code>{format_money(lot.price)} {escape_html(PAYMENT_CURRENCY)}</code>"
    )


async def send_lot_card(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    lot: Lot,
    admin_view: bool = False,
) -> None:
    text = build_lot_text(lot)
    reply_markup = lot_markup(lot.id, admin_view=admin_view)
    if lot.photo_file_id:
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=lot.photo_file_id,
            caption=truncate_text(text, 900),
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
        return
    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
    )


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
            ],
            [
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
            ],
            [
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
                InlineKeyboardButton("Разделы", callback_data="menu:catalog_admin"),
                InlineKeyboardButton("Оформление", callback_data="menu:appearance"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


@admin_only
async def addlot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_pending_buy(context)
    clear_prompt_state(context)
    context.user_data[LOT_WIZARD_KEY] = {"step": "title"}
    await reply_html(
        update,
        "Создание лота.\nШаг 1/7: отправьте <b>название</b> лота.",
        reply_markup=cancel_only_markup(),
    )


async def handle_lot_wizard_text_v2(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    wizard: dict[str, Any],
) -> None:
    if update.message is None or not update.message.text:
        return
    text = update.message.text.strip()
    step = wizard.get("step")

    if step == "title":
        wizard["title"] = text
        wizard["step"] = "subtitle"
        await reply_html(update, "Шаг 2/7: отправьте подзаголовок. Если не нужен, напишите <code>-</code>.", reply_markup=cancel_only_markup())
        return

    if step == "subtitle":
        wizard["subtitle"] = "" if text == "-" else text
        wizard["step"] = "description"
        await reply_html(update, "Шаг 3/7: отправьте описание лота.", reply_markup=cancel_only_markup())
        return

    if step == "description":
        wizard["description"] = text
        wizard["step"] = "photo"
        await reply_html(update, "Шаг 4/7: отправьте фото лота или напишите <code>skip</code>.", reply_markup=photo_step_markup())
        return

    if step == "photo":
        if text.lower() != "skip":
            await reply_html(update, "Отправьте фото или нажмите пропуск.", reply_markup=photo_step_markup())
            return
        wizard["photo_file_id"] = ""
        wizard["step"] = "service_id"
        await reply_html(update, "Шаг 5/7: отправьте ID услуги.", reply_markup=cancel_only_markup())
        return

    if step == "service_id":
        if not text.isdigit():
            await reply_html(update, "ID услуги должен быть числом.", reply_markup=cancel_only_markup())
            return
        wizard["service_id"] = int(text)
        wizard["step"] = "quantity"
        await reply_html(update, "Шаг 6/7: отправьте минимальное количество.", reply_markup=cancel_only_markup())
        return

    if step == "quantity":
        if not text.isdigit() or int(text) <= 0:
            await reply_html(update, "Количество должно быть положительным числом.", reply_markup=cancel_only_markup())
            return
        wizard["quantity"] = int(text)
        wizard["step"] = "price"
        await reply_html(update, "Шаг 7/7: отправьте цену за 1 штуку.", reply_markup=cancel_only_markup())
        return

    if step == "price":
        normalized = text.replace(",", ".")
        try:
            price = float(normalized)
        except ValueError:
            await reply_html(update, "Цена должна быть числом.", reply_markup=cancel_only_markup())
            return
        if price <= 0:
            await reply_html(update, "Цена должна быть больше нуля.", reply_markup=cancel_only_markup())
            return
        wizard["price"] = price
        categories = db.list_categories()
        if not categories:
            await reply_html(update, "Сначала создайте хотя бы один раздел в админке.", reply_markup=admin_menu_markup())
            clear_lot_wizard(context)
            return
        wizard["step"] = "category"
        await reply_html(
            update,
            "Выберите раздел для лота.",
            reply_markup=category_picker_markup("lotwizard_category", categories),
        )
        return


async def finalize_lot_creation(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    wizard: dict[str, Any],
) -> None:
    lot_id = db.create_lot(
        title=wizard["title"],
        subtitle=wizard.get("subtitle", ""),
        description=wizard["description"],
        photo_file_id=wizard.get("photo_file_id", ""),
        service_id=wizard["service_id"],
        quantity=wizard["quantity"],
        price=wizard["price"],
        category_id=wizard.get("category_id"),
        subcategory_id=wizard.get("subcategory_id"),
    )
    clear_lot_wizard(context)
    lot = db.get_lot(lot_id)
    await reply_html(update, f"Лот <code>{lot_id}</code> создан.", reply_markup=admin_menu_markup())
    if lot:
        await send_lot_card(context, update.effective_chat.id, lot, admin_view=True)


async def handle_lot_wizard_photo_v2(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    wizard: dict[str, Any],
) -> None:
    if update.message is None or not update.message.photo:
        return
    if wizard.get("step") != "photo":
        await reply_html(update, "Сейчас фото не ожидается.")
        return
    wizard["photo_file_id"] = update.message.photo[-1].file_id
    wizard["step"] = "service_id"
    await reply_html(update, "Шаг 5/7: отправьте ID услуги.", reply_markup=cancel_only_markup())


@admin_only
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply_html(update, "<b>Админ-панель</b>\nВыберите действие через кнопки ниже.", reply_markup=admin_menu_markup())


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    is_admin_user = is_admin(update.effective_user.id if update.effective_user else None)
    text = "Выберите действие через кнопки ниже."
    if is_admin_user:
        text += "\n\nДля администратора доступна отдельная панель."
    if update.effective_chat is not None:
        sent = await send_shop_showcase(context, update.effective_chat.id, caption=text, reply_markup=main_menu_markup(is_admin_user))
        if sent:
            return
    await reply_html(update, text, reply_markup=main_menu_markup(is_admin_user))


async def catalog_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    categories = db.list_categories()
    if not categories:
        await reply_html(
            update,
            "Каталог пока пуст.",
            reply_markup=main_menu_markup(is_admin(update.effective_user.id if update.effective_user else None)),
        )
        return
    header_text = "<b>Каталог</b>\nВыберите раздел."
    if update.effective_chat is not None:
        sent = await send_shop_showcase(
            context,
            update.effective_chat.id,
            caption=header_text,
            reply_markup=catalog_sections_markup(categories),
        )
        if not sent:
            await reply_html(
                update,
                header_text,
                reply_markup=catalog_sections_markup(categories),
            )
            return
        return
    await reply_html(update, header_text, reply_markup=catalog_sections_markup(categories))


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message is None or update.effective_message.text is None:
        return

    wizard = context.user_data.get(LOT_WIZARD_KEY)
    if wizard and is_admin(update.effective_user.id if update.effective_user else None):
        await handle_lot_wizard_text(update, context, wizard)
        return

    pending_buy = context.user_data.get(BUY_LOT_KEY)
    if isinstance(pending_buy, dict):
        await handle_buy_message(update, context, int(pending_buy.get("lot_id", 0)))
        return

    prompt_state = context.user_data.get(PROMPT_KEY)
    if prompt_state is not None:
        await handle_prompt_text(update, context, prompt_state)


async def photo_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    wizard = context.user_data.get(LOT_WIZARD_KEY)
    if wizard and is_admin(update.effective_user.id if update.effective_user else None):
        await handle_lot_wizard_photo(update, context, wizard)
        return

    if update.message is not None and update.message.photo:
        await handle_payment_proof(
            update,
            context,
            proof_file_id=update.message.photo[-1].file_id,
            proof_type="photo",
        )


async def document_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.message.document is None:
        return
    await handle_payment_proof(
        update,
        context,
        proof_file_id=update.message.document.file_id,
        proof_type="document",
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled error", exc_info=context.error)
    if not isinstance(update, Update) or update.effective_message is None:
        return

    error = context.error
    if isinstance(error, ValueError):
        message = escape_html(str(error))
    elif isinstance(error, TwiboostAPIError):
        message = f"Ошибка API: <code>{escape_html(error)}</code>"
    elif isinstance(error, httpx.HTTPStatusError):
        message = (
            "HTTP ошибка при обращении к API: "
            f"<code>{escape_html(error.response.status_code)}</code>"
        )
    elif isinstance(error, httpx.HTTPError):
        message = "Не удалось подключиться к API. Проверьте сеть, URL API и ключ."
    else:
        message = "Произошла непредвиденная ошибка. Подробности записаны в лог."

    await update.effective_message.reply_text(message, parse_mode=ParseMode.HTML)


async def post_init(application: Application) -> None:
    if CRYPTO_PAY_TOKEN:
        application.bot_data["crypto_payment_poller"] = asyncio.create_task(
            crypto_payment_poller(application)
        )
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Главное меню"),
            BotCommand("catalog", "Показать лоты"),
            BotCommand("lot", "Открыть лот по ID"),
            BotCommand("buy", "Купить лот по ID"),
            BotCommand("myorders", "Мои последние заказы"),
            BotCommand("status", "Проверить статус заказа"),
            BotCommand("statuses", "Проверить несколько заказов"),
            BotCommand("refill", "Запросить рефилл заказа"),
            BotCommand("cancelorder", "Отменить заказ в Twiboost"),
            BotCommand("admin", "Команды админа"),
            BotCommand("addlot", "Создать лот"),
            BotCommand("managelots", "Список и удаление лотов"),
            BotCommand("payments", "Заявки на оплату"),
            BotCommand("cancel", "Отменить текущий ввод"),
        ]
    )


def validate_config() -> None:
    missing = []
    if not BOT_TOKEN:
        missing.append("BOT_TOKEN")
    if not TWIBOOST_API_KEY:
        missing.append("TWIBOOST_API_KEY")
    if not ADMIN_USER_IDS:
        logger.warning("Admin IDs are empty. Configure OWNER_ID or ALLOWED_USER_IDS.")
    if not CRYPTO_PAY_TOKEN and not PAYMENT_CARD_NUMBER:
        logger.warning("No payment method configured. Set CRYPTO_PAY_TOKEN or PAYMENT_CARD_NUMBER.")
    if missing:
        raise RuntimeError(f"Заполните переменные окружения: {', '.join(missing)}")


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Добавить много", callback_data="menu:bulk_import"),
            ],
            [
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
            ],
            [
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
            ],
            [
                InlineKeyboardButton("Разделы", callback_data="menu:catalog_admin"),
                InlineKeyboardButton("Оформление", callback_data="menu:appearance"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Добавить много", callback_data="menu:bulk_import"),
            ],
            [
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
            ],
            [
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
                InlineKeyboardButton("Наценка", callback_data="menu:bulk_markup"),
            ],
            [
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
                InlineKeyboardButton("Разделы", callback_data="menu:catalog_admin"),
                InlineKeyboardButton("Оформление", callback_data="menu:appearance"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


def admin_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Создать лот", callback_data="menu:addlot"),
                InlineKeyboardButton("Добавить много", callback_data="menu:bulk_import"),
            ],
            [InlineKeyboardButton("Добавить весь сайт", callback_data="menu:bulk_import_all")],
            [
                InlineKeyboardButton("Мои лоты", callback_data="menu:managelots"),
                InlineKeyboardButton("Баланс", callback_data="menu:balance"),
            ],
            [
                InlineKeyboardButton("Услуги", callback_data="prompt:services_query"),
                InlineKeyboardButton("Наценка", callback_data="menu:bulk_markup"),
            ],
            [
                InlineKeyboardButton("Заказы", callback_data="menu:orders"),
                InlineKeyboardButton("Разделы", callback_data="menu:catalog_admin"),
                InlineKeyboardButton("Оформление", callback_data="menu:appearance"),
            ],
            [InlineKeyboardButton("Главное меню", callback_data="menu:main")],
        ]
    )


def build_application() -> Application:
    validate_config()
    application = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("catalog", catalog_command))
    application.add_handler(CommandHandler("lots", catalog_command))
    application.add_handler(CommandHandler("lot", lot_command))
    application.add_handler(CommandHandler("buy", buy_command))
    application.add_handler(CommandHandler("wallet", wallet_overview_command))
    application.add_handler(CommandHandler("myorders", myorders_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("statuses", statuses_command))
    application.add_handler(CommandHandler("refill", refill_command))
    application.add_handler(CommandHandler("cancelorder", cancelorder_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("addlot", addlot_command))
    application.add_handler(CommandHandler("managelots", managelots_command))
    application.add_handler(CommandHandler("payments", payments_command_v2))
    application.add_handler(CommandHandler("deletelot", deletelot_command))
    application.add_handler(CommandHandler("balance", balance_command))
    application.add_handler(CommandHandler("services", services_command))
    application.add_handler(CommandHandler("order", order_command))
    application.add_handler(CallbackQueryHandler(callback_handler_v2))
    application.add_handler(
        MessageHandler(filters.PHOTO & ~filters.COMMAND, photo_message_handler_v2)
    )
    application.add_handler(
        MessageHandler(filters.Document.ALL & ~filters.COMMAND, document_message_handler_v2)
    )
    application.add_handler(
        MessageHandler(filters.Sticker.ALL & ~filters.COMMAND, sticker_message_handler_v2)
    )
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler_v2)
    )
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    application = build_application()
    logger.info("Starting Twiboost shop bot")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

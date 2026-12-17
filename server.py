#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
«Улыбка» — учебный сервер стоматологии.
Только стандартная библиотека Python 3.10+.

Запуск:
    python server.py            # http://127.0.0.1:8775/
    python server.py --port 8776
    python server.py --db my.db # своя база (для автопроверок)

Администратор создаётся автоматически при первом запуске:
    логин:  admin
    пароль: значение переменной окружения ADMIN_PASSWORD,
            если не задана — учебный пароль по умолчанию
            (только для локальной учебной проверки, не для продакшена).
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DEMO_FILE = BASE_DIR / "demo_dental.json"

# Рабочие часы: слоты 09:00–18:00 с шагом 1 час (09:00..17:00).
SLOT_HOURS = list(range(9, 18))

# Границы полей (CHECKS.md: тема/услуга/контакт/комментарий).
LIMITS = {
    "login": (3, 32),
    "password": (6, 128),
    "full_name": (3, 120),
    "contact": (3, 100),
    "comment": (0, 500),
    "message": (1, 1000),
    "service": (1, 80),
}

# Статусы можно менять в обе стороны по цепочке new ↔ in_progress ↔ done.
# Пропуск шага (new → done) запрещён.
STATUS_TRANSITIONS = {
    "new": {"in_progress"},
    "in_progress": {"new", "done"},
    "done": {"in_progress"},
}
STATUS_LABELS = {"new": "Новая", "in_progress": "В работе", "done": "Готово"}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LOGIN_RE = re.compile(r"^[a-zA-Z0-9_.-]+$")

DB_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------

def load_services():
    with open(DEMO_FILE, encoding="utf-8") as f:
        data = json.load(f)
    services = []
    for s in data.get("services", []):
        services.append({
            "name": str(s["name"]),
            "price": int(s["price"]),
            "note": str(s.get("note", "")),
        })
    return services


SERVICES = load_services()
SERVICE_NAMES = {s["name"] for s in SERVICES}


def hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("utf-8"), 100_000)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


class Database:
    def __init__(self, path: str):
        self.path = path
        self._init_schema()
        self._ensure_admin()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self):
        with DB_LOCK, self.connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                login TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'client',
                full_name TEXT NOT NULL,
                contact TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                service TEXT NOT NULL,
                price INTEGER NOT NULL,
                book_date TEXT NOT NULL,
                book_time TEXT NOT NULL,
                comment TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT NOT NULL,
                UNIQUE (book_date, book_time)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                booking_id INTEGER NOT NULL REFERENCES bookings(id),
                author_role TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """)

    def _ensure_admin(self):
        admin_password = os.environ.get("ADMIN_PASSWORD", "smile-admin-local")
        with DB_LOCK, self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE login = ?", ("admin",)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users (login, password, role, full_name, contact, created_at)"
                    " VALUES (?, ?, 'admin', 'Администратор', 'admin@smile.local', ?)",
                    ("admin", hash_password(admin_password), datetime.now().isoformat(timespec="seconds")),
                )


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today_str() -> str:
    return date.today().isoformat()


def month_prefix() -> str:
    return today_str()[:7]  # YYYY-MM


def check_text(value, field: str, required: bool = True):
    """Возвращает (очищенное значение, ошибка)."""
    if not isinstance(value, str):
        return None, f"Поле «{field}» должно быть строкой"
    value = value.strip()
    lo, hi = LIMITS[field]
    if required and not value:
        return None, f"Поле «{field}» обязательно"
    if not value and not required:
        return "", None
    if len(value) < lo:
        return None, f"Поле «{field}»: минимум {lo} символов"
    if len(value) > hi:
        return None, f"Поле «{field}»: максимум {hi} символов"
    return value, None


def valid_slot(time_str: str) -> bool:
    return time_str in {f"{h:02d}:00" for h in SLOT_HOURS}


def valid_date(date_str: str) -> bool:
    if not DATE_RE.match(date_str):
        return False
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# HTTP-обработчик
# ---------------------------------------------------------------------------

class DentalHandler(BaseHTTPRequestHandler):
    db: Database = None  # устанавливается в main()
    sessions: dict = {}  # token -> {"user_id": int, "role": str, "login": str}
    server_version = "SmileDental/1.0"

    def log_message(self, fmt, *args):  # тише в консоли
        pass

    # ---- базовые помощники -------------------------------------------------

    def _send_json(self, obj, status=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status, message):
        self._send_json({"error": message}, status)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length <= 0 or length > 64 * 1024:
            return None
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None

    def _session(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get("session")
        if not morsel:
            return None
        return self.sessions.get(morsel.value)

    def _require_user(self):
        sess = self._session()
        if not sess:
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "Требуется вход")
            return None
        return sess

    def _require_admin(self):
        sess = self._require_user()
        if sess is None:
            return None
        if sess["role"] != "admin":
            self._send_error_json(HTTPStatus.FORBIDDEN, "Недостаточно прав")
            return None
        return sess

    # ---- статика ------------------------------------------------------------

    def _serve_static(self, path: str):
        if path in ("/", "/index.html"):
            rel = "index.html"
        elif path == "/admin":
            rel = "admin.html"
        else:
            rel = path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        # защита от path traversal
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "Не найдено")
            return
        ext = target.suffix.lower()
        types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }
        ctype = types.get(ext, "application/octet-stream")
        body = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---- маршрутизация ------------------------------------------------------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path.startswith("/api/"):
            self._api_get(path, query)
            return
        self._serve_static(path)

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()
        if data is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректный JSON")
            return

        if path == "/api/register":
            self._api_register(data)
        elif path == "/api/login":
            self._api_login(data)
        elif path == "/api/logout":
            self._api_logout()
        elif path == "/api/bookings":
            self._api_create_booking(data)
        elif re.fullmatch(r"/api/bookings/(\d+)/messages", path):
            bid = int(re.fullmatch(r"/api/bookings/(\d+)/messages", path).group(1))
            self._api_client_message(bid, data)
        elif re.fullmatch(r"/api/admin/bookings/(\d+)/status", path):
            bid = int(re.fullmatch(r"/api/admin/bookings/(\d+)/status", path).group(1))
            self._api_admin_status(bid, data)
        elif re.fullmatch(r"/api/admin/bookings/(\d+)/messages", path):
            bid = int(re.fullmatch(r"/api/admin/bookings/(\d+)/messages", path).group(1))
            self._api_admin_message(bid, data)
        else:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Не найдено")

    # ---- API: GET -----------------------------------------------------------

    def _api_get(self, path, query):
        if path == "/api/services":
            self._send_json({"services": SERVICES,
                             "slot_hours": [f"{h:02d}:00" for h in SLOT_HOURS]})
            return

        if path == "/api/slots":
            (d,) = query.get("date", [""])
            if not valid_date(d):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректная дата")
                return
            with DB_LOCK, self.db.connect() as conn:
                taken = {r["book_time"] for r in conn.execute(
                    "SELECT book_time FROM bookings WHERE book_date = ?", (d,))}
            slots = [{"time": f"{h:02d}:00", "busy": f"{h:02d}:00" in taken}
                     for h in SLOT_HOURS]
            self._send_json({"date": d, "slots": slots})
            return

        if path == "/api/me":
            sess = self._require_user()
            if sess is None:
                return
            with DB_LOCK, self.db.connect() as conn:
                row = conn.execute(
                    "SELECT login, role, full_name, contact FROM users WHERE id = ?",
                    (sess["user_id"],)).fetchone()
            if row is None:
                self.sessions.pop(sess.get("token", ""), None)
                self._send_error_json(HTTPStatus.UNAUTHORIZED, "Требуется вход")
                return
            self._send_json({"login": row["login"], "role": row["role"],
                             "full_name": row["full_name"], "contact": row["contact"]})
            return

        if path == "/api/bookings":
            sess = self._require_user()
            if sess is None:
                return
            self._send_json({"bookings": self._bookings_for_user(sess["user_id"])})
            return

        if path == "/api/admin/bookings":
            if self._require_admin() is None:
                return
            with DB_LOCK, self.db.connect() as conn:
                rows = conn.execute("""
                    SELECT b.id, b.service, b.price, b.book_date, b.book_time,
                           b.comment, b.status, b.created_at,
                           u.full_name, u.contact, u.login
                    FROM bookings b JOIN users u ON u.id = b.user_id
                    ORDER BY b.book_date, b.book_time
                """).fetchall()
            items = []
            for r in rows:
                items.append(dict(r))
                items[-1]["messages"] = self._messages_for(r["id"])
            self._send_json({"bookings": items})
            return

        if path == "/api/admin/stats":
            if self._require_admin() is None:
                return
            self._send_json(self._stats())
            return

        if path == "/api/admin/export.csv":
            if self._require_admin() is None:
                return
            self._send_csv()
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "Не найдено")

    # ---- API: auth ----------------------------------------------------------

    def _create_session(self, user_row) -> str:
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {"token": token, "user_id": user_row["id"],
                                "role": user_row["role"], "login": user_row["login"]}
        return token

    def _api_register(self, data):
        login, err = check_text(data.get("login"), "login")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        if not LOGIN_RE.match(login):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Логин: только латиница, цифры, . _ -")
            return
        password, err = check_text(data.get("password"), "password")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        full_name, err = check_text(data.get("full_name"), "full_name")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        contact, err = check_text(data.get("contact"), "contact")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return

        with DB_LOCK, self.db.connect() as conn:
            exists = conn.execute("SELECT 1 FROM users WHERE login = ?",
                                  (login,)).fetchone()
            if exists:
                self._send_error_json(HTTPStatus.CONFLICT, "Такой логин уже занят")
                return
            cur = conn.execute(
                "INSERT INTO users (login, password, role, full_name, contact, created_at)"
                " VALUES (?, ?, 'client', ?, ?, ?)",
                (login, hash_password(password), full_name, contact, now_iso()))
            user_row = conn.execute(
                "SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()

        token = self._create_session(user_row)
        self._send_json(
            {"ok": True, "user": {"login": login, "role": "client",
                                  "full_name": full_name, "contact": contact}},
            extra_headers={"Set-Cookie":
                           f"session={token}; HttpOnly; Path=/; SameSite=Lax"})

    def _api_login(self, data):
        login = data.get("login")
        password = data.get("password")
        if not isinstance(login, str) or not isinstance(password, str):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректные данные")
            return
        login = login.strip()
        with DB_LOCK, self.db.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE login = ?",
                               (login,)).fetchone()
        if row is None or not verify_password(password, row["password"]):
            self._send_error_json(HTTPStatus.UNAUTHORIZED,
                                  "Неверный логин или пароль")
            return
        token = self._create_session(row)
        self._send_json(
            {"ok": True, "user": {"login": row["login"], "role": row["role"],
                                  "full_name": row["full_name"],
                                  "contact": row["contact"]}},
            extra_headers={"Set-Cookie":
                           f"session={token}; HttpOnly; Path=/; SameSite=Lax"})

    def _api_logout(self):
        sess = self._session()
        if sess:
            self.sessions.pop(sess["token"], None)
        self._send_json({"ok": True},
                        extra_headers={"Set-Cookie": "session=; HttpOnly; Path=/; Max-Age=0"})

    # ---- API: записи клиента --------------------------------------------------

    def _messages_for(self, booking_id) -> list:
        with DB_LOCK, self.db.connect() as conn:
            rows = conn.execute(
                "SELECT author_role, text, created_at FROM messages"
                " WHERE booking_id = ? ORDER BY id", (booking_id,)).fetchall()
        return [dict(r) for r in rows]

    def _bookings_for_user(self, user_id) -> list:
        with DB_LOCK, self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bookings WHERE user_id = ?"
                " ORDER BY book_date, book_time", (user_id,)).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item["status_label"] = STATUS_LABELS.get(r["status"], r["status"])
            item["messages"] = self._messages_for(r["id"])
            items.append(item)
        return items

    def _api_create_booking(self, data):
        sess = self._require_user()
        if sess is None:
            return
        if sess["role"] == "admin":
            self._send_error_json(HTTPStatus.FORBIDDEN,
                                  "Администратор не записывается")
            return

        service, err = check_text(data.get("service"), "service")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        if service not in SERVICE_NAMES:
            self._send_error_json(HTTPStatus.BAD_REQUEST,
                                  "Неизвестная услуга")
            return

        book_date = data.get("date")
        if not isinstance(book_date, str) or not valid_date(book_date):
            self._send_error_json(HTTPStatus.BAD_REQUEST,
                                  "Некорректная дата (ожидается YYYY-MM-DD)")
            return

        book_time = data.get("time")
        if not isinstance(book_time, str) or not valid_slot(book_time):
            self._send_error_json(HTTPStatus.BAD_REQUEST,
                                  "Некорректное время (слот 09:00–17:00)")
            return

        comment, err = check_text(data.get("comment", ""), "comment",
                                  required=False)
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return

        price = next(s["price"] for s in SERVICES if s["name"] == service)

        with DB_LOCK, self.db.connect() as conn:
            # проверка занятости слота
            busy = conn.execute(
                "SELECT id FROM bookings WHERE book_date = ? AND book_time = ?",
                (book_date, book_time)).fetchone()
            if busy:
                self._send_error_json(HTTPStatus.CONFLICT,
                                      "Это время уже занято, выберите другое")
                return
            cur = conn.execute(
                "INSERT INTO bookings (user_id, service, price, book_date,"
                " book_time, comment, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'new', ?)",
                (sess["user_id"], service, price, book_date, book_time,
                 comment, now_iso()))
            booking_id = cur.lastrowid

        self._send_json({"ok": True, "id": booking_id, "service": service,
                         "price": price, "date": book_date, "time": book_time,
                         "status": "new", "status_label": STATUS_LABELS["new"]},
                        status=HTTPStatus.CREATED)

    def _api_client_message(self, booking_id, data):
        sess = self._require_user()
        if sess is None:
            return
        text, err = check_text(data.get("text"), "message")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        with DB_LOCK, self.db.connect() as conn:
            row = conn.execute("SELECT id FROM bookings WHERE id = ? AND user_id = ?",
                               (booking_id, sess["user_id"])).fetchone()
            if row is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Запись не найдена")
                return
            conn.execute(
                "INSERT INTO messages (booking_id, author_role, text, created_at)"
                " VALUES (?, 'client', ?, ?)",
                (booking_id, text, now_iso()))
        self._send_json({"ok": True}, status=HTTPStatus.CREATED)

    # ---- API: админ -----------------------------------------------------------

    def _api_admin_status(self, booking_id, data):
        if self._require_admin() is None:
            return
        new_status = data.get("status")
        if not isinstance(new_status, str):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректный статус")
            return
        with DB_LOCK, self.db.connect() as conn:
            row = conn.execute("SELECT status FROM bookings WHERE id = ?",
                               (booking_id,)).fetchone()
            if row is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Запись не найдена")
                return
            current = row["status"]
            allowed = STATUS_TRANSITIONS.get(current, set())
            if new_status not in allowed:
                self._send_error_json(
                    HTTPStatus.CONFLICT,
                    f"Недопустимый переход: {current} → {new_status}"
                    + (f" (разрешено: {', '.join(sorted(allowed))})" if allowed else ""))
                return
            conn.execute("UPDATE bookings SET status = ? WHERE id = ?",
                         (new_status, booking_id))
        self._send_json({"ok": True, "id": booking_id, "status": new_status,
                         "status_label": STATUS_LABELS[new_status]})

    def _api_admin_message(self, booking_id, data):
        if self._require_admin() is None:
            return
        text, err = check_text(data.get("text"), "message")
        if err:
            self._send_error_json(HTTPStatus.BAD_REQUEST, err)
            return
        with DB_LOCK, self.db.connect() as conn:
            row = conn.execute("SELECT id FROM bookings WHERE id = ?",
                               (booking_id,)).fetchone()
            if row is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Запись не найдена")
                return
            conn.execute(
                "INSERT INTO messages (booking_id, author_role, text, created_at)"
                " VALUES (?, 'admin', ?, ?)",
                (booking_id, text, now_iso()))
        self._send_json({"ok": True}, status=HTTPStatus.CREATED)

    def _stats(self) -> dict:
        t = today_str()
        m = month_prefix()
        with DB_LOCK, self.db.connect() as conn:
            today = conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s"
                " FROM bookings WHERE substr(created_at, 1, 10) = ?", (t,)).fetchone()
            month = conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s"
                " FROM bookings WHERE substr(created_at, 1, 7) = ?", (m,)).fetchone()
            total = conn.execute("SELECT COUNT(*) AS c FROM bookings").fetchone()
        return {
            "today": {"count": today["c"], "sum": today["s"]},
            "month": {"count": month["c"], "sum": month["s"]},
            "total": total["c"],
            "generated_at": now_iso(),
        }

    def _send_csv(self):
        m = month_prefix()
        with DB_LOCK, self.db.connect() as conn:
            rows = conn.execute("""
                SELECT b.book_date, b.book_time, u.full_name, b.service, b.price
                FROM bookings b JOIN users u ON u.id = b.user_id
                WHERE substr(b.created_at, 1, 7) = ?
                ORDER BY b.book_date, b.book_time
            """, (m,)).fetchall()
        lines = ["Дата;Время;ФИО;Услуга;Сумма, RUB"]
        month_sum = 0
        for r in rows:
            month_sum += r["price"]
            lines.append(f"{r['book_date']};{r['book_time']};"
                         f"{r['full_name']};{r['service']};{r['price']}")
        lines.append(f";;;ИТОГ ЗА {m};{month_sum}")
        # UTF-8 с BOM — чтобы Excel корректно распознал кириллицу
        body = ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition",
                         f'attachment; filename="bookings-{m}.csv"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Учебный сервер клиники «Улыбка»")
    parser.add_argument("--port", type=int, default=8775)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--db", default=str(BASE_DIR / "dental.db"))
    args = parser.parse_args()

    DentalHandler.db = Database(args.db)
    server = ThreadingHTTPServer((args.host, args.port), DentalHandler)
    print(f"Клиника «Улыбка» запущена: http://{args.host}:{args.port}/")
    print(f"Админка: http://{args.host}:{args.port}/admin  (логин: admin)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
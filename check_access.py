#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автопроверки доступности и бизнес-правил «Улыбки».
Запуск:  python check_access.py

Поднимает сервер на свободном порту с ВРЕМЕННОЙ базой данных
(файл создаётся рядом и удаляется после проверки).
Ничего не публикует и не трогает основную dental.db.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SERVER = BASE_DIR / "server.py"

PASSED = 0
FAILED = 0
RESULTS = []


def record(name, ok, detail=""):
    global PASSED, FAILED
    if ok:
        PASSED += 1
    else:
        FAILED += 1
    mark = "OK " if ok else "FAIL"
    line = f"[{mark}] {name}" + (f" — {detail}" if detail else "")
    RESULTS.append(line)
    print(line)


class Client:
    """Простой HTTP-клиент с хранением cookie (сессии)."""

    def __init__(self, base):
        self.base = base
        self.cookie = None

    def request(self, method, path, body=None, raw=False):
        url = self.base + path
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.cookie:
            headers["Cookie"] = self.cookie
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = resp.read()
                status = resp.status
                set_cookie = resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as e:
            payload = e.read()
            status = e.code
            set_cookie = e.headers.get("Set-Cookie")
        if set_cookie:
            morsel = SimpleCookie()
            morsel.load(set_cookie)
            for name, m in morsel.items():
                if m["max-age"] == "0" or not m.value:
                    self.cookie = None
                else:
                    self.cookie = f"{name}={m.value}"
        if raw:
            return status, payload
        try:
            return status, json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_server(base, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/api/services", timeout=2)
            return True
        except Exception:
            time.sleep(0.2)
    return False


def main():
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    tmpdir = tempfile.mkdtemp(prefix="smile-check-")
    db_path = os.path.join(tmpdir, "test.db")

    env = os.environ.copy()
    env["ADMIN_PASSWORD"] = "test-admin-pass"
    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port), "--db", db_path],
        cwd=str(BASE_DIR), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )

    try:
        if not wait_server(base):
            record("Сервер запустился", False, "таймаут ожидания")
            finish(proc, tmpdir)
            return summary()

        record("Сервер запустился на временной базе", True, base)

        # ------------------------------------------------------------------
        # 1. Доступ без входа → 401
        # ------------------------------------------------------------------
        anon = Client(base)
        st, _ = anon.request("GET", "/api/bookings")
        record("Без входа /api/bookings → 401", st == 401, f"status={st}")

        st, _ = anon.request("GET", "/api/admin/bookings")
        record("Без входа /api/admin/bookings → 401", st == 401, f"status={st}")

        st, _ = anon.request("GET", "/api/admin/stats")
        record("Без входа /api/admin/stats → 401", st == 401, f"status={st}")

        st, _ = anon.request("POST", "/api/bookings",
                             {"service": "Пломба", "date": "2030-01-10", "time": "10:00"})
        record("Без входа POST /api/bookings → 401", st == 401, f"status={st}")

        # ------------------------------------------------------------------
        # 2. Регистрация / вход / выход, сессия
        # ------------------------------------------------------------------
        alice = Client(base)
        st, body = alice.request("POST", "/api/register", {
            "login": "alice", "password": "secret123",
            "full_name": "Алиса Петрова", "contact": "+7 900 123-45-67",
        })
        record("Регистрация клиента → 200", st == 200, f"status={st}")

        st, body = alice.request("GET", "/api/me")
        record("Сессия после регистрации (/api/me)", st == 200 and body and body.get("login") == "alice",
               f"status={st}")

        # повторная регистрация того же логина → 409
        st, _ = alice.request("POST", "/api/register", {
            "login": "alice", "password": "secret123",
            "full_name": "Алиса Петрова", "contact": "+7 900 123-45-67",
        })
        record("Повторный логин → 409", st == 409, f"status={st}")

        # выход и повторный вход
        alice.request("POST", "/api/logout", {})
        st, _ = alice.request("GET", "/api/me")
        record("После выхода /api/me → 401", st == 401, f"status={st}")

        st, body = alice.request("POST", "/api/login",
                                 {"login": "alice", "password": "secret123"})
        record("Вход верного клиента → 200", st == 200, f"status={st}")

        st, _ = alice.request("POST", "/api/login",
                              {"login": "alice", "password": "wrong"})
        record("Неверный пароль → 401", st == 401, f"status={st}")

        # ------------------------------------------------------------------
        # 3. Границы полей
        # ------------------------------------------------------------------
        st, _ = alice.request("POST", "/api/register", {
            "login": "bo", "password": "secret123",
            "full_name": "Боб", "contact": "bob@example.com",
        })
        record("Короткий логин (2 simb) → 400", st == 400, f"status={st}")

        st, _ = alice.request("POST", "/api/register", {
            "login": "good_login", "password": "123",
            "full_name": "Боб", "contact": "bob@example.com",
        })
        record("Короткий пароль → 400", st == 400, f"status={st}")

        st, _ = alice.request("POST", "/api/register", {
            "login": "good_login", "password": "secret123",
            "full_name": "Боб", "contact": "",
        })
        record("Пустой контакт при регистрации → 400", st == 400, f"status={st}")

        st, _ = alice.request("POST", "/api/register", {
            "login": "x" * 40, "password": "secret123",
            "full_name": "Очень-длинное-ФИО-" + "ы" * 200, "contact": "a@b.co",
        })
        record("Длинные поля → 400", st == 400, f"status={st}")

        # ------------------------------------------------------------------
        # 4. Создание записи, сумма = цена услуги
        # ------------------------------------------------------------------
        st, services = alice.request("GET", "/api/services")
        prices = {s["name"]: s["price"] for s in (services or {}).get("services", [])}
        hygiene_price = prices.get("Гигиеническая чистка")

        st, body = alice.request("POST", "/api/bookings", {
            "service": "Гигиеническая чистка",
            "date": "2030-02-14", "time": "10:00",
            "comment": "Профессиональная чистка",
        })
        booking_id = (body or {}).get("id")
        record("Создание записи → 201", st == 201 and booking_id is not None, f"status={st}")
        record("Сумма записи = цена услуги",
               (body or {}).get("price") == hygiene_price,
               f"price={(body or {}).get('price')}, ожидалось {hygiene_price}")

        # неизвестная услуга → 400
        st, _ = alice.request("POST", "/api/bookings", {
            "service": "Несуществующая", "date": "2030-02-14", "time": "11:00",
        })
        record("Неизвестная услуга → 400", st == 400, f"status={st}")

        # невалидная дата → 400
        st, _ = alice.request("POST", "/api/bookings", {
            "service": "Пломба", "date": "не-дата", "time": "11:00",
        })
        record("Невалидная дата → 400", st == 400, f"status={st}")

        # невалидное время → 400
        st, _ = alice.request("POST", "/api/bookings", {
            "service": "Пломба", "date": "2030-02-14", "time": "25:00",
        })
        record("Вне рабочих часов → 400", st == 400, f"status={st}")

        # ------------------------------------------------------------------
        # 5. Занятость слота → 409
        # ------------------------------------------------------------------
        bob = Client(base)
        st, body = bob.request("POST", "/api/register", {
            "login": "bob", "password": "secret123",
            "full_name": "Боб Смирнов", "contact": "bob@example.com",
        })
        record("Регистрация второго клиента → 200", st == 200, f"status={st} body={body}")
        st, body = bob.request("POST", "/api/bookings", {
            "service": "Пломба", "date": "2030-02-14", "time": "10:00",
        })
        record("Занятый слот вторым клиентом → 409", st == 409, f"status={st} body={body}")

        # ------------------------------------------------------------------
        # 6. Клиент не видит чужую запись → 404
        # ------------------------------------------------------------------
        st, _ = bob.request("POST", f"/api/bookings/{booking_id}/messages",
                            {"text": "Сообщение в чужую запись"})
        record("Чужая запись (сообщение) → 404", st == 404, f"status={st}")

        # bob создаёт свою запись на другое время — для проверки статистики
        st, body = bob.request("POST", "/api/bookings", {
            "service": "Пломба", "date": "2030-02-15", "time": "11:00",
        })
        bob_booking_id = (body or {}).get("id")
        record("Второй клиент создаёт свою запись → 201", st == 201, f"status={st}")

        st, body = bob.request("GET", "/api/bookings")
        own_ids = [b["id"] for b in (body or {}).get("bookings", [])]
        record("В списке клиента только его запись (чужой нет)",
               booking_id not in own_ids and own_ids == [bob_booking_id],
               f"ids={own_ids}, чужой id={booking_id}")

        # ------------------------------------------------------------------
        # 7. XSS в сообщении возвращается как текст
        # ------------------------------------------------------------------
        xss = "<script>alert('xss')</script>"
        st, _ = alice.request("POST", f"/api/bookings/{booking_id}/messages",
                              {"text": xss})
        record("Сообщение клиента с XSS принято → 201", st == 201, f"status={st}")

        st, body = alice.request("GET", "/api/bookings")
        found = None
        for b in (body or {}).get("bookings", []):
            if b["id"] == booking_id:
                found = b
        msg_texts = [m["text"] for m in (found or {}).get("messages", [])]
        record("XSS вернулся как есть (текст, не HTML)", xss in msg_texts,
               f"messages={msg_texts}")

        # слишком длинное сообщение → 400
        st, _ = alice.request("POST", f"/api/bookings/{booking_id}/messages",
                              {"text": "ы" * 1001})
        record("Слишком длинное сообщение → 400", st == 400, f"status={st}")

        # пустое сообщение → 400
        st, _ = alice.request("POST", f"/api/bookings/{booking_id}/messages",
                              {"text": "   "})
        record("Пустое сообщение → 400", st == 400, f"status={st}")

        # ------------------------------------------------------------------
        # 8. Админ: статусы, переписка, статистика, CSV
        # ------------------------------------------------------------------
        admin = Client(base)
        st, _ = admin.request("POST", "/api/login",
                              {"login": "admin", "password": "test-admin-pass"})
        record("Вход администратора → 200", st == 200, f"status={st}")

        # клиент не может менять статус → 403
        st, _ = alice.request("POST", f"/api/admin/bookings/{booking_id}/status",
                              {"status": "in_progress"})
        record("Клиент меняет статус → 403", st == 403, f"status={st}")

        # пропуск шага new → done → 409
        st, _ = admin.request("POST", f"/api/admin/bookings/{booking_id}/status",
                              {"status": "done"})
        record("Пропуск шага new→done → 409", st == 409, f"status={st}")

        # новый шаг
        st, body = admin.request("POST", f"/api/admin/bookings/{booking_id}/status",
                                 {"status": "in_progress"})
        record("Статус new→in_progress → 200", st == 200, f"status={st}")

        # обратный переход in_progress→new разрешён
        st, body = admin.request("POST", f"/api/admin/bookings/{booking_id}/status",
                                 {"status": "new"})
        record("Обратный статус in_progress→new → 200", st == 200, f"status={st}")

        # возвращаем в рабочий статус для дальнейших проверок
        st, _ = admin.request("POST", f"/api/admin/bookings/{booking_id}/status",
                              {"status": "in_progress"})
        record("Статус снова new→in_progress → 200", st == 200, f"status={st}")

        # ответ администратора
        st, _ = admin.request("POST", f"/api/admin/bookings/{booking_id}/messages",
                              {"text": "Здравствуйте! Ждём вас 14 февраля в 10:00."})
        record("Ответ администратора → 201", st == 201, f"status={st}")

        # клиент видит ответ
        st, body = alice.request("GET", "/api/bookings")
        found = None
        for b in (body or {}).get("bookings", []):
            if b["id"] == booking_id:
                found = b
        admin_msgs = [m["text"] for m in (found or {}).get("messages", [])
                      if m["author_role"] == "admin"]
        record("Клиент видит ответ клиники",
               any("Здравствуйте" in t for t in admin_msgs), f"admin_msgs={admin_msgs}")

        # статус виден клиенту
        record("Клиент видит статус in_progress",
               (found or {}).get("status") == "in_progress",
               f"status={(found or {}).get('status')}")

        # статистика
        st, stats = admin.request("GET", "/api/admin/stats")
        ok_stats = (st == 200 and stats
                    and stats["total"] == 2  # alice + bob
                    and stats["month"]["count"] == 2
                    and stats["month"]["sum"] == (hygiene_price or 0) + prices.get("Пломба", 0))
        record("Статистика: количество и сумма совпадают", ok_stats,
               f"stats={stats}")

        # CSV
        st, csv_bytes = admin.request("GET", "/api/admin/export.csv", raw=True)
        csv_text = csv_bytes.decode("utf-8-sig")
        lines = [l for l in csv_text.splitlines() if l]
        header_ok = lines and "ФИО" in lines[0] and "Услуга" in lines[0]
        total_line = lines[-1] if lines else ""
        expected_sum = (hygiene_price or 0) + prices.get("Пломба", 0)
        record("CSV: BOM + заголовок", st == 200 and csv_bytes.startswith(b"\xef\xbb\xbf") and header_ok,
               f"status={st}")
        record("CSV: итоговая сумма за месяц", str(expected_sum) in total_line,
               f"last={total_line!r}, ожидалось {expected_sum}")
        record("CSV: содержит запись клиента",
               any("Гигиеническая чистка" in l for l in lines), "")

        # админ видит все записи
        st, body = admin.request("GET", "/api/admin/bookings")
        record("Админ видит обе записи",
               st == 200 and len((body or {}).get("bookings", [])) == 2,
               f"count={len((body or {}).get('bookings', []))}")

        # несуществующий endpoint → 404
        st, _ = admin.request("GET", "/api/nonexistent")
        record("Несуществующий API → 404", st == 404, f"status={st}")

        finish(proc, tmpdir)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    return summary()


def finish(proc, tmpdir):
    try:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception:
        pass


def summary():
    print()
    print(f"Итого: {PASSED} прошло, {FAILED} провалено.")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сценарные проверки по CHECKS.md.

Поднимает сервер на свободном порту с ВРЕМЕННОЙ базой (чистое состояние),
прогоняет сценарии и удаляет базу. Основная dental.db не затрагивается.
Запуск:  python scenario_test.py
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


def rec(name, ok, detail=""):
    global PASSED, FAILED
    PASSED += bool(ok)
    FAILED += (not ok)
    print(("[OK ] " if ok else "[FAIL] ") + name + (f" — {detail}" if detail else ""))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class C:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def req(self, method, path, body=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json"} if data else {}
        if self.cookie:
            h["Cookie"] = self.cookie
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                p, st, sc = resp.read(), resp.status, resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as e:
            p, st, sc = e.read(), e.code, e.headers.get("Set-Cookie")
        if sc:
            m = SimpleCookie()
            m.load(sc)
            for n, v in m.items():
                self.cookie = None if (v["max-age"] == "0" or not v.value) else f"{n}={v.value}"
        if raw:
            return st, p
        try:
            return st, json.loads(p.decode())
        except Exception:
            return st, None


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
    tmpdir = tempfile.mkdtemp(prefix="smile-scen-")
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
            rec("Сервер запустился", False, "таймаут ожидания")
            return summary()

        # === Основной сценарий (шаги 2–11) ===
        alice = C(base)
        st, _ = alice.req("POST", "/api/register", {
            "login": "client_test", "password": "pass12345",
            "full_name": "Тестова Мария", "contact": "+7 900 000-11-22"})
        rec("2. Регистрация клиента", st == 200, f"status={st}")

        st, slots = alice.req("GET", "/api/slots?date=2030-03-20")
        free = [s["time"] for s in slots["slots"] if not s["busy"]]
        rec("3. Слоты 09:00–17:00, все свободны", len(free) == 9 and free[0] == "09:00", f"free={free}")

        st, bk = alice.req("POST", "/api/bookings", {
            "service": "Гигиеническая чистка", "date": "2030-03-20", "time": "10:00",
            "comment": "Первая запись"})
        rec("3–4. Запись «Гигиеническая чистка» на 10:00", st == 201 and bk.get("price") == 4000,
            f"status={st} price={bk.get('price')}")
        rec("4. Итоговая сумма = цена услуги (4000)", bk.get("price") == 4000, f"price={bk.get('price')}")

        st, mine = alice.req("GET", "/api/bookings")
        rec("5. Запись видна в истории клиента",
            any(b["id"] == bk["id"] and b["status"] == "new" for b in mine["bookings"]), "")

        admin = C(base)
        st, _ = admin.req("POST", "/api/login", {"login": "admin", "password": "test-admin-pass"})
        rec("6. Вход администратора", st == 200, f"status={st}")

        st, allbk = admin.req("GET", "/api/admin/bookings")
        rec("6. Админ видит запись клиента",
            any(b["id"] == bk["id"] for b in allbk["bookings"]), f"count={len(allbk['bookings'])}")

        st, _ = admin.req("POST", f"/api/admin/bookings/{bk['id']}/messages",
                          {"text": "Здравствуйте! Подтверждаем запись на 20.03 в 10:00."})
        rec("7. Ответ администратора", st == 201, f"status={st}")

        st, _ = admin.req("POST", f"/api/admin/bookings/{bk['id']}/status", {"status": "in_progress"})
        rec("7. Статус → «В работе»", st == 200, f"status={st}")

        st, mine = alice.req("GET", "/api/bookings")
        b = next(x for x in mine["bookings"] if x["id"] == bk["id"])
        rec("8. Клиент видит ответ и статус (после «обновления»)",
            b["status"] == "in_progress" and any(m["author_role"] == "admin" for m in b["messages"]),
            f"status={b['status']} msgs={len(b['messages'])}")

        st, _ = admin.req("POST", f"/api/admin/bookings/{bk['id']}/status", {"status": "done"})
        rec("9. Статус → «Готово»", st == 200, f"status={st}")

        st, stats = admin.req("GET", "/api/admin/stats")
        rec("10. Статистика: запись за месяц учтена",
            stats["month"]["count"] >= 1 and stats["month"]["sum"] >= 4000, f"stats={stats}")

        st, csvb = admin.req("GET", "/api/admin/export.csv", raw=True)
        csv = csvb.decode("utf-8-sig")
        rec("11. CSV: BOM, заголовок, запись, итог",
            csvb.startswith(b"\xef\xbb\xbf") and "Гигиеническая чистка" in csv
            and "ИТОГ ЗА" in csv and "4000" in csv, f"lines={len(csv.splitlines())}")

        # === Статусы в обе стороны ===
        st, _ = admin.req("POST", f"/api/admin/bookings/{bk['id']}/status",
                          {"status": "in_progress"})
        rec("Обратный переход done→in_progress → 200", st == 200, f"status={st}")
        st, _ = admin.req("POST", f"/api/admin/bookings/{bk['id']}/status",
                          {"status": "new"})
        rec("Обратный переход in_progress→new → 200", st == 200, f"status={st}")

        # === Пересчёт цены при смене услуги ===
        st, sv = alice.req("GET", "/api/services")
        prices = {s["name"]: s["price"] for s in sv["services"]}
        st, bk2 = alice.req("POST", "/api/bookings", {
            "service": "Пломба", "date": "2030-03-21", "time": "09:00"})
        rec("Пересчёт: «Пломба» → сумма 4500", bk2.get("price") == prices["Пломба"], f"{bk2.get('price')}")
        st, bk3 = alice.req("POST", "/api/bookings", {
            "service": "Брекеты", "date": "2030-03-22", "time": "09:00"})
        rec("Пересчёт: «Брекеты» → сумма 120000", bk3.get("price") == prices["Брекеты"], f"{bk3.get('price')}")
        st, bk4 = alice.req("POST", "/api/bookings", {
            "service": "Диагностика", "date": "2030-03-23", "time": "09:00"})
        rec("Пересчёт: «Диагностика» → сумма 0", bk4.get("price") == 0, f"{bk4.get('price')}")

        # === Пустой контакт ===
        st, body = alice.req("POST", "/api/register", {
            "login": "nocontact", "password": "pass12345",
            "full_name": "Без Контактова", "contact": "   "})
        rec("Пустой контакт (прямой POST) → 400", st == 400, f"status={st} body={body}")

        # === Сессия переживает «обновление страницы» ===
        reloaded = C(base)
        reloaded.cookie = alice.cookie
        st, me = reloaded.req("GET", "/api/me")
        rec("Обновление страницы: сессия сохраняется (/api/me)", st == 200 and me.get("login") == "client_test", f"status={st}")
        st, mine2 = reloaded.req("GET", "/api/bookings")
        rec("Обновление страницы: записи на месте", len(mine2["bookings"]) == 4, f"count={len(mine2['bookings'])}")

        reloaded_admin = C(base)
        reloaded_admin.cookie = admin.cookie
        st, _ = reloaded_admin.req("GET", "/api/admin/stats")
        rec("Админка после «обновления»: статистика доступна", st == 200, f"status={st}")

        return summary()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def summary():
    print(f"\nИтого: {PASSED} прошло, {FAILED} провалено.")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
/* «Улыбка» — админка. Только vanilla JS. */
"use strict";

const $ = (sel) => document.querySelector(sel);

const state = { user: null };

// Статусы можно менять в обе стороны по цепочке new ↔ in_progress ↔ done.
// Кнопки для каждого текущего статуса: вперёд и назад.
const STATUS_BUTTONS = {
  new: [{ to: "in_progress", label: "В работе", cls: "btn-mint" }],
  in_progress: [
    { to: "new", label: "← Новая", cls: "btn-ghost" },
    { to: "done", label: "Готово", cls: "btn-mint" },
  ],
  done: [{ to: "in_progress", label: "← В работе", cls: "btn-ghost" }],
};

async function api(path, options = {}) {
  const opts = {
    method: options.method || "GET",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...options,
  };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* пустое тело */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `Ошибка ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function showMessage(el, text, kind) {
  el.textContent = text; // XSS-безопасно
  el.className = "form-message show " + (kind || "info");
}

function formatPrice(price) {
  if (price === 0) return "0 ₽";
  return new Intl.NumberFormat("ru-RU").format(price) + " ₽";
}

// ---------------------------------------------------------------------------
// Сессия
// ---------------------------------------------------------------------------
async function refreshSession() {
  try {
    const me = await api("/api/me");
    state.user = me.role === "admin" ? me : null;
  } catch {
    state.user = null;
  }
  render();
}

function render() {
  const loggedIn = !!state.user;
  $("#admin-auth").hidden = loggedIn;
  $("#admin-panel").hidden = !loggedIn;
  $("#btn-login-open").hidden = loggedIn;
  $("#btn-logout").hidden = !loggedIn;
  $("#nav-user").hidden = !loggedIn;
  if (loggedIn) {
    $("#nav-user").textContent = state.user.full_name;
    loadStats();
    loadBookings();
  }
}

// ---------------------------------------------------------------------------
// Статистика
// ---------------------------------------------------------------------------
async function loadStats() {
  const grid = $("#stats-grid");
  let stats;
  try {
    stats = await api("/api/admin/stats");
  } catch (e) {
    showMessage($("#msg-admin"), "Статистика недоступна: " + e.message, "error");
    return;
  }
  grid.textContent = "";
  const cards = [
    { label: "Записей сегодня", value: stats.today.count },
    { label: "Сумма сегодня", value: formatPrice(stats.today.sum) },
    { label: "Записей за месяц", value: stats.month.count },
    { label: "Сумма за месяц", value: formatPrice(stats.month.sum) },
    { label: "Всего записей", value: stats.total },
  ];
  for (const c of cards) {
    const card = document.createElement("div");
    card.className = "stat-card";
    const label = document.createElement("div");
    label.className = "label";
    label.textContent = c.label;
    const value = document.createElement("div");
    value.className = "value";
    value.textContent = String(c.value);
    card.append(label, value);
    grid.append(card);
  }
}

// ---------------------------------------------------------------------------
// Записи
// ---------------------------------------------------------------------------
async function loadBookings() {
  const tbody = $("#bookings-tbody");
  let data;
  try {
    data = await api("/api/admin/bookings");
  } catch (e) {
    showMessage($("#msg-admin"), "Не удалось загрузить записи: " + e.message, "error");
    return;
  }
  tbody.textContent = "";
  $("#empty-bookings").hidden = data.bookings.length > 0;

  for (const b of data.bookings) {
    const tr = document.createElement("tr");

    const tdDate = document.createElement("td");
    tdDate.textContent = b.book_date;

    const tdTime = document.createElement("td");
    tdTime.textContent = b.book_time;

    const tdClient = document.createElement("td");
    const name = document.createElement("div");
    name.textContent = b.full_name; // текст, не HTML
    const contact = document.createElement("div");
    contact.style.color = "var(--ink-soft)";
    contact.style.fontSize = ".85rem";
    contact.textContent = b.contact;
    tdClient.append(name, contact);
    if (b.comment) {
      const c = document.createElement("div");
      c.style.fontSize = ".85rem";
      c.textContent = `Комментарий: ${b.comment}`;
      tdClient.append(c);
    }

    const tdService = document.createElement("td");
    tdService.textContent = b.service;

    const tdPrice = document.createElement("td");
    tdPrice.textContent = formatPrice(b.price);

    const tdStatus = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "status-badge status-" + b.status;
    const labels = { new: "Новая", in_progress: "В работе", done: "Готово" };
    badge.textContent = labels[b.status] || b.status;
    tdStatus.append(badge);

    const tdActions = document.createElement("td");
    const actions = document.createElement("div");
    actions.style.display = "grid";
    actions.style.gap = "6px";

    // кнопки смены статуса (в обе стороны по цепочке)
    for (const btnDef of (STATUS_BUTTONS[b.status] || [])) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn " + btnDef.cls + " btn-small";
      btn.textContent = btnDef.label;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/admin/bookings/${b.id}/status`, {
            method: "POST",
            body: { status: btnDef.to },
          });
          await Promise.all([loadBookings(), loadStats()]);
        } catch (e) {
          showMessage($("#msg-admin"), e.message, "error");
          btn.disabled = false;
        }
      });
      actions.append(btn);
    }

    // переписка + ответ
    const msgs = document.createElement("div");
    msgs.style.display = "grid";
    msgs.style.gap = "4px";
    msgs.style.fontSize = ".85rem";
    for (const m of (b.messages || [])) {
      const line = document.createElement("div");
      line.style.color = m.author_role === "admin" ? "var(--accent-dark)" : "var(--ink-soft)";
      line.textContent = `${m.author_role === "admin" ? "Клиника" : "Клиент"}: ${m.text}`;
      msgs.append(line);
    }
    actions.append(msgs);

    const form = document.createElement("form");
    form.style.display = "flex";
    form.style.gap = "6px";
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 1000;
    input.placeholder = "Ответ клиенту";
    input.setAttribute("aria-label", `Ответ клиенту по записи ${b.id}`);
    input.style.font = "inherit";
    input.style.padding = "6px 8px";
    input.style.border = "1.5px solid var(--line)";
    input.style.borderRadius = "8px";
    input.style.minWidth = "0";
    input.style.flex = "1";
    const send = document.createElement("button");
    send.type = "submit";
    send.className = "btn btn-ghost btn-small";
    send.textContent = "Ответить";
    form.append(input, send);
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const text = input.value.trim();
      if (!text) return;
      send.disabled = true;
      try {
        await api(`/api/admin/bookings/${b.id}/messages`, {
          method: "POST", body: { text },
        });
        input.value = "";
        await loadBookings();
      } catch (e) {
        showMessage($("#msg-admin"), e.message, "error");
      } finally {
        send.disabled = false;
      }
    });
    actions.append(form);

    tdActions.append(actions);
    tr.append(tdDate, tdTime, tdClient, tdService, tdPrice, tdStatus, tdActions);
    tbody.append(tr);
  }
}

// ---------------------------------------------------------------------------
// Вход / выход
// ---------------------------------------------------------------------------
async function submitLogin(event) {
  event.preventDefault();
  showMessage($("#msg-admin-login"), "", "info");
  $("#msg-admin-login").className = "form-message";
  $("#err-adm-login").textContent = "";
  $("#err-adm-password").textContent = "";

  const login = $("#adm-login").value.trim();
  const password = $("#adm-password").value;
  let valid = true;
  if (!login) { $("#err-adm-login").textContent = "Введите логин"; valid = false; }
  if (!password) { $("#err-adm-password").textContent = "Введите пароль"; valid = false; }
  if (!valid) return;

  try {
    await api("/api/login", { method: "POST", body: { login, password } });
    $("#adm-password").value = "";
    await refreshSession();
  } catch (e) {
    showMessage($("#msg-admin-login"), e.message, "error");
  }
}

async function logout() {
  try { await api("/api/logout", { method: "POST", body: {} }); } catch { /* ок */ }
  state.user = null;
  render();
}

// ---------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  $("#login-form").addEventListener("submit", submitLogin);
  $("#btn-login-open").addEventListener("click", () => {
    $("#admin-auth").hidden = false;
    $("#adm-login").focus();
  });
  $("#btn-logout").addEventListener("click", logout);
  refreshSession();
});
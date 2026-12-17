/* «Улыбка» — логика лендинга и личного кабинета.
   Только vanilla JS, без внешних зависимостей. */
"use strict";

const $ = (sel) => document.querySelector(sel);

const state = {
  user: null,          // {login, role, full_name, contact}
  services: [],        // из /api/services
  slotHours: [],
  selectedTime: null,
};

const SERVICE_ICONS = {
  "Диагностика": "img/icon-diagnostics.svg",
  "Пломба": "img/icon-filling.svg",
  "Гигиеническая чистка": "img/icon-hygiene.svg",
  "Брекеты": "img/icon-braces.svg",
};

// ---------------------------------------------------------------------------
// API-обёртка
// ---------------------------------------------------------------------------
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
  el.textContent = text; // XSS-безопасно: только текст
  el.className = "form-message show " + (kind || "info");
}

function hideMessage(el) {
  el.textContent = "";
  el.className = "form-message";
}

function setFieldError(inputId, errorId, text) {
  const input = $("#" + inputId);
  const err = $("#" + errorId);
  if (err) err.textContent = text || "";
  if (input) input.setAttribute("aria-invalid", text ? "true" : "false");
}

// ---------------------------------------------------------------------------
// Форматирование
// ---------------------------------------------------------------------------
function formatPrice(price) {
  if (price === 0) return "0 ₽ (бесплатно)";
  return new Intl.NumberFormat("ru-RU").format(price) + " ₽";
}

function todayISO() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

// ---------------------------------------------------------------------------
// Сессия / навигация
// ---------------------------------------------------------------------------
async function refreshSession() {
  try {
    state.user = await api("/api/me");
  } catch {
    state.user = null;
  }
  renderNav();
  renderSections();
}

function renderNav() {
  const btnAuth = $("#btn-auth");
  const btnLogout = $("#btn-logout");
  const navUser = $("#nav-user");
  const navAdmin = $("#nav-admin");
  const isAdmin = !!state.user && state.user.role === "admin";
  if (state.user) {
    btnAuth.hidden = true;
    btnLogout.hidden = false;
    navUser.hidden = false;
    navUser.textContent = state.user.full_name;
  } else {
    btnAuth.hidden = false;
    btnLogout.hidden = true;
    navUser.hidden = true;
  }
  if (navAdmin) navAdmin.hidden = !isAdmin;
}

function renderSections() {
  const loggedIn = !!state.user;
  const isClient = loggedIn && state.user.role === "client";
  $("#auth").hidden = loggedIn;
  $("#booking").hidden = !isClient;
  $("#cabinet").hidden = !isClient;

  // при смене сессии сбрасываем сообщения форм и черновики —
  // данные прошлой сессии не должны «висеть» в новой
  hideMessage($("#msg-login"));
  hideMessage($("#msg-register"));
  hideMessage($("#msg-booking"));

  if (isClient) {
    $("#cabinet-welcome").textContent =
      `Здравствуйте, ${state.user.full_name}! contact: ${state.user.contact}`;
    loadBookings();
  }
}

// ---------------------------------------------------------------------------
// Услуги
// ---------------------------------------------------------------------------
async function loadServices() {
  const data = await api("/api/services");
  state.services = data.services;
  state.slotHours = data.slot_hours;

  // карточки
  const grid = $("#services-grid");
  grid.textContent = "";
  for (const s of state.services) {
    const card = document.createElement("article");
    card.className = "service-card";

    const icon = document.createElement("img");
    icon.src = SERVICE_ICONS[s.name] || "img/icon-diagnostics.svg";
    icon.alt = "";
    icon.width = 56; icon.height = 56;

    const h3 = document.createElement("h3");
    h3.textContent = s.name;

    const price = document.createElement("div");
    price.className = "price";
    price.textContent = formatPrice(s.price);

    card.append(icon, h3, price);
    if (s.note) {
      const note = document.createElement("div");
      note.className = "note";
      note.textContent = s.note;
      card.append(note);
    }
    grid.append(card);
  }

  // селект в форме записи
  const select = $("#bk-service");
  select.textContent = "";
  for (const s of state.services) {
    const opt = document.createElement("option");
    opt.value = s.name;
    opt.textContent = `${s.name} — ${formatPrice(s.price)}`;
    select.append(opt);
  }
  updateTotal();
}

function updateTotal() {
  const name = $("#bk-service").value;
  const s = state.services.find((x) => x.name === name);
  $("#bk-total").textContent = s ? formatPrice(s.price) : "—";
}

// ---------------------------------------------------------------------------
// Слоты
// ---------------------------------------------------------------------------
async function loadSlots() {
  const date = $("#bk-date").value;
  const wrap = $("#bk-slots");
  const hidden = $("#bk-time");
  state.selectedTime = null;
  hidden.value = "";

  // чистим старые кнопки, оставляем span с ошибкой
  wrap.querySelectorAll(".slot-btn").forEach((b) => b.remove());

  if (!date) return;

  let data;
  try {
    data = await api("/api/slots?date=" + encodeURIComponent(date));
  } catch (e) {
    showMessage($("#msg-booking"), "Не удалось загрузить слоты: " + e.message, "error");
    return;
  }

  for (const slot of data.slots) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "slot-btn";
    btn.textContent = slot.time;
    btn.disabled = slot.busy;
    btn.setAttribute("aria-pressed", "false");
    btn.setAttribute("aria-label",
      `Время ${slot.time}${slot.busy ? ", занято" : ", свободно"}`);
    btn.addEventListener("click", () => {
      wrap.querySelectorAll(".slot-btn").forEach((b) =>
        b.setAttribute("aria-pressed", "false"));
      btn.setAttribute("aria-pressed", "true");
      state.selectedTime = slot.time;
      hidden.value = slot.time;
      setFieldError("bk-date", "err-bk-time", "");
    });
    wrap.append(btn);
  }
}

// ---------------------------------------------------------------------------
// Запись
// ---------------------------------------------------------------------------
async function submitBooking(event) {
  event.preventDefault();
  hideMessage($("#msg-booking"));
  ["err-bk-service", "err-bk-date", "err-bk-time", "err-bk-comment"].forEach(
    (id) => { const el = $("#" + id); if (el) el.textContent = ""; });

  const service = $("#bk-service").value;
  const date = $("#bk-date").value;
  const time = state.selectedTime;
  const comment = $("#bk-comment").value;

  let valid = true;
  if (!service) { setFieldError("bk-service", "err-bk-service", "Выберите услугу"); valid = false; }
  if (!date) { setFieldError("bk-date", "err-bk-date", "Укажите дату"); valid = false; }
  if (!time) {
    const err = $("#err-bk-time");
    if (err) err.textContent = "Выберите свободное время";
    valid = false;
  }
  if (comment.length > 500) {
    setFieldError("bk-comment", "err-bk-comment", "Максимум 500 символов");
    valid = false;
  }
  if (!valid) return;

  const btn = $("#booking-form button[type=submit]");
  btn.disabled = true;
  try {
    await api("/api/bookings", {
      method: "POST",
      body: { service, date, time, comment },
    });
    // успех — очищаем форму и обновляем список
    $("#bk-comment").value = "";
    state.selectedTime = null;
    $("#bk-time").value = "";
    showMessage($("#msg-booking"), "Запись создана! Она появилась в личном кабинете.", "success");
    await Promise.all([loadSlots(), loadBookings()]);
  } catch (e) {
    // сетевая ошибка или 409 — форму НЕ очищаем, данные сохраняются
    showMessage($("#msg-booking"),
      e.status === 409 ? e.message + " — выберите другое время." : "Ошибка: " + e.message,
      "error");
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Кабинет: список записей
// ---------------------------------------------------------------------------
async function loadBookings() {
  const list = $("#bookings-list");
  let data;
  try {
    data = await api("/api/bookings");
  } catch (e) {
    list.textContent = "";
    const p = document.createElement("p");
    p.className = "form-message error show";
    p.textContent = "Не удалось загрузить записи: " + e.message;
    list.append(p);
    return;
  }

  list.textContent = "";
  if (!data.bookings.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const img = document.createElement("img");
    img.src = "img/empty.svg";
    img.alt = "";
    const p = document.createElement("p");
    p.textContent = "Записей пока нет. Выберите услугу и время выше — и первая запись появится здесь.";
    empty.append(img, p);
    list.append(empty);
    return;
  }

  for (const b of data.bookings) {
    const item = document.createElement("article");
    item.className = "booking-item";

    const head = document.createElement("div");
    head.className = "booking-head";

    const h3 = document.createElement("h3");
    h3.textContent = `${b.service} — ${formatPrice(b.price)}`;

    const badge = document.createElement("span");
    badge.className = "status-badge status-" + b.status;
    badge.textContent = b.status_label;

    head.append(h3, badge);

    const when = document.createElement("p");
    when.style.color = "var(--ink-soft)";
    when.textContent = `Дата: ${b.book_date} в ${b.book_time}` +
      (b.comment ? ` · Комментарий: ${b.comment}` : "");

    item.append(head, when);

    // переписка
    if (b.messages && b.messages.length) {
      const box = document.createElement("div");
      box.className = "messages";
      for (const m of b.messages) {
        const msg = document.createElement("div");
        msg.className = "message " + (m.author_role === "admin" ? "admin" : "client");
        const who = document.createElement("span");
        who.className = "who";
        who.textContent = (m.author_role === "admin" ? "Клиника" : "Вы") +
          " · " + m.created_at.replace("T", " ");
        const text = document.createElement("span");
        text.textContent = m.text; // XSS как текст
        msg.append(who, text);
        box.append(msg);
      }
      item.append(box);
    }

    // форма ответа (только если запись не завершена)
    if (b.status !== "done") {
      const form = document.createElement("form");
      form.className = "form-grid";
      form.style.marginTop = "12px";

      const field = document.createElement("div");
      field.className = "field";
      const label = document.createElement("label");
      label.textContent = "Сообщение клинике";
      label.setAttribute("for", `msg-${b.id}`);
      const input = document.createElement("input");
      input.type = "text";
      input.id = `msg-${b.id}`;
      input.maxLength = 1000;
      input.required = true;
      field.append(label, input);

      const btn = document.createElement("button");
      btn.type = "submit";
      btn.className = "btn btn-ghost btn-small";
      btn.textContent = "Отправить";
      btn.style.justifySelf = "start";

      form.append(field, btn);
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        btn.disabled = true;
        try {
          await api(`/api/bookings/${b.id}/messages`, { method: "POST", body: { text } });
          input.value = "";
          await loadBookings();
        } catch (e) {
          showMessage($("#msg-booking"), "Не удалось отправить: " + e.message, "error");
        } finally {
          btn.disabled = false;
        }
      });
      item.append(form);
    }

    list.append(item);
  }
}

// ---------------------------------------------------------------------------
// Авторизация
// ---------------------------------------------------------------------------
function switchTab(which) {
  const isLogin = which === "login";
  $("#tab-login").setAttribute("aria-selected", String(isLogin));
  $("#tab-register").setAttribute("aria-selected", String(!isLogin));
  $("#panel-login").hidden = !isLogin;
  $("#panel-register").hidden = isLogin;
}

async function submitLogin(event) {
  event.preventDefault();
  hideMessage($("#msg-login"));
  setFieldError("login-login", "err-login-login", "");
  setFieldError("login-password", "err-login-password", "");

  const login = $("#login-login").value.trim();
  const password = $("#login-password").value;
  let valid = true;
  if (!login) { setFieldError("login-login", "err-login-login", "Введите логин"); valid = false; }
  if (!password) { setFieldError("login-password", "err-login-password", "Введите пароль"); valid = false; }
  if (!valid) return;

  try {
    await api("/api/login", { method: "POST", body: { login, password } });
    $("#login-password").value = "";
    await refreshSession();
    // админ сразу попадает в админку — без промежуточной страницы
    if (state.user && state.user.role === "admin") {
      window.location.href = "/admin";
      return;
    }
    $("#cabinet").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    showMessage($("#msg-login"), e.message, "error");
  }
}

async function submitRegister(event) {
  event.preventDefault();
  hideMessage($("#msg-register"));
  ["err-reg-login", "err-reg-password", "err-reg-fullname", "err-reg-contact"]
    .forEach((id) => { const el = $("#" + id); if (el) el.textContent = ""; });

  const login = $("#reg-login").value.trim();
  const password = $("#reg-password").value;
  const full_name = $("#reg-fullname").value.trim();
  const contact = $("#reg-contact").value.trim();

  let valid = true;
  if (login.length < 3) { setFieldError("reg-login", "err-reg-login", "Минимум 3 символа"); valid = false; }
  if (password.length < 6) { setFieldError("reg-password", "err-reg-password", "Минимум 6 символов"); valid = false; }
  if (full_name.length < 3) { setFieldError("reg-fullname", "err-reg-fullname", "Минимум 3 символа"); valid = false; }
  if (!contact) { setFieldError("reg-contact", "err-reg-contact", "Укажите телефон или email"); valid = false; }
  if (!valid) return;

  try {
    await api("/api/register", {
      method: "POST",
      body: { login, password, full_name, contact },
    });
    // успех: очищаем форму — данные сохранены на сервере,
    // черновик прошлой сессии не должен висеть в новой
    $("#reg-login").value = "";
    $("#reg-password").value = "";
    $("#reg-fullname").value = "";
    $("#reg-contact").value = "";
    await refreshSession();
    $("#cabinet").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    showMessage($("#msg-register"), e.message, "error");
  }
}

async function logout() {
  try { await api("/api/logout", { method: "POST", body: {} }); } catch { /* уже вышли */ }
  state.user = null;
  // сбрасываем сообщения и черновики форм при выходе
  hideMessage($("#msg-login"));
  hideMessage($("#msg-register"));
  hideMessage($("#msg-booking"));
  $("#login-password").value = "";
  $("#reg-password").value = "";
  renderNav();
  renderSections();
}

// ---------------------------------------------------------------------------
// Инициализация
// ---------------------------------------------------------------------------
function init() {
  // дата по умолчанию — сегодня
  $("#bk-date").min = todayISO();
  $("#bk-date").value = todayISO();

  $("#tab-login").addEventListener("click", () => switchTab("login"));
  $("#tab-register").addEventListener("click", () => switchTab("register"));
  $("#panel-login").addEventListener("submit", submitLogin);
  $("#panel-register").addEventListener("submit", submitRegister);
  $("#booking-form").addEventListener("submit", submitBooking);
  $("#bk-service").addEventListener("change", updateTotal);
  $("#bk-date").addEventListener("change", loadSlots);

  $("#btn-auth").addEventListener("click", () => {
    $("#auth").hidden = false;
    $("#auth").scrollIntoView({ behavior: "smooth" });
  });
  $("#btn-logout").addEventListener("click", logout);
  $("#cta-book").addEventListener("click", () => {
    if (!state.user) {
      $("#auth").hidden = false;
      $("#auth").scrollIntoView({ behavior: "smooth" });
    } else if (state.user.role === "admin") {
      window.location.href = "/admin";
    } else {
      $("#booking").scrollIntoView({ behavior: "smooth" });
    }
  });

  loadServices()
    .then(() => refreshSession())
    .then(() => loadSlots())
    .catch((e) => {
      showMessage($("#msg-login"), "Сервер недоступен: " + e.message, "error");
    });
}

document.addEventListener("DOMContentLoaded", init);
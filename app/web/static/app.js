const SOURCE_META = {
  workua: { label: "Work.ua", cls: "badge-workua", color: "#3b82f6" },
  rabota: { label: "robota.ua", cls: "badge-rabota", color: "#a855f7" },
  olx:    { label: "OLX", cls: "badge-olx", color: "#10b981" },
};
const STAGE_META = {
  "":          { label: "Новая", cls: "" },
  "applied":   { label: "📨 Откликнулся", cls: "badge-applied" },
  "interview": { label: "🗓 Собеседование", cls: "badge-interview" },
  "offer":     { label: "🎉 Оффер", cls: "badge-offer" },
  "rejected":  { label: "❌ Отказ", cls: "badge-rejected" },
};
const QUICK_CITIES = ["Киев", "удалённо", "Львов", "Харьков", "Одесса", "Днепр", "Запорожье", "Винница", "вся Украина"];

// ── Telegram Mini App detection & token bootstrap ──
const tgApp =
  window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData
    ? window.Telegram.WebApp
    : null;

(() => {
  const params = new URLSearchParams(window.location.search);
  const urlToken = (params.get("token") || "").trim();
  if (urlToken) {
    localStorage.setItem("vr_web_token", urlToken);
    params.delete("token");
    const clean = params.toString();
    window.history.replaceState({}, "", window.location.pathname + (clean ? `?${clean}` : ""));
  }
})();

function tgHaptic(style = "light") {
  try {
    if (tgApp && tgApp.HapticFeedback) tgApp.HapticFeedback.impactOccurred(style);
  } catch {}
}

const state = {
  view: "feed",
  tab: "all",
  stage: "",
  source: "",
  q: "",
  sort: "newest",
  remote: false,
  withSalary: false,
  limit: 60,
  editingNoteKey: null,
  data: null,
  user: null,
  authMode: "",
  botUsername: "",
  tgPollTimer: null,
  draft: { keywords: [], exclude: [], cities: [], employment: [] },
  webToken: localStorage.getItem("vr_web_token") || "",
  anSource: "",
  anNoMil: null,
  anNoMed: null,
  anData: null,
};

const fmtUah = (n) => (n > 0 ? `${Math.round(n).toLocaleString("ru-RU")} грн` : "—");

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightKeywords(rawText) {
  const safe = esc(rawText);
  const kws = ((state.data && state.data.settings && state.data.settings.keywords) || [])
    .map((k) => k.trim())
    .filter((k) => k.length >= 2);
  if (!kws.length) return safe;
  const pattern = new RegExp(`(${kws.map((k) => escapeRegExp(esc(k))).join("|")})`, "gi");
  return safe.replace(pattern, `<mark class="kw-hit">$1</mark>`);
}

let toastTimer = null;
function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

// ── Theme ──
function applyTheme(theme) {
  document.body.classList.toggle("theme-light", theme === "light");
  $("#btnTheme").textContent = theme === "light" ? "☀️" : "🌙";
  localStorage.setItem("vr_theme", theme);
}
if (tgApp) {
  document.body.classList.add("is-tg-miniapp");
  try {
    tgApp.ready();
    tgApp.expand();
  } catch {}
  applyTheme(tgApp.colorScheme === "light" ? "light" : "dark");
  try {
    tgApp.onEvent("themeChanged", () => {
      applyTheme(tgApp.colorScheme === "light" ? "light" : "dark");
    });
  } catch {}
} else {
  applyTheme(localStorage.getItem("vr_theme") || "dark");
}
$("#btnTheme").addEventListener("click", () => {
  tgHaptic();
  const next = document.body.classList.contains("theme-light") ? "dark" : "light";
  applyTheme(next);
});

function showAuthGate(errText = "", infoText = "", hideForms = false) {
  $("#authGate").classList.remove("hidden");
  const errEl = $("#authError");
  const infoEl = $("#authInfo");
  errEl.textContent = errText;
  errEl.classList.toggle("hidden", !errText);
  infoEl.textContent = infoText;
  infoEl.classList.toggle("hidden", !infoText);
  $("#authTgBlock").classList.toggle("hidden", hideForms || !state.botUsername);
  $("#authTabs").classList.toggle("hidden", hideForms);
  if (hideForms) {
    $("#authFormLogin").classList.add("hidden");
    $("#authFormReg").classList.add("hidden");
  }
}

function hideAuthGate() {
  $("#authGate").classList.add("hidden");
  $("#authError").classList.add("hidden");
  $("#authInfo").classList.add("hidden");
  if (state.tgPollTimer) {
    clearInterval(state.tgPollTimer);
    state.tgPollTimer = null;
  }
  $("#tgWaitBox").classList.add("hidden");
}

// ── API helper with Telegram Mini App initData & cookie sessions ──
async function api(url, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (tgApp && tgApp.initData) headers["X-Telegram-Init-Data"] = tgApp.initData;
  if (state.webToken) headers["X-Web-Token"] = state.webToken;
  const res = await fetch(url, { credentials: "same-origin", ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 || (res.status === 403 && data.reason)) {
    if (!url.startsWith("/api/auth/")) {
      showAuthGate(data.error || "", "", Boolean(tgApp && data.reason));
    }
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function setView(view) {
  state.view = view;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  const isList = view === "feed" || view === "saved" || view === "crm";
  $("#viewFeed").classList.toggle("hidden", !isList);
  $("#viewSettings").classList.toggle("hidden", view !== "settings");
  $("#viewBlacklist").classList.toggle("hidden", view !== "blacklist");
  $("#viewStats").classList.toggle("hidden", view !== "stats");
  $("#viewAdmin").classList.toggle("hidden", view !== "admin");

  if (view === "saved") {
    $("#feedHeading").textContent = "⭐ Избранные вакансии";
    $("#tabPills").classList.add("hidden");
    $("#crmPills").classList.add("hidden");
    loadVacancies(true);
  } else if (view === "crm") {
    $("#feedHeading").textContent = "📋 Мои отклики (мини-CRM)";
    $("#tabPills").classList.add("hidden");
    $("#crmPills").classList.remove("hidden");
    loadVacancies(true);
  } else if (view === "feed") {
    $("#feedHeading").textContent = "Лента вакансий";
    $("#tabPills").classList.remove("hidden");
    $("#crmPills").classList.add("hidden");
    loadVacancies(true);
  } else if (view === "settings" && state.data) {
    renderSettingsForm(state.data.settings);
  } else if (view === "blacklist" && state.data) {
    renderBlacklist(state.data.blocked_companies);
  } else if (view === "stats" && state.data) {
    renderStats(state.data);
    loadAnalytics();
  } else if (view === "admin") {
    loadAdminOverview();
  }
}

async function loadState(updateForm = false) {
  try {
    const data = await api("/api/state");
    state.data = data;
    state.user = data.user || null;
    state.authMode = data.auth_mode || "";

    if (state.user) {
      const isAdmin = state.user.role === "admin";
      $("#userPill").classList.remove("hidden");
      $("#userPillName").textContent = `${isAdmin ? "👑 " : "👤 "}${state.user.display_name || state.user.username}`;
      $("#userPillSub").textContent = state.user.username ? `@${state.user.username}` : (state.user.telegram_id ? "Telegram аккаунт" : "профиль");
      $("#btnLogout").classList.toggle("hidden", Boolean(tgApp) || state.authMode === "local_direct");
      $("#navAdminBtn").classList.toggle("hidden", !isAdmin);
      $("#fieldInterval").classList.toggle("hidden", !isAdmin);
      $("#inCredUser").value = state.user.username || "";
      $("#credHint").textContent = state.user.has_password
        ? `Логин задан (${state.user.username}). Можно сменить логин или пароль в любой момент.`
        : "Логин/пароль ещё не заданы — задайте их здесь, чтобы входить с любого браузера без Telegram.";
    }

    $("#statusDot").classList.toggle("paused", data.paused);
    $("#statusDot").classList.toggle("quiet", !data.paused && !!data.quiet_active);
    $("#statusLabel").textContent = data.checking
      ? "Идёт проверка..."
      : data.paused
        ? "На паузе"
        : data.quiet_active
          ? `🌙 Тихие до ${data.settings.quiet_end}`
          : (data.has_bot ? "Бот активен" : "Локальный режим");

    $("#btnPause").classList.toggle("hidden", !data.has_bot);
    $("#btnPause").textContent = data.paused ? "▶️ Возобновить" : "⏸ Пауза рассылки";

    const crm = data.stats.crm || { total: 0, applied: 0, interview: 0, offer: 0, rejected: 0 };
    $("#navTotal").textContent = data.stats.total;
    $("#navSaved").textContent = data.stats.saved;
    $("#navCrm").textContent = crm.total;
    $("#navBlocked").textContent = data.stats.blocked_companies;

    $("#kpiTotal").textContent = data.stats.total;
    $("#kpiToday").textContent = data.stats.today_sent;
    $("#kpiSaved").textContent = `${data.stats.saved} / ${crm.total}`;
    $("#kpiCrmSub").textContent = `${crm.applied} откл. · ${crm.interview} собес. · ${crm.offer} оффер`;
    $("#kpiPending").textContent = data.stats.pending;
    $("#kpiBlockedSub").textContent = `${data.stats.blocked_companies} компаний в блок-листе`;

    const hasPending = data.stats.pending > 0;
    $("#queueBanner").classList.toggle("hidden", !hasPending);
    $("#queueCnt").textContent = data.stats.pending;

    $("#sidebarSources").innerHTML = data.sources.map((s) => {
      const dotCls = !s.enabled ? "off" : (s.state === "ok" ? "ok" : (s.state === "error" ? "error" : ""));
      return `<div class="source-row" title="${esc(s.detail)}">
        <div class="source-row-left"><span class="s-dot ${dotCls}"></span>${esc(s.name)}</div>
        <span class="source-status-txt">${s.enabled ? esc(s.detail) : "выкл"}</span>
      </div>`;
    }).join("");

    if (updateForm) renderSettingsForm(data.settings);
    if (state.view === "blacklist") renderBlacklist(data.blocked_companies);
    if (state.view === "stats") {
      renderStats(data);
      loadAnalytics();
    }
  } catch (err) {
    console.error(err);
  }
}

function buildFilterQuery(limitVal) {
  const effectiveTab = state.view === "saved" ? "saved" : (state.view === "crm" ? "crm" : state.tab);
  return new URLSearchParams({
    tab: effectiveTab,
    source: state.source,
    stage: state.view === "crm" ? state.stage : "",
    q: state.q,
    sort: state.sort,
    remote: state.remote ? "1" : "0",
    salary: state.withSalary ? "1" : "0",
    limit: String(limitVal),
  });
}

async function loadVacancies(resetLimit = false) {
  if (resetLimit) state.limit = 60;
  const params = buildFilterQuery(state.limit);
  try {
    const data = await api(`/api/vacancies?${params}`);
    renderVacancies(data.items);
    const hasMore = data.total > data.items.length;
    $("#loadMoreWrap").classList.toggle("hidden", !hasMore);
    if (hasMore) {
      $("#btnLoadMore").textContent = `Показать ещё (${data.items.length} из ${data.total})`;
    }
  } catch (err) {
    toast("Ошибка загрузки вакансий: " + err.message);
  }
}

function renderVacancies(items) {
  const list = $("#vacList");
  if (!items.length) {
    list.innerHTML = `<div class="empty-state">
      <h3>Пока ничего не найдено</h3>
      <p>Измените фильтры или нажмите «⚡ Проверить сейчас» (клавиша R), чтобы загрузить свежие вакансии.</p>
    </div>`;
    return;
  }

  list.innerHTML = items.map((v) => {
    const sm = SOURCE_META[v.source] || { label: v.source, cls: "badge-status" };
    const stInfo = STAGE_META[v.stage || ""] || STAGE_META[""];
    const stageBadge = v.stage ? `<span class="badge ${stInfo.cls}">${esc(stInfo.label)}</span>` : "";
    const statusBadge = v.notified === 1
      ? `<span class="badge badge-status">Отправлено</span>`
      : (v.notified === 0 ? `<span class="badge badge-pending">В очереди</span>` : `<span class="badge badge-status">В базе</span>`);
    const remoteBadge = v.remote ? `<span class="badge badge-remote">🌍 Удалённо</span>` : "";
    const salEl = v.salary
      ? `<div class="vac-salary">${esc(v.salary)}</div>`
      : `<div class="vac-salary empty">ЗП не указана</div>`;
    const descEl = v.description ? `<div class="vac-desc">${highlightKeywords(v.description)}</div>` : "";
    const isEditingNote = state.editingNoteKey === v.key;
    const noteDisplay = (!isEditingNote && v.note) ? `<div class="vac-note">📝 ${esc(v.note)}</div>` : "";
    const noteEditor = isEditingNote
      ? `<div class="note-editor">
          <textarea data-note-input="${esc(v.key)}" placeholder="Заметка: контакт HR, этап, впечатления...">${esc(v.note || "")}</textarea>
          <div style="display:flex; flex-direction:column; gap:6px;">
            <button class="btn btn-sm btn-primary" data-act="save-note" data-key="${esc(v.key)}">💾</button>
            <button class="btn btn-sm btn-ghost" data-act="cancel-note">✖</button>
          </div>
        </div>`
      : "";
    const blkBtn = v.company
      ? `<button class="btn btn-sm" data-act="block" data-co="${esc(v.company)}">🚫 Компания</button>`
      : "";
    const hideBtn = v.hidden
      ? `<button class="btn btn-sm" data-act="unhide" data-key="${esc(v.key)}">↩ Вернуть</button>`
      : `<button class="btn btn-sm btn-ghost" data-act="hide" data-key="${esc(v.key)}">✕ Скрыть</button>`;

    const stageOptions = [
      ["", "Статус: Новая"],
      ["applied", "📨 Откликнулся"],
      ["interview", "🗓 Собеседование"],
      ["offer", "🎉 Оффер"],
      ["rejected", "❌ Отказ"],
    ].map(([val, lbl]) => `<option value="${val}" ${v.stage === val ? "selected" : ""}>${lbl}</option>`).join("");

    return `<article class="vac-card">
      <div class="vac-top">
        <div style="flex:1; min-width: 240px;">
          <div class="vac-badges">
            <span class="badge ${sm.cls}">${esc(sm.label)}</span>
            ${stageBadge}
            ${remoteBadge}
            ${statusBadge}
          </div>
          <a class="vac-title" href="${esc(v.url || "#")}" target="_blank" rel="noopener">${highlightKeywords(v.title || "Без названия")}</a>
        </div>
        ${salEl}
      </div>
      <div class="vac-meta">
        <span>🏢 ${esc(v.company || "Компания не указана")}</span>
        <span>📍 ${esc(v.city || "—")}</span>
        ${v.employment ? `<span>📋 ${esc(v.employment)}</span>` : ""}
        ${v.published ? `<span>🕒 ${esc(v.published)}</span>` : ""}
      </div>
      ${descEl}
      ${noteDisplay}
      ${noteEditor}
      <div class="vac-footer">
        <div class="vac-actions">
          ${v.url ? `<a class="btn btn-sm btn-primary" href="${esc(v.url)}" target="_blank" rel="noopener">Открыть ↗</a>` : ""}
          <button class="btn btn-sm" data-act="copy-reply" data-title="${esc(v.title)}" data-co="${esc(v.company)}">📋 Отклик</button>
          <select class="stage-select" data-stage-key="${esc(v.key)}" aria-label="Статус отклика">${stageOptions}</select>
          <button class="btn btn-sm" data-act="edit-note" data-key="${esc(v.key)}">📝 ${v.note ? "Заметка" : "+ Заметка"}</button>
          <button class="btn btn-sm btn-star ${v.saved ? "saved" : ""}" data-act="save" data-key="${esc(v.key)}">
            ${v.saved ? "⭐ В избранном" : "⭐ Сохранить"}
          </button>
          ${blkBtn}
          ${hideBtn}
        </div>
        <span class="vac-date">${esc(v.first_seen)}</span>
      </div>
    </article>`;
  }).join("");
}

function renderChipBox(containerId, arr, chipClass, placeholder) {
  const box = $(containerId);
  box.innerHTML = "";
  arr.forEach((val, idx) => {
    const chip = document.createElement("span");
    chip.className = `chip ${chipClass}`;
    chip.innerHTML = `${esc(val)} <button type="button" aria-label="Удалить">&times;</button>`;
    chip.querySelector("button").onclick = () => {
      arr.splice(idx, 1);
      renderChipBox(containerId, arr, chipClass, placeholder);
    };
    box.appendChild(chip);
  });
  const input = document.createElement("input");
  input.className = "chip-input";
  input.placeholder = placeholder;
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      const v = input.value.replace(/,/g, "").trim();
      if (v && !arr.some((x) => x.toLowerCase() === v.toLowerCase())) {
        arr.push(v);
        renderChipBox(containerId, arr, chipClass, placeholder);
      } else {
        input.value = "";
      }
    } else if (e.key === "Backspace" && !input.value && arr.length) {
      arr.pop();
      renderChipBox(containerId, arr, chipClass, placeholder);
    }
  });
  box.appendChild(input);
}

function renderSettingsForm(s) {
  state.draft.keywords = [...s.keywords];
  state.draft.exclude = [...s.exclude];
  state.draft.cities = [...s.cities];

  renderChipBox("#chipsKeywords", state.draft.keywords, "", "Добавить ключ + Enter...");
  renderChipBox("#chipsExclude", state.draft.exclude, "exclude", "Добавить исключение + Enter...");
  renderChipBox("#chipsCities", state.draft.cities, "city", "Добавить город + Enter...");

  $("#quickCities").innerHTML = QUICK_CITIES.map((c) =>
    `<button type="button" class="quick-chip" data-qcity="${esc(c)}">+ ${esc(c)}</button>`
  ).join("");
  document.querySelectorAll("[data-qcity]").forEach((btn) => {
    btn.onclick = () => {
      const val = btn.dataset.qcity;
      if (!state.draft.cities.some((x) => x.toLowerCase() === val.toLowerCase())) {
        state.draft.cities.push(val);
        renderChipBox("#chipsCities", state.draft.cities, "city", "Добавить город + Enter...");
      }
    };
  });

  $("#swNoCv").checked = !!s.no_cv;
  $("#swNoExp").checked = !!s.no_experience;
  $("#swDisab").checked = !!s.disability;
  $("#swStudents").checked = !!s.students;
  $("#swReservation").checked = !!s.reservation;
  $("#swNoAgencies").checked = !!s.no_agencies;
  $("#swNoMilitary").checked = !!s.no_military;
  $("#swNoMedical").checked = !!s.no_medical;
  $("#swHasPhone").checked = !!s.has_phone;
  $("#swCross").checked = !!s.cross_source_dedup;
  $("#swAllKw").checked = !!s.require_all_keywords;
  $("#swStrict").checked = !!s.strict_salary;

  state.draft.employment = [...(s.employment || [])];
  syncEmpPills();
  $("#inReplyTemplate").value = s.reply_template || "";

  const en = new Set(s.enabled_sources || []);
  $("#swSrcWorkua").checked = en.has("workua");
  $("#swSrcRabota").checked = en.has("rabota");
  $("#swSrcOlx").checked = en.has("olx");

  $("#inSalary").value = Math.round(s.salary_min || 0);
  $("#inInterval").value = Math.round(s.check_interval || 180);
  $("#inMaxSend").value = s.max_send_per_cycle || 10;

  $("#swQuiet").checked = !!s.quiet_enabled;
  $("#inQuietStart").value = s.quiet_start || "23:00";
  $("#inQuietEnd").value = s.quiet_end || "08:00";
}

function renderBlacklist(items) {
  const el = $("#blkList");
  if (!items.length) {
    el.innerHTML = `<div class="empty-state"><h3>Чёрный список пуст</h3><p>Добавьте компанию выше или нажмите «🚫 Компания» на любой вакансии.</p></div>`;
    return;
  }
  el.innerHTML = items.map((b) => `<div class="blk-item">
    <div>
      <div style="font-weight:600;">${esc(b.display_name)}</div>
      <div style="font-size:12px; color:var(--text-dim);">добавлена ${esc(b.created_at)}</div>
    </div>
    <button class="btn btn-sm btn-danger" data-unblk="${esc(b.name_norm)}">♻️ Разблокировать</button>
  </div>`).join("");
}

function renderStats(data) {
  const days = data.stats.days || [];
  const maxDay = Math.max(...days.map((d) => d.total), 1);
  $("#daysChart").innerHTML = days.map((d) => {
    const pct = Math.max(4, Math.round((d.total / maxDay) * 100));
    return `<div class="chart-col" title="${esc(d.date)}: найдено ${d.total}, отправлено ${d.sent}">
      <div class="chart-val">${d.total}</div>
      <div class="chart-bar-wrap"><div class="chart-bar" style="height:${pct}%"></div></div>
      <div class="chart-lbl">${esc(d.label)}</div>
    </div>`;
  }).join("");

  renderSourceBars(data, state.anData);

  const crm = data.stats.crm || { applied: 0, interview: 0, offer: 0, rejected: 0 };
  $("#crmFunnel").innerHTML = [
    ["📨 Откликнулся", crm.applied, "#60a5fa"],
    ["🗓 Собеседование", crm.interview, "#c084fc"],
    ["🎉 Оффер", crm.offer, "#10b981"],
    ["❌ Отказ", crm.rejected, "#f87171"],
  ].map(([lbl, val, color]) => `<div class="kpi-card">
    <div class="kpi-label">${lbl}</div>
    <div class="kpi-val" style="color:${color};">${val}</div>
  </div>`).join("");
}

function renderSourceBars(data, an) {
  const bySrcMap = {};
  ((an && an.by_source) || []).forEach((x) => { bySrcMap[x.source] = x; });
  const maxSrc = Math.max(
    ...data.sources.map((s) => (bySrcMap[s.source] ? bySrcMap[s.source].count : ((data.stats.by_source || {})[s.source] || 0))),
    1
  );
  $("#sourceBars").innerHTML = data.sources.map((s) => {
    const m = bySrcMap[s.source];
    const cnt = m ? m.count : ((data.stats.by_source || {})[s.source] || 0);
    const today = (data.stats.today_by_source || {})[s.source] || 0;
    const pct = Math.round((cnt / maxSrc) * 100);
    const color = (SOURCE_META[s.source] || {}).color || "#6366f1";
    const salInfo = m && m.median > 0
      ? `мед. ${fmtUah(m.median)} · ср. ${fmtUah(m.avg)} · с ЗП ${m.with_salary_pct}%`
      : `сегодня: ${today}`;
    return `<div class="src-bar-row">
      <div class="src-bar-head">
        <strong>${esc(s.name)}</strong>
        <span style="color:var(--text-muted); font-family:var(--mono); font-size:12px;">${cnt} вак. · ${esc(salInfo)}</span>
      </div>
      <div class="src-track"><div class="src-fill" style="width:${pct}%; background:${color};"></div></div>
      <div style="font-size:12px; color:var(--text-dim); margin-top:4px;">${esc(s.detail)}</div>
    </div>`;
  }).join("");
}

async function loadAnalytics() {
  if (state.anNoMil === null && state.data && state.data.settings) {
    state.anNoMil = !!state.data.settings.no_military;
    state.anNoMed = !!state.data.settings.no_medical;
  }
  $("#anNoMil").classList.toggle("active-green", !!state.anNoMil);
  $("#anNoMed").classList.toggle("active-green", !!state.anNoMed);
  document.querySelectorAll("#anSrcPills .pill").forEach((p) => {
    p.classList.toggle("active", p.dataset.ansrc === state.anSource);
  });

  const qs = new URLSearchParams({
    exclude_military: state.anNoMil ? "1" : "0",
    exclude_medical: state.anNoMed ? "1" : "0",
    source: state.anSource,
  });
  try {
    const an = await api(`/api/analytics?${qs}`);
    state.anData = an;
    renderAnalytics(an);
  } catch (err) {
    toast("Ошибка загрузки аналитики: " + err.message);
  }
}

function renderAnalytics(an) {
  const s = an.summary || {};
  $("#anKpiMedian").textContent = fmtUah(s.median || 0);
  $("#anKpiAvgSub").textContent = `Средняя: ${fmtUah(s.avg || 0)} (${s.monthly_count || 0} мес. ЗП)`;
  $("#anKpiCorridor").textContent = s.p25 && s.p75
    ? `${Math.round(s.p25 / 1000)}к – ${Math.round(s.p75 / 1000)}к грн`
    : "—";
  $("#anKpiMinMaxSub").textContent = s.min && s.max
    ? `Мин ${fmtUah(s.min)} · Макс ${fmtUah(s.max)}`
    : "Нет данных по ЗП";
  $("#anKpiTotal").textContent = `${s.total || 0}`;
  $("#anKpiSalPctSub").textContent = `${s.with_salary_pct || 0}% с ЗП (${s.with_salary || 0} из ${s.total || 0})`;
  $("#anKpiResv").textContent = `${s.reservation_count || 0} / ${s.remote_count || 0}`;
  $("#anKpiDailySub").textContent = `Почасовых/дневных: ${s.daily_count || 0} · воен.: ${s.military_count || 0} · мед.: ${s.medical_count || 0}`;

  if (state.data) renderSourceBars(state.data, an);

  // Salary histogram
  const buckets = an.buckets || [];
  const maxB = Math.max(...buckets.map((b) => b.count), 1);
  $("#anSalaryBuckets").innerHTML = buckets.map((b) => {
    const h = b.count ? Math.max(8, Math.round((b.count / maxB) * 100)) : 3;
    return `<div class="chart-col" title="${esc(b.label)} грн: ${b.count} вак. (${b.pct}%)">
      <div class="chart-val">${b.count}</div>
      <div class="chart-bar-wrap"><div class="chart-bar" style="height:${h}%; background:linear-gradient(180deg, var(--green), var(--accent));"></div></div>
      <div class="chart-lbl">${esc(b.label)}</div>
    </div>`;
  }).join("");

  // Categories
  const cats = an.categories || [];
  const maxCat = Math.max(...cats.map((c) => c.count), 1);
  $("#anCategories").innerHTML = cats.length
    ? cats.map((c) => {
        const w = Math.max(4, Math.round((c.count / maxCat) * 100));
        return `<div class="an-cat-row">
          <div>
            <div class="an-cat-name">${esc(c.name)}</div>
            <div class="an-cat-meta">${c.count} вак. (${c.share_pct}%) · с ЗП: ${c.monthly_count}</div>
          </div>
          <div class="an-cat-bar-wrap"><div class="an-cat-bar-fill" style="width:${w}%"></div></div>
          <div class="an-cat-sal">${fmtUah(c.median)}<small>${c.avg ? `ср. ${fmtUah(c.avg)}` : "без ЗП"}</small></div>
        </div>`;
      }).join("")
    : `<div class="empty-state"><p>Пока недостаточно данных для разбивки по сферам.</p></div>`;

  // Top vacancies
  const tops = an.top_vacancies || [];
  $("#anTopVacancies").innerHTML = tops.length
    ? tops.map((v, idx) => {
        const sm = SOURCE_META[v.source] || { label: v.source, cls: "badge-status" };
        const resv = v.reservation ? `<span class="badge badge-offer">🛡 Бронь</span>` : "";
        const titleHtml = v.url
          ? `<a class="an-top-title" href="${esc(v.url)}" target="_blank" rel="noopener">${idx + 1}. ${esc(v.title)}</a>`
          : `<span class="an-top-title">${idx + 1}. ${esc(v.title)}</span>`;
        return `<div class="an-top-row">
          <div class="an-top-left">
            ${titleHtml}
            <div class="an-top-sub">
              <span class="badge ${sm.cls}">${esc(sm.label)}</span>
              <span>${esc(v.category)}</span>
              ${v.company ? `<span>🏢 ${esc(v.company)}</span>` : ""}
              ${v.city ? `<span>📍 ${esc(v.city)}</span>` : ""}
              ${resv}
            </div>
          </div>
          <div class="an-sal-badge">${esc(v.salary || fmtUah(v.salary_mid))}</div>
        </div>`;
      }).join("")
    : `<div class="empty-state"><p>Нет вакансий с месячной зарплатой в текущей выборке.</p></div>`;

  // Top companies
  const comps = an.top_companies || [];
  $("#anTopCompanies").innerHTML = comps.length
    ? comps.map((c) => `<div class="an-top-row">
        <div class="an-top-left">
          <div style="font-size:13.5px; font-weight:600;">${esc(c.company)}</div>
          <div class="an-top-sub">${c.count} ваканс.</div>
        </div>
        <div class="an-sal-badge">${c.median ? `мед. ${fmtUah(c.median)}` : "без ЗП"}</div>
      </div>`).join("")
    : `<div class="empty-state"><p>Нет данных по компаниям.</p></div>`;

  // Hourly activity (group into 12 two-hour slots so bars stay crisp on mobile)
  const hrs = an.by_hour || [];
  const slots = [];
  for (let i = 0; i < 24; i += 2) {
    const a = hrs[i] ? hrs[i].count : 0;
    const b = hrs[i + 1] ? hrs[i + 1].count : 0;
    slots.push({ label: `${String(i).padStart(2, "0")}`, count: a + b, title: `${String(i).padStart(2, "0")}:00–${String(i + 2).padStart(2, "0")}:00` });
  }
  const maxH = Math.max(...slots.map((x) => x.count), 1);
  $("#anHourChart").innerHTML = slots.map((x) => {
    const h = x.count ? Math.max(8, Math.round((x.count / maxH) * 100)) : 3;
    return `<div class="chart-col" title="${esc(x.title)}: ${x.count} вак.">
      <div class="chart-val">${x.count || ""}</div>
      <div class="chart-bar-wrap"><div class="chart-bar" style="height:${h}%"></div></div>
      <div class="chart-lbl">${esc(x.label)}</div>
    </div>`;
  }).join("");
}

document.querySelectorAll("#anSrcPills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    state.anSource = p.dataset.ansrc;
    loadAnalytics();
  });
});
$("#anNoMil").addEventListener("click", () => {
  state.anNoMil = !state.anNoMil;
  loadAnalytics();
});
$("#anNoMed").addEventListener("click", () => {
  state.anNoMed = !state.anNoMed;
  loadAnalytics();
});
$("#btnRefreshStats").addEventListener("click", () => {
  loadState();
});

// ── Events ──
document.querySelectorAll(".nav-btn").forEach((b) => {
  b.addEventListener("click", () => setView(b.dataset.view));
});

document.querySelectorAll("#tabPills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    state.tab = p.dataset.tab;
    document.querySelectorAll("#tabPills .pill").forEach((x) => x.classList.toggle("active", x === p));
    loadVacancies(true);
  });
});

document.querySelectorAll("#crmPills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    state.stage = p.dataset.stage;
    document.querySelectorAll("#crmPills .pill").forEach((x) => x.classList.toggle("active", x === p));
    loadVacancies(true);
  });
});

document.querySelectorAll("[data-qpreset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const [s, e] = btn.dataset.qpreset.split(",");
    $("#swQuiet").checked = true;
    $("#inQuietStart").value = s;
    $("#inQuietEnd").value = e;
  });
});

document.querySelectorAll("#srcPills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    state.source = p.dataset.src;
    document.querySelectorAll("#srcPills .pill").forEach((x) => x.classList.toggle("active", x === p));
    loadVacancies(true);
  });
});

function syncEmpPills() {
  const active = new Set((state.draft.employment || []).map((x) => x.toLowerCase().replace("ё", "е")));
  document.querySelectorAll("#empPills .pill").forEach((p) => {
    const key = p.dataset.emp.toLowerCase().replace("ё", "е");
    p.classList.toggle("active", active.has(key));
  });
}

document.querySelectorAll("#empPills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    const val = p.dataset.emp;
    const norm = val.toLowerCase().replace("ё", "е");
    const idx = state.draft.employment.findIndex((x) => x.toLowerCase().replace("ё", "е") === norm);
    if (idx >= 0) state.draft.employment.splice(idx, 1);
    else state.draft.employment.push(val);
    syncEmpPills();
  });
});

$("#sortSelect").addEventListener("change", (e) => {
  state.sort = e.target.value;
  loadVacancies(true);
});

$("#pillRemote").addEventListener("click", () => {
  state.remote = !state.remote;
  $("#pillRemote").classList.toggle("active-green", state.remote);
  loadVacancies(true);
});

$("#pillSalary").addEventListener("click", () => {
  state.withSalary = !state.withSalary;
  $("#pillSalary").classList.toggle("active-green", state.withSalary);
  loadVacancies(true);
});

let searchTimer = null;
$("#searchInput").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.q = e.target.value;
    loadVacancies(true);
  }, 220);
});

$("#btnExportCsv").addEventListener("click", () => {
  const params = buildFilterQuery(2000);
  if (tgApp && tgApp.initData) params.set("initData", tgApp.initData);
  else if (state.webToken) params.set("token", state.webToken);
  const url = `/api/export.csv?${params}`;
  if (tgApp && tgApp.openLink) {
    tgApp.openLink(new URL(url, window.location.origin).toString());
  } else {
    window.open(url, "_blank");
  }
});

$("#vacList").addEventListener("change", async (e) => {
  const sel = e.target.closest("select[data-stage-key]");
  if (!sel) return;
  const key = sel.dataset.stageKey;
  const stage = sel.value;
  try {
    await api(`/api/vacancies/${encodeURIComponent(key)}/crm`, {
      method: "POST",
      body: JSON.stringify({ stage }),
    });
    const info = STAGE_META[stage] || STAGE_META[""];
    toast(stage ? `Статус CRM: ${info.label}` : "Статус отклика сброшен");
    await Promise.all([loadState(), loadVacancies()]);
  } catch (err) {
    toast("Ошибка CRM: " + err.message);
  }
});

$("#vacList").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-act]");
  if (!btn) return;
  const act = btn.dataset.act;
  try {
    if (act === "copy-reply") {
      const tpl =
        (state.data && state.data.settings && state.data.settings.reply_template) ||
        "Здравствуйте! Интересует вакансия «{title}». Готов обсудить детали и приступить к работе.";
      const text = tpl
        .replace(/\{title\}/g, btn.dataset.title || "")
        .replace(/\{company\}/g, btn.dataset.co || "");
      try {
        await navigator.clipboard.writeText(text);
        toast("📋 Текст отклика скопирован — можно вставлять в чат!");
      } catch {
        window.prompt("Скопируйте текст отклика:", text);
      }
      return;
    }
    if (act === "edit-note") {
      state.editingNoteKey = state.editingNoteKey === btn.dataset.key ? null : btn.dataset.key;
      await loadVacancies();
      const ta = document.querySelector(`textarea[data-note-input="${CSS.escape(btn.dataset.key)}"]`);
      if (ta) ta.focus();
      return;
    }
    if (act === "cancel-note") {
      state.editingNoteKey = null;
      await loadVacancies();
      return;
    }
    if (act === "save-note") {
      const key = btn.dataset.key;
      const ta = document.querySelector(`textarea[data-note-input="${CSS.escape(key)}"]`);
      const note = ta ? ta.value : "";
      await api(`/api/vacancies/${encodeURIComponent(key)}/crm`, {
        method: "POST",
        body: JSON.stringify({ note }),
      });
      state.editingNoteKey = null;
      toast("📝 Заметка сохранена");
      await loadVacancies();
      return;
    }
    if (act === "save") {
      const res = await api(`/api/vacancies/${encodeURIComponent(btn.dataset.key)}/save`, { method: "POST" });
      toast(res.saved ? "⭐ Добавлено в избранное" : "Убрано из избранного");
      await Promise.all([loadState(), loadVacancies()]);
    } else if (act === "hide" || act === "unhide") {
      await api(`/api/vacancies/${encodeURIComponent(btn.dataset.key)}/hide`, {
        method: "POST",
        body: JSON.stringify({ hidden: act === "hide" }),
      });
      toast(act === "hide" ? "Вакансия скрыта" : "Вакансия восстановлена");
      await Promise.all([loadState(), loadVacancies()]);
    } else if (act === "block") {
      await api("/api/blacklist", { method: "POST", body: JSON.stringify({ company: btn.dataset.co }) });
      toast(`🚫 Компания «${btn.dataset.co}» добавлена в чёрный список`);
      await loadState();
    }
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

async function triggerManualCheck() {
  const btn = $("#btnCheckNow");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Проверяю сайты...`;
  try {
    const res = await api("/api/check", { method: "POST" });
    const s = res.summary || {};
    toast(`✅ Готово! Найдено: ${s.found || 0}, по фильтрам: ${s.passing || 0}, новых: ${s.fresh || 0}`);
    await Promise.all([loadState(), loadVacancies()]);
  } catch (err) {
    toast("Ошибка проверки: " + err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = "⚡ Проверить сейчас";
  }
}

$("#btnCheckNow").addEventListener("click", triggerManualCheck);

$("#btnPause").addEventListener("click", async () => {
  try {
    const res = await api("/api/pause", { method: "POST", body: JSON.stringify({}) });
    toast(res.paused ? "⏸ Рассылка поставлена на паузу" : "▶️ Рассылка возобновлена");
    await loadState();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#btnClearQueue").addEventListener("click", async () => {
  try {
    const res = await api("/api/queue/clear", { method: "POST" });
    toast(`✅ Очередь очищена (${res.cleared})`);
    await Promise.all([loadState(), loadVacancies()]);
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#btnSaveSettings").addEventListener("click", async () => {
  const enabled_sources = [];
  if ($("#swSrcWorkua").checked) enabled_sources.push("workua");
  if ($("#swSrcRabota").checked) enabled_sources.push("rabota");
  if ($("#swSrcOlx").checked) enabled_sources.push("olx");
  if (!enabled_sources.length) {
    toast("⚠️ Нужно выбрать хотя бы 1 источник");
    return;
  }
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        keywords: state.draft.keywords,
        exclude: state.draft.exclude,
        cities: state.draft.cities,
        employment: state.draft.employment,
        no_cv: $("#swNoCv").checked,
        no_experience: $("#swNoExp").checked,
        disability: $("#swDisab").checked,
        students: $("#swStudents").checked,
        reservation: $("#swReservation").checked,
        no_agencies: $("#swNoAgencies").checked,
        no_military: $("#swNoMilitary").checked,
        no_medical: $("#swNoMedical").checked,
        has_phone: $("#swHasPhone").checked,
        reply_template: $("#inReplyTemplate").value.trim(),
        cross_source_dedup: $("#swCross").checked,
        require_all_keywords: $("#swAllKw").checked,
        strict_salary: $("#swStrict").checked,
        enabled_sources,
        salary_min: Number($("#inSalary").value || 0),
        check_interval: Number($("#inInterval").value || 180),
        max_send_per_cycle: Number($("#inMaxSend").value || 10),
        quiet_enabled: $("#swQuiet").checked,
        quiet_start: $("#inQuietStart").value || "23:00",
        quiet_end: $("#inQuietEnd").value || "08:00",
      }),
    });
    toast("💾 Настройки сохранены и синхронизированы с ботом");
    await loadState();
  } catch (err) {
    toast("Ошибка сохранения: " + err.message);
  }
});

$("#btnAddBlk").addEventListener("click", async () => {
  const val = $("#blkInput").value.trim();
  if (!val) return;
  try {
    const res = await api("/api/blacklist", { method: "POST", body: JSON.stringify({ company: val }) });
    $("#blkInput").value = "";
    renderBlacklist(res.blocked_companies);
    toast(`⛔ «${val}» в чёрном списке`);
    await loadState();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#blkList").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-unblk]");
  if (!btn) return;
  try {
    const res = await api("/api/blacklist", {
      method: "DELETE",
      body: JSON.stringify({ name_norm: btn.dataset.unblk }),
    });
    renderBlacklist(res.blocked_companies);
    toast("♻️ Компания разблокирована");
    await loadState();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#btnLoadMore").addEventListener("click", () => {
  state.limit += 60;
  loadVacancies(false);
});

// ── Keyboard shortcuts ──
document.addEventListener("keydown", (e) => {
  const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName);
  if (e.key === "Escape") {
    if (state.editingNoteKey) {
      state.editingNoteKey = null;
      loadVacancies();
    } else if (document.activeElement === $("#searchInput")) {
      $("#searchInput").blur();
    }
    return;
  }
  if (inInput) return;
  if (e.key === "/") {
    e.preventDefault();
    if (state.view !== "feed" && state.view !== "saved" && state.view !== "crm") setView("feed");
    $("#searchInput").focus();
  } else if (e.key === "r" || e.key === "R" || e.key === "к" || e.key === "К") {
    e.preventDefault();
    triggerManualCheck();
  }
});

// ── Real-time SSE connection with graceful fallback ──
let sseRef = null;
function connectSSE() {
  if (sseRef) {
    try { sseRef.close(); } catch {}
  }
  const params = new URLSearchParams();
  if (tgApp && tgApp.initData) params.set("initData", tgApp.initData);
  else if (state.webToken) params.set("token", state.webToken);
  const qs = params.toString();
  const es = new EventSource(`/api/events${qs ? `?${qs}` : ""}`);
  sseRef = es;
  es.onmessage = async (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "cycle_started") {
        $("#statusLabel").textContent = "Идёт проверка...";
      } else if (msg.type === "cycle_finished" || msg.type === "state_changed" || msg.type === "vacancy_updated") {
        await loadState(false);
        if (!state.editingNoteKey && ["feed", "saved", "crm"].includes(state.view)) {
          await loadVacancies(false);
        }
      }
    } catch {}
  };
  es.onerror = () => {
    es.close();
    if ($("#authGate").classList.contains("hidden")) {
      setTimeout(connectSSE, 5000);
    }
  };
}

// Открываем внешние ссылки вакансий через tgApp.openLink внутри Telegram Mini App
if (tgApp && tgApp.openLink) {
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a.vac-title, a[target='_blank']");
    if (!a) return;
    const href = a.getAttribute("href") || "";
    if (/^https?:\/\//i.test(href)) {
      e.preventDefault();
      tgHaptic();
      tgApp.openLink(href);
    }
  });
}

// ── Admin view ──
async function loadAdminOverview() {
  try {
    const res = await api("/api/admin/overview");
    const users = res.users || [];
    const invites = res.invites || [];
    const pend = users.filter((u) => u.status === "pending").length;
    $("#navPendingUsers").textContent = pend ? `+${pend}` : String(users.length);

    if (!invites.length) {
      $("#adminInvites").innerHTML = `<div style="color:var(--text-dim); font-size:13px;">Активных инвайтов нет. Нажмите «🎟 Создать инвайт-код» сверху.</div>`;
    } else {
      $("#adminInvites").innerHTML = invites.map((inv) => `
        <div class="adm-row">
          <div>
            <div style="font-family:var(--mono); font-weight:700; font-size:14px;">${esc(inv.code)} <span style="color:var(--text-dim); font-weight:400;">(${inv.uses}/${inv.max_uses})</span></div>
            ${inv.tg_link ? `<div style="font-size:12px; color:var(--text-muted); margin-top:2px;">${esc(inv.tg_link)}</div>` : ""}
          </div>
          <div class="adm-actions">
            <button class="btn btn-sm" data-copy="${esc(inv.tg_link || inv.code)}">📋 Копировать</button>
            <button class="btn btn-sm btn-danger" data-revinv="${esc(inv.code)}">✖ Удалить</button>
          </div>
        </div>
      `).join("");
    }

    const stLabels = { active: "🟢 Активен", pending: "⏳ Ждёт одобрения", banned: "🚫 Заблокирован" };
    $("#adminUsers").innerHTML = users.map((u) => {
      const isMe = state.user && u.id === state.user.id;
      const cities = (u.cities || []).join(", ") || "вся Украина";
      const meta = [
        u.role === "admin" ? "👑 Админ" : (stLabels[u.status] || u.status),
        u.username ? `логин: ${u.username}` : "",
        u.telegram_id ? `TG: ${u.telegram_id}` : "",
        `города: ${cities}`,
      ].filter(Boolean).join(" · ");
      let actions = "";
      if (!isMe && u.role !== "admin") {
        if (u.status === "pending") {
          actions += `<button class="btn btn-sm btn-primary" data-uact="approve" data-uid="${u.id}">✅ Одобрить</button>`;
          actions += `<button class="btn btn-sm btn-danger" data-uact="delete" data-uid="${u.id}">❌ Отклонить</button>`;
        } else if (u.status === "active") {
          actions += `<button class="btn btn-sm btn-danger" data-uact="ban" data-uid="${u.id}">🚫 Бан</button>`;
          actions += `<button class="btn btn-sm" data-uact="delete" data-uid="${u.id}">🗑 Удалить</button>`;
        } else {
          actions += `<button class="btn btn-sm" data-uact="unban" data-uid="${u.id}">♻️ Разбан</button>`;
          actions += `<button class="btn btn-sm btn-danger" data-uact="delete" data-uid="${u.id}">🗑 Удалить</button>`;
        }
      }
      return `<div class="adm-row">
        <div>
          <div style="font-weight:600;">#${u.id} ${esc(u.display_name || "Пользователь")}</div>
          <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">${esc(meta)}</div>
        </div>
        <div class="adm-actions">${actions}</div>
      </div>`;
    }).join("");
  } catch (err) {
    toast("Ошибка админки: " + err.message);
  }
}

$("#btnCreateInvite").addEventListener("click", async () => {
  try {
    const res = await api("/api/admin/invites", { method: "POST", body: JSON.stringify({ max_uses: 1 }) });
    const inv = res.invite || {};
    const copyVal = inv.tg_link || inv.code || "";
    try { await navigator.clipboard.writeText(copyVal); } catch {}
    toast(`🎟 Инвайт ${inv.code} создан и скопирован!`);
    await loadAdminOverview();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#viewAdmin").addEventListener("click", async (e) => {
  const copyBtn = e.target.closest("button[data-copy]");
  if (copyBtn) {
    try {
      await navigator.clipboard.writeText(copyBtn.dataset.copy);
      toast("📋 Скопировано в буфер!");
    } catch {
      window.prompt("Скопируйте инвайт:", copyBtn.dataset.copy);
    }
    return;
  }
  const revBtn = e.target.closest("button[data-revinv]");
  if (revBtn) {
    await api(`/api/admin/invites/${encodeURIComponent(revBtn.dataset.revinv)}`, { method: "DELETE" });
    toast("Инвайт удалён");
    await loadAdminOverview();
    return;
  }
  const uBtn = e.target.closest("button[data-uact]");
  if (uBtn) {
    const uid = uBtn.dataset.uid;
    const act = uBtn.dataset.uact;
    try {
      if (act === "delete") {
        await api(`/api/admin/users/${uid}`, { method: "DELETE" });
        toast("Пользователь удалён");
      } else {
        const nextStatus = act === "ban" ? "banned" : "active";
        await api(`/api/admin/users/${uid}`, { method: "POST", body: JSON.stringify({ status: nextStatus }) });
        toast(act === "ban" ? "🚫 Пользователь заблокирован" : "✅ Доступ открыт");
      }
      await loadAdminOverview();
    } catch (err) {
      toast("Ошибка: " + err.message);
    }
  }
});

$("#btnSaveCreds").addEventListener("click", async () => {
  const username = $("#inCredUser").value.trim();
  const password = $("#inCredPass").value;
  if (!username || !password) {
    toast("⚠️ Заполните и логин, и пароль");
    return;
  }
  try {
    await api("/api/auth/credentials", { method: "POST", body: JSON.stringify({ username, password }) });
    $("#inCredPass").value = "";
    toast("🔑 Логин и пароль сохранены!");
    await loadState(false);
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

$("#btnLogout").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch {}
  localStorage.removeItem("vr_web_token");
  state.webToken = "";
  state.user = null;
  if (sseRef) { try { sseRef.close(); } catch {} sseRef = null; }
  showAuthGate("", "Вы вышли из аккаунта.");
});

// ── Auth modal logic (Telegram 1-tap + Login + Register) ──
document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const mode = btn.dataset.authTab;
    document.querySelectorAll("[data-auth-tab]").forEach((x) => x.classList.toggle("active", x === btn));
    $("#authFormLogin").classList.toggle("hidden", mode !== "login");
    $("#authFormReg").classList.toggle("hidden", mode !== "register");
    $("#authError").classList.add("hidden");
    $("#authInfo").classList.add("hidden");
  });
});

async function afterAuthenticated() {
  hideAuthGate();
  await loadState(true);
  await loadVacancies(true);
  connectSSE();
}

$("#btnTgLogin").addEventListener("click", async () => {
  try {
    const res = await api("/api/auth/tg/start", { method: "POST" });
    const link = res.deep_link;
    $("#tgDeepLink").href = link;
    $("#tgWaitBox").classList.remove("hidden");
    $("#authError").classList.add("hidden");
    window.open(link, "_blank");

    if (state.tgPollTimer) clearInterval(state.tgPollTimer);
    state.tgPollTimer = setInterval(async () => {
      try {
        const st = await api(`/api/auth/tg/poll?code=${encodeURIComponent(res.code)}`);
        if (st.status === "approved") {
          clearInterval(state.tgPollTimer);
          state.tgPollTimer = null;
          toast("✈️ Вход через Telegram выполнен!");
          await afterAuthenticated();
        } else if (st.status === "denied" || st.status === "expired") {
          clearInterval(state.tgPollTimer);
          state.tgPollTimer = null;
          $("#tgWaitBox").classList.add("hidden");
          showAuthGate(st.status === "denied" ? "Вход отклонён в Telegram" : "Ссылка устарела — нажмите ещё раз");
        }
      } catch {}
    }, 1500);
  } catch (err) {
    showAuthGate(err.message);
  }
});

async function doPasswordLogin() {
  const username = $("#inLoginUser").value.trim();
  const password = $("#inLoginPass").value;
  if (!username || !password) return showAuthGate("Введите логин и пароль");
  try {
    await api("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
    $("#inLoginPass").value = "";
    await afterAuthenticated();
  } catch (err) {
    showAuthGate(err.message);
  }
}

$("#btnLoginSubmit").addEventListener("click", doPasswordLogin);
$("#inLoginPass").addEventListener("keydown", (e) => { if (e.key === "Enter") doPasswordLogin(); });

$("#btnRegSubmit").addEventListener("click", async () => {
  const display_name = $("#inRegName").value.trim();
  const username = $("#inRegUser").value.trim();
  const password = $("#inRegPass").value;
  const invite_code = $("#inRegInvite").value.trim();
  if (!username || !password) return showAuthGate("Укажите логин и пароль");
  try {
    const res = await api("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ display_name, username, password, invite_code }),
    });
    if (res.pending) {
      showAuthGate("", res.message || "Заявка отправлена администратору! После одобрения вы сможете войти.");
    } else {
      toast("🎉 Аккаунт создан!");
      await afterAuthenticated();
    }
  } catch (err) {
    showAuthGate(err.message);
  }
});

// Init: проверяем текущую сессию / Mini App через /api/auth/me
(async () => {
  try {
    const me = await api("/api/auth/me");
    state.botUsername = me.bot_username || "";
    if (me.authenticated) {
      await afterAuthenticated();
      if (me.user && me.user.role === "admin") loadAdminOverview();
    } else {
      const msgMap = {
        pending: "⏳ Ваша заявка ещё на рассмотрении у администратора.",
        banned: "⛔ Доступ к вашему аккаунту ограничен администратором.",
        unregistered: "👋 Аккаунт не найден. Нажмите /start в боте или зарегистрируйтесь по инвайту.",
      };
      showAuthGate(msgMap[me.auth_mode] || "", "", Boolean(tgApp && msgMap[me.auth_mode]));
    }
  } catch (err) {
    showAuthGate(err.message);
  }
})();

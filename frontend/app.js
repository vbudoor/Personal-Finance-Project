const SESSION_KEY = "penny-session-id";
const sessionId =
  localStorage.getItem(SESSION_KEY) ||
  (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`);
localStorage.setItem(SESSION_KEY, sessionId);

const PALETTE = ["#54a985", "#9d8bd9", "#e7ae56", "#e18370", "#71b8c1", "#d27ea5", "#9ca9bb", "#6f8ecc"];
const CATEGORY_ICONS = {
  Housing: "⌂", Food: "◒", Transport: "↗", Utilities: "ϟ", Shopping: "◇",
  Health: "+", Entertainment: "♫", Travel: "✈", Education: "▤", Other: "·",
};
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
let dashboard = null;
let currency = "INR";

function money(amount, code = currency) {
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: code, maximumFractionDigits: 0 }).format(amount || 0);
  } catch {
    return `${code} ${Number(amount || 0).toLocaleString()}`;
  }
}

function parseIncome(value) {
  const input = String(value).trim();
  const validFormat =
    /^\d+(?:\.\d{1,2})?$/.test(input) ||
    /^\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?$/.test(input) ||
    /^\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d{1,2})?$/.test(input);
  if (!validFormat) return null;

  const amount = Number(input.replaceAll(",", ""));
  return Number.isFinite(amount) ? amount : null;
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const token = window.PENNY_AUTH_TOKEN;
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Something went wrong. Please try again.");
  return data;
}

function showToast(message, isError = false) {
  const toast = document.createElement("div");
  toast.className = `toast${isError ? " error" : ""}`;
  toast.textContent = message;
  $("#toast-region").append(toast);
  window.setTimeout(() => toast.remove(), 3400);
}

function setCurrency(code) {
  currency = code || "INR";
  $("#currency-caption").textContent = `Home currency · ${currency}`;
}

async function initializeAuth() {
  const config = window.PENNY_AUTH0_CONFIG || {};
  if (!config.domain && !config.clientId) return;
  if (!config.domain || !config.clientId) {
    throw new Error("Complete the Auth0 settings in frontend/config.js to enable sign-in.");
  }
  const domain = config.domain.replace(/^https?:\/\//, "").replace(/\/+$/, "");
  const callbackUrl = window.location.origin;
  const query = new URLSearchParams(window.location.search);
  if (query.has("error")) {
    const message = query.get("error_description") || query.get("error");
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error(`Auth0 sign-in failed: ${message}`);
  }
  if (query.has("code")) {
    const expectedState = sessionStorage.getItem("penny-auth-state");
    const receivedState = query.get("state");
    const verifier = sessionStorage.getItem("penny-auth-verifier");
    sessionStorage.removeItem("penny-auth-state");
    sessionStorage.removeItem("penny-auth-verifier");
    window.history.replaceState({}, document.title, window.location.pathname);
    if (!expectedState || receivedState !== expectedState || !verifier) {
      throw new Error("Auth0 sign-in could not be verified. Please try again.");
    }
    const tokenResponse = await fetch(`https://${domain}/oauth/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        client_id: config.clientId,
        code: query.get("code"),
        redirect_uri: callbackUrl,
        code_verifier: verifier,
      }),
    });
    const tokenData = await tokenResponse.json().catch(() => ({}));
    if (!tokenResponse.ok || !tokenData.access_token) {
      throw new Error(tokenData.error_description || "Auth0 did not return an access token.");
    }
    window.PENNY_AUTH_TOKEN = tokenData.access_token;
    return;
  }
  const randomToken = (size) => {
    const bytes = crypto.getRandomValues(new Uint8Array(size));
    return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  };
  const verifier = randomToken(32);
  const state = randomToken(24);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const challenge = btoa(String.fromCharCode(...new Uint8Array(digest)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  sessionStorage.setItem("penny-auth-state", state);
  sessionStorage.setItem("penny-auth-verifier", verifier);
  const authorizationUrl = new URL(`https://${domain}/authorize`);
  authorizationUrl.search = new URLSearchParams({
    response_type: "code",
    client_id: config.clientId,
    redirect_uri: callbackUrl,
    scope: "openid profile email",
    state,
    code_challenge: challenge,
    code_challenge_method: "S256",
    ...(config.audience ? { audience: config.audience } : {}),
  }).toString();
  window.location.assign(authorizationUrl);
}

function renderDashboard(data) {
  dashboard = data;
  setCurrency(data.currency);
  $("#income-value").textContent = data.monthly_income ? money(data.monthly_income) : "Set up";
  $("#spent-value").textContent = money(data.spent_this_month);
  $("#remaining-value").textContent = money(data.remaining);
  $("#savings-value").textContent = data.savings_rate || 0;
  $("#income-foot").textContent = data.monthly_income ? "Your monthly take-home pay" : "Set your income to get started";
  $("#spent-foot").textContent = `${data.transaction_count} expense${data.transaction_count === 1 ? "" : "s"} recorded`;
  $("#remaining-foot").textContent = data.remaining < 0 ? "Spending is above your income" : "After recorded expenses";
  $("#savings-foot").textContent = data.monthly_income ? "Based on recorded monthly spending" : "A good place to build from";
  renderCategories(data.spending_by_category || []);
  renderWeekly(data.weekly_breakdown || []);
  renderBudgets(data.budget_recommendations || []);
  renderTransactions(data.recent_transactions || [], data.transaction_count || 0);
  renderGoals(data.goals || []);
  renderInsight(data);
  renderAlerts(data.alerts || []);
}

function renderCategories(items) {
  const total = items.reduce((sum, item) => sum + item.amount, 0);
  $("#donut-total").textContent = money(total);
  const slices = items.length
    ? items.reduce((state, item, index) => {
      const start = state.offset;
      const end = start + (total ? item.amount / total * 360 : 0);
      state.parts.push(`${PALETTE[index % PALETTE.length]} ${start}deg ${end}deg`);
      state.offset = end;
      return state;
    }, { offset: 0, parts: [] }).parts
    : [];
  $("#spending-donut").style.background = slices.length
    ? `conic-gradient(${slices.join(", ")})`
    : "conic-gradient(#e9edf3 0deg 360deg)";
  $("#category-list").innerHTML = items.length
    ? items.slice(0, 5).map((item, index) => `
      <div class="category-row">
        <i class="category-dot" style="background:${PALETTE[index % PALETTE.length]}"></i>
        <span>${escapeHtml(item.category)}</span><strong>${money(item.amount)}</strong>
      </div>`).join("")
    : '<div class="empty-note">Add a few transactions to see your spending breakdown.</div>';
}

function renderWeekly(items) {
  const weeks = Array.from({ length: 4 }, (_, index) => {
    const monday = new Date();
    monday.setDate(monday.getDate() - monday.getDay() + 1 - (3 - index) * 7);
    const key = monday.toISOString().slice(0, 10);
    const found = items.find((item) => item.week === key);
    return { label: monday.toLocaleDateString(undefined, { month: "short", day: "numeric" }), amount: found?.amount || 0 };
  });
  const max = Math.max(...weeks.map((week) => week.amount), 1);
  $("#weekly-chart").innerHTML = weeks.map((week, index) => `
    <div class="chart-column" title="${escapeHtml(money(week.amount))}">
      <div class="chart-bar-track"><div class="chart-bar" style="height:${Math.max(3, week.amount / max * 100)}%"></div></div>
      <span>${index === 3 ? "This wk" : escapeHtml(week.label)}</span>
    </div>`).join("");
}

function renderBudgets(items) {
  $("#budget-list").innerHTML = items.length
    ? items.map((item) => {
      const spent = dashboard.spending_by_category.find((entry) => entry.category === item.category)?.amount || 0;
      const percent = item.budget ? Math.min(100, spent / item.budget * 100) : 0;
      return `<div class="budget-row">
        <span>${escapeHtml(item.category)}</span>
        <div class="progress-track"><div class="progress-fill" style="width:${percent}%"></div></div>
        <strong>${money(item.budget)}</strong>
      </div>`;
    }).join("")
    : '<div class="empty-note">Add monthly income for a personalized budget.</div>';
  if (items.length) {
    const overBudget = items.filter((item) => {
      const spent = dashboard.spending_by_category.find((entry) => entry.category === item.category)?.amount || 0;
      return item.budget > 0 && spent > item.budget;
    });
    $("#budget-tip").innerHTML = overBudget.length
      ? `<span>✦</span><p><strong>${escapeHtml(overBudget[0].category)}</strong> is above its suggested budget. Consider adjusting it to fit your month.</p>`
      : "<span>✦</span><p>These are flexible starting estimates based on your income and spending. Use what feels realistic for your life.</p>";
  }
}

function renderTransactions(items, count) {
  $("#transaction-count").textContent = `${count} transaction${count === 1 ? "" : "s"} this session`;
  $("#transaction-list").innerHTML = items.length
    ? items.map((item) => `
      <div class="transaction-row">
        <span class="transaction-icon">${CATEGORY_ICONS[item.category] || "·"}</span>
        <span class="transaction-meta"><strong>${escapeHtml(item.description)}</strong><span>${escapeHtml(item.category)} · ${escapeHtml(formatDate(item.date))}</span></span>
        <strong class="transaction-amount">−${money(item.amount_base)}</strong>
      </div>`).join("")
    : '<div class="empty-note">No transactions yet. Your first one is just a click away.</div>';
}

function renderGoals(items) {
  $("#goals-list").innerHTML = items.length
    ? items.map((goal) => `
      <div class="goal-item">
        <div class="goal-heading"><span>${escapeHtml(goal.name)}</span><strong>${money(goal.saved)} <span style="color:#9ba2b0;font-weight:400">/ ${money(goal.target)}</span></strong></div>
        <div class="progress-track"><div class="progress-fill" style="width:${goal.progress}%;background:#79b99a"></div></div>
        <div class="goal-foot"><span>${goal.progress}% funded</span><span>${goal.deadline_passed ? "Target date passed" : (goal.required_monthly_saving == null ? (goal.estimated_months == null ? `${money(goal.remaining)} to go` : `${goal.estimated_months} months at 20% savings`) : `${money(goal.required_monthly_saving)} / month to target date`)}</span></div>
        ${goal.remaining > 0 ? `<button class="goal-contribute" data-goal-id="${escapeHtml(goal.id)}">＋ Add savings</button>` : ""}
      </div>`).join("")
    : '<div class="empty-note">What are you saving for? Create a goal to make a plan.</div>';
  document.querySelectorAll(".goal-contribute").forEach((button) => {
    button.addEventListener("click", () => {
      const goal = items.find((item) => item.id === button.dataset.goalId);
      if (goal) showGoalContribution(goal);
    });
  });
}

function renderInsight(data) {
  const container = $("#insight-content");
  if (!data.transaction_count && !data.monthly_income) return;
  let title = "Your snapshot is taking shape.";
  let detail = "Every entry helps build a clearer picture of your finances.";
  if (data.alerts?.length) {
    title = "Worth a quick look.";
    detail = data.alerts[0].message;
  } else if (data.spending_by_category?.length) {
    const top = data.spending_by_category[0];
    title = `${top.category} is your top category.`;
    detail = `You’ve spent ${money(top.amount)} there this month. A little awareness can help you decide what feels right.`;
    if (data.monthly_change_percent !== null && data.monthly_change_percent !== undefined) {
      const direction = data.monthly_change_percent > 0 ? "up" : "down";
      detail += ` Your spending is ${Math.abs(data.monthly_change_percent)}% ${direction} from last month at this point.`;
    }
  } else if (data.monthly_income) {
    title = "Your budget has room to grow.";
    detail = `A flexible 20% savings target would set aside about ${money(data.monthly_income * 0.2)} each month.`;
  }
  container.innerHTML = `<span class="insight-illustration">✳</span><strong>${escapeHtml(title)}</strong><p>${escapeHtml(detail)}</p>`;
}

function renderAlerts(items) {
  if (items.length) $("#spent-foot").textContent = items[items.length - 1].message;
}

function formatDate(value) {
  const parsed = new Date(`${value}T12:00:00`);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function addMessage(role, text) {
  const message = document.createElement("div");
  message.className = `chat-message ${role}`;
  message.textContent = text;
  $("#chat-messages").append(message);
  message.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

async function loadSession() {
  try {
    const result = await api(`/api/session/${encodeURIComponent(sessionId)}`);
    renderDashboard(result.dashboard);
    if (result.conversation?.length) {
      $("#quick-prompts").hidden = true;
      result.conversation.forEach((item) => addMessage(item.role, item.content));
    }
  } catch (error) {
    showToast(error.message, true);
  }
}

function openModal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-content").innerHTML = html;
  $("#modal-backdrop").hidden = false;
  const input = $("#modal-content input");
  if (input) input.focus();
}

function closeModal() { $("#modal-backdrop").hidden = true; }

function showSettings() {
  openModal("Make this yours", `
    <form class="modal-form" id="settings-form">
      <p class="modal-help">Set your take-home income and home currency. This information stays in your current session.</p>
      <label class="form-field">Monthly take-home income<input name="income" type="text" inputmode="decimal" required value="${dashboard?.monthly_income || ""}" placeholder="e.g. 45,000"></label>
      <label class="form-field">Home currency<select name="currency">
        ${["INR", "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "SGD"].map((code) => `<option value="${code}" ${currency === code ? "selected" : ""}>${code}</option>`).join("")}
      </select></label>
      <button class="primary-button modal-submit" type="submit">Save my details</button>
    </form>`);
  $("#settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const monthlyIncome = parseIncome(values.get("income"));
    if (monthlyIncome === null) {
      showToast("Enter a valid monthly income, such as 45,000.", true);
      return;
    }
    try {
      const result = await api("/api/profile", { method: "PUT", body: JSON.stringify({ session_id: sessionId, monthly_income: monthlyIncome, currency: values.get("currency") }) });
      renderDashboard(result.dashboard);
      closeModal();
      showToast("Your monthly income is saved.");
    } catch (error) { showToast(error.message, true); }
  });
}

function showTransactionForm() {
  openModal("Add a transaction", `
    <form class="modal-form" id="transaction-form">
      <label class="form-field">Entry type<select name="type" id="transaction-type">
        <option value="expense">Expense</option>
        <option value="income">Income</option>
      </select></label>
      <label class="form-field">Description<input name="description" required maxlength="160" placeholder="Salary, groceries, rent…"></label>
      <div class="form-grid">
        <label class="form-field">Amount<input name="amount" type="number" min="0.01" step="0.01" required placeholder="0.00"></label>
        <label class="form-field">Currency<select name="currency">${[currency, "INR", "USD", "EUR", "GBP", "CAD", "AUD"].filter((item, index, list) => list.indexOf(item) === index).map((code) => `<option ${code === currency ? "selected" : ""}>${code}</option>`).join("")}</select></label>
      </div>
      <div class="form-grid">
        <label class="form-field" id="category-field">Category<select name="category"><option value="">Auto-detect</option>${["Housing", "Food", "Transport", "Utilities", "Shopping", "Health", "Entertainment", "Travel", "Education", "Other"].map((name) => `<option>${name}</option>`).join("")}</select></label>
        <label class="form-field">Date<input name="date" type="date" value="${new Date().toISOString().slice(0, 10)}"></label>
      </div>
      <p class="modal-help" id="transaction-help">Foreign currency transactions are converted to your home currency using the latest available rate.</p>
      <button class="primary-button modal-submit" id="transaction-submit" type="submit">Add expense</button>
    </form>`);
  $("#transaction-type").addEventListener("change", (event) => {
    const isIncome = event.target.value === "income";
    const categoryField = $("#category-field");
    const select = categoryField.querySelector("select");
    select.name = isIncome ? "income_type" : "category";
    select.innerHTML = isIncome
      ? `${["Salary", "Freelance", "Business", "Investment", "Other"].map((name) => `<option value="${name}">${name}</option>`).join("")}`
      : `<option value="">Auto-detect</option>${["Housing", "Food", "Transport", "Utilities", "Shopping", "Health", "Entertainment", "Travel", "Education", "Other"].map((name) => `<option>${name}</option>`).join("")}`;
    select.required = isIncome;
    categoryField.firstChild.textContent = isIncome ? "Income type" : "Category";
    $("#transaction-submit").textContent = isIncome ? "Add income" : "Add expense";
    $("#transaction-help").textContent = isIncome
      ? "Income entries are tracked separately and do not change your monthly planning-income baseline."
      : "Foreign currency transactions are converted to your home currency using the latest available rate.";
  });
  $("#transaction-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const type = values.get("type");
    const item = { description: values.get("description"), amount: Number(values.get("amount")), currency: values.get("currency"), type };
    if (type === "income") item.income_type = values.get("income_type");
    else if (values.get("category")) item.category = values.get("category");
    if (values.get("date")) item.date = values.get("date");
    try {
      const result = await api("/api/transactions", { method: "POST", body: JSON.stringify({ session_id: sessionId, transactions: [item] }) });
      renderDashboard(result.dashboard);
      closeModal();
      showToast("Transaction added.");
    } catch (error) { showToast(error.message, true); }
  });
}

function showGoalForm() {
  openModal("A goal worth saving for", `
    <form class="modal-form" id="goal-form">
      <label class="form-field">What are you saving for?<input name="name" required maxlength="100" placeholder="A rainy-day fund, a trip…"></label>
      <div class="form-grid">
        <label class="form-field">Target amount<input name="target" type="number" min="0.01" step="0.01" required placeholder="0.00"></label>
        <label class="form-field">Already saved<input name="saved" type="number" min="0" step="0.01" value="0"></label>
      </div>
      <label class="form-field">Target date <span class="modal-help">(optional)</span><input name="target_date" type="date"></label>
      <p class="modal-help">We’ll estimate a monthly savings pace using your income, whenever you’ve shared it.</p>
      <button class="primary-button modal-submit" type="submit">Create savings goal</button>
    </form>`);
  $("#goal-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const goal = { session_id: sessionId, name: values.get("name"), target: Number(values.get("target")), saved: Number(values.get("saved") || 0) };
    if (values.get("target_date")) goal.target_date = values.get("target_date");
    try {
      const result = await api("/api/goals", { method: "POST", body: JSON.stringify(goal) });
      renderDashboard(result.dashboard);
      closeModal();
      showToast("Your savings goal is ready.");
    } catch (error) { showToast(error.message, true); }
  });
}

function showGoalContribution(goal) {
  openModal(`Add to ${goal.name}`, `
    <form class="modal-form" id="contribution-form">
      <p class="modal-help">${money(goal.remaining)} left to reach this goal.</p>
      <label class="form-field">Amount to add<input name="amount" type="number" min="0.01" max="${goal.remaining}" step="0.01" required placeholder="0.00"></label>
      <button class="primary-button modal-submit" type="submit">Add savings</button>
    </form>`);
  $("#contribution-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const amount = Number(new FormData(event.currentTarget).get("amount"));
    try {
      const result = await api(`/api/goals/${encodeURIComponent(goal.id)}/contributions`, {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, amount }),
      });
      renderDashboard(result.dashboard);
      closeModal();
      showToast("Savings progress updated.");
    } catch (error) { showToast(error.message, true); }
  });
}

function showLocationForm() {
  openModal("Add a little local context", `
    <form class="modal-form" id="location-form">
      <p class="modal-help">Alexa can use Open-Meteo to find a place and its local weather. Location is optional and is only kept for this session; it is not used as a cost-of-living estimate.</p>
      <label class="form-field">City or place<input name="query" required minlength="2" maxlength="100" placeholder="e.g. Toronto"></label>
      <button class="primary-button modal-submit" type="submit">Find location</button>
    </form>`);
  $("#location-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = new FormData(event.currentTarget).get("query");
    try {
      const result = await api("/api/location", { method: "POST", body: JSON.stringify({ session_id: sessionId, query }) });
      renderDashboard(result.dashboard);
      closeModal();
      showToast(`Location set to ${result.location.name}${result.location.temperature_c == null ? "" : ` · ${result.location.temperature_c}°C`}.`);
    } catch (error) { showToast(error.message, true); }
  });
}

async function sendMessage(text) {
  const message = text.trim();
  if (!message) return;
  addMessage("user", message);
  $("#quick-prompts").hidden = true;
  $("#chat-input").value = "";
  $("#send-message").disabled = true;
  const pending = document.createElement("div");
  pending.className = "chat-message assistant";
  pending.textContent = "Let me take a look…";
  $("#chat-messages").append(pending);
  try {
    const result = await api("/api/chat", { method: "POST", body: JSON.stringify({ session_id: sessionId, message }) });
    pending.remove();
    addMessage("assistant", result.reply);
    renderDashboard(result.dashboard);
  } catch (error) {
    pending.remove();
    showToast(error.message, true);
    addMessage("assistant", "I couldn’t process that just now. Please try again.");
  } finally { $("#send-message").disabled = false; }
}

async function initialize() {
  const today = new Date();
  $("#today-label").textContent = today.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }).toUpperCase();
  $("#add-transaction").addEventListener("click", showTransactionForm);
  $("#add-goal").addEventListener("click", showGoalForm);
  $("#open-settings").addEventListener("click", showSettings);
  $("#top-settings").addEventListener("click", showSettings);
  $("#logout-button").addEventListener("click", () => {
    const config = window.PENNY_AUTH0_CONFIG || {};
    const domain = config.domain.replace(/^https?:\/\//, "").replace(/\/+$/, "");
    const logoutUrl = new URL(`https://${domain}/v2/logout`);
    logoutUrl.search = new URLSearchParams({
      client_id: config.clientId,
      returnTo: window.location.origin,
    }).toString();
    sessionStorage.removeItem(SESSION_KEY);
    sessionStorage.removeItem("penny-auth-state");
    sessionStorage.removeItem("penny-auth-verifier");
    window.location.assign(logoutUrl);
  });
  $("#open-location").addEventListener("click", showLocationForm);
  $("#close-modal").addEventListener("click", closeModal);
  $("#modal-backdrop").addEventListener("click", (event) => {
    if (event.target === $("#modal-backdrop")) closeModal();
  });
  $("#ask-insight").addEventListener("click", () => {
    $("#chat-input").value = "How am I doing this month?";
    $("#chat-input").focus();
  });
  $("#view-transactions").addEventListener("click", () => $("#activity").scrollIntoView({ behavior: "smooth" }));
  $("#clear-chat").addEventListener("click", async () => {
    try {
      await api(`/api/session/${encodeURIComponent(sessionId)}/conversation`, { method: "DELETE" });
      $("#chat-messages").replaceChildren();
      $("#quick-prompts").hidden = false;
      showToast("Your conversation has been cleared.");
    } catch (error) { showToast(error.message, true); }
  });
  $("#chat-form").addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage($("#chat-input").value);
  });
  $("#chat-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });
  document.querySelectorAll("[data-prompt]").forEach((button) => {
    button.addEventListener("click", () => sendMessage(button.dataset.prompt));
  });
  document.querySelectorAll(".nav-link").forEach((link) => {
    link.addEventListener("click", () => {
      document.querySelectorAll(".nav-link").forEach((item) => item.classList.remove("active"));
      link.classList.add("active");
    });
  });
  try {
    await initializeAuth();
    if (window.PENNY_AUTH0_CONFIG?.domain) {
      $("#logout-button").hidden = false;
    }
    await loadSession();
    if (!window.PENNY_AUTH0_CONFIG?.domain && !localStorage.getItem("penny-welcomed")) {
      window.setTimeout(() => showSettings(), 450);
      localStorage.setItem("penny-welcomed", "true");
    }
  } catch (error) {
    showToast(error.message, true);
  }
}

initialize();

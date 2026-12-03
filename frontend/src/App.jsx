import { useEffect, useMemo, useRef, useState } from "react";
import { initializeAuth0 } from "./auth0";

const PALETTE = ["#54a985", "#9d8bd9", "#e7ae56", "#e18370", "#71b8c1", "#d27ea5", "#9ca9bb", "#6f8ecc"];
const CATEGORY_ICONS = {
  Housing: "⌂",
  Food: "◒",
  Transport: "↗",
  Utilities: "ϟ",
  Shopping: "◇",
  Health: "+",
  Entertainment: "♫",
  Travel: "✈",
  Education: "▤",
  Other: "·",
};

function money(amount, currency = "INR") {
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      maximumFractionDigits: 0,
    }).format(amount || 0);
  } catch {
    return `${currency} ${Number(amount || 0).toLocaleString()}`;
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

function apiUrl(path) {
  if (import.meta.env.DEV) return path;
  const apiBaseUrl = window.PENNY_AUTH0_CONFIG?.apiBaseUrl?.trim().replace(/\/+$/, "");
  return apiBaseUrl ? `${apiBaseUrl}${path}` : path;
}

async function api(path, options = {}) {
  const headers = {
    ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
    ...(options.headers || {}),
  };
  const token = window.PENNY_AUTH_TOKEN;
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(apiUrl(path), { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = response.status === 404
      ? "API endpoint not found. Check that the backend is deployed and apiBaseUrl is configured."
      : `Request failed (${response.status}). Please try again.`;
    throw new Error(data.detail || message);
  }
  return data;
}

async function downloadExcel(path) {
  const headers = {};
  const token = window.PENNY_AUTH_TOKEN;
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(apiUrl(path), { headers });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || "Unable to export transactions.");
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = "alexa-transactions.xlsx";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Modal({ title, children, onClose }) {
  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <section className="modal-card" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <button className="modal-close" type="button" aria-label="Close dialog" onClick={onClose}>×</button>
        <p className="eyebrow">YOUR FINANCIAL WORKSPACE</p>
        <h2 id="modal-title">{title}</h2>
        {children}
      </section>
    </div>
  );
}

function AuthScreen({ onAuthenticated, auth0Client, initialError, onAuth0Login, onLogout }) {
  const [mode, setMode] = useState("login");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    setError(initialError || "");
  }, [initialError]);

  const submit = async (event) => {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    const values = new FormData(event.currentTarget);
    const body = {
      email: values.get("email"),
      password: values.get("password"),
    };
    if (mode === "register") body.name = values.get("name");
    try {
      const result = await api(`/api/auth/${mode === "register" ? "register" : "login"}`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      onAuthenticated(result.user);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="auth-page">
      <section className="auth-card">
        <a className="auth-brand" href="#"><span className="brand-mark">a.</span><span>Alexa<span className="brand-period">.</span></span></a>
        <p className="eyebrow">{mode === "register" ? "START YOUR FINANCIAL WORKSPACE" : "WELCOME BACK"}</p>
        <h1>{mode === "register" ? "Create your account" : "Sign in to Alexa"}</h1>
        <p className="auth-copy">Your budget and transactions stay linked to your account.</p>
        {auth0Client && (
          <>
            <button
              className="primary-button auth-submit"
              type="button"
              disabled={submitting}
              onClick={async () => {
                setError("");
                setSubmitting(true);
                try {
                  await onAuth0Login();
                } catch (loginError) {
                  setError(loginError.message);
                  setSubmitting(false);
                }
              }}
            >
              Continue with Auth0
            </button>
            <p className="auth-divider">Or use an email and password</p>
          </>
        )}
        <form className="auth-form" onSubmit={submit}>
          {mode === "register" && (
            <label className="form-field">Name
              <input name="name" type="text" autoComplete="name" maxLength="100" required />
            </label>
          )}
          <label className="form-field">Email
            <input name="email" type="email" autoComplete="email" maxLength="254" required />
          </label>
          <label className="form-field">Password
            <input name="password" type="password" autoComplete={mode === "register" ? "new-password" : "current-password"} minLength={mode === "register" ? 8 : 1} maxLength="128" required />
          </label>
          {error && <p className="auth-error" role="alert">{error}</p>}
          <button className="primary-button auth-submit" type="submit" disabled={submitting}>
            {submitting ? "Please wait…" : mode === "register" ? "Create account" : "Sign in"}
          </button>
        </form>
        <p className="auth-switch">
          {mode === "register" ? "Already have an account?" : "New to Alexa?"}{" "}
          <button type="button" onClick={() => { setError(""); setMode(mode === "register" ? "login" : "register"); }}>
            {mode === "register" ? "Sign in" : "Create account"}
          </button>
        </p>
        <button
          className="secondary-button auth-logout"
          type="button"
          disabled={submitting}
          onClick={async () => {
            setError("");
            setSubmitting(true);
            try {
              await onLogout();
            } catch (logoutError) {
              setError(logoutError.message);
            } finally {
              setSubmitting(false);
            }
          }}
        >
          {submitting ? "Signing out…" : "Sign out of active session"}
        </button>
        <p className="auth-disclaimer">Passwords are securely hashed. Alexa is an educational budgeting tool, not professional financial advice.</p>
      </section>
    </main>
  );
}

export default function App() {
  const [sessionId, setSessionId] = useState(null);
  const [user, setUser] = useState(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [auth0Client, setAuth0Client] = useState(null);
  const [authError, setAuthError] = useState("");
  const [dashboard, setDashboard] = useState(null);
  const [currency, setCurrency] = useState("INR");
  const [conversation, setConversation] = useState([]);
  const [modal, setModal] = useState(null);
  const [selectedGoalId, setSelectedGoalId] = useState("");
  const [toast, setToast] = useState("");
  const [chatText, setChatText] = useState("");
  const [sending, setSending] = useState(false);
  const [transactionType, setTransactionType] = useState("expense");
  const chatEnd = useRef(null);
  const importInput = useRef(null);
  const authInitialization = useRef(null);

  const notify = (message) => {
    setToast(message);
    window.setTimeout(() => setToast(""), 3400);
  };

  const loadSession = async () => {
    if (!sessionId) return;
    try {
      const result = await api(`/api/session/${encodeURIComponent(sessionId)}`);
      setDashboard(result.dashboard);
      setCurrency(result.dashboard.currency || "INR");
      setConversation(result.conversation || []);
    } catch (error) {
      notify(error.message);
    }
  };

  useEffect(() => {
    let active = true;
    if (!authInitialization.current) {
      authInitialization.current = initializeAuth0();
    }
    const isAuth0Callback = new URLSearchParams(window.location.search).has("code")
      && new URLSearchParams(window.location.search).has("state");
    const restoreAuth0Session = async () => {
      try {
        const auth0Session = await authInitialization.current;
        if (!active) return;
        if (!auth0Session) return;
        setAuth0Client(auth0Session.client);
        if (auth0Session.accessToken) {
          window.PENNY_AUTH_TOKEN = auth0Session.accessToken;
          const currentUser = await api("/api/auth/me");
          if (!active) return;
          setUser({
            ...currentUser,
            email: auth0Session.user?.email || currentUser.email,
            name: auth0Session.user?.name || currentUser.name,
            auth_provider: auth0Session.user ? "auth0" : currentUser.auth_provider,
          });
          setSessionId(currentUser.session_id);
        }
      } catch (error) {
        window.PENNY_AUTH_TOKEN = null;
        if (!active) return;
        setAuthError(error.message);
      } finally {
        if (isAuth0Callback && active) setAuthChecking(false);
      }
    };
    const restoreLocalSession = async () => {
      try {
        const currentUser = await api("/api/auth/me");
        if (!active) return;
        setUser(currentUser);
        setSessionId(currentUser.session_id);
      } catch (error) {
        if (!active) return;
        if (error.message !== "Please log in to continue.") {
          setAuthError(error.message);
        }
      } finally {
        if (!isAuth0Callback && active) setAuthChecking(false);
      }
    };
    if (isAuth0Callback) {
      restoreAuth0Session();
    } else {
      restoreLocalSession();
      restoreAuth0Session();
    }
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!sessionId) return;
    loadSession();
  }, [sessionId]);

  const handleLogout = async () => {
    if (user?.auth_provider === "auth0" && auth0Client) {
      window.PENNY_AUTH_TOKEN = null;
      await auth0Client.logout({ logoutParams: { returnTo: window.location.origin } });
      return;
    }
    await api("/api/auth/logout", { method: "POST" }).catch(() => null);
    window.PENNY_AUTH_TOKEN = null;
    setUser(null);
    setSessionId(null);
    setDashboard(null);
    setConversation([]);
  };

  const handleLoginLogout = async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch (error) {
      if (!auth0Client) throw error;
    }

    window.PENNY_AUTH_TOKEN = null;
    setUser(null);
    setSessionId(null);
    setDashboard(null);
    setConversation([]);

    if (auth0Client) {
      await auth0Client.logout({ logoutParams: { returnTo: window.location.origin } });
    }
  };

  const handleAuthenticated = (authenticatedUser) => {
    setAuthError("");
    setUser(authenticatedUser);
    setSessionId(authenticatedUser.session_id);
  };

  const handleAuth0Login = async () => {
    if (!auth0Client) {
      throw new Error("Auth0 is not configured. Check frontend/public/config.js.");
    }
    await auth0Client.loginWithRedirect();
  };

  useEffect(() => {
    chatEnd.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [conversation, sending]);

  const today = useMemo(
    () =>
      new Date().toLocaleDateString(undefined, {
        weekday: "long",
        month: "long",
        day: "numeric",
      }).toUpperCase(),
    [],
  );

  const spendItems = dashboard?.spending_by_category || [];
  const budgetSummary = dashboard?.budget_summary || [];
  const spendTotal = spendItems.reduce((sum, item) => sum + item.amount, 0);
  const donutBackground = spendItems.length
    ? `conic-gradient(${spendItems
        .reduce(
          (state, item, index) => {
            const start = state.offset;
            const end = start + (spendTotal ? (item.amount / spendTotal) * 360 : 0);
            state.parts.push(`${PALETTE[index % PALETTE.length]} ${start}deg ${end}deg`);
            state.offset = end;
            return state;
          },
          { offset: 0, parts: [] },
        )
        .parts.join(", ")})`
    : "conic-gradient(#e9edf3 0deg 360deg)";

  const submitProfile = async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const monthlyIncome = parseIncome(values.get("income"));
    if (monthlyIncome === null) {
      notify("Enter a valid monthly income, such as 45,000.");
      return;
    }
    try {
      const result = await api("/api/profile", {
        method: "PUT",
        body: JSON.stringify({
          session_id: sessionId,
          monthly_income: monthlyIncome,
          currency: values.get("currency"),
        }),
      });
      setDashboard(result.dashboard);
      setCurrency(result.dashboard.currency);
      setModal(null);
      notify("Your monthly income is saved.");
    } catch (error) {
      notify(error.message);
    }
  };

  const openSavingsForm = (goal) => {
    const availableGoals = (dashboard?.goals || []).filter((item) => item.remaining > 0);
    if (!availableGoals.length) {
      setModal("goal");
      return;
    }
    setSelectedGoalId(goal?.id || availableGoals[0].id);
    setModal("savings");
  };

  const submitSavings = async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const goalId = values.get("goalId");
    try {
      const result = await api(`/api/goals/${encodeURIComponent(goalId)}/contributions`, {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId,
          amount: Number(values.get("amount")),
        }),
      });
      setDashboard(result.dashboard);
      setModal(null);
      notify("Savings progress updated.");
    } catch (error) {
      notify(error.message);
    }
  };

  const submitTransaction = async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const type = values.get("type");
    const item = {
      description: values.get("description"),
      amount: Number(values.get("amount")),
      currency: values.get("currency"),
      date: values.get("date") || undefined,
      type,
    };
    if (type === "income") {
      item.income_type = values.get("income_type");
    } else if (values.get("category")) {
      item.category = values.get("category");
    }
    try {
      const result = await api("/api/transactions", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, transactions: [item] }),
      });
      setDashboard(result.dashboard);
      setModal(null);
      setTransactionType("expense");
      notify(`${type === "income" ? "Income" : "Expense"} added.`);
    } catch (error) {
      notify(error.message);
    }
  };

  const submitBudget = async (event) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    try {
      const result = await api("/api/budgets", {
        method: "PUT",
        body: JSON.stringify({
          session_id: sessionId,
          category: values.get("category"),
          amount: Number(values.get("amount")),
          month: values.get("month"),
          description: values.get("description"),
        }),
      });
      setDashboard(result.dashboard);
      setModal(null);
      notify("Monthly category budget saved.");
    } catch (error) {
      notify(error.message);
    }
  };

  const importTransactions = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const formData = new FormData();
    formData.append("session_id", sessionId);
    formData.append("file", file);
    try {
      const result = await api("/api/transactions/import", {
        method: "POST",
        body: formData,
      });
      setDashboard(result.dashboard);
      notify(`Imported ${result.imported} transaction(s); skipped ${result.skipped} duplicate(s).`);
    } catch (error) {
      notify(error.message);
    } finally {
      event.target.value = "";
    }
  };

  const exportTransactions = async () => {
    try {
      await downloadExcel(`/api/transactions/export?session_id=${encodeURIComponent(sessionId)}`);
      notify("Transactions exported to Excel.");
    } catch (error) {
      notify(error.message);
    }
  };

  const sendMessage = async (text) => {
    const message = text.trim();
    if (!message || sending) return;
    setConversation((current) => [...current, { role: "user", content: message }]);
    setChatText("");
    setSending(true);
    try {
      const result = await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, message }),
      });
      setConversation((current) => [...current, { role: "assistant", content: result.reply }]);
      setDashboard(result.dashboard);
    } catch (error) {
      setConversation((current) => [
        ...current,
        { role: "assistant", content: "I couldn’t process that just now. Please try again." },
      ]);
      notify(error.message);
    } finally {
      setSending(false);
    }
  };

  const profileModal = (
    <Modal title="Add or update income" onClose={() => setModal(null)}>
      <form className="modal-form" onSubmit={submitProfile}>
        <p className="modal-help">Set your take-home income and home currency. This information stays in your current session.</p>
        <label className="form-field">
          Monthly take-home income
          <input name="income" type="text" inputMode="decimal" required defaultValue={dashboard?.monthly_income || ""} placeholder="e.g. 45,000" />
        </label>
        <label className="form-field">
          Home currency
          <select name="currency" defaultValue={currency}>
            {["INR", "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "SGD"].map((code) => (
              <option key={code} value={code}>{code}</option>
            ))}
          </select>
        </label>
        <button className="primary-button modal-submit" type="submit">Save my details</button>
      </form>
    </Modal>
  );

  const transactionModal = (
    <Modal title={transactionType === "income" ? "Add income" : "Add an expense"} onClose={() => setModal(null)}>
      <form className="modal-form" onSubmit={submitTransaction}>
        <label className="form-field">
          Entry type
          <select
            name="type"
            value={transactionType}
            onChange={(event) => setTransactionType(event.target.value)}
          >
            <option value="expense">Expense</option>
            <option value="income">Income</option>
          </select>
        </label>
        <label className="form-field">
          Description
          <input name="description" required maxLength="160" placeholder="Salary, groceries, rent…" />
        </label>
        <div className="form-grid">
          <label className="form-field">
            Amount
            <input name="amount" type="number" min="0.01" step="0.01" required placeholder="0.00" />
          </label>
          <label className="form-field">
            Currency
            <select name="currency" defaultValue={currency}>
              {[currency, "INR", "USD", "EUR", "GBP", "CAD", "AUD"].filter((code, index, codes) => codes.indexOf(code) === index).map((code) => (
                <option key={code}>{code}</option>
              ))}
            </select>
          </label>
        </div>
        <div className="form-grid">
          {transactionType === "income" ? (
            <label className="form-field">
              Income type
              <select name="income_type" required>
                {["Salary", "Freelance", "Business", "Investment", "Other"].map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
          ) : (
            <label className="form-field">
              Category
              <select name="category" defaultValue="">
                <option value="">Auto-detect</option>
                {["Housing", "Food", "Transport", "Utilities", "Shopping", "Health", "Entertainment", "Travel", "Education", "Other"].map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
            </label>
          )}
          <label className="form-field">
            Date
            <input name="date" type="date" defaultValue={new Date().toISOString().slice(0, 10)} />
          </label>
        </div>
        <p className="modal-help">Income entries are tracked separately and do not change your monthly planning-income baseline.</p>
        <button className="primary-button modal-submit" type="submit">
          Add {transactionType === "income" ? "income" : "expense"}
        </button>
      </form>
    </Modal>
  );

  const budgetModal = (
    <Modal title="Set a monthly category budget" onClose={() => setModal(null)}>
      <form className="modal-form" onSubmit={submitBudget}>
        <label className="form-field">
          Category
          <select name="category" required>
            {["Housing", "Food", "Transport", "Utilities", "Shopping", "Health", "Entertainment", "Travel", "Education", "Other"].map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        <div className="form-grid">
          <label className="form-field">
            Monthly limit
            <input name="amount" type="number" min="0.01" step="0.01" required placeholder="0.00" />
          </label>
          <label className="form-field">
            Month
            <input name="month" type="month" defaultValue={new Date().toISOString().slice(0, 7)} required />
          </label>
        </div>
        <label className="form-field">
          Description (optional)
          <input name="description" maxLength="160" placeholder="e.g. Household essentials" />
        </label>
        <p className="modal-help">Saving another limit for the same category and month updates the existing budget.</p>
        <button className="primary-button modal-submit" type="submit">Save budget</button>
      </form>
    </Modal>
  );

  const goalModal = (
    <Modal title="A goal worth saving for" onClose={() => setModal(null)}>
      <form className="modal-form" onSubmit={async (event) => {
        event.preventDefault();
        const values = new FormData(event.currentTarget);
        const body = {
          session_id: sessionId,
          name: values.get("name"),
          target: Number(values.get("target")),
          saved: Number(values.get("saved") || 0),
        };
        if (values.get("target_date")) body.target_date = values.get("target_date");
        try {
          const result = await api("/api/goals", { method: "POST", body: JSON.stringify(body) });
          setDashboard(result.dashboard);
          setModal(null);
          notify("Your savings goal is ready.");
        } catch (error) {
          notify(error.message);
        }
      }}>
        <label className="form-field">
          What are you saving for?
          <input name="name" required maxLength="100" placeholder="A rainy-day fund, a trip…" />
        </label>
        <div className="form-grid">
          <label className="form-field">Target amount<input name="target" type="number" min="0.01" step="0.01" required placeholder="0.00" /></label>
          <label className="form-field">Already saved<input name="saved" type="number" min="0" step="0.01" defaultValue="0" /></label>
        </div>
        <label className="form-field">Target date (optional)<input name="target_date" type="date" /></label>
        <p className="modal-help">Alexa estimates a monthly savings pace using your income, whenever you’ve shared it.</p>
        <button className="primary-button modal-submit" type="submit">Create savings goal</button>
      </form>
    </Modal>
  );

  const availableGoals = (dashboard?.goals || []).filter((goal) => goal.remaining > 0);
  const selectedGoal = availableGoals.find((goal) => goal.id === selectedGoalId) || availableGoals[0];
  const savingsModal = (
    <Modal title="Record a savings contribution" onClose={() => setModal(null)}>
      <form className="modal-form" onSubmit={submitSavings}>
        <label className="form-field">
          Savings goal
          <select name="goalId" value={selectedGoal?.id || ""} onChange={(event) => setSelectedGoalId(event.target.value)} required>
            {availableGoals.map((goal) => <option key={goal.id} value={goal.id}>{goal.name}</option>)}
          </select>
        </label>
        <p className="modal-help">{selectedGoal ? `${money(selectedGoal.remaining, currency)} left to reach this goal.` : "Create a savings goal to start recording contributions."}</p>
        <label className="form-field">
          Amount to add
          <input name="amount" type="number" min="0.01" max={selectedGoal?.remaining} step="0.01" required disabled={!selectedGoal} placeholder="0.00" />
        </label>
        <button className="primary-button modal-submit" type="submit" disabled={!selectedGoal}>Add savings</button>
      </form>
    </Modal>
  );

  const weeklyItems = dashboard?.weekly_breakdown || [];
  const weekly = Array.from({ length: 4 }, (_, index) => {
    const monday = new Date();
    monday.setDate(monday.getDate() - monday.getDay() + 1 - (3 - index) * 7);
    const key = monday.toISOString().slice(0, 10);
    const found = weeklyItems.find((item) => item.week === key);
    return {
      label: monday.toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      amount: found?.amount || 0,
    };
  });
  const weeklyMax = Math.max(...weekly.map((item) => item.amount), 1);

  if (authChecking) {
    return <main className="auth-page"><p className="auth-copy">Loading your workspace…</p></main>;
  }
  if (!user) {
    return (
      <AuthScreen
        onAuthenticated={handleAuthenticated}
        auth0Client={auth0Client}
        initialError={authError}
        onAuth0Login={handleAuth0Login}
        onLogout={handleLoginLogout}
      />
    );
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#overview"><span className="brand-mark">a.</span><span>Alexa<span className="brand-period">.</span></span></a>
        <div className="workspace-label">YOUR WORKSPACE</div>
        <nav className="main-nav" aria-label="Main navigation">
          <a className="nav-link active" href="#overview"><span>◫</span> Overview</a>
          <a className="nav-link" href="#activity"><span>↕</span> Transactions</a>
          <a className="nav-link" href="#budget"><span>▤</span> Budgets</a>
          <a className="nav-link" href="#goals"><span>◎</span> Savings goals</a>
        </nav>
        <div className="sidebar-bottom">
          <div className="privacy-card">
            <span className="privacy-icon">✳</span>
            <strong>Your money stays yours.</strong>
            <p>Your data is saved to this app’s local database and linked to your account.</p>
          </div>
          <button className="profile-button" type="button" onClick={() => setModal("profile")}>
            <span className="avatar">P</span>
            <span className="profile-copy"><strong>My finances</strong><small>Home currency · {currency}</small></span>
            <span className="profile-menu">···</span>
          </button>
        </div>
      </aside>

      <main className="main-content" id="overview">
        <header className="topbar">
          <div className="breadcrumb">My finances <span>/</span> <strong>Overview</strong></div>
          <div className="topbar-actions">
            <span className="session-status"><i></i> {user.email || user.name || "Auth0 account"}</span>
            <button className="sign-out-button" type="button" onClick={handleLogout}>Sign out</button>
            <button className="icon-button" type="button" aria-label="Settings" onClick={() => setModal("profile")}>⚙</button>
          </div>
        </header>

        <section className="page-heading">
          <div>
            <p className="eyebrow">{today}</p>
            <h1>Money, meet <span>clarity.</span></h1>
            <p className="heading-copy">A little more perspective makes a big difference.</p>
          </div>
          <div className="heading-actions">
            <button className="secondary-button" type="button" onClick={() => setModal("profile")}>＋ Set income plan</button>
            <button className="secondary-button" type="button" onClick={() => setModal("budget")}>＋ Set budget</button>
            <button className="secondary-button" type="button" onClick={() => openSavingsForm()}>＋ Add savings</button>
            <button className="primary-button" type="button" onClick={() => { setTransactionType("expense"); setModal("transaction"); }}><span>＋</span> Add transaction</button>
          </div>
        </section>

        <section className="summary-grid" aria-label="Financial summary">
          <article className="summary-card">
            <div className="card-top"><span>Monthly plan</span><span className="metric-icon green">↗</span></div>
            <div className="metric-value">{dashboard?.monthly_income ? money(dashboard.monthly_income, currency) : "Set up"}</div>
            <div className="metric-foot"><span className="status-dot green-dot"></span><span>Planning-income baseline</span></div>
          </article>
          <article className="summary-card">
            <div className="card-top"><span>Income recorded</span><span className="metric-icon green">＋</span></div>
            <div className="metric-value">{money(dashboard?.income_this_month || 0, currency)}</div>
            <div className="metric-foot"><span className="status-dot green-dot"></span><span>{dashboard?.income_count || 0} income entries this month</span></div>
          </article>
          <article className="summary-card">
            <div className="card-top"><span>Spent this month</span><span className="metric-icon coral">↘</span></div>
            <div className="metric-value">{money(dashboard?.spent_this_month || 0, currency)}</div>
            <div className="metric-foot"><span className="status-dot coral-dot"></span><span>{dashboard?.expense_count || 0} expenses recorded</span></div>
          </article>
          <article className="summary-card">
            <div className="card-top"><span>Available to spend</span><span className="metric-icon lilac">◉</span></div>
            <div className="metric-value">{money(dashboard?.remaining || 0, currency)}</div>
            <div className="metric-foot"><span className="status-dot lilac-dot"></span><span>Against your monthly plan</span></div>
          </article>
          <article className="summary-card">
            <div className="card-top"><span>Savings rate</span><span className="metric-icon amber">✳</span></div>
            <div className="metric-value">{dashboard?.savings_rate || 0}<small>%</small></div>
            <div className="metric-foot"><span className="status-dot amber-dot"></span><span>Based on recorded monthly spending</span></div>
          </article>
        </section>

        <section className="dashboard-grid">
          <article className="panel">
            <div className="panel-heading"><div><h2>Spending overview</h2><p>Where your money went this month</p></div><span className="select-pill">This month <span>⌄</span></span></div>
            <div className="spending-content">
              <div className="donut-wrap">
                <div className="donut" style={{ background: donutBackground }}><div className="donut-center"><strong>{money(spendTotal, currency)}</strong><span>total spent</span></div></div>
              </div>
              <div className="category-list">
                {spendItems.length ? spendItems.slice(0, 5).map((item, index) => (
                  <div className="category-row" key={item.category}>
                    <i className="category-dot" style={{ background: PALETTE[index % PALETTE.length] }}></i>
                    <span>{item.category}</span><strong>{money(item.amount, currency)}</strong>
                  </div>
                )) : <div className="empty-note">Add a few transactions to see your spending breakdown.</div>}
              </div>
            </div>
          </article>

          <article className="panel insight-panel">
            <div className="panel-heading"><div><h2>Analysis</h2><p>Personalized to your month</p></div><span className="sparkle">✳</span></div>
            <div className="insight-content">
              <div className="insight-illustration">✳</div>
              <strong>{spendItems.length ? `${spendItems[0].category} is your top category.` : "Your financial picture starts here."}</strong>
              <p>{spendItems.length ? `You’ve spent ${money(spendItems[0].amount, currency)} there this month.` : "Record income and expenses to see monthly trends and category patterns."}</p>
            </div>
            <div className="analysis-facts">
              <span>Month-over-month spending</span>
              <strong>{dashboard?.monthly_change_percent == null ? "Not enough data" : `${dashboard.monthly_change_percent > 0 ? "+" : ""}${dashboard.monthly_change_percent}%`}</strong>
              <span>Recorded net cash flow</span>
              <strong>{money(dashboard?.net_cashflow_this_month || 0, currency)}</strong>
            </div>
            <button className="text-button" type="button" onClick={() => sendMessage("How am I doing this month?")}>Ask Alexa <span>→</span></button>
          </article>

          <article className="panel" id="budget">
            <div className="panel-heading">
              <div><h2>Budget summary</h2><p>Monthly category limits and spending</p></div>
              <button className="add-goal-button" type="button" onClick={() => setModal("budget")} aria-label="Set category budget">＋</button>
            </div>
            {budgetSummary.length ? (
              <>
                <div className="budget-totals">
                  <span>Budgeted <strong>{money(dashboard?.budget_total || 0, currency)}</strong></span>
                  <span>Remaining <strong>{money(dashboard?.budget_remaining || 0, currency)}</strong></span>
                </div>
                <div className="budget-list">
                  {budgetSummary.map((item) => (
                    <div className="budget-row" key={`${item.month}-${item.category}`} title={item.description}>
                      <span>{item.category}</span>
                      <div className="progress-track">
                        <div className={`progress-fill${item.percent > 100 ? " over-budget" : ""}`} style={{ width: `${Math.min(100, item.percent)}%` }}></div>
                      </div>
                      <strong>{money(item.spent, currency)} / {money(item.amount, currency)}</strong>
                    </div>
                  ))}
                </div>
              </>
            ) : <div className="empty-note">Set monthly limits by category to track your budget.</div>}
          </article>

          <article className="panel">
            <div className="panel-heading"><div><h2>Your spending rhythm</h2><p>Recent weekly spending</p></div><span className="legend"><i></i> Spent</span></div>
            <div className="weekly-chart">
              {weekly.map((item, index) => (
                <div className="chart-column" key={item.label} title={money(item.amount, currency)}>
                  <div className="chart-bar-track"><div className="chart-bar" style={{ height: `${Math.max(3, (item.amount / weeklyMax) * 100)}%` }}></div></div>
                  <span>{index === 3 ? "This wk" : item.label}</span>
                </div>
              ))}
            </div>
          </article>

          <article className="panel">
            <div className="panel-heading"><div><h2>Alerts</h2><p>Income and category budget checks</p></div></div>
            <div className="alert-list">
              {(dashboard?.alerts || []).length ? dashboard.alerts.map((alert, index) => (
                <div className={`budget-alert ${alert.type}`} key={`${alert.type}-${index}`}>
                  <span aria-hidden="true">{alert.type === "danger" ? "!" : "•"}</span>
                  <p>{alert.message}</p>
                </div>
              )) : <div className="empty-note">No budget alerts. You’re within the current limits.</div>}
            </div>
          </article>

          <article className="panel">
            <div className="panel-heading"><div><h2>Budget recommendations</h2><p>A starting point based on your planning income</p></div></div>
            <div className="budget-list">
              {(dashboard?.budget_recommendations || []).length ? dashboard.budget_recommendations.map((item) => {
                const spent = spendItems.find((entry) => entry.category === item.category)?.amount || 0;
                const percent = item.budget ? Math.min(100, (spent / item.budget) * 100) : 0;
                return (
                  <div className="budget-row" key={item.category}>
                    <span>{item.category}</span><div className="progress-track"><div className="progress-fill" style={{ width: `${percent}%` }}></div></div><strong>{money(item.budget, currency)}</strong>
                  </div>
                );
              }) : <div className="empty-note">Add monthly income for a personalized budget.</div>}
            </div>
          </article>

          <article className="panel transactions-panel" id="activity">
            <div className="panel-heading">
              <div><h2>Recent transactions</h2><p>{dashboard?.transaction_count || 0} transactions this session</p></div>
              <div className="transaction-actions">
                <button className="secondary-button" type="button" onClick={exportTransactions}>Export Excel</button>
                <button className="secondary-button" type="button" onClick={() => importInput.current?.click()}>Import Excel</button>
                <input ref={importInput} type="file" accept=".xlsx" onChange={importTransactions} hidden />
              </div>
            </div>
            <p className="excel-help">.xlsx columns: date, type, description, category, income_type, amount, currency</p>
            <div className="transaction-list">
              {(dashboard?.recent_transactions || []).length ? dashboard.recent_transactions.map((item) => (
                <div className="transaction-row" key={item.id}>
                  <span className="transaction-icon">{item.type === "income" ? "↗" : CATEGORY_ICONS[item.category] || "·"}</span>
                  <span className="transaction-meta">
                    <strong>{item.description}</strong>
                    <span>{item.type === "income" ? item.income_type : item.category} · {item.date}</span>
                  </span>
                  <strong className={`transaction-amount${item.type === "income" ? " income" : ""}`}>
                    {item.type === "income" ? "+" : "−"}{money(item.amount_base, currency)}
                  </strong>
                </div>
              )) : <div className="empty-note">No transactions yet. Your first one is just a click away.</div>}
            </div>
          </article>

          <article className="panel goals-panel" id="goals">
            <div className="panel-heading"><div><h2>Savings goals</h2><p>Small steps, meaningful milestones</p></div><button className="add-goal-button" type="button" onClick={() => setModal("goal")} aria-label="Add savings goal">＋</button></div>
            <div className="goals-list">
              {(dashboard?.goals || []).length ? dashboard.goals.map((goal) => (
                <div className="goal-item" key={goal.id}>
                  <div className="goal-heading"><span>{goal.name}</span><strong>{money(goal.saved, currency)} <span style={{ color: "#9ba2b0", fontWeight: 400 }}>/{money(goal.target, currency)}</span></strong></div>
                  <div className="progress-track"><div className="progress-fill" style={{ width: `${goal.progress}%`, background: "#79b99a" }}></div></div>
                  <div className="goal-foot"><span>{goal.progress}% funded</span><span>{goal.estimated_months ? `${goal.estimated_months} months at 20% savings` : `${money(goal.remaining, currency)} to go`}</span></div>
                  {goal.remaining > 0 && <button className="goal-contribute" type="button" onClick={() => openSavingsForm(goal)}>＋ Add savings</button>}
                </div>
              )) : <div className="empty-note">What are you saving for? Create a goal to make a plan.</div>}
            </div>
          </article>
        </section>
      </main>

      <aside className="assistant-panel" aria-label="Chat with Alexa">
        <div className="assistant-header">
          <div className="assistant-identity"><span className="assistant-avatar">✳</span><div><strong>Alexa</strong><small><i></i> Your budget companion</small></div></div>
          <button className="icon-button" type="button" aria-label="Clear conversation" onClick={async () => {
            await api(`/api/session/${encodeURIComponent(sessionId)}/conversation`, { method: "DELETE" }).catch(() => null);
            setConversation([]);
            notify("Your conversation has been cleared.");
          }}>↻</button>
        </div>
        <div className="assistant-welcome"><span className="welcome-sparkle">✳</span><h2>Let’s make your<br />money feel <em>lighter.</em></h2><p>Ask me anything about your budget, spending, or savings goals.</p></div>
        {!conversation.length && (
          <div className="quick-prompts">
            {["How am I doing this month?", "Help me make a budget", "How can I reach my savings goal faster?"].map((prompt) => (
              <button type="button" key={prompt} onClick={() => sendMessage(prompt)}>{prompt} <span>→</span></button>
            ))}
          </div>
        )}
        <div className="chat-messages" aria-live="polite">
          {conversation.map((item, index) => <div className={`chat-message ${item.role}`} key={index}>{item.content}</div>)}
          {sending && <div className="chat-message assistant">Let me take a look…</div>}
          <div ref={chatEnd}></div>
        </div>
        <form className="chat-composer" onSubmit={(event) => { event.preventDefault(); sendMessage(chatText); }}>
          <textarea rows="2" maxLength="4000" value={chatText} onChange={(event) => setChatText(event.target.value)} onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              sendMessage(chatText);
            }
          }} placeholder="Tell Alexa what’s on your mind…" />
          <div className="composer-bottom"><span>Return to send · Shift + return for a new line</span><button type="submit" disabled={sending}>↑</button></div>
        </form>
        <div className="assistant-disclaimer">Alexa is here to help you think things through, not to give professional financial advice.</div>
      </aside>

      {modal === "profile" && profileModal}
      {modal === "transaction" && transactionModal}
      {modal === "budget" && budgetModal}
      {modal === "goal" && goalModal}
      {modal === "savings" && savingsModal}
      {toast && <div className="toast-region"><div className="toast">{toast}</div></div>}
    </div>
  );
}

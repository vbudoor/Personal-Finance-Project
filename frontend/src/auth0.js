import { createAuth0Client } from "@auth0/auth0-spa-js";

export async function initializeAuth0() {
  const config = window.PENNY_AUTH0_CONFIG || {};
  const hasConfiguration = Boolean(config.domain || config.clientId || config.audience);
  if (!hasConfiguration) return null;
  if (!config.domain || !config.clientId || !config.audience) {
    throw new Error("Set the Auth0 domain, client ID, and API audience in frontend/public/config.js.");
  }

  const domain = config.domain.replace(/^https?:\/\//, "").replace(/\/+$/, "");
  const client = await createAuth0Client({
    domain,
    clientId: config.clientId,
    authorizeTimeoutInSeconds: 5,
    authorizationParams: {
      redirect_uri: window.location.origin,
      audience: config.audience,
      scope: "openid profile email",
    },
  });
  const query = new URLSearchParams(window.location.search);

  if (query.has("error")) {
    const message = query.get("error_description") || query.get("error");
    window.history.replaceState({}, document.title, window.location.pathname + window.location.hash);
    throw new Error(`Auth0 sign-in failed: ${message}`);
  }

  if (query.has("code") && query.has("state")) {
    try {
      await client.handleRedirectCallback();
    } finally {
      window.history.replaceState({}, document.title, window.location.pathname + window.location.hash);
    }
  }

  if (!(await client.isAuthenticated())) {
    return { client, user: null, accessToken: null };
  }

  const [user, accessToken] = await Promise.all([
    client.getUser(),
    client.getTokenSilently(),
  ]);
  return { client, user, accessToken };
}

// Sign-in with MSAL.js (@azure/msal-browser 5.x, vendored into /vendor at image build time).
// AUTH_MODE=dev (from /api/config) skips MSAL entirely and sends no token.

const MSAL_SCRIPT = "/vendor/msal-browser.min.js";
const BRIDGE_SCRIPT = "/vendor/msal-redirect-bridge.min.js";
const INTERACTION_GUARD_KEY = "shipyard.ui.interactionAt";
const INTERACTION_GUARD_MS = 60_000;
const INTERACTION_CODES = new Set([
  "interaction_required",
  "login_required",
  "consent_required",
  "no_tokens_found",
  "no_account_error",
  "refresh_token_expired",
]);

export function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error(`Could not load ${src}`));
    document.head.append(script);
  });
}

function hasAuthResponse(part) {
  return /(^|[#?&])(code|error)=/.test(part) && /(^|[#?&])state=/.test(part);
}

/**
 * MSAL.js 5 completes silent (iframe) and popup flows on the redirect URI page, which must hand the
 * response back to the main window. This page is the redirect URI, so it detects that case first.
 */
export function isRedirectBridge() {
  if (!hasAuthResponse(window.location.hash) && !hasAuthResponse(window.location.search)) return false;
  let framed;
  try {
    framed = window.self !== window.top;
  } catch {
    framed = true;
  }
  const popup = Boolean(window.opener) && window.opener !== window;
  return framed || popup;
}

export async function runRedirectBridge() {
  await loadScript(BRIDGE_SCRIPT);
  await window.msalRedirectBridge.broadcastResponseToMainFrame();
}

class DevAuth {
  constructor() {
    this.mode = "dev";
    this.account = null;
    this.redirectError = null;
  }

  async getToken() {
    return null;
  }

  isSignedIn() {
    return true;
  }

  async signIn() {}

  async signOut() {}
}

class EntraAuth {
  constructor(pca, config) {
    this.mode = "entra";
    this.pca = pca;
    this.scopes = [config.apiScope];
    this.redirectError = null;
  }

  get account() {
    return this.pca.getActiveAccount();
  }

  isSignedIn() {
    return Boolean(this.account);
  }

  needsInteraction(error) {
    return error instanceof window.msal.InteractionRequiredAuthError || INTERACTION_CODES.has(error?.errorCode);
  }

  async getToken({ forceRefresh = false } = {}) {
    const account = this.account;
    if (!account) {
      await this.signIn();
      return new Promise(() => {}); // the browser navigates to Microsoft Entra ID
    }
    try {
      const result = await this.pca.acquireTokenSilent({ scopes: this.scopes, account, forceRefresh });
      sessionStorage.removeItem(INTERACTION_GUARD_KEY);
      return result.accessToken;
    } catch (error) {
      if (!this.needsInteraction(error)) throw error;
      // Guard against redirect loops (for example a missing app role assignment or consent).
      const last = Number(sessionStorage.getItem(INTERACTION_GUARD_KEY) || 0);
      if (Date.now() - last < INTERACTION_GUARD_MS) {
        throw new Error(`Microsoft Entra ID needs an interactive sign-in (${error.errorCode}). Reload the page.`);
      }
      sessionStorage.setItem(INTERACTION_GUARD_KEY, String(Date.now()));
      await this.pca.acquireTokenRedirect({ scopes: this.scopes, account });
      return new Promise(() => {});
    }
  }

  async signIn() {
    await this.pca.loginRedirect({ scopes: this.scopes });
  }

  async signOut() {
    await this.pca.logoutRedirect({ account: this.account });
  }
}

export async function initAuth(config) {
  if (config.authMode === "dev") return new DevAuth();
  if (!config.clientId || !config.authority || !config.apiScope) {
    throw new Error("Sign-in is not configured: set UI_CLIENT_ID, AZURE_TENANT_ID and UI_APP_ID_URI on the UI app.");
  }
  try {
    await loadScript(MSAL_SCRIPT);
  } catch {
    throw new Error("MSAL.js is missing from /vendor. The image build vendors it with src/ui/vendor_msal.py.");
  }
  const origin = window.location.origin;
  const pca = new window.msal.PublicClientApplication({
    auth: {
      clientId: config.clientId,
      authority: config.authority,
      redirectUri: `${origin}/`,
      postLogoutRedirectUri: `${origin}/`,
    },
    cache: { cacheLocation: "sessionStorage" },
  });
  await pca.initialize();
  const auth = new EntraAuth(pca, config);
  try {
    const result = await pca.handleRedirectPromise();
    if (result && result.account) pca.setActiveAccount(result.account);
  } catch (error) {
    auth.redirectError = error;
  }
  if (!pca.getActiveAccount()) {
    const [first] = pca.getAllAccounts();
    if (first) pca.setActiveAccount(first);
  }
  return auth;
}

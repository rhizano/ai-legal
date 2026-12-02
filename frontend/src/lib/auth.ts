/**
 * Browser-side bearer-token storage for the dev auth flow.
 *
 * The backend protects domain endpoints with `Authorization: Bearer <token>`
 * (see backend/app/auth). In development it registers static tokens (see
 * backend app.auth.dev_seed). The UI stores the chosen token in localStorage
 * and attaches it to every API request. This is a development convenience, not
 * a production identity solution.
 */

const STORAGE_KEY = "ldr.authToken";

/** Read the saved bearer token, or null when none is set. */
export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(STORAGE_KEY);
}

/** Persist (or clear, when empty) the bearer token. */
export function setToken(token: string): void {
  if (typeof window === "undefined") return;
  const trimmed = token.trim();
  if (trimmed) {
    window.localStorage.setItem(STORAGE_KEY, trimmed);
  } else {
    window.localStorage.removeItem(STORAGE_KEY);
  }
}

/** Clear the saved bearer token. */
export function clearToken(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(STORAGE_KEY);
}

/**
 * Build request headers including the Authorization header when a token exists.
 * An explicit `token` argument overrides the stored one (useful in tests).
 */
export function authHeaders(
  token?: string | null,
  extra?: Record<string, string>,
): Record<string, string> {
  const t = token ?? getToken();
  return {
    ...(t ? { Authorization: `Bearer ${t}` } : {}),
    ...(extra ?? {}),
  };
}

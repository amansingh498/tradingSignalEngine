/**
 * Runtime backend endpoint configuration.
 * Empty values use same-origin relative URLs (local dev, Docker Compose, or Render monolith).
 * Vercel deployments override this file during build using API_BASE_URL via scripts/build-vercel.mjs.
 */
window.ASLAN_CONFIG = window.ASLAN_CONFIG || {
  apiBase: "",
  wsBase: "",
};

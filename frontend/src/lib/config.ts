/**
 * Frontend runtime configuration.
 *
 * Mirrors the backend deployment-mode concept (Requirement 21.3) so the UI can
 * surface whether the system runs on-cloud or on-prem. Values are read from
 * VITE_* environment variables so they are available in the browser.
 */

export type DeploymentMode = "on_cloud" | "on_prem";

export const config = {
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000",
  deploymentMode: (import.meta.env.VITE_DEPLOYMENT_MODE ?? "on_cloud") as DeploymentMode,
} as const;

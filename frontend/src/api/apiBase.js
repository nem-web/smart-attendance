export function getApiBaseUrl() {
  const baseUrl = (import.meta.env.VITE_API_URL ?? "").replace(/\/+$/, "");

  return baseUrl.endsWith("/api") ? baseUrl : `${baseUrl}/api`;
}
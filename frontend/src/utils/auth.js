export function getStoredUser() {
  const storedUser = localStorage.getItem("user");
  if (!storedUser) return null;
  try {
    return JSON.parse(storedUser);
  } catch {
    return null;
  }
}

export function getHomeRouteForRole(role) {
  const normalized = typeof role === "string" ? role.toLowerCase() : "";
  if (normalized === "teacher") return "/dashboard";
  if (normalized === "student") return "/student-dashboard";
  if (normalized === "parent") return "/parent/dashboard";
  return "/login";
}

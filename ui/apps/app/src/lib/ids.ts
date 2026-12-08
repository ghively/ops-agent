/** crypto.randomUUID exists only in secure contexts (https/localhost); the tailnet URL is plain http. */
export function newId(prefix = "id"): string {
  return typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

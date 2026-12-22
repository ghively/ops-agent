/**
 * Host names this UI answers to. A page on another site can point its own domain at this address (DNS rebinding); the
 * browser then treats it as same-origin, so the name itself has to be checked. A name from public DNS must be listed in
 * ALLOWED_HOSTS ("ops.example.com", or ".example.com" for every name below it). Always accepted: IP addresses, names
 * without a dot (localhost, container names, MagicDNS short names) and suffixes that no outsider can register or point
 * elsewhere. agent/app.py (host_allowed) is the same rule for the agent.
 */
const LOCAL_SUFFIXES = [".localhost", ".local", ".localdomain", ".lan", ".home", ".home.arpa", ".internal", ".ts.net",
  ".test", ".example", ".invalid"];

export function hostAllowed(host: string, listed = process.env.ALLOWED_HOSTS ?? ""): boolean {
  const name = host.trim().toLowerCase().replace(/:\d+$/, "").replace(/\.+$/, "");
  if (/^[a-z0-9_-]+$/.test(name) || /^\d{1,3}(\.\d{1,3}){3}$/.test(name) || /^\[[0-9a-f:.]+\]$/.test(name)) return true;
  if (LOCAL_SUFFIXES.some((s) => name.endsWith(s))) return true;
  return name !== "" && listed.split(",").map((h) => h.trim().toLowerCase()).filter(Boolean)
    .some((h) => name === h || (h.startsWith(".") && name.endsWith(h)));
}

/** Null when Host, and every X-Forwarded-Host a proxy added, is a name this UI answers to; otherwise [status, reason]. */
export function refuseUnknownHost(headers: Headers): [number, string] | null {
  const names = [headers.get("host") ?? "", ...(headers.get("x-forwarded-host") ?? "").split(",").filter((h) => h.trim())];
  return names.every((n) => hostAllowed(n)) ? null : [403, "this host name is not in ALLOWED_HOSTS"];
}

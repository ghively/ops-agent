import { refuseUnknownHost } from "@/lib/allowed-host";

/**
 * Cross-site request check for state-changing routes (POST /api/agent/..., POST /api/copilotkit).
 *
 * The UI has no login: identity comes from the network (Tailscale header, LAN address). Without this check any web
 * page a signed-in person visits could POST to this UI from their browser and act as them. A request is refused
 * unless it is JSON (a cross-site JSON POST needs a CORS preflight, which this app never grants) and the browser
 * says it came from this same origin: Sec-Fetch-Site must be "same-origin" when present, and an Origin header must
 * name the host the browser asked for (Host or X-Forwarded-Host). Clients that send neither header (curl, scripts)
 * are not browsers and cannot carry someone else's identity, so they pass this check. The host itself must be a name
 * this UI answers to (allowed-host.ts), or a page whose domain was pointed at this address would pass as same-origin.
 *
 * Returns null when the request may proceed, otherwise [status, reason].
 */
export function refuseCrossSite(headers: Headers): [number, string] | null {
  const unknown = refuseUnknownHost(headers);
  if (unknown) return unknown;
  const ctype = (headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  if (ctype !== "application/json") return [415, "Content-Type must be application/json"];
  const site = headers.get("sec-fetch-site");
  if (site !== null && site.trim().toLowerCase() !== "same-origin") return [403, "cross-site request refused"];
  const origin = headers.get("origin");
  if (origin !== null) {
    let host: string;
    try {
      host = new URL(origin).host.toLowerCase();
    } catch {
      return [403, "bad Origin"];
    }
    const own = [headers.get("host"), ...(headers.get("x-forwarded-host") ?? "").split(",")]
      .map((h) => (h ?? "").trim().toLowerCase())
      .filter(Boolean);
    if (!own.includes(host)) return [403, "cross-origin request refused"];
  }
  return null;
}

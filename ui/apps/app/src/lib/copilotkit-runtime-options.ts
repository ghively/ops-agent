import { HttpAgent } from "@ag-ui/client";

/**
 * The agent (Strands + ag-ui-strands) speaks AG-UI on POST {OA_AGENT_URL}/agui.
 * Server-side only: the browser talks to /api/copilotkit, never to the agent.
 */
export function agentBaseUrl(raw = process.env.OA_AGENT_URL): string {
  const url = (raw || "http://agent:8080").replace(/\/+$/, "");
  return url.startsWith("http") ? url : `http://${url}`;
}

/** Fail closed on redirects so forwarded identity never follows one to another host. */
class OpsAgent extends HttpAgent {
  protected override requestInit(input: Parameters<HttpAgent["requestInit"]>[0]): RequestInit {
    return { ...super.requestInit(input), redirect: "error" };
  }
}

/** Hosts running `tailscale serve` (TAILSCALE_SERVE_HOSTS, comma-separated). Only requests from them may carry
 * Tailscale identity. Empty = never (everyone is identified by address only). */
const SERVE_HOSTS = new Set((process.env.TAILSCALE_SERVE_HOSTS ?? "").split(",").map((s) => s.trim()).filter(Boolean));

function plainIp(raw: string | null | undefined): string {
  const ip = (raw ?? "").trim().replace(/^::ffff:/i, "");
  return /^[0-9A-Fa-f:.]{2,45}$/.test(ip) ? ip : "";
}

/**
 * Identity: `tailscale serve` adds Tailscale-User-Login to the browser's request. The agent maps it to a user
 * (TAILSCALE_USER_MAP), else a LAN_AUTO_NETS address -> LAN_AUTO_USER, else guest. No login screen.
 *
 * Hardening: the real TCP peer comes from X-Oa-Peer, set by ops-server.cjs for every request
 * (a client-sent copy is overwritten). Tailscale-User-Login and the incoming X-Forwarded-For are forwarded only when
 * that peer is the `tailscale serve` host; from anyone else both are dropped, so a LAN client cannot forge them.
 * X-Forwarded-For to the agent = [serve host's XFF (the tailnet client's 100.x), ] + the peer. This only holds behind
 * ops-server.cjs, which the Docker image runs: under `next dev` or `next start` nothing overwrites a client-sent
 * X-Oa-Peer, so never put those in front of an agent that trusts this container.
 */
export function identityHeaders(headers: Headers): Record<string, string> {
  const out: Record<string, string> = {};
  const peer = plainIp(headers.get("x-oa-peer"));
  if (!peer) return out;
  const hops: string[] = [];
  if (SERVE_HOSTS.has(peer)) {
    const login = headers.get("tailscale-user-login")?.trim();
    if (login && /^[\x21-\x7e]{1,200}$/.test(login)) out["Tailscale-User-Login"] = login;
    const forwarded = headers.get("x-forwarded-for")?.trim();
    if (forwarded && /^[0-9A-Fa-f:., \[\]]{1,400}$/.test(forwarded)) hops.push(forwarded);
  }
  hops.push(peer);
  out["X-Forwarded-For"] = hops.join(", ");
  return out;
}

export function buildRuntimeOptions(identity: Record<string, string>) {
  return {
    agents: {
      default: new OpsAgent({ url: `${agentBaseUrl()}/agui`, headers: identity }),
    },
  };
}

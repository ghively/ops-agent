import { NextRequest } from "next/server";
import { agentBaseUrl, identityHeaders } from "@/lib/copilotkit-runtime-options";
import { refuseUnknownHost } from "@/lib/allowed-host";
import { refuseCrossSite } from "@/lib/same-origin";

// Model-free agent endpoints the UI panels use. Nothing else is proxied; the browser never talks to the agent.
const GET_ALLOWED = new Set(["status", "whoami", "health", "panel/alerts", "panel/audit", "panel/map", "panel/spend", "panel/chart", "panel/checks"]);
const POST_ALLOWED = new Set(["panel/slash", "panel/checks/run"]);

async function forward(req: NextRequest, path: string, method: "GET" | "POST") {
  const allowed = method === "GET" ? GET_ALLOWED : POST_ALLOWED;
  if (!allowed.has(path)) return Response.json({ error: "not found" }, { status: 404 });
  const unknown = refuseUnknownHost(req.headers);  // reads too: the panels show logs, alerts and the audit log
  if (unknown) return Response.json({ error: unknown[1] }, { status: unknown[0] });
  let body: string | undefined;
  if (method === "POST") {
    // State-changing: JSON from this same origin only (see lib/same-origin.ts).
    const refused = refuseCrossSite(req.headers);
    if (refused) return Response.json({ error: refused[1] }, { status: refused[0] });
    try {
      body = JSON.stringify(await req.json());
    } catch {
      return Response.json({ error: "body must be JSON" }, { status: 400 });
    }
  }
  const query = method === "GET" ? req.nextUrl.search : "";
  try {
    const upstream = await fetch(`${agentBaseUrl()}/${path}${query}`, {
      method,
      headers: { ...identityHeaders(req.headers), ...(method === "POST" ? { "Content-Type": "application/json" } : {}) },
      body,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(path === "panel/slash" || path === "panel/checks/run" ? 60_000 : 30_000),
    });
    return new Response(await upstream.text(), {
      status: upstream.status,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
    });
  } catch {
    return Response.json({ error: "agent unreachable" }, { status: 502 });
  }
}

type Params = { params: Promise<{ path: string[] }> };

export async function GET(req: NextRequest, { params }: Params) {
  return forward(req, (await params).path.join("/"), "GET");
}

export async function POST(req: NextRequest, { params }: Params) {
  return forward(req, (await params).path.join("/"), "POST");
}

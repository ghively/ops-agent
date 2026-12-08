import { NextRequest } from "next/server";
import { agentBaseUrl, identityHeaders } from "@/lib/copilotkit-runtime-options";

// Model-free agent endpoints the UI panels use. Nothing else is proxied; the browser never talks to the agent.
const GET_ALLOWED = new Set(["status", "whoami", "health", "panel/alerts", "panel/audit", "panel/map", "panel/spend", "panel/chart", "panel/checks"]);
const POST_ALLOWED = new Set(["panel/silence", "panel/slash", "panel/checks/run"]);

async function forward(req: NextRequest, path: string, method: "GET" | "POST") {
  const allowed = method === "GET" ? GET_ALLOWED : POST_ALLOWED;
  if (!allowed.has(path)) return Response.json({ error: "not found" }, { status: 404 });
  const query = method === "GET" ? req.nextUrl.search : "";
  try {
    const upstream = await fetch(`${agentBaseUrl()}/${path}${query}`, {
      method,
      headers: { ...identityHeaders(req.headers), ...(method === "POST" ? { "Content-Type": "application/json" } : {}) },
      body: method === "POST" ? JSON.stringify(await req.json()) : undefined,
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

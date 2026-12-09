import {
  CopilotRuntime,
  ExperimentalEmptyAdapter,
  copilotRuntimeNextJSAppRouterEndpoint,
} from "@copilotkit/runtime";
import { NextRequest } from "next/server";
import { buildRuntimeOptions, identityHeaders } from "@/lib/copilotkit-runtime-options";
import { refuseCrossSite } from "@/lib/same-origin";

// Built per request so one visitor's identity header can never reach another visitor's run.
export const POST = async (req: NextRequest) => {
  // Runs and approval answers act with the visitor's identity: JSON from this same origin only.
  const refused = refuseCrossSite(req.headers);
  if (refused) return Response.json({ error: refused[1] }, { status: refused[0] });
  const { handleRequest } = copilotRuntimeNextJSAppRouterEndpoint({
    endpoint: "/api/copilotkit",
    serviceAdapter: new ExperimentalEmptyAdapter(),
    runtime: new CopilotRuntime(buildRuntimeOptions(identityHeaders(req.headers))),
  });
  return handleRequest(req);
};

import {
  CopilotRuntime,
  ExperimentalEmptyAdapter,
  copilotRuntimeNextJSAppRouterEndpoint,
} from "@copilotkit/runtime";
import { NextRequest } from "next/server";
import { buildRuntimeOptions, identityHeaders } from "@/lib/copilotkit-runtime-options";

// Built per request so one visitor's identity header can never reach another visitor's run.
export const POST = async (req: NextRequest) => {
  const { handleRequest } = copilotRuntimeNextJSAppRouterEndpoint({
    endpoint: "/api/copilotkit",
    serviceAdapter: new ExperimentalEmptyAdapter(),
    runtime: new CopilotRuntime(buildRuntimeOptions(identityHeaders(req.headers))),
  });
  return handleRequest(req);
};

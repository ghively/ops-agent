// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { refuseCrossSite } from "@/lib/same-origin";
import { hostAllowed, refuseUnknownHost } from "@/lib/allowed-host";
import { GET, POST } from "@/app/api/agent/[...path]/route";

const SILENCE_ALL = JSON.stringify({ alertmanager: "grafana", matchers: { alertname: "~.*" }, minutes: 10080 });

function post(headers: Record<string, string>, body = SILENCE_ALL) {
  return new NextRequest("http://ops.example.test:8090/api/agent/panel/checks/run", {
    method: "POST",
    headers: { host: "ops.example.test:8090", ...headers },
    body,
  });
}

const params = { params: Promise.resolve({ path: ["panel", "checks", "run"] }) };

describe("refuseCrossSite", () => {
  const h = (o: Record<string, string>) => new Headers({ host: "ops.example.test:8090", ...o });

  it("refuses anything that is not JSON", () => {
    expect(refuseCrossSite(h({}))?.[0]).toBe(415);
    expect(refuseCrossSite(h({ "content-type": "text/plain;charset=UTF-8" }))?.[0]).toBe(415);
    expect(refuseCrossSite(h({ "content-type": "application/x-www-form-urlencoded" }))?.[0]).toBe(415);
  });

  it("refuses another site, by Sec-Fetch-Site or by Origin", () => {
    const json = { "content-type": "application/json" };
    expect(refuseCrossSite(h({ ...json, "sec-fetch-site": "cross-site" }))?.[0]).toBe(403);
    expect(refuseCrossSite(h({ ...json, "sec-fetch-site": "same-site" }))?.[0]).toBe(403);
    expect(refuseCrossSite(h({ ...json, origin: "https://evil.example" }))?.[0]).toBe(403);
    expect(refuseCrossSite(h({ ...json, origin: "null" }))?.[0]).toBe(403);
  });

  it("allows same-origin JSON, also behind a proxy that sets X-Forwarded-Host", () => {
    const json = { "content-type": "application/json; charset=utf-8" };
    expect(refuseCrossSite(h({ ...json, "sec-fetch-site": "same-origin", origin: "http://ops.example.test:8090" }))).toBeNull();
    expect(refuseCrossSite(h({ ...json, origin: "https://ops.tail.example", "x-forwarded-host": "ops.tail.example" }))).toBeNull();
    expect(refuseCrossSite(h(json))).toBeNull();
  });
});

// agent/tests/test_security.py checks the same names for the agent.
describe("host names", () => {
  it("needs no setting for addresses, short names, tailnet names and private suffixes", () => {
    for (const host of ["127.0.0.1:8090", "localhost:8090", "[::1]:8090", "10.0.0.25:8090", "agent:8080", "ops-host:8080",
      "ops-host.tail1234.ts.net:8080", "ops.example.lan", "ops.local", "OPS.HOME.ARPA."]) expect([host, hostAllowed(host, "")]).toEqual([host, true]);
  });
  it("refuses a public name unless it is listed", () => {
    for (const host of ["rebind.example.com:8090", "ts.net.example.com", "10.0.0.25.example.com", ""]) {
      expect([host, hostAllowed(host, "")]).toEqual([host, false]);
    }
    const listed = "ops.example.com, .corp.example.com";
    expect(["ops.example.com:443", "a.corp.example.com", "corp.example.com", "notops.example.com"].map((h) => hostAllowed(h, listed)))
      .toEqual([true, true, false, false]);
  });
  it("refuses a page whose own domain points at this address, although its Origin matches", () => {
    const headers = { "content-type": "application/json", "sec-fetch-site": "same-origin", origin: "http://rebind.example.com:8090" };
    expect(refuseCrossSite(new Headers({ ...headers, host: "rebind.example.com:8090" }))?.[0]).toBe(403);
    expect(refuseUnknownHost(new Headers({ host: "127.0.0.1:8090", "x-forwarded-host": "rebind.example.com" }))?.[0]).toBe(403);
  });
  it("covers the panel reads too", async () => {
    const upstream = vi.fn();
    vi.stubGlobal("fetch", upstream);
    const req = new NextRequest("http://rebind.example.com:8090/api/agent/panel/audit", { headers: { host: "rebind.example.com:8090" } });
    expect((await GET(req, { params: Promise.resolve({ path: ["panel", "audit"] }) })).status).toBe(403);
    expect(upstream).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
});

describe("POST /api/agent/panel/checks/run", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("never reaches the agent for a cross-site or non-JSON request", async () => {
    const upstream = vi.fn();
    vi.stubGlobal("fetch", upstream);
    expect((await POST(post({ "content-type": "text/plain" }), params)).status).toBe(415);
    expect((await POST(post({ "content-type": "application/json", origin: "https://evil.example" }), params)).status).toBe(403);
    expect((await POST(post({ "content-type": "application/json", "sec-fetch-site": "cross-site" }), params)).status).toBe(403);
    expect(upstream).not.toHaveBeenCalled();
  });

  it("forwards a same-origin JSON request", async () => {
    const upstream = vi.fn(async () => new Response('{"result":"ok"}', { status: 200 }));
    vi.stubGlobal("fetch", upstream);
    const res = await POST(post({ "content-type": "application/json", "sec-fetch-site": "same-origin",
      origin: "http://ops.example.test:8090" }), params);
    expect(res.status).toBe(200);
    expect(upstream).toHaveBeenCalledTimes(1);
  });
});

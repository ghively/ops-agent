import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { chartRows, parseChart } from "@/components/generative-ui/charts/chart-card";
import { sanitizeSvg } from "@/components/visuals/svg-sketch";
import { parseServiceLines } from "@/components/generative-ui/oa-cards/service-status";
import { summarizePage } from "@/components/generative-ui/oa-cards/kb-cards";
import { renderToolCall, resultText, TOOL_CARDS } from "@/components/generative-ui/oa-cards/registry";
import { rehypeOpsVisuals } from "@/components/chat/answer-markdown";
import { ApprovalCard } from "@/components/generative-ui/approval-card";
import { describeAction, exactArgs } from "@/components/generative-ui/approval-text";
import { layout } from "@/components/panels/service-map";

describe("chart card", () => {
  const result = JSON.stringify({ chart: { type: "line", title: "Latency", series: [
    { name: "kiwifs", points: [[1765000000, 12], [1765000060, 15]] },
    { name: "litellm", points: [[1765000000, 30], [1765000060, null]] },
  ] } });

  it("parses a tool result shaped {chart: ...} and merges series by time", () => {
    const spec = parseChart(result)!;
    expect(spec.title).toBe("Latency");
    const { rows, time } = chartRows(spec);
    expect(time).toBe(true);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ x: 1765000000000, kiwifs: 12, litellm: 30 });
  });

  it("ignores results that are not charts", () => {
    expect(parseChart("kiwifs: up (HTTP 200, 9 ms)")).toBeNull();
    expect(parseChart('{"chart": {"series": []}}')).toBeNull();
  });

  it("any tool returning chart JSON gets the chart card", () => {
    render(renderToolCall({ name: "metrics_query", status: "complete", parameters: {}, result }));
    expect(screen.getByTestId("oa-chart")).toBeTruthy();
    expect(screen.getByText("Latency")).toBeTruthy();
  });

  it("unwraps the JSON-encoded result ag-ui-strands sends", () => {
    expect(resultText(JSON.stringify("kiwifs: up\ngitea: up"))).toBe("kiwifs: up\ngitea: up");
    expect(resultText(JSON.stringify([{ text: "a" }, { text: "b" }]))).toBe("ab");
    expect(resultText("plain")).toBe("plain");
    render(renderToolCall({ name: "metrics_query", status: "complete", parameters: {}, result: JSON.stringify(result) }));
    expect(screen.getAllByTestId("oa-chart").length).toBeGreaterThan(0);
  });
});

describe("svg sanitiser", () => {
  it("drops scripts, handlers, foreignObject and external links", () => {
    const dirty = `<svg viewBox="0 0 10 10" onload="alert(1)"><script>alert(2)</script>
      <foreignObject><div>x</div></foreignObject><a href="https://evil.example"><rect width="5" height="5"/></a>
      <image href="https://evil.example/x.png"/><circle cx="5" cy="5" r="3" fill="red"/></svg>`;
    const clean = sanitizeSvg(dirty)!;
    expect(clean).toContain("<circle");
    expect(clean).not.toMatch(/script|onload|foreignObject|evil\.example|<image/i);
  });
  it("refuses text without an svg", () => {
    expect(sanitizeSvg("hello")).toBeNull();
  });
});

describe("svg sizing (no thin-strip sketches)", () => {
  const attrs = (svg: string) => {
    const el = new DOMParser().parseFromString(svg, "image/svg+xml").documentElement;
    expect(el.getElementsByTagName("parsererror")).toHaveLength(0); // valid standalone XML for the <img>
    return { vb: el.getAttribute("viewBox")!.split(" ").map(Number), w: Number(el.getAttribute("width")), h: Number(el.getAttribute("height")), el };
  };

  it("(a) viewBox only: keeps the viewBox and adds a matching intrinsic width/height", () => {
    const { vb, w, h, el } = attrs(sanitizeSvg(`<svg viewBox="0 0 800 400"><rect x="10" y="10" width="100" height="50"/></svg>`)!);
    expect(vb).toEqual([0, 0, 800, 400]);
    expect([w, h]).toEqual([800, 400]);
    expect(el.getAttribute("preserveAspectRatio")).toBe("xMidYMid meet");
    expect(el.namespaceURI).toBe("http://www.w3.org/2000/svg");
  });

  it("(a2) viewBox with percentage width: absolute size from the viewBox ratio", () => {
    const { w, h } = attrs(sanitizeSvg(`<svg viewBox="0 0 600 300" width="100%"><circle cx="5" cy="5" r="3"/></svg>`)!);
    expect([w, h]).toEqual([600, 300]);
  });

  it("(b) width/height only: derives the viewBox from them", () => {
    const { vb, w, h } = attrs(sanitizeSvg(`<svg width="320px" height="160"><circle cx="20" cy="20" r="10"/></svg>`)!);
    expect(vb).toEqual([0, 0, 320, 160]);
    expect([w, h]).toEqual([320, 160]);
  });

  it("(c) neither: derives the viewBox from the drawing's geometry", () => {
    const raw = `<svg><rect x="100" y="50" width="200" height="100" stroke-width="2"/>
      <g transform="translate(400,0)"><circle cx="50" cy="100" r="40"/></g>
      <path d="M 100 300 l 50 20 h 100"/><text x="120" y="40" font-size="12">Gateway</text>&nbsp;</svg>`;
    const { vb, w, h } = attrs(sanitizeSvg(raw)!);
    const [x, y, bw, bh] = vb;
    // covers rect (100..300, 50..150), translated circle (410..490, 60..140), path (100..250, 300..320), text
    expect(x).toBeLessThanOrEqual(99);
    expect(y).toBeLessThanOrEqual(28);
    expect(x + bw).toBeGreaterThanOrEqual(490);
    expect(y + bh).toBeGreaterThanOrEqual(320);
    expect(x + bw).toBeLessThan(520);
    expect([w, h]).toEqual([bw, bh]);
  });

  it("(c2) neither and nothing measurable: falls back to the SVG default 300x150", () => {
    const { vb } = attrs(sanitizeSvg(`<svg><g></g></svg>`)!);
    expect(vb).toEqual([0, 0, 300, 150]);
  });
});

describe("ops cards", () => {
  it("parses service_status lines", () => {
    const rows = parseServiceLines("kiwifs: up (HTTP 200, 12 ms)\ngitea: answering but HTTP 503\nlitellm: DOWN (URLError)");
    expect(rows.map((r) => r.state)).toEqual(["up", "warn", "down"]);
    expect(rows[0].detail).toBe("HTTP 200, 12 ms");
  });
  it("summarises a runbook page with steps", () => {
    const page = summarizePage("03-Operations/Runbook - Restore.md",
      "# Restore the KB\n\nRestores KiwiFS from the Gitea mirror.\n\n## Steps\n1. Stop kiwifs\n2. Run restore --from gitea\n3. Start it again\n");
    expect(page.title).toBe("Restore the KB");
    expect(page.snippet).toBe("Restores KiwiFS from the Gitea mirror.");
    expect(page.steps).toEqual(["Stop kiwifs", "Run restore --from gitea", "Start it again"]);
  });
  it("registers cards by tool name", () => {
    expect(Object.keys(TOOL_CARDS).sort()).toEqual(["kb_read", "kb_search", "service_status"]);
  });
});

describe("visual fences", () => {
  it("turns svg and chart fences into custom elements and leaves other code alone", () => {
    const fence = (lang: string, text: string) => ({ type: "element", tagName: "pre", properties: {}, children: [
      { type: "element", tagName: "code", properties: { className: [`language-${lang}`] }, children: [{ type: "text", value: text }] },
    ] });
    const tree = { type: "root", children: [fence("svg", "<svg></svg>"), fence("chart", "{}"), fence("python", "x=1")] };
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    rehypeOpsVisuals()(tree as any);
    expect(tree.children.map((c) => c.tagName)).toEqual(["oa-svg", "oa-chart", "pre"]);
  });
});

describe("ops additions", () => {
  it("parses prom_query's fenced chart and marks it live", () => {
    const fenced = '```chart\n{"chart":{"type":"line","title":"up","series":[{"name":"a","points":[[1765000000,1]]}]}}\n```\n1 series over 60m.';
    expect(parseChart(fenced)?.title).toBe("up");
    render(renderToolCall({ name: "prom_query", status: "complete", parameters: { query: "up", range_minutes: 60 }, result: JSON.stringify(fenced) }));
    expect(screen.getByText(/Live/)).toBeTruthy();
  });
  it("links knowledge base paths to KiwiFS, not inside code blocks", () => {
    const tree = { type: "root", children: [
      { type: "element", tagName: "p", properties: {}, children: [{ type: "text", value: "See 03-Operations/Runbook - Restore.md for steps." }] },
      { type: "element", tagName: "pre", properties: {}, children: [{ type: "element", tagName: "code", properties: {}, children: [{ type: "text", value: "03-Operations/X.md" }] }] },
    ] };
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    rehypeOpsVisuals()(tree as any);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const p = tree.children[0] as any;
    expect(p.children.map((c: { type: string; tagName?: string }) => c.tagName ?? c.type)).toEqual(["text", "a", "text"]);
    expect(p.children[1].properties.href).toBe("http://kb.example.test:3333/page/03-Operations/Runbook%20-%20Restore.md");
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect((tree.children[1] as any).tagName).toBe("pre");
  });
  it("describes destructive actions in plain English", () => {
    expect(describeAction("obs_config_rollback", { kind: "rules" })).toMatch(/rules config back/);
    expect(describeAction("prom_reload")).toMatch(/Reload Prometheus/);
  });
});

describe("approval card", () => {
  const config = "scrape_configs:\n" + "  # an ordinary comment line\n".repeat(200) + "      __path__: /etc/last-line\n";

  it("shows a 5,000-character config in full, open by default", () => {
    expect(config.length).toBeGreaterThan(5000);
    const { container } = render(
      <ApprovalCard canApprove onAnswer={() => {}} interrupts={[{ id: "1", tool: "obs_config_set",
        args: { kind: "promtail", config_yaml: config, message: "tidy comments" } }]} />);
    expect(container.querySelector("details")!.open).toBe(true);
    expect([...container.querySelectorAll("pre")].map((p) => p.textContent)).toEqual(["promtail", config, "tidy comments"]);
    expect(container.textContent).toContain("202 lines, ");
  });
  it("names the role, the matchers and the length in the one-line summary", () => {
    expect(describeAction("grafana_user_admin", { action: "set_role", login: "bob", role: "Admin" })).toContain("role Admin");
    expect(describeAction("grafana_silence_create", { matchers: "alertname=~.*", minutes: 10080 }))
      .toBe("Silence every grafana alert that matches alertname=~.* for 10080 minutes.");
  });
  it("writes out invisible and text-reordering characters", () => {
    expect(exactArgs({ name: "a\u202Eb\u200Bc\n" })[0].value).toBe("a\\u{202e}b\\u{200b}c\n");
  });
  it("shows arguments that are not text as JSON", () => {
    expect(exactArgs({ minutes: 60, labels: { a: 1 } }).map((a) => a.value)).toEqual(["60", '{\n  "a": 1\n}']);
    expect(exactArgs({})).toEqual([]);
  });
});

describe("service map layout", () => {
  it("uses configured positions, centres the agent and rings the rest", () => {
    const pos = layout([
      { id: "agent", self: true, pos: null },
      { id: "kb", self: false, pos: [10, 20] },
      { id: "a", self: false, pos: null },
      { id: "b", self: false, pos: null },
    ]);
    expect(pos.get("agent")).toEqual([170, 150]);
    expect(pos.get("kb")).toEqual([10, 20]);
    expect(pos.get("a")).toEqual([170, 35]);
    expect(pos.get("b")).toEqual([170, 265]);
  });
});

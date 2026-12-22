# ops-ui

The chat UI for ops-agent: a Next.js + CopilotKit front end pointed at the agent's AG-UI endpoint.

It is derived from CopilotKit's [Open Intelligent UI](https://github.com/CopilotKit/OpenIntelligentUI) (MIT,
see `LICENSE`, which keeps the upstream copyright notice). Upstream provides the Next.js/CopilotKit chat app this
started from. Added for ops-agent: the approval card, the Alerts / Services / Approvals panels, the tool cards, the
Prometheus chart card, the sanitised SVG sketch renderer, the `/api/agent` allow-list proxy and `ops-server.cjs`.

## How it connects
Browser → Next.js (`ops-ui` container) → `/api/copilotkit` (CopilotKit runtime, per request) → AG-UI `HttpAgent` →
`http://agent:8080/agui` inside the compose network.
Panels call `/api/agent/<path>`: an allow-list proxy to the agent's model-free endpoints (`src/app/api/agent/[...path]/route.ts`).
The browser never talks to the agent directly. Both POST routes refuse requests that are not JSON or not from this
same origin (`src/lib/same-origin.ts`), and every API route except `/api/health` refuses a public host name that is not in `ALLOWED_HOSTS`
(`src/lib/allowed-host.ts`), so another web page cannot act with a visitor's network identity.

## Features
- Streaming answers, live tool steps (`components/tool-rendering.tsx`; declined tools show "declined, nothing changed").
- Generative cards: service status tiles, KB page / KB search cards (link to the KiwiFS web UI), Prometheus charts.
- **Approval card** (`hooks/use-oa-tools.tsx` `useApproval` → `generative-ui/approval-card.tsx`): CopilotKit `useInterrupt`
  renders it for the agent's `on_interrupt` event; Approve/Decline resolves the interrupt and the run resumes.
- Visuals: Mermaid (vendored via streamdown, no CDN), sanitised ```svg (DOMPurify SVG profile) with click-to-zoom,
  markdown images with zoom, ```chart JSON → recharts.
- Charts from `prom_query` ranges re-run every 30 s while visible (the Live pill toggles it).
- KB paths in answers link to `NEXT_PUBLIC_KIWI_URL/page/<path>` when that build argument is set.
- Panels beside the chat (a drawer under 1100 px): **Alerts** (Alertmanager, Grafana, webhook, Wazuh level 7+;
  Explain / Silence 1h (asks the assistant for an exact-match silence, which stops at the approval card) / Open in
  Grafana), **Services** (live map from the agent's service map file; click = details +
  "Ask about it"), **Approvals** (audit log; Undo on the newest committed config change → approval-gated
  `obs_config_rollback`).
- Header: the model that served the latest request (LiteLLM response header) and the agent's spend against its
  LiteLLM virtual-key budget (`/key/info`).
- **Save to KB** on every answer (`components/chat/oa-assistant-message.tsx`): asks the agent to save that answer; the
  agent's `kb_save` stops for the approval card and writes a draft page to the KiwiFS `runs` space only.
- Alerts panel **Checks** section: the agent's scheduled read-only checks with state, reason, Explain and a run-now button.
- Identity forwarding: `Tailscale-User-Login` and `X-Forwarded-For`, only for requests whose TCP peer is in
  `TAILSCALE_SERVE_HOSTS` (see `ops-server.cjs` and the agent README). The container is read-only, non-root, with no
  capabilities.
- Slash commands answered without the model: `/status`, `/alerts`, `/logs <svc>`, `/backup`, `/help`.
- Styles: `globals.css` (upstream base), `chat.css`, `theme.css` (the dark theme, its tokens and the shared pieces) and
  `oa.css` (accent and ops cards). The font is the bundled Plus Jakarta Sans in `public/fonts` (SIL OFL); nothing is
  loaded from another site.

## Adding a tool card
Write a component taking `ToolCardProps` (`{name, status, parameters, result}`) in `src/components/generative-ui/oa-cards/`
and register it by tool name in `TOOL_CARDS` in `oa-cards/registry.tsx`. Unregistered tools fall back to a chart (if the
result is chart-shaped) or the plain tool step. Use `resultText(result)` to unwrap ag-ui-strands' JSON-encoded results.
For a new destructive tool, add a plain-English line to `WHAT` in
`approval-text.ts` (`agent/tests/test_approval_list.py` fails without one).

## Develop / build
`pnpm install && pnpm --filter @repo/app dev` (needs `OA_AGENT_URL`). Checks (in `apps/app`): `pnpm exec vitest run`,
`pnpm exec tsc --noEmit`, `pnpm exec eslint .`. Image: `docker build -t ops-agent-ui:local .` (Next standalone,
node:22-alpine, non-root).

Licence: MIT. `LICENSE` in this directory is the upstream notice; the repository root `LICENSE` covers the changes.

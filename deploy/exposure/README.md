# Exposure and identity

There is no login screen. Identity is resolved per request by `user_of()` in `agent/app.py`:

1. `Authorization: Bearer <token>` matching `AGENT_USERS` (`name:token,...`).
2. `Tailscale-User-Login` header (added by `tailscale serve` for tailnet users), honoured **only** when the TCP peer
   is in `TS_HEADER_PEERS` (the serve host's LAN address + the UI container's fixed IP); from anyone else it is
   ignored, so a LAN client cannot forge it. The full login is mapped through `TAILSCALE_USER_MAP`
   (`login=user,...`, e.g. `alice@example.com=alice,bob@example.org=bob`, case-insensitive); an unmapped login is
   `guest`, and logins that differ only in the domain are different people.
3. Real client address inside `LAN_AUTO_NETS` -> `LAN_AUTO_USER`. The real address is the TCP peer, or the next
   `X-Forwarded-For` hop while the peer is in `TRUSTED_PROXIES` (the UI container's fixed IP and the host running
   `tailscale serve` / Caddy). Tailnet addresses (the RFC 6598 range 100.64/10 and fd7a:115c:a1e0::/48) never get LAN auto sign-in.
4. Otherwise `guest`: can chat with the knowledge-base tools and `service_status` only (no logs, metrics, alerts,
   configs or user lists), sees no panels, cannot approve destructive tools, run checks or create silences.

The UI server forwards `Tailscale-User-Login` and the incoming `X-Forwarded-For` to the agent only when its own TCP
peer is in `TAILSCALE_SERVE_HOSTS` (UI container env, compose `.env`), always appends that peer to
`X-Forwarded-For` (`identityHeaders()` in `ui/apps/app/src/lib/copilotkit-runtime-options.ts`), and refuses
redirects so identity never follows one.

| Setting | Where | Example (placeholders) |
|---|---|---|
| `TAILSCALE_SERVE_HOSTS` | compose `.env` (UI) | `10.0.0.2` (the host running `tailscale serve`) |
| `TS_HEADER_PEERS` | agent.env | `10.0.0.2,172.31.0.20` |
| `TRUSTED_PROXIES` | agent.env | `172.31.0.20,10.0.0.2` |
| `TAILSCALE_USER_MAP` | agent.env | `alice@example.com=alice,bob@example.org=bob` |
| `ALLOWED_HOSTS` | compose `.env` (UI and agent) | empty; `ops.example.com` when a public name is used |
| `LAN_AUTO_NETS` / `LAN_AUTO_USER` | agent.env | empty (off); see the warning below |

LAN auto sign-in makes everyone on `LAN_AUTO_NETS` a full user who can approve changes. Leave it off unless every
device on that network is trusted.

The compose files publish every port on `127.0.0.1` by default (`AGENT_BIND`, `UI_BIND`, ... in the compose `.env`).
If `tailscale serve` or the proxy runs on the same host, point it at `127.0.0.1`; the UI container then sees it as the
compose network's gateway (e.g. `172.31.0.1`), which is the address for `TAILSCALE_SERVE_HOSTS`, `TS_HEADER_PEERS`
and `TRUSTED_PROXIES`. If it runs on another host, set `UI_BIND` / `AGENT_BIND` to this host's private address.

The UI refuses state-changing requests (`POST /api/agent/...`, `POST /api/copilotkit`) that are not JSON or come from
another origin (`ui/apps/app/src/lib/same-origin.ts`), so a web page cannot act with a visitor's network identity.

Both services also check the host name in the request, so a page whose own domain is pointed at your address is refused
(403). These always work: IP addresses, names without a dot (`localhost`, MagicDNS short names), `*.ts.net`, and private
suffixes (`.lan`, `.local`, `.localdomain`, `.home`, `.home.arpa`, `.internal`, `.localhost`). If browsers reach the UI or
the agent's port by a public DNS name, list it in `ALLOWED_HOSTS` in the compose `.env` (`ops.example.com,agent.example.com`;
`.example.com` means every name below it). `POST /alerts/webhook` is not checked; it needs its own token.

Options:

- `tailscale-serve.sh`: tailnet-only (8080 UI, 8081 classic page, 3001 Grafana).
- `Caddyfile`: LAN/public reverse proxy with TLS; strips any client-supplied `Tailscale-User-Login`. It carries no
  identity, so its visitors are guests (bearer tokens still work on the classic page). Single sign-on is not
  supported by this example.

Check identity end to end: `curl -s http://<ui-or-agent>/whoami` (agent) or open the UI and look at the header
badge; from a tailnet device it must show your mapped name, from the LAN `LAN_AUTO_USER`, elsewhere `guest`.

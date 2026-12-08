# Exposure and identity

There is no login screen. Identity is resolved per request by `user_of()` in `agent/app.py`:

1. `Authorization: Bearer <token>` matching `AGENT_USERS` (`name:token,...`).
2. `Tailscale-User-Login` header (added by `tailscale serve` for tailnet users), honoured **only** when the TCP peer
   is in `TS_HEADER_PEERS` (the serve host's LAN address + the UI container's fixed IP); from anyone else it is
   ignored, so a LAN client cannot forge it. The local part before `@` is mapped through `TAILSCALE_USER_MAP`
   (`login=user,...`, e.g. `alice-gh=alice,bob=bob`); unmapped logins are used as-is (sanitised).
3. Real client address inside `LAN_AUTO_NETS` -> `LAN_AUTO_USER`. The real address is the TCP peer, or the next
   `X-Forwarded-For` hop while the peer is in `TRUSTED_PROXIES` (the UI container's fixed IP and the host running
   `tailscale serve` / Caddy). Tailnet addresses (the RFC 6598 range 100.64/10 and fd7a:115c:a1e0::/48) never get LAN auto sign-in.
4. Otherwise `guest`: can chat and read, cannot approve destructive tools, run checks or create silences.

The UI server forwards `Tailscale-User-Login` and the incoming `X-Forwarded-For` to the agent only when its own TCP
peer is in `TAILSCALE_SERVE_HOSTS` (UI container env, compose `.env`), always appends that peer to
`X-Forwarded-For` (`identityHeaders()` in `ui/apps/app/src/lib/copilotkit-runtime-options.ts`), and refuses
redirects so identity never follows one.

| Setting | Where | Example (placeholders) |
|---|---|---|
| `TAILSCALE_SERVE_HOSTS` | compose `.env` (UI) | `10.0.0.2` (the host running `tailscale serve`) |
| `TS_HEADER_PEERS` | agent.env | `10.0.0.2,172.31.0.20` |
| `TRUSTED_PROXIES` | agent.env | `172.31.0.20,10.0.0.2` |
| `TAILSCALE_USER_MAP` | agent.env | `alice-gh=alice,bob=bob` |
| `LAN_AUTO_NETS` / `LAN_AUTO_USER` | agent.env | empty (off); see the warning below |

LAN auto sign-in makes everyone on `LAN_AUTO_NETS` a full user who can approve changes. Leave it off unless every
device on that network is trusted.

Options:

- `tailscale-serve.sh`: tailnet-only (8080 UI, 8081 classic page, 3001 Grafana).
- `Caddyfile`: LAN/public reverse proxy; strip any client-supplied `Tailscale-User-Login`, optionally map an SSO
  header into it.

Check identity end to end: `curl -s http://<ui-or-agent>/whoami` (agent) or open the UI and look at the header
badge; from a tailnet device it must show your mapped name, from the LAN `LAN_AUTO_USER`, elsewhere `guest`.

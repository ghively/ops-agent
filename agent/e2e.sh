#!/bin/sh
# End-to-end test of the deployed agent through its /chat API (same questions as the knowledge test).
# Fresh identity per run (Tailscale-User-Login e2e-<epoch>) so answers come from tools, not an old session.
# Run it on a TS_HEADER_PEERS host (the `tailscale serve` host): the agent honours Tailscale-User-Login only from
# there or from the UI container. From any other peer the header is ignored and every run would share the LAN
# user's session. OA_E2E_URL = the agent's URL as seen from that host (required). E.g.:
#   cat agent/e2e.sh | ssh root@<serve-host> 'cat > /root/e2e.sh && OA_E2E_URL=http://<agent-lan-ip>:8080 sh /root/e2e.sh'
# The questions below are examples: edit them (and the expected words) to match your own knowledge base.
: "${OA_E2E_URL:?set OA_E2E_URL to the agent URL, e.g. http://10.0.0.25:8080}"
export OA_E2E_URL
python3 - <<'EOF'
import json, os, sys, time, urllib.request
URL = os.environ["OA_E2E_URL"].rstrip("/")
who = f"e2e-{int(time.time())}@test"
# (id, question, any of these words must appear, and (optional) any of these too)
T = [("restore", "How do I restore the knowledge base from its backup?", ["restore"], None),
     ("status", "Is everything up right now?", ["up", "down"], None),
     ("direct", "Thanks! What does the acronym NFS stand for?", ["network file system"], None)]
ok = 0
for tid, q, g1, g2 in T:
    r = json.load(urllib.request.urlopen(urllib.request.Request(f"{URL}/chat", json.dumps({"message": q}).encode(),
        {"Content-Type": "application/json", "Tailscale-User-Login": who}), timeout=300))
    a = r["answer"].lower()
    p = any(k in a for k in g1) and (g2 is None or any(k in a for k in g2))
    if tid == "direct": p = p and not r["tools"] and "kiwifs" not in a
    ok += p
    print(f"[{'PASS' if p else 'FAIL'}] {tid} {r['seconds']}s tools={r['tools']}\n    {r['answer'][:260]!r}")
print(f"SCORE {ok}/{len(T)} (session {who.split('@')[0]}; delete /data/sessions/session_{who.split('@')[0]} to clean up)")
EOF

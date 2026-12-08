// ops-ui entry point: wraps Next.js's standalone server.js so route handlers can see the real TCP peer.
// Next.js (App Router) exposes no socket address and only fills X-Forwarded-For when the client sent none, so a LAN
// client could pass anything. Every incoming request gets X-Oa-Peer = req.socket.remoteAddress (any client-sent copy
// is overwritten); identityHeaders() forwards Tailscale-User-Login only when that peer is the `tailscale serve` host.
const http = require("node:http");

const emit = http.Server.prototype.emit;
http.Server.prototype.emit = function (event, req, ...rest) {
  if (event === "request" && req && req.headers) {
    req.headers["x-oa-peer"] = (req.socket && req.socket.remoteAddress) || "";
  }
  return emit.call(this, event, req, ...rest);
};

require("./server.js");

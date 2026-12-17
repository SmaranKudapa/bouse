/*
 * bouse relay — a Cloudflare Worker with one Durable Object per pairing.
 *
 * The phone and the laptop each open a WebSocket to /r/<topic>, where
 * <topic> is the same hash of the QR key that bouse already used with
 * ntfy.sh. The relay never sees the key: everything the two send is
 * encrypted end to end (AES-256-GCM), and the relay only passes it across:
 * phone -> laptop(s), laptop -> phone(s).
 *
 * It also says who is there ({"relay":"peers",...}), so the phone knows at
 * once whether the laptop is online.
 *
 * Sockets use the hibernation API: an idle laptop costs nothing, and
 * "ping" is answered by Cloudflare without waking the object.
 */

const TOPIC = /^\/r\/(bouse-[0-9a-f]{32})$/;
const MAX_MESSAGE = 64 * 1024;
const MAX_SOCKETS = { laptop: 4, phone: 8 };

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/" || url.pathname === "/health") {
      return new Response("bouse relay: ok\n", { headers: { "content-type": "text/plain" } });
    }
    const m = url.pathname.match(TOPIC);
    if (!m) return new Response("not found\n", { status: 404 });
    if (request.headers.get("Upgrade") !== "websocket") {
      return new Response("expected a WebSocket\n", { status: 426 });
    }
    return env.ROOMS.get(env.ROOMS.idFromName(m[1])).fetch(request);
  },
};

export class Room {
  constructor(state) {
    this.state = state;
    this.state.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  async fetch(request) {
    const role = new URL(request.url).searchParams.get("role");
    if (role !== "phone" && role !== "laptop") return new Response("bad role\n", { status: 400 });

    // A laptop that restarted may leave an old socket behind: keep the newest few.
    const same = this.live(role);
    while (same.length >= MAX_SOCKETS[role]) {
      try { same.shift().close(1000, "replaced"); } catch {}
    }

    const [client, server] = Object.values(new WebSocketPair());
    this.state.acceptWebSocket(server, [role]);
    this.announce();
    return new Response(null, { status: 101, webSocket: client });
  }

  live(role, except) {
    return this.state.getWebSockets(role).filter((ws) => ws !== except && ws.readyState === WebSocket.OPEN);
  }

  announce(except) {
    const laptops = this.live("laptop", except).length;
    const phones = this.live("phone", except).length;
    for (const ws of this.live("phone", except)) this.send(ws, JSON.stringify({ relay: "peers", laptop: laptops > 0 }));
    for (const ws of this.live("laptop", except)) this.send(ws, JSON.stringify({ relay: "peers", phones }));
  }

  send(ws, text) {
    try { ws.send(text); } catch {}
  }

  async webSocketMessage(ws, message) {
    if (typeof message !== "string" || message.length > MAX_MESSAGE) return;
    const [role] = this.state.getTags(ws);
    const to = role === "phone" ? "laptop" : "phone";
    for (const peer of this.live(to)) this.send(peer, message);
  }

  async webSocketClose(ws, code) {
    try { ws.close(code === 1005 || code === 1006 ? 1000 : code, "bye"); } catch {}
    this.announce(ws);
  }

  async webSocketError(ws) {
    this.announce(ws);
  }
}

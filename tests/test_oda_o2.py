"""Kami Oda O2 (Anlik sinyal + coklu adres) testleri, 14.12.2026.

Kapsam: Durable Object sinyal odasi (bilet, here, sig, nack, sinirlar), Worker /ws yonlendirmesi ve /ice CORS (U8),
Kami'nin imzali bileti + X-Kami-Peer basligi (U10), tunel tekil acilis / kapali odayi yayinlamama / yeniden deneme (O8),
istemci WebSocket yolu + yoklamaya dusme, coklu adres (status.alt, /info addrs, davet metni).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.core import room

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
WORKER = (ROOT / "cloud" / "kami-oda-worker.js").as_uri()
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node yok")


def _node(tmp_path: Path, js: str) -> dict:
    f = tmp_path / "t.mjs"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run([NODE, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr[-1200:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def _srv_with_stable(key: str = "gizli-set") -> room.RoomServer:
    srv = room.RoomServer()
    srv.stable = lambda: ("https://kami-oda.x.workers.dev", key)
    return srv


# ---------------------------------------------------------------- bilet (Python uretir, Worker dogrular)
@needs_node
def test_ticket_python_signs_worker_verifies(tmp_path):
    srv = _srv_with_stable()
    t = srv.ws_ticket("roomabc123", "kisi0001")
    assert t["wsu"] == "wss://kami-oda.x.workers.dev/roomabc123/ws" and "." in t["wst"]
    exp, sig = t["wst"].split(".")
    old = f"{int(time.time()) - 10}.{sig}"
    res = _node(tmp_path, f"""
const m = await import({json.dumps(WORKER)});
const k = "gizli-set", w = {json.dumps(t["wst"])};
console.log(JSON.stringify({{
  ok: await m.wsTicketOk(k, "roomabc123", "kisi0001", w),
  otherPid: await m.wsTicketOk(k, "roomabc123", "kisi0002", w),
  otherRoom: await m.wsTicketOk(k, "roomzzz999", "kisi0001", w),
  wrongKey: await m.wsTicketOk("baska", "roomabc123", "kisi0001", w),
  expired: await m.wsTicketOk(k, "roomabc123", "kisi0001", {json.dumps(old)}),
  junk: await m.wsTicketOk(k, "roomabc123", "kisi0001", "x.y"),
}}));""")
    assert res == {"ok": True, "otherPid": False, "otherRoom": False, "wrongKey": False, "expired": False, "junk": False}


def test_no_ticket_without_stable_address():
    srv = room.RoomServer()
    srv.stable = lambda: ("", "")
    assert srv.ws_ticket("roomabc123", "kisi0001") == {}


# ---------------------------------------------------------------- Durable Object (sahte baglantilarla)
@needs_node
def test_durable_object_relay_here_nack_and_auth(tmp_path):
    srv = _srv_with_stable()
    ta = srv.ws_ticket("roomabc123", "kisiaaaa")["wst"]
    tb = srv.ws_ticket("roomabc123", "kisibbbb")["wst"]
    res = _node(tmp_path, f"""
const m = await import({json.dumps(WORKER)});
class W {{ constructor() {{ this.readyState = 1; this.out = []; this.closed = null; this.att = null; }}
  send(s) {{ this.out.push(s); }} close(c) {{ this.closed = c; this.readyState = 3; }}
  serializeAttachment(v) {{ this.att = v; }} deserializeAttachment() {{ return this.att; }} }}
const socks = [];
const state = {{ getWebSockets: () => socks.filter((w) => w.readyState !== 3) }};
const d = new m.KamiSignal(state, {{ SET_KEY: "gizli-set" }});
const mk = () => {{ const w = new W(); w.serializeAttachment({{ room: "roomabc123", pid: "", at: Date.now() }}); socks.push(w); return w; }};
const a = mk(), b = mk(), bad = mk(), big = mk();
await d.webSocketMessage(a, JSON.stringify({{ t: "auth", pid: "kisiaaaa", wst: {json.dumps(ta)} }}));
await d.webSocketMessage(bad, JSON.stringify({{ t: "auth", pid: "kisiaaaa", wst: {json.dumps(tb)} }}));   // baskasinin bileti
await d.webSocketMessage(a, JSON.stringify({{ t: "sig", to: "kisibbbb", data: {{ t: "ice" }}, mid: 7 }}));     // b henuz yok
await d.webSocketMessage(b, JSON.stringify({{ t: "auth", pid: "kisibbbb", wst: {json.dumps(tb)} }}));
await d.webSocketMessage(a, JSON.stringify({{ t: "sig", to: "kisibbbb", data: {{ t: "sdp", d: 1 }}, mid: 8 }}));
await d.webSocketMessage(big, "x".repeat(80000));
const noauth = mk(); await d.webSocketMessage(noauth, JSON.stringify({{ t: "sig", to: "kisiaaaa", data: {{}} }}));
const parse = (w) => w.out.map((s) => JSON.parse(s));
console.log(JSON.stringify({{
  aNack: parse(a).some((x) => x.t === "nack" && x.mid === 7),
  bGot: parse(b).find((x) => x.t === "sig"),
  here: parse(b).filter((x) => x.t === "here").pop(),
  bad: bad.closed, big: big.closed, noauth: noauth.closed,
}}));""")
    assert res["aNack"] is True
    assert res["bGot"] == {"t": "sig", "from": "kisiaaaa", "data": {"t": "sdp", "d": 1}}
    assert sorted(res["here"]["ids"]) == ["kisiaaaa", "kisibbbb"]
    assert res["bad"] == 4003 and res["big"] == 1009 and res["noauth"] == 4003


@needs_node
def test_worker_ws_route_and_ice_cors(tmp_path):
    res = _node(tmp_path, f"""
globalThis.caches = {{ default: {{ match: async () => undefined, put: async () => {{}} }} }};
globalThis.fetch = async (u) => new Response(JSON.stringify({{ iceServers: [{{ urls: "turn:t:3478" }}] }}),
  {{ headers: {{ "content-type": "application/json", "access-control-allow-origin": "https://kami-oda.x.workers.dev", vary: "Origin" }} }});
const kv = {{ target: "https://a-b.trycloudflare.com", room: "roomabc123" }};
const env = {{ ROOM: {{ get: async (k) => kv[k] ?? null, put: async () => {{}} }}, SET_KEY: "s" }};
const m = await import({json.dumps(WORKER)});
const noBind = await m.default.fetch(new Request("https://w.workers.dev/roomabc123/ws", {{ headers: {{ upgrade: "websocket" }} }}), env);
let routed = null;
const env2 = {{ ...env, SIG: {{ idFromName: (n) => "id:" + n, get: (id) => ({{ fetch: async () => {{ routed = id; return new Response("ok"); }} }}) }} }};
await m.default.fetch(new Request("https://w.workers.dev/roomabc123/ws", {{ headers: {{ upgrade: "websocket" }} }}), env2);
const noUp = await m.default.fetch(new Request("https://w.workers.dev/roomabc123/ws"), env2);
const ice = await m.default.fetch(new Request("https://w.workers.dev/roomabc123/ice"), env);
console.log(JSON.stringify({{ noBind: noBind.status, routed, noUp: noUp.status, acao: ice.headers.get("access-control-allow-origin") }}));""")
    assert res == {"noBind": 426, "routed": "id:roomabc123", "noUp": 426, "acao": "https://kami-oda.x.workers.dev"}


# ---------------------------------------------------------------- Kami sunucusu: bilet + X-Kami-Peer + adresler
def _get(url: str, headers: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_poll_gives_ticket_and_accepts_peer_header(monkeypatch):
    srv = room.SERVER
    monkeypatch.setattr(srv, "stable", lambda: ("https://kami-oda.x.workers.dev", "gizli-set"))
    monkeypatch.setattr(srv, "_publish", lambda *a, **k: None)
    info = srv.start("test", tunnel=False)
    try:
        base = info["local"].rstrip("/")
        code, body = _get(f"{base}/poll?id=kisi0001&name=A&kind=user&n=0&rv=zz&a=-1")
        assert code == 200 and body["wsu"].endswith(f"/{srv.room.id}/ws") and body["wst"]
        ps = body["ps"]
        code, _ = _get(f"{base}/poll?id=kisi0001&name=A&kind=user&n=0&rv=zz&a=-1", {"X-Kami-Peer": ps})
        assert code == 200                                              # anahtar baslikta
        code, body = _get(f"{base}/poll?id=kisi0001&name=A&kind=user&n=0&rv=zz&a=-1", {"X-Kami-Peer": "yanlis"})
        assert code == 403 and body["error"] == "peer_key"
        srv.public, srv.published = "https://a-b.trycloudflare.com", True
        st = srv.status()
        assert st["url"].startswith("https://kami-oda.x.workers.dev/") and st["alt"].startswith("https://a-b.trycloudflare.com/")
        code, body = _get(f"{base}/info")
        assert len(body["addrs"]) == 2
    finally:
        srv.stop()


# ---------------------------------------------------------------- O8 tunel
def test_open_tunnel_single_flight(monkeypatch):
    srv = room.RoomServer()
    srv.room = room.Room("M", "r-o8a")
    calls = []

    def slow():
        calls.append(1)
        time.sleep(0.4)
        srv.tunnel_state = "on"
    monkeypatch.setattr(srv, "_open_tunnel_once", slow)
    ths = [threading.Thread(target=srv._open_tunnel) for _ in range(3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert len(calls) == 1                                              # eskiden iki cloudflared acilabiliyordu


def test_open_tunnel_retries_with_backoff(monkeypatch):
    srv = room.RoomServer()
    srv.room = room.Room("M", "r-o8b")
    started = []

    def fail():
        srv.tunnel_state = "error"
    monkeypatch.setattr(srv, "_open_tunnel_once", fail)
    monkeypatch.setattr(room.threading, "Thread", lambda target=None, **k: type("T", (), {"start": lambda self: started.append(k.get("name"))})())
    srv._open_tunnel()
    assert srv._tun_fails == 1 and started == ["kami-tunnel-retry"]   # oda acikken tek denemede vazgecmez
    srv.room = None
    srv._open_tunnel()
    assert started == ["kami-tunnel-retry"]                             # oda kapaliysa tekrar yok


def test_publish_skips_when_room_closed_meanwhile(monkeypatch):
    srv = _srv_with_stable()
    srv.room = room.Room("M", "roomabc123")
    sent = []

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake(req, timeout=0):
        sent.append(json.loads(req.data))
        return R()
    monkeypatch.setattr(room.urllib.request, "urlopen", fake)
    srv.room = None                                                      # yayin oncesi oda kapandi
    r0 = room.Room("M", "roomabc123")
    srv.room = r0
    srv._publish("https://a-b.trycloudflare.com")
    assert sent and sent[-1]["room"] == "roomabc123"
    sent.clear()
    srv.room = None
    srv._publish("")                                                     # kapanis: hedef ve oda bos
    assert sent[-1] == {"target": "", "host": "", "room": ""}


def test_open_tunnel_once_kills_process_if_room_closed(monkeypatch):
    srv = room.RoomServer()
    srv.room = room.Room("M", "r-o8c")
    killed = []

    class P:
        stdout = iter(["INF |  https://abc-def.trycloudflare.com  |\n"])
        def poll(self): return None
        def kill(self): killed.append(1)
    monkeypatch.setattr(srv, "_ensure_cf", lambda: "cloudflared")
    def fake_popen(*a, **k):
        srv.room = None                                                  # surec acilirken oda kapandi
        return P()
    monkeypatch.setattr(room.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(room, "attach", lambda p: p)
    monkeypatch.setattr(srv, "_publish", lambda *a: pytest.fail("kapali oda yayinlanmamali"))
    srv._open_tunnel_once()
    assert killed and not srv.public


# ---------------------------------------------------------------- istemci
@needs_node
def test_client_uses_ws_then_falls_back_on_nack(tmp_path):
    core = (WEB / "room-core.js").as_uri()
    res = _node(tmp_path, f"""
globalThis.window = globalThis; globalThis.addEventListener = () => {{}};
globalThis.RTCPeerConnection = class {{}};
const sockets = [];
globalThis.WebSocket = class {{ constructor(u) {{ this.u = u; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen?.(), 0); }}
  send(s) {{ this.sent.push(s); }} close() {{ this.readyState = 3; this.onclose?.({{ code: 1000 }}); }} }};
const posts = []; let polls = 0; const pollHdrs = [];
globalThis.fetch = async (u, init = {{}}) => {{
  u = String(u);
  if (u.includes("/poll")) {{ polls++; pollHdrs.push(init.headers || {{}}); await new Promise((ok) => setTimeout(ok, 20));
    return new Response(JSON.stringify({{ roster: [], rv: "1", ps: "PS1", wsu: "wss://w/roomabc123/ws", wst: "123.abc" }})); }}
  if (u.endsWith("/sig")) {{ posts.push(JSON.parse(init.body)); return new Response(JSON.stringify({{ ok: true }})); }}
  return new Response("{{}}");
}};
await import({json.dumps(core)});
const c = new window.KamiRoom({{ base: "http://x/roomabc123/", id: "kisiaaaa", name: "T" }});
c.alive = true; c._loop();
for (let i = 0; i < 200 && !(sockets[0] && sockets[0].sent.length); i++) await new Promise((ok) => setTimeout(ok, 25));   // yavas makinede de
const ws = sockets[0];
const auth = JSON.parse(ws.sent[0]);
ws.onmessage({{ data: JSON.stringify({{ t: "here", ids: ["kisiaaaa", "kisibbbb"] }}) }});
await c.post("sig", {{ to: "kisibbbb", data: {{ t: "ice" }} }});
await c.post("sig", {{ to: "kisicccc", data: {{ t: "ice" }} }});       // kanalda degil -> HTTP
const viaWs = JSON.parse(ws.sent[1]);
ws.onmessage({{ data: JSON.stringify({{ t: "nack", mid: viaWs.mid }}) }});   // b dustu -> ayni mesaj HTTP'den
await new Promise((ok) => setTimeout(ok, 30));
c.alive = false;
console.log(JSON.stringify({{ url: ws.u, auth, viaWs, posts: posts.map((p) => p.to), path: c.sigPath(),
  hdr: pollHdrs.some((h) => h["X-Kami-Peer"] === "PS1"), q: false }}));
process.exit(0);""")
    assert res["url"] == "wss://w/roomabc123/ws"
    assert res["auth"] == {"t": "auth", "pid": "kisiaaaa", "wst": "123.abc"}
    assert res["viaWs"]["to"] == "kisibbbb" and res["viaWs"]["t"] == "sig"
    assert res["posts"] == ["kisicccc", "kisibbbb"]
    assert res["hdr"] is True                                             # U10: anahtar baslikta


def test_client_static_bits():
    core = (WEB / "room-core.js").read_text(encoding="utf-8")
    js = (WEB / "room.js").read_text(encoding="utf-8")
    rs = (WEB / "room-settings.js").read_text(encoding="utf-8")
    assert "&ps=" not in core                                             # U10: anahtar artik sorguda yok
    assert "Sinyal: anlık kanal" in js and "function offerAlt" in js and "Yedek adrese geç" in js
    assert "yedek link" in rs and "dataset.alt" in rs

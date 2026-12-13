"""Kami Oda O1b (Saglamlastirma) regresyon testleri, 14.12.2026.

Antigravity salt-okuma incelemesindeki (kami_tmp/antigravity_inceleme.md) dogrulanan bulgular:
K1 yoklama dongusu + 7. kisi kilidi, K2 ortak anahtar kilidi, O1 Worker TURN yedegi, O2 peer_ok, O3 TURN onbellegi,
O4 yalniz-role, O5 // adresi, O6 replaceTrack, O7 sifreli oda istekleri, O9 null koken + kapak, U1-U5, U9, S1-S3.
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
from unittest.mock import MagicMock

import pytest

from app.core import net, room

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"


# ---------------------------------------------------------------- O2 / K1 (sunucu)
def test_o2_unknown_peer_cannot_post():
    rm = room.Room("Metehan", "r-o1b")
    assert not rm.peer_ok("yabanci01", "")            # eskiden anahtari olmayan her kimlik gecerdi
    ok, key = rm.bind_peer("kisi0001", "")
    assert ok and rm.peer_ok("kisi0001", key) and not rm.peer_ok("kisi0001", "yanlis")


def _get(url: str, headers: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_k1_seventh_user_not_stuck_and_gets_in_when_room_frees():
    srv = room.SERVER
    info = srv.start("test", tunnel=False)
    try:
        base = info["local"].rstrip("/")
        rm = srv.room
        for i in range(room.MAX_USERS):
            rm.touch(f"dolu{i}aa", f"K{i}")
        url = f"{base}/poll?id=yedinci1&name=Y&kind=user&n=0&rv=&a=-1&ps="
        code, body = _get(url.replace("n=0", "n=0&cid=c7"))
        assert code == 429 and body.get("error") == "full"
        assert "yedinci1" not in rm.peer_keys                           # anahtar tutulmadi
        code, body = _get(url)                                         # ayni sekme tekrar: 403 peer_key DEGIL
        assert code == 429 and body.get("error") == "full"
        with rm.cv:
            rm.peers.pop("dolu0aa", None)
        rm.rv = "x"   # roster degisti
        code, body = _get(url.replace("rv=", "rv=zz"))
        assert code == 200 and body.get("ps")                          # yer acilinca girdi
    finally:
        srv.stop()


# ---------------------------------------------------------------- O3 TURN onbellegi
def test_o3_ice_cache_does_not_extend_expired_credential(monkeypatch):
    srv = room.RoomServer()
    srv.turn_key = lambda: ("kid", "tok")
    good = [{"urls": ["turn:t:3478?transport=udp"], "username": "u", "credential": "c"}]

    def boom(*a, **k):
        raise OSError("ag yok")
    monkeypatch.setattr(room.urllib.request, "urlopen", boom)
    srv._ice = (time.time() - 22 * 3600, 0.0, good)
    assert srv.ice() == good                                           # 22 sa: hala gecerli
    created = srv._ice[0]
    assert created < time.time() - 21 * 3600                           # uretim zamani KAYMADI (eski hata)
    assert srv._ice[1] > time.time()                                   # sonraki deneme ileride
    srv._ice = (time.time() - 23.5 * 3600, 0.0, good)
    assert srv.ice() == room.STUN                                      # suresi dolmak uzere: verilmez


def test_o3_stun_only_answer_retried_soon(monkeypatch):
    srv = room.RoomServer()
    srv.turn_key = lambda: ("kid", "tok")

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"iceServers": [{"urls": ["stun:x:3478"]}]}).encode()
    monkeypatch.setattr(room.urllib.request, "urlopen", lambda *a, **k: R())
    srv.ice()
    assert srv._ice[1] - time.time() < 300                             # eskiden 12 sa STUN'a kilitleniyordu


# ---------------------------------------------------------------- K2 ortak anahtar kilidi
def test_k2_check_key_locks_every_endpoint():
    from app.core.phone import PhoneServer
    ps = PhoneServer.__new__(PhoneServer)
    ps._lock = threading.Lock()
    ps.key = lambda: "dogru-anahtar"
    assert ps.check_key("dogru-anahtar", "1.2.3.4") == 0
    for _ in range(10):
        assert ps.check_key("yanlis", "1.2.3.4") == 401
    assert ps.check_key("dogru-anahtar", "1.2.3.4") == 429             # kilitli adres dogru anahtarla da 5 dk bekler
    assert ps.check_key("dogru-anahtar", "5.6.7.8") == 0
    src = (ROOT / "app" / "core" / "room.py").read_text(encoding="utf-8")
    assert src.count("_phone_key(ph, ") == 5 and "exp = ph.key()\n                        got" not in src


# ---------------------------------------------------------------- O9 / U2 koken ve cerez
def test_o9_null_origin_only_local():
    srv = room.RoomServer()
    srv.stable = lambda: ("", "")
    assert srv.origin_ok("null") and srv.origin_ok("null", remote=False)
    assert not srv.origin_ok("null", remote=True)
    src = (ROOT / "app" / "core" / "room.py").read_text(encoding="utf-8")
    assert "srv.origin_ok(origin, self._via_https())" in src
    assert 'HttpOnly; SameSite=Lax" + ("; Secure" if self._via_https() else "")}' in src   # U2 kami_portal


# ---------------------------------------------------------------- U3 / S2 yardimcilar
def test_u3_content_length_parsing():
    assert net.content_length({"Content-Length": "12"}) == 12
    assert net.content_length({}) == 0
    assert net.content_length({"Content-Length": "abc"}) == -1
    assert net.content_length({"Content-Length": "-1"}) == -1


@pytest.mark.parametrize("given,want", [
    ("../../x.exe", "x.exe"), ("CON.txt", "_CON.txt"), ("a:b*c?.png", "a_b_c_.png"), ("", "snap.bin"),
    ("fotoğraf ş.jpg", "fotoğraf_ş.jpg"), ("C:\\Windows\\evil.bat", "evil.bat"), ("x" * 200 + ".jpg", "x" * 80),
])
def test_s2_safe_upload_name(given, want):
    assert net.safe_upload_name(given) == want


# ---------------------------------------------------------------- S1 onay kilidi
def test_s1_deck_gate_one_dialog_at_a_time():
    from app.ui.api import Api
    api = Api.__new__(Api)
    store: dict = {}
    api._manager = MagicMock()
    api._manager.settings.get = lambda k, d=None: store.get(k, d)
    api._manager.settings.set = lambda k, v: store.__setitem__(k, v)
    gate = threading.Event()
    win = MagicMock()
    win.create_confirmation_dialog = lambda *a: gate.wait(3) or True
    api._window = win
    out: list = []
    t = threading.Thread(target=lambda: out.append(api._deck_danger_gate("sys:open", "a.exe")))
    t.start()
    time.sleep(0.2)
    second = api._deck_danger_gate("sys:open", "b.exe")                 # ilk pencere acikken
    assert second and "bekleyen" in second["error"]
    gate.set()
    t.join(5)
    assert out == [None] and len(store["deck_danger_ok"]) == 1


# ---------------------------------------------------------------- U9 gecmis yazimi
def test_u9_persist_concurrent(tmp_path):
    rm = room.Room("Metehan", "r-u9")
    rm.history_path = tmp_path / "h.json"
    ths = [threading.Thread(target=rm.say, args=("A", f"m{i}")) for i in range(20)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    data = json.loads(rm.history_path.read_text("utf-8"))
    assert len(data["events"]) == 20


# ---------------------------------------------------------------- istemci (statik + node)
def test_client_fixes_present():
    core = (WEB / "room-core.js").read_text(encoding="utf-8")
    js = (WEB / "room.js").read_text(encoding="utf-8")
    assert "!res.ok || r.ok === false || !Array.isArray(r.roster)" in core            # K1
    assert 'err === "password" || err === "peer_key"' in core and 'err === "full"' in core
    assert '!this.hasTurn() && age > 30_000' in core and "_policy()" in core           # O4
    assert 'this.relayOnly ? "relay" : "all"' in core and "relay_noturn" in core
    assert "L.stream.removeTrack(oldT)" in core and "L.stream.addTrack(newT)" in core    # O6
    assert '.replace(/\\/+$/, "") + "/" + ep' in js                                    # O5
    assert js.count("headers: S.core._headers()") >= 3                                  # O7 ses panosu
    assert "Oda şifreli: TURN testi" in js                                              # O7 giris testi
    assert "coverOk" in js and "scdn" in js                                             # O9
    assert "v.dataset.uv" in js and "base * target" in js                               # U5
    assert "x.id === p.id" in js                                                         # U4
    dp = (ROOT / "app" / "core" / "deck_page.py").read_text(encoding="utf-8")
    assert "Q(cur.color||'#171222')" in dp                                              # S3


NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node yok")
def test_k1_poll_loop_backs_off_on_503(tmp_path):
    """503 offline yanitinda dongu 0 ms'de donmemeli: 1.5 sn'de en fazla birkac istek."""
    core = (WEB / "room-core.js").as_uri()
    js = f"""
globalThis.window = globalThis; globalThis.addEventListener = () => {{}};
globalThis.RTCPeerConnection = class {{}};
let n = 0; const errs = [];
globalThis.fetch = async () => {{ n++; return new Response(JSON.stringify({{ ok: false, offline: true }}), {{ status: 503 }}); }};
await import({json.dumps(core)});
const c = new window.KamiRoom({{ base: "http://x/r/", id: "abc12345", name: "T", on: {{ error: (e) => errs.push(e) }} }});
c.alive = true; c._loop();
await new Promise((ok) => setTimeout(ok, 1500));
c.alive = false;
console.log(JSON.stringify({{ n, errs }}));
"""
    f = tmp_path / "t.mjs"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run([NODE, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr[-800:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["n"] <= 6, res                                          # eskiden binlerce


@pytest.mark.skipif(not NODE, reason="node yok")
def test_k1_poll_stops_on_password_error(tmp_path):
    core = (WEB / "room-core.js").as_uri()
    js = f"""
globalThis.window = globalThis; globalThis.addEventListener = () => {{}};
globalThis.RTCPeerConnection = class {{}};
let n = 0; const errs = [];
globalThis.fetch = async () => {{ n++; return new Response(JSON.stringify({{ ok: false, error: "password" }}), {{ status: 401 }}); }};
await import({json.dumps(core)});
const c = new window.KamiRoom({{ base: "http://x/r/", id: "abc12345", name: "T", on: {{ error: (e) => errs.push(e) }} }});
c.alive = true; await c._loop();
console.log(JSON.stringify({{ n, errs, alive: c.alive }}));
"""
    f = tmp_path / "t2.mjs"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run([NODE, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr[-800:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res == {"n": 1, "errs": ["password"], "alive": False}


# ---------------------------------------------------------------- Worker (O1, U1)
@pytest.mark.skipif(not NODE, reason="node yok")
def test_worker_room_cleared_and_locked_room_no_fallback(tmp_path):
    w = (ROOT / "cloud" / "kami-oda-worker.js").as_uri()
    js = """
globalThis.caches = { default: { match: async () => undefined, put: async () => {} } };
globalThis.fetch = async (u) => {
  u = String(u);
  if (u.includes("rtc.live.cloudflare.com")) return new Response(JSON.stringify({ iceServers: [{ urls: ["turn:t:3478?transport=udp"], username: "u", credential: "c" }] }));
  return new Response("x", { status: 530 });
};
const kv = { target: "", room: "roomabc123", host: "<svg onload=x>" };
const env = { ROOM: { get: async (k) => kv[k] ?? null, put: async (k, v) => { kv[k] = v; } }, SET_KEY: "s", CF_TURN_KEY_ID: "kid", CF_TURN_API_TOKEN: "tok" };
const mod = await import(%s);
const set = (b) => mod.default.fetch(new Request("https://w.workers.dev/_kami/set", { method: "POST", headers: { "x-kami-key": "s" }, body: JSON.stringify(b) }), env);
await set({ target: "https://a-b.trycloudflare.com", host: "<svg onload=x>", room: "roomabc123" });
const open = JSON.stringify(await (await mod.default.fetch(new Request("https://w.workers.dev/roomabc123/ice"), env)).json()).includes("turn:");
await set({ target: "https://a-b.trycloudflare.com", host: "M", room: "" });     // sifre konuldu
const lockedR = await mod.default.fetch(new Request("https://w.workers.dev/roomabc123/ice"), env);
await set({ target: "" });                                                      // oda kapandi
const page = await (await mod.default.fetch(new Request("https://w.workers.dev/roomabc123/", { headers: { accept: "text/html" } }), env)).text();
console.log(JSON.stringify({ open, lockedStatus: lockedR.status, room: kv.room, xss: page.includes("<svg onload") }));
""" % json.dumps(w)
    f = tmp_path / "w.mjs"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run([NODE, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr[-800:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["open"] is True and res["lockedStatus"] == 503 and res["room"] == "-" and res["xss"] is False

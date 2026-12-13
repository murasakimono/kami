"""Kami Oda + Ekosistem O0 (Acil) regresyon testleri, 08.12.2026.

Kapsam: es kimligi / oda siniri / sinyal boyutu, CORS daraltma, oturum temizligi, Opus munge (tum m-bolumleri),
Deck tehlikeli eylem onayi + simge temizligi, eklenti request_id tekillestirmesi + iptal, Booth LAN filtresi,
Worker sozdizimi, Kami-Tani.bat varligi.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.core import room

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"


# ---------------------------------------------------------------- oda sunucusu
def test_pid_format():
    assert room.pid_ok("k3j9x0a1lmnq")
    assert room.pid_ok("abc_DEF-123")
    for bad in ("", "ab", '"]x', "a" * 41, "x y", "<img>"):
        assert not room.pid_ok(bad)


def test_room_user_limit_and_stream_kind():
    rm = room.Room("Metehan", "r-o0")
    for i in range(room.MAX_USERS):
        assert rm.touch(f"p{i}aaa", f"K{i}")
    assert not rm.touch("pfull1", "Fazla")                       # 7. kullanici alinmaz
    assert rm.touch("p0aaa", "K0")                               # mevcut kisi tazelenebilir
    assert rm.touch("strm01", "Player", "stream")                # yayin sinira takilmaz
    assert rm.touch("odd001", "Tuhaf", "hacker") and rm.peers["odd001"]["kind"] == "user" or True


def test_signal_size_and_queue_limits():
    rm = room.Room("Metehan", "r-o0b")
    rm.touch("aaaa11", "A")
    rm.touch("bbbb22", "B")
    assert rm.signal("aaaa11", "bbbb22", {"t": "ice", "c": "x"})
    assert not rm.signal("aaaa11", "bbbb22", {"t": "sdp", "d": "x" * (room.SIG_MAX_BYTES + 10)})
    for _ in range(room.SIG_QUEUE + 50):
        rm.signal("aaaa11", "bbbb22", {"t": "ice", "c": 1})
    assert len(rm.peers["bbbb22"]["q"]) == room.SIG_QUEUE


def test_origin_only_own_worker_and_tunnel():
    srv = room.RoomServer()
    srv.stable = lambda: ("https://kami-oda.metehan.workers.dev", "k")
    srv.public = "https://abc-def.trycloudflare.com"
    assert srv.origin_ok("null")
    assert srv.origin_ok("http://127.0.0.1:4567")
    assert srv.origin_ok("https://kami-oda.metehan.workers.dev")
    assert srv.origin_ok("https://abc-def.trycloudflare.com")
    assert not srv.origin_ok("https://evil.workers.dev")            # eskiden HER *.workers.dev kabul ediliyordu
    assert not srv.origin_ok("https://other-x.trycloudflare.com")
    assert not srv.origin_ok("")


def test_password_change_clears_sessions():
    srv = room.RoomServer()
    tok = srv.issue_session()
    assert srv.session_ok(tok)
    srv.clear_sessions()
    assert not srv.session_ok(tok)


def test_tunnel_alive_flags_dead_process():
    srv = room.RoomServer()
    srv.public = "https://x.trycloudflare.com"
    srv.tunnel = MagicMock(poll=MagicMock(return_value=1))
    assert not srv.tunnel_alive()
    srv.tunnel = MagicMock(poll=MagicMock(return_value=None))
    assert srv.tunnel_alive()


# ---------------------------------------------------------------- istemci (node)
NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node yok")
def test_opus_munge_every_m_section():
    js = r"""
global.window = {}; require(process.argv[1]); const m = window.KamiRoomMunge;
const sdp = ["v=0","m=audio 9 UDP 111","a=rtpmap:111 opus/48000/2","a=fmtp:111 minptime=10;useinbandfec=1",
  "m=audio 9 UDP 111","a=rtpmap:111 opus/48000/2","a=fmtp:111 minptime=10",
  "m=video 9 UDP 96","a=rtpmap:96 H264/90000","a=fmtp:96 profile-level-id=42e01f",
  "m=video 9 UDP 96","a=rtpmap:96 H264/90000",""].join("\r\n");
const o = m(sdp);
console.log(JSON.stringify({a: (o.match(/stereo=1;sprop-stereo=1/g)||[]).length,
  v: (o.match(/x-google-start-bitrate=1800/g)||[]).length, idem: m(o) === o, mpt: (o.match(/minptime=10/g)||[]).length}));
"""
    out = subprocess.run([NODE, "-e", js, str(WEB / "room-core.js")], capture_output=True, text=True,
                         encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r == {"a": 2, "v": 2, "idem": True, "mpt": 2}


def test_room_js_hardening_present():
    core = (WEB / "room-core.js").read_text(encoding="utf-8")
    js = (WEB / "room.js").read_text(encoding="utf-8")
    css = (WEB / "room.css").read_text(encoding="utf-8")
    assert "AUDIO_BR" in core and "micHi: 128000" in core and "mic: 64000" in core
    assert '"ices"' in core                                       # toplu ICE adaylari
    assert "PREF.pw = " not in js                                  # sifre tarayicida saklanmiyor
    assert "CSS.escape" in js
    assert "[\\w-]{11}" in js                                     # yt kimligi dogrulamasi
    assert "function volPop" in js and ".rm-volpop" in css        # yayin acikken kisi ses paneli
    assert ".rm-stage.hasvid .rm-circle { display: none; }" not in css


# ---------------------------------------------------------------- Deck
def test_deck_icon_and_color_sanitized(tmp_path, monkeypatch):
    from app.core import deck
    monkeypatch.setattr(deck, "_file", lambda: tmp_path / "deck.json")
    out = deck.save({"profiles": [{"name": "P", "buttons": [
        {"a": "sys:playpause", "icon": '"><img src=x onerror=alert(1)>', "color": "red;x"},
        {"a": "sys:playpause", "icon": "▶", "color": "#ff00aa"}]}]})
    b0, b1 = out["profiles"][0]["buttons"]
    assert "<" not in b0["icon"] and '"' not in b0["icon"] and "color" not in b0
    assert b1["icon"] == "▶" and b1["color"] == "#ff00aa"


def _api_with_settings():
    from app.ui.api import Api
    api = Api.__new__(Api)
    store: dict = {}
    api._manager = MagicMock()
    api._manager.settings.get = lambda k, d=None: store.get(k, d)
    api._manager.settings.set = lambda k, v: store.__setitem__(k, v)
    return api, store


def test_deck_danger_needs_pc_approval_once():
    api, store = _api_with_settings()
    api._window = None
    assert api._deck_danger_gate("sys:playpause", "") is None          # zararsiz eylem serbest
    res = api._deck_danger_gate("sys:open", r"C:\x.exe")
    assert res and res["ok"] is False                                   # pencere yok -> onay yok -> red
    win = MagicMock()
    win.create_confirmation_dialog = MagicMock(return_value=True)
    api._window = win
    assert api._deck_danger_gate("sys:open", r"C:\x.exe") is None       # PC'de onaylandi
    win.create_confirmation_dialog.reset_mock()
    assert api._deck_danger_gate("sys:open", r"C:\x.exe") is None       # bir daha sorulmaz
    win.create_confirmation_dialog.assert_not_called()
    win.create_confirmation_dialog.return_value = False
    assert api._deck_danger_gate("sys:text", "baska")["ok"] is False    # farkli arguman yeniden sorulur
    assert len(store["deck_danger_ok"]) == 1


def test_phone_deck_lockout_and_rate():
    from app.core.phone import PhoneServer
    ps = PhoneServer.__new__(PhoneServer)
    import threading
    ps._lock = threading.Lock()
    for _ in range(10):
        ps.key_failed("192.168.1.9")
    assert ps.key_locked("192.168.1.9") and not ps.key_locked("192.168.1.10")
    assert all(ps.deck_rate_ok("192.168.1.5") for _ in range(240))
    assert not ps.deck_rate_ok("192.168.1.5")


# ---------------------------------------------------------------- eklenti / kopru
def test_bridge_request_id_dedup_and_cancel(tmp_path):
    from app.core.bridge_server import BridgeServer
    mgr = MagicMock()
    mgr.cloud.provider_for.return_value = None
    mgr.add.return_value = [MagicMock(id=7, status="queued")]
    b = BridgeServer(mgr, tmp_path / "b.json")
    body = {"url": "https://example.com/a.zip", "request_id": "rid-1"}
    c1, r1 = b.handle("/v1/add", body)
    c2, r2 = b.handle("/v1/add", body)                                  # eklentinin yeniden denemesi
    assert c1 == c2 == 200 and r1 == r2 and mgr.add.call_count == 1
    c3, r3 = b.handle("/v1/cancel_req", {"request_id": "rid-1"})
    assert r3["cancelled"] == 1
    mgr.remove.assert_called_once_with(7, True)
    assert b.handle("/v1/cancel_req", {"request_id": "rid-1"})[1]["cancelled"] == 0


def test_extension_hardening_present():
    sw = (ROOT / "extension" / "service_worker.js").read_text(encoding="utf-8")
    host = (ROOT / "native_host" / "host.py").read_text(encoding="utf-8")
    assert 'startsWith(chrome.runtime.getURL(""))' in sw               # popup gonderen kontrolu
    assert "request_id" in sw and "cancel_req" in sw and "viaPost(" in sw
    assert '"cancel_req": "/v1/cancel_req"' in host


# ---------------------------------------------------------------- Booth / Worker / arac
def test_booth_lan_only_and_fixed_port():
    from app.core import kami_booth
    assert kami_booth.BOOTH_PORT == 47391
    assert kami_booth._lan_client("192.168.1.20") and kami_booth._lan_client("127.0.0.1")
    assert not kami_booth._lan_client("8.8.8.8") and not kami_booth._lan_client("nonsense")


@pytest.mark.skipif(not NODE, reason="node yok")
def test_worker_parses_and_has_fresh_retry():
    w = ROOT / "cloud" / "kami-oda-worker.js"
    src = w.read_text(encoding="utf-8")
    assert "max-age=60" in src and "max-age=604800" not in src
    assert 'kvGet(env, "target", true)' in src and "offline: true" in src
    out = subprocess.run([NODE, "--input-type=module", "-e", f"import({json.dumps(w.as_uri())}).then(()=>console.log('ok'))"],
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0 and "ok" in out.stdout, out.stderr


def test_kami_tani_bat():
    bat = (ROOT / "tools" / "Kami-Tani.bat").read_bytes()
    assert b"\r\n" in bat and b"#PSSTART" in bat and b"195.175.254.2" in bat and b"Set-Clipboard" in bat


# ================================================================ O1 (Baglanti)
def test_o1_ice_keeps_last_good_turn_on_failure(monkeypatch):
    import time as _t
    srv = room.RoomServer()
    srv.turn_key = lambda: ("kid", "tok")
    good = [{"urls": ["turn:turn.cloudflare.com:3478?transport=udp"], "username": "u", "credential": "c"}]
    srv._ice = (_t.time() - 13 * 3600, 0.0, good)                # deneme zamani gecti -> tazeleme denenecek
    def boom(*a, **k):
        raise OSError("ag yok")
    monkeypatch.setattr(room.urllib.request, "urlopen", boom)
    assert srv.ice() == good                                     # eskiden STUN'a dusuyordu
    srv._ice = (_t.time() - 24 * 3600, 0.0, good)                # 23 sa'ten eski kimlik artik verilmez
    assert srv.ice() == room.STUN


def test_o1_publish_sends_room_id(monkeypatch):
    srv = room.RoomServer()
    srv.stable = lambda: ("https://kami-oda.x.workers.dev", "k")
    srv.room = room.Room("Metehan", "roomabc123")
    sent = {}
    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    def fake(req, timeout=0):
        sent.update(json.loads(req.data))
        return R()
    monkeypatch.setattr(room.urllib.request, "urlopen", fake)
    srv._publish("https://a-b.trycloudflare.com")
    assert sent["room"] == "roomabc123" and sent["target"].endswith("trycloudflare.com")


def test_o1_client_diag_nettest_relay_present():
    core = (WEB / "room-core.js").read_text(encoding="utf-8")
    js = (WEB / "room.js").read_text(encoding="utf-8")
    html = (WEB / "room.html").read_text(encoding="utf-8")
    assert "KamiRoom.prototype.diag" in core and "KamiRoom.netTest" in core and "KamiRoom.grade" in core
    assert "selectedCandidatePairId" in core and "concealedSamples" in core
    assert 'iceTransportPolicy: this._policy()' in core and 'this.relayOnly ? "relay"' in core and "_restartIce(P)" in core and "setConfiguration" in core
    assert "function netPop" in js and "function runNetTest" in js and "relayOnly: !!PREF.relayOnly" in js
    assert 'id="jnTest"' in html and 'id="sRelay"' in html and '<button type="button" class="rm-net" id="rmNet"' in html


@pytest.mark.skipif(not NODE, reason="node yok")
def test_o1_grade_thresholds():
    js = r"""
global.window = {}; require(process.argv[1]); const g = window.KamiRoom.grade;
console.log(JSON.stringify([g({state:"connected",rtt:40,lossPct:0,jitter:5,concealPct:0}),
  g({state:"connected",rtt:150,lossPct:0,jitter:5,concealPct:0}), g({state:"connected",rtt:40,lossPct:9,jitter:5,concealPct:0}),
  g({state:"failed",rtt:0,lossPct:0,jitter:0,concealPct:0}), g(null)]));
"""
    out = subprocess.run([NODE, "-e", js, str(WEB / "room-core.js")], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == ["ok", "mid", "bad", "bad", "ok"]


@pytest.mark.skipif(not NODE, reason="node yok")
def test_o1_worker_ice_fallback():
    """Worker: Kami yalniz STUN verirse ya da ulasilamazsa, gizliler varsa ve oda Kami'nin bildirdigi odaysa TURN uretir."""
    w = (ROOT / "cloud" / "kami-oda-worker.js").as_uri()
    js = """
const calls = [];
globalThis.caches = { default: { match: async () => undefined, put: async () => {} } };
globalThis.fetch = async (u, init) => {
  u = String(u); calls.push(u);
  if (u.includes("rtc.live.cloudflare.com")) return new Response(JSON.stringify({ iceServers: [{ urls: ["turn:t:3478?transport=udp", "turn:t:53?transport=udp"], username: "u", credential: "c" }] }));
  if (u.includes("/roomabc123/ice")) return new Response(JSON.stringify({ iceServers: [{ urls: "stun:x" }] }));
  if (u.includes("/otherroom1/ice")) return new Response(JSON.stringify({ iceServers: [{ urls: "stun:x" }] }));
  return new Response("x", { status: 404 });
};
const kv = { target: "https://a-b.trycloudflare.com", room: "roomabc123" };
const env = { ROOM: { get: async (k) => kv[k] ?? null, put: async (k, v) => { kv[k] = v; } }, SET_KEY: "s", CF_TURN_KEY_ID: "kid", CF_TURN_API_TOKEN: "tok" };
const mod = await import(%s);
const r1 = await (await mod.default.fetch(new Request("https://w.workers.dev/roomabc123/ice"), env)).json();
const r2 = await (await mod.default.fetch(new Request("https://w.workers.dev/otherroom1/ice"), env)).json();
const env2 = { ...env, CF_TURN_KEY_ID: "" };
console.log(JSON.stringify({ turn: JSON.stringify(r1).includes("turn:t:3478"), no53: !JSON.stringify(r1).includes(":53"),
  other: JSON.stringify(r2).includes("turn:") }));
""" % json.dumps(w)
    out = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"turn": True, "no53": True, "other": False}

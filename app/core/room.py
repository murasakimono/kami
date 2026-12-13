"""Kami Oda: Discord benzeri sesli oda + ekran paylasimi + Oynatici yayini (WebRTC).

- Yerel sunucu (127.0.0.1) /<oda>/ altinda: oda sayfasi (room.html), sinyal (uzun yoklama), sohbet, ICE (TURN).
- Ses/goruntu WebRTC ile dogrudan cihazlar arasinda (mesh, 2-5 kisi). Dogrudan olmazsa Cloudflare TURN rolesi.
- Disariya Cloudflare quick tunnel (cloudflared, hesap gerekmez): https://<rastgele>.trycloudflare.com/<oda>/
- TURN anahtari (Turn Token ID + API Token) DPAPI ile saklanir; tarayiciya yalnizca kisa omurlu kimlik verilir.
- Oda anahtari rastgele; bilmeyen giremez. Oda kapaninca tunel de kapanir.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
from pathlib import Path
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable

from app import paths

from app.core.net import safe_upload_name
from app.core.procjob import attach

log = logging.getLogger("kami")
NOWIN = 0x08000000 if os.name == "nt" else 0
CF_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
CF_EXE = paths.DATA_DIR / "tools" / "cloudflared.exe"
STUN = [{"urls": ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"]}]
STATIC = {   # oda sayfasinin kullandigi dosyalar (WEB_DIR altinda)
    "room.js": "room.js", "kami-guard.js": "kami-guard.js", "kami-embed.js": "kami-embed.js",
    "kami-motion.css": "kami-motion.css", "kami-motion.js": "kami-motion.js", "kami-20.js": "kami-20.js",
    "room-core.js": "room-core.js", "room.css": "room.css", "ns.js": "vendor/ns/ns.js",
    "rnnoise-worklet.js": "vendor/ns/rnnoise-worklet.js", "rnnoise.wasm": "vendor/ns/rnnoise.wasm",
    "rnnoise_simd.wasm": "vendor/ns/rnnoise_simd.wasm",
    "icon-192.png": "room-icon-192.png", "icon-512.png": "room-icon-512.png",
}
MIME = {".png": "image/png", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".wasm": "application/wasm",
        ".ttf": "font/ttf", ".html": "text/html; charset=utf-8"}


class Room:
    def __init__(self, host_name: str, room_id: str = "") -> None:
        self.id = room_id or secrets.token_urlsafe(9)
        self.host_name = host_name
        self.events: list[dict[str, Any]] = []           # sohbet + sistem satirlari
        self.seq = 0
        self.peers: dict[str, dict[str, Any]] = {}       # id -> {name, kind, seen, muted, deaf, sharing, q}
        self.media_queue: list[dict[str, Any]] = []
        self.queue_v = 0
        self.cv = threading.Condition()
        self.on_join: Callable[[str], None] | None = None
        self.peer_keys: dict[str, str] = {}   # v2.5.3: pid -> sunucunun verdigi gizli anahtar (kimlige burunmeyi onler)

    def bind_peer(self, pid: str, ps: str) -> tuple[bool, str]:
        """Ilk yoklamada pid'e anahtar verilir; sonraki her istek ayni anahtari gostermek zorunda."""
        with self.cv:
            key = self.peer_keys.get(pid)
            if key is None:
                if len(self.peer_keys) > 500:
                    self.peer_keys = {k: v for k, v in self.peer_keys.items() if k in self.peers}
                key = secrets.token_urlsafe(16)
                self.peer_keys[pid] = key
                return True, key
        return hmac.compare_digest(str(ps or "").encode(), key.encode()), key

    def peer_ok(self, pid: str, ps: str) -> bool:
        # O1b O2: yoklamayla kabul edilmemis (anahtar almamis) kimlik POST atamaz -> 6 kisi siniri atlatilamaz
        key = self.peer_keys.get(pid)
        return key is not None and hmac.compare_digest(str(ps or "").encode(), key.encode())

    def say(self, who: str, text: str, kind: str = "chat", reply: int = 0) -> None:
        who_c = re.sub(r"\s+", " ", str(who or "")).strip()[:40]
        text = re.sub(r"\s+", " ", str(text or "")).strip()[:800] if kind == "sys" else str(text or "").strip()[:800]
        if not text:
            return
        with self.cv:
            now = time.time()
            if kind == "sys":
                # Ayni kisi icin 12 sn icindeki ardarda giris/cikis tekrarlarini filtrele
                for prev in reversed(self.events[-6:]):
                    if prev.get("kind") == "sys" and prev.get("who") == who_c and (now - float(prev.get("t") or 0)) < 12.0:
                        if prev.get("text") == text or (
                            prev.get("text") in ("odaya girdi", "ayrıldı", "bağlantısı koptu")
                            and text in ("odaya girdi", "ayrıldı", "bağlantısı koptu")
                        ):
                            return
                        break
            self.seq += 1
            e: dict[str, Any] = {"n": self.seq, "who": who_c, "text": text, "kind": kind, "t": now}
            if reply:
                tgt = next((x for x in self.events if x["n"] == int(reply) and x.get("kind") == "chat"), None)
                if tgt:
                    e["re"] = {"n": tgt["n"], "who": tgt["who"], "text": tgt["text"][:90]}
            self.events.append(e)
            self.events = self.events[-300:]
            self.cv.notify_all()
        if kind == "chat":
            self._persist()

    def queue_add(self, title: str, url: str, added_by: str, kind: str = "yt") -> dict[str, Any]:
        t = str(title or "").strip()[:140]
        u = str(url or "").strip()[:600]
        if not (t or u):
            return {"ok": False, "error": "empty"}
        with self.cv:
            item = {"id": secrets.token_hex(4), "title": t or u[:60], "url": u, "by": str(added_by or "Misafir")[:40], "kind": kind}
            self.media_queue.append(item)
            self.media_queue = self.media_queue[-60:]
            self.queue_v += 1
            self.cv.notify_all()
        return {"ok": True, "item": item, "queue": list(self.media_queue), "qv": self.queue_v}

    def queue_remove(self, item_id: str) -> dict[str, Any]:
        with self.cv:
            self.media_queue = [x for x in self.media_queue if x.get("id") != item_id]
            self.queue_v += 1
            self.cv.notify_all()
        return {"ok": True, "queue": list(self.media_queue), "qv": self.queue_v}

    def queue_next(self) -> dict[str, Any]:
        with self.cv:
            nxt = self.media_queue.pop(0) if self.media_queue else None
            self.queue_v += 1
            self.cv.notify_all()
        return {"ok": True, "next": nxt, "queue": list(self.media_queue), "qv": self.queue_v}

    def update(self, n: int, who: str, emoji: str = "", pin: bool | None = None) -> bool:
        """Tepki (ayni kisi ayni emojiye tekrar basinca geri alir) ya da sabitleme. Istemcilere 'upd' olayi gider."""
        with self.cv:
            tgt = next((x for x in self.events if x["n"] == int(n) and x.get("kind") == "chat"), None)
            if not tgt:
                return False
            if emoji:
                emoji = str(emoji)[:8]
                rx = tgt.setdefault("rx", {})
                names = rx.setdefault(emoji, [])
                if who in names:
                    names.remove(who)
                else:
                    names.append(who[:40])
                if not names:
                    rx.pop(emoji, None)
            if pin is not None:
                tgt["pin"] = bool(pin)
            self.seq += 1
            self.events.append({"n": self.seq, "kind": "upd", "target": tgt["n"], "rx": tgt.get("rx", {}), "pin": tgt.get("pin", False),
                                "t": time.time(), "who": who[:40], "text": ""})
            self.events = self.events[-300:]
            self.cv.notify_all()
        self._persist()
        return True

    # kalici oda: sohbet (tepki, sabitleme dahil) Kami yeniden acilinca geri gelir
    history_path: Path | None = None

    def _persist(self) -> None:
        if not self.history_path:
            return
        # O1b U9: ayni anda iki mesaj ayni .tmp'ye yazip birbirini ezmesin; olay listesi kilit altinda kopyalanir
        with self.cv:
            keep = [e for e in self.events if e.get("kind") == "chat"][-200:]
        with _PERSIST_LOCK:
            try:
                tmp = self.history_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"id": self.id, "events": keep}, ensure_ascii=False), "utf-8")
                tmp.replace(self.history_path)
            except OSError as exc:
                log.debug("Oda gecmisi yazilamadi: %s", exc)

    def restore(self) -> None:
        if not self.history_path or not self.history_path.is_file():
            return
        try:
            d = json.loads(self.history_path.read_text("utf-8"))
        except (OSError, ValueError):
            return
        if d.get("id") != self.id:
            return
        evs = [e for e in d.get("events") or [] if isinstance(e, dict) and e.get("kind") == "chat"][-200:]
        with self.cv:
            for i, e in enumerate(evs, 1):   # siralari yeniden ver: istemciler 0'dan baslayip hepsini alir
                if e.get("re"):
                    e["re"]["n"] = 0
                e["n"] = i
            self.events = evs
            self.seq = len(evs)

    def touch(self, pid: str, name: str, kind: str = "user", cid: str = "") -> bool:
        """Kisiyi kaydeder/tazeler. Oda doluysa (MAX_USERS kullanici) yeni kullaniciyi almaz: False."""
        evicted: list[str] = []
        kind = kind if kind in ("user", "stream") else "user"
        with self.cv:
            if cid:   # ayni sekme/pencere yenilenince eski hayalet kimligi aninda dusur
                for old_id in [k for k, v in self.peers.items() if k != pid and v.get("cid") == cid and v.get("kind") == kind]:
                    old_p = self.peers.pop(old_id, None)
                    if old_p:
                        evicted.append(old_p["name"])
            p = self.peers.get(pid)
            new = p is None
            if new and kind == "user" and sum(1 for v in self.peers.values() if v.get("kind") == "user") >= MAX_USERS:
                return False
            if new:
                p = self.peers[pid] = {"name": name[:40] or "Misafir", "kind": kind, "seen": time.time(), "muted": False,
                                       "deaf": False, "sharing": "", "bg": False, "q": [], "joined": time.time(), "cid": cid[:48]}
            else:
                p["seen"] = time.time()
                p["name"] = name[:40] or p["name"]
                if cid:
                    p["cid"] = cid[:48]
            self.cv.notify_all()
        if new and kind == "user" and not evicted:
            self.say(p["name"], "odaya girdi", "sys")
            if self.on_join:
                try:
                    self.on_join(p["name"])
                except Exception:
                    log.exception("oda katilim bildirimi")
        return True

    def leave(self, pid: str) -> None:
        with self.cv:
            p = self.peers.pop(pid, None)
            self.cv.notify_all()
        if p and p["kind"] == "user":
            self.say(p["name"], "ayrıldı", "sys")

    def leave_cid(self, cid: str) -> None:
        """Pencere kapanisinda ayni istemciye (or. ev sahibi penceresi) ait hayaletleri temizle."""
        if not cid:
            return
        removed: list[dict[str, Any]] = []
        with self.cv:
            for k in [k for k, v in self.peers.items() if v.get("cid") == cid]:
                removed.append(self.peers.pop(k))
            if removed:
                self.cv.notify_all()
        for p in removed:
            if p.get("kind") == "user":
                self.say(p["name"], "ayrıldı", "sys")

    def set_me(self, pid: str, **kw: Any) -> None:
        with self.cv:
            p = self.peers.get(pid)
            if p:
                for k in ("muted", "deaf", "sharing", "bg"):
                    if k in kw:
                        p[k] = kw[k]
                self.cv.notify_all()

    def signal(self, frm: str, to: str, data: Any) -> bool:
        with self.cv:
            p = self.peers.get(to)
            if not p:
                return False
            try:
                if len(json.dumps(data, ensure_ascii=False)) > SIG_MAX_BYTES:
                    return False
            except (TypeError, ValueError):
                return False
            p["sq"] = p.get("sq", 0) + 1   # onayli teslim: istemci aldigi son sirayi (a=) bildirene kadar tutulur
            p["q"].append({"s": p["sq"], "from": frm, "data": data})
            p["q"] = p["q"][-SIG_QUEUE:]
            self.cv.notify_all()
            return True

    def _roster(self) -> list[dict[str, Any]]:
        return [{"id": k, "name": p["name"], "kind": p["kind"], "muted": p["muted"], "deaf": p["deaf"],
                 "sharing": p["sharing"], "bg": p.get("bg", False)} for k, p in sorted(self.peers.items(), key=lambda kv: kv[1]["joined"])]

    def poll(self, pid: str, since_n: int, roster_v: str, wait: float, ack: int = -1) -> dict[str, Any]:
        """ack >= 0: istemci o siraya kadar sinyalleri aldi; kalanlar (tunelde kaybolan yanit dahil) yeniden gonderilir.
        ack < 0 (eski istemci): gonderilen sinyaller hemen silinir."""
        end = time.time() + wait
        with self.cv:
            me0 = self.peers.get(pid)
            if me0 and ack >= 0:
                me0["q"] = [x for x in me0["q"] if x.get("s", 0) > ack]
            while True:
                me = self.peers.get(pid)
                sig = me["q"] if me else []
                ros = self._roster()
                rv = str(abs(hash(json.dumps([[r["id"], r["name"], r["muted"], r["deaf"], r["sharing"], r["bg"]] for r in ros]))))
                if sig or self.seq > since_n or rv != roster_v or time.time() >= end:
                    break
                self.cv.wait(max(0.05, end - time.time()))
            if me:
                if ack < 0:
                    me["q"] = []
                me["seen"] = time.time()
            now = time.time()
            for k in [k for k, p in self.peers.items() if now - p["seen"] > 40]:   # kopanlar
                nm, kind = self.peers[k]["name"], self.peers[k]["kind"]
                del self.peers[k]
                if kind == "user":
                    self.seq += 1
                    self.events.append({"n": self.seq, "who": nm, "text": "bağlantısı koptu", "kind": "sys", "t": now})
            return {"signals": sig, "events": [e for e in self.events if e["n"] > since_n], "roster": ros, "rv": rv,
                    "now": now, "host": self.host_name, "queue": list(self.media_queue), "qv": self.queue_v}


def soundboard_list() -> list[dict[str, str]]:
    """Odanin ses panosu: Kami Studio'nun yerlesik efektlerinden meme, oyun ve dramatik olanlar (ev sahibinde uretilir)."""
    try:
        from app.core import studio
    except Exception:
        return []
    keep = ("Meme", "UI & Oyun", "Dramatik", "Vuruş", "TR")
    out = []
    for key, (_expr, label) in studio.SFX.items():
        cat = studio.SFX_CAT.get(key, "")
        if any(k in cat for k in keep):
            out.append({"id": key, "label": label, "cat": cat})
    return out


_SB_CACHE: dict[str, bytes] = {}
_SB_VER = ""


def soundboard_file(key: str) -> bytes | None:
    global _SB_VER
    from app.core import studio
    if _SB_VER != getattr(studio, "_SFX_VERSION", ""):
        _SB_CACHE.clear()
        _SB_VER = getattr(studio, "_SFX_VERSION", "")
    if key in _SB_CACHE:
        return _SB_CACHE[key]
    if key not in {x["id"] for x in soundboard_list()}:
        return None
    from app.engines.ytdlp_engine import find_ffmpeg
    got = studio.ensure_sfx(find_ffmpeg() or "", key)
    f = got.get(key)
    if not f or not os.path.isfile(f) or os.path.getsize(f) > 10_000_000:
        return None
    with open(f, "rb") as fh:
        data = fh.read()
    _SB_CACHE[key] = data
    return data


def hash_pw(password: str) -> str:
    """Oda parolasini tuzlu scrypt ozeti olarak sakla."""
    pw = str(password or "").strip()
    if not pw:
        return ""
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


_PW_SEM = threading.BoundedSemaphore(2)


def _clen(headers) -> int:
    """v2.5.3: Content-Length -1 / sayi degil -> read(-1) tuneli EOF'a kadar bekletiyordu ya da istisna."""
    try:
        return max(0, min(int(headers.get("Content-Length") or 0), 64 * 1024 * 1024))
    except (TypeError, ValueError):
        return 0


def _verify_pw(stored: str, given: str) -> bool:
    if not stored:
        return True
    if not given:
        return False
    if stored.startswith("scrypt$"):
        parts = stored.split("$")
        if len(parts) != 3:
            return False
        try:
            salt = bytes.fromhex(parts[1])
            want = bytes.fromhex(parts[2])
        except ValueError:
            return False
        got = hashlib.scrypt(given.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(want))
        return hmac.compare_digest(got, want)
    # Eski SHA-256 kayitlari icin: ham parola veya dogrudan SHA-256 ozeti
    raw_hash = hashlib.sha256(given.encode("utf-8")).hexdigest()
    return hmac.compare_digest(raw_hash.encode(), stored.lower().encode())   # v2.5.3: ozetin kendisi parola yerine gecmez


_PID_RE = re.compile(r"[A-Za-z0-9_-]{4,40}")   # O0: es kimligi bicimi (istemci rid(): base36); bozuk kimlik roster'i cokertiyordu
MAX_USERS = 6          # O0: mesh 6 kisiyi gecince zaten bogulur; link sizarsa roster sisirmesini de onler
SIG_MAX_BYTES = 64_000  # O0: tek sinyal mesaji ust siniri (SDP ~10 KB, toplu ICE birkac KB)
SIG_QUEUE = 200         # O0: kisi basina bekleyen sinyal (eskiden 400 x 200 KB)


_PERSIST_LOCK = threading.Lock()


def _phone_key(ph, given: str, ip: str) -> int:
    """O1b K2: telefon anahtari ortak kapisi (kilit + hatali deneme sayimi). Eski arayuzlu nesnelerde duz karsilastirma."""
    if hasattr(ph, "check_key"):
        return ph.check_key(given, ip)
    exp = ph.key()
    return 0 if exp and hmac.compare_digest(str(given or "").encode(), exp.encode()) else 401


def pid_ok(pid: str) -> bool:
    return bool(_PID_RE.fullmatch(pid or ""))


_ROOM_ORIGIN_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?$|^https://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:workers\.dev|trycloudflare\.com)$",
    re.I,
)


class RoomServer:
    def __init__(self) -> None:
        self.room: Room | None = None
        self.httpd = None
        self.tunnel: subprocess.Popen | None = None
        self.public = ""
        self.tunnel_state = "off"          # off | installing | starting | on | error
        self.tunnel_error = ""
        self.lock = threading.Lock()
        self.turn_key: Callable[[], tuple[str, str]] = lambda: ("", "")
        self._ice: tuple[float, float, list] = (0.0, 0.0, [])   # (uretim, sonraki deneme, sunucular)
        self._ice_lock = threading.Lock()
        self.stable: Callable[[], tuple[str, str]] = lambda: ("", "")   # (workers.dev adresi, gizli anahtar)
        self.on_join: Callable[[str], None] | None = None
        self.key_hash: Callable[[], str] = lambda: ""   # oda sifresi: scrypt$/sha256; bos = sifresiz
        self.host_token: str = secrets.token_urlsafe(24)
        self._sessions: dict[str, float] = {}
        self._bad: dict[str, list[float]] = {}           # ip -> yanlis sifre zamanlari (kaba kuvvet freni)

    def session_ok(self, tok: str) -> bool:
        if not tok:
            return False
        ts = self._sessions.get(tok)
        if not ts or (time.time() - ts > 86400 * 7):
            self._sessions.pop(tok, None)
            return False
        return True

    def issue_session(self) -> str:
        tok = secrets.token_urlsafe(24)
        if len(self._sessions) > 200:
            now = time.time()
            for k in list(self._sessions):
                if now - self._sessions[k] > 86400 * 7:
                    self._sessions.pop(k, None)
            while len(self._sessions) > 200:
                self._sessions.pop(next(iter(self._sessions)))
        self._sessions[tok] = time.time()
        return tok

    # ---- oda sifresi
    def locked(self) -> bool:
        try:
            return bool(self.key_hash())
        except Exception:
            return False

    def key_ok(self, given: str, ip: str) -> bool:
        want = self.key_hash() if self.locked() else ""
        if not want:
            return True
        if given and hmac.compare_digest(given.encode(), self.host_token.encode()):
            return True
        # v2.5.3: dogru parola HER ZAMAN gecer (eskiden 10 yanlistan sonra dogru parola da reddediliyordu; sabit Worker
        # adresinden gelen herkes ayni IP gorundugu icin linki bilen biri esini odadan kilitleyebiliyordu).
        # Kaba kuvvet: scrypt ayni anda en fazla 2 deneme + cok yanlis yapan adrese artan bekleme.
        if not given:
            return False
        with _PW_SEM:
            ok = _verify_pw(want, given)
        if ok:
            return True
        now = time.time()
        hits = [t for t in self._bad.get(ip, []) if now - t < 60]
        hits.append(now)
        self._bad[ip] = hits[-20:]
        if len(hits) > 5:
            time.sleep(min(4.0, 0.5 * (len(hits) - 5)))
        return False

    def start(self, host_name: str, tunnel: bool = True, room_id: str = "") -> dict[str, Any]:
        with self.lock:
            if not self.room:
                self.room = Room(host_name, room_id)
                self.room.on_join = self.on_join
                if room_id:   # sabit oda: sohbet gecmisi kalici
                    self.room.history_path = paths.DATA_DIR / f"room_history_{re.sub(r'[^A-Za-z0-9_-]', '', room_id)[:40]}.json"
                    self.room.restore()
            if not self.httpd:
                from app.core.net import ExclusiveHTTPServer
                self.httpd = ExclusiveHTTPServer.make(("127.0.0.1", 0), _handler(self))
                self.httpd.daemon_threads = True
                threading.Thread(target=self.httpd.serve_forever, name="kami-room", daemon=True).start()
        if tunnel and not (self.tunnel and self.tunnel.poll() is None):
            threading.Thread(target=self._open_tunnel, name="kami-tunnel", daemon=True).start()
        return self.status()

    def stop(self) -> None:
        threading.Thread(target=self._publish, args=("",), daemon=True).start()
        with self.lock:
            self.room = None
            t, self.tunnel = self.tunnel, None
            self.public, self.tunnel_state = "", "off"
        if t and t.poll() is None:
            t.terminate()

    @property
    def port(self) -> int:
        return self.httpd.server_address[1] if self.httpd else 0

    def origin_ok(self, origin: str, remote: bool = False) -> bool:
        """O0: CORS yalniz Kami Player (file:// 'null'), localhost, KENDI sabit Worker adresi ve AKTIF tunel adresi.
        (Eskiden her *.workers.dev / *.trycloudflare.com kokenine aciktik.)"""
        if not origin:
            return False
        if origin == "null":   # O1b O9: 'null' (file:// Kami Player) yalniz yerel istekte; internetten gelen null koken reddedilir
            return not remote
        if re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost)(?::\d+)?", origin, re.I):
            return True
        mine = {self.public.rstrip("/").lower()} if self.public else set()
        try:
            base = (self.stable()[0] or "").rstrip("/")
            if base:
                mine.add(urllib.parse.urlsplit(base)._replace(path="", query="", fragment="").geturl().rstrip("/").lower())
        except Exception:
            pass
        return origin.rstrip("/").lower() in mine

    def clear_sessions(self) -> None:
        """O0: oda sifresi degisince eski 7 gunluk oturumlar gecersiz olur."""
        self._sessions.clear()

    def public_base(self) -> str:
        """Disaridan erisilen kok adres: sabit Worker (yayinlandiysa) ya da gecici trycloudflare; yoksa bos."""
        base = self.stable()[0].rstrip("/")
        if self.public:
            return base if base and self.published else self.public.rstrip("/")
        return ""

    def status(self) -> dict[str, Any]:
        r = self.room
        local = f"http://127.0.0.1:{self.port}/{r.id}/" if r else ""
        base = self.stable()[0].rstrip("/")
        url = ""
        if r and self.public:
            url = f"{base}/{r.id}/" if base and self.published else self.public + f"/{r.id}/"
        alt = self.public + f"/{r.id}/" if r and self.public and base and self.published else ""   # O2: coklu adres (yedek)
        return {"on": bool(r), "local": local, "url": url, "alt": alt, "stable": bool(base and self.published),
                "tunnel": self.tunnel_state, "error": self.tunnel_error,
                "people": [p["name"] for p in (list(r.peers.values()) if r else []) if p["kind"] == "user"],
                "turn": bool(self.turn_key()[0])}

    # ---- ICE: STUN + Cloudflare TURN (kisa omurlu kimlik, 12 sa onbellek)
    def ice(self) -> list[dict[str, Any]]:
        """O1b O3: kimligin uretim zamani (created) ile bir sonraki deneme zamani (retry) ayri tutulur.
        Basarisiz tazelemede eldeki kimlik yalniz gercekten 23 sa'ten yeniyse verilir; bos/yalniz STUN sonucu kisa sure onbellekte kalir."""
        kid, tok = self.turn_key()
        if not kid or not tok:
            return STUN
        with self._ice_lock:   # ayni anda giren katilimcilar paralel API cagrisi yapmasin
            now = time.time()
            created, retry, cached = self._ice
            if cached and now < retry:
                return cached if now - created < 23 * 3600 else STUN
            try:
                req = urllib.request.Request(f"https://rtc.live.cloudflare.com/v1/turn/keys/{kid}/credentials/generate-ice-servers",
                                             data=json.dumps({"ttl": 86400}).encode(), method="POST",
                                             headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                                      "User-Agent": "Kami/1.6 (+github.com/murasakimono/kami)"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    servers = json.loads(r.read()).get("iceServers") or []
                out = []
                for s in servers if isinstance(servers, list) else [servers]:
                    raw = s.get("urls")
                    urls = [u for u in (raw if isinstance(raw, list) else [raw]) if u and ":53?" not in u and not u.endswith(":53")]
                    if urls:
                        out.append({**s, "urls": urls})
                if any("turn" in str(x.get("urls")) for x in out):
                    self._ice = (now, now + 12 * 3600, out)
                    return out
                self._ice = (created, now + 120, cached)   # TURN donmedi: 2 dk sonra tekrar
            except Exception as exc:
                log.warning("TURN kimligi alinamadi: %s", exc)
                self._ice = (created, now + 120, cached)
            # tazeleme basarisiz: eldeki kimlik hala gecerliyse onu ver (24 sa omurlu), degilse yalniz STUN
            return cached if cached and now - created < 23 * 3600 else STUN

    def test_turn(self) -> dict[str, Any]:
        self._ice = (0.0, 0.0, [])
        s = self.ice()
        return {"ok": any("turn:" in json.dumps(x) for x in s), "servers": len(s)}

    published = False

    def _publish(self, target: str) -> None:
        """Sabit adrese (Cloudflare Worker) guncel tunel adresini bildirir."""
        base, key = self.stable()
        if not base or not key:
            return
        r = self.room   # O2 (O8): oda bilgisi bir kez alinir; kontrol ile erisim arasinda stop() None yapamaz
        payload = {"target": target, "host": r.host_name if r and target else "",
                   "room": r.id if r and target and not self.locked() else ""}   # O1b O1: sifreli/kapali oda -> TURN yedegi yok
        for _ in range(5):
            if target and self.room is not r:   # bu arada oda kapandi/degisti: eski adresi yayinlama
                return
            try:
                req = urllib.request.Request(base.rstrip("/") + "/_kami/set", method="POST",
                                             data=json.dumps(payload).encode(),
                                             headers={"Content-Type": "application/json", "x-kami-key": key, "User-Agent": "Kami"})
                with urllib.request.urlopen(req, timeout=10):
                    pass
                self.published = bool(target)
                log.info("Kami Oda sabit adresi guncellendi")
                return
            except Exception as exc:
                log.warning("Sabit adres guncellenemedi: %s", exc)
                time.sleep(3)

    def _keep_published(self, proc, target: str) -> None:
        """Sabit adres ilk denemede guncellenemezse (ag kesintisi vb.) arayuz gecici trycloudflare linkini gosterir;
        tunel acik oldugu surece 45 sn'de bir yeniden dener, basardiktan sonra da 10 dk'da bir tazeler."""
        last, tick = time.time(), 0
        while proc.poll() is None and self.public == target:
            time.sleep(5)   # O0: 5 sn'de bir bak -> tunel olunce hemen fark et
            tick += 5
            if proc.poll() is not None or self.public != target:
                break
            if tick >= 45 and (not self.published or time.time() - last > 600):
                tick = 0
                self._publish(target)
                last = time.time()
        # O0 bekci: cloudflared kendiliginden oldu (oda hala acik, adres degismedi) -> yeni tunel ac, sabit adresi tazele
        if proc.poll() is not None and self.public == target and self.room:
            log.warning("Kami Oda tuneli kapandi (kod %s); yeniden aciliyor", proc.returncode)
            self.public, self.published = "", False
            self.tunnel_state, self.tunnel_error = "starting", "tünel koptu, yeniden açılıyor"
            time.sleep(3)
            if self.room and not self.public:
                self._open_tunnel()

    def ws_ticket(self, room_id: str, pid: str) -> dict[str, str]:
        """O2: Worker'daki Durable Object sinyal kanali icin imzali bilet. Yalniz odaya kabul edilmis (sifre + yer)
        kimlige verilir; DO, Worker'in SET_KEY'i ile dogrular. Adres her zaman SABIT Worker'dir (sayfa yerelden acilsa da)."""
        try:
            base, key = self.stable()
        except Exception:
            return {}
        if not base or not key:
            return {}
        exp = int(time.time()) + 12 * 3600
        sig = hmac.new(key.encode(), f"{room_id}|{pid}|{exp}".encode(), "sha256").hexdigest()
        ws = re.sub(r"^http", "ws", base.rstrip("/"), flags=re.I)
        return {"wst": f"{exp}.{sig}", "wsu": f"{ws}/{room_id}/ws"}

    def tunnel_alive(self) -> bool:
        t = getattr(self, "tunnel", None)
        return bool(self.public) and t is not None and t.poll() is None

    # ---- cloudflared
    def _ensure_cf(self) -> str:
        if CF_EXE.exists() and CF_EXE.stat().st_size > 1_000_000:
            return str(CF_EXE)
        self.tunnel_state = "installing"
        CF_EXE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CF_EXE.with_suffix(".part")
        req = urllib.request.Request(CF_URL, headers={"User-Agent": "Kami"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            while True:
                b = r.read(1 << 16)
                if not b:
                    break
                f.write(b)
        tmp.replace(CF_EXE)
        return str(CF_EXE)

    def _open_tunnel(self) -> None:
        """O2 (O8): ayni anda tek cloudflared (bekci + 'yeniden bagla' yarisi iki surec aciyordu)."""
        lock = self.__dict__.setdefault("_tun_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            return
        try:
            self._open_tunnel_once()
        finally:
            lock.release()
        if self.tunnel_state == "error" and self.room:   # ag kesintisi: oda acik oldugu surece 10 -> 300 sn arayla tekrar
            n = self.__dict__.get("_tun_fails", 0) + 1
            self._tun_fails = n
            delay = min(300, 10 * 2 ** min(n - 1, 5))
            room_ref = self.room

            def _retry():
                time.sleep(delay)
                if self.room is room_ref and not self.tunnel_alive():
                    log.info("Kami Oda tuneli yeniden deneniyor (%d. deneme)", n + 1)
                    self._open_tunnel()
            threading.Thread(target=_retry, name="kami-tunnel-retry", daemon=True).start()
        elif self.tunnel_state == "on":
            self._tun_fails = 0

    def _open_tunnel_once(self) -> None:
        room_ref = self.room
        try:
            exe = self._ensure_cf()
            self.tunnel_state, self.tunnel_error = "starting", ""
            p = attach(subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NOWIN,
                                 text=True, encoding="utf-8", errors="replace"))
            self.tunnel = p
            deadline = time.time() + 60

            def _stall_guard():   # O1: cloudflared hic satir yazmadan takilirsa 'starting'de sonsuza kalmasin
                time.sleep(62)
                if self.tunnel is p and not self.public and p.poll() is None:
                    log.warning("Kami Oda tuneli 60 sn'de adres vermedi; durduruluyor")
                    try:
                        p.kill()
                    except Exception:
                        pass
            threading.Thread(target=_stall_guard, daemon=True).start()
            for line in p.stdout:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m:
                    if self.room is not room_ref or self.room is None:   # O2 (O8): acilirken oda kapandi -> sahipsiz surec birakma
                        p.kill()
                        if self.tunnel is p:
                            self.tunnel = None
                        return
                    self.public, self.tunnel_state = m.group(0), "on"
                    log.info("Kami Oda tuneli: %s", self.public)
                    self._publish(self.public)
                    break
                if time.time() > deadline:
                    raise RuntimeError("tunel adresi gelmedi")
            else:
                raise RuntimeError("cloudflared kapandi")
            threading.Thread(target=lambda: [None for _ in p.stdout], daemon=True).start()   # ciktiyi bosalt
            threading.Thread(target=self._keep_published, args=(p, self.public), daemon=True).start()
        except Exception as exc:
            self.tunnel_state, self.tunnel_error = "error", str(exc)[:160]
            log.warning("Kami Oda tuneli acilamadi: %s", exc)


def _handler(srv: RoomServer):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _room(self) -> tuple[Room | None, list[str]]:
            seg = self.path.split("?", 1)[0].strip("/").split("/")
            r = srv.room
            if not r or not seg or not secrets.compare_digest(seg[0], r.id):
                return None, seg
            return r, seg[1:]

        def end_headers(self):   # Yalnizca guvenli kokenlere (Kami Player file:// 'null', localhost, Worker/CF tunel) izin ver
            hdrs = getattr(self, "headers", None)
            origin = (hdrs.get("Origin") or "").strip() if hdrs is not None else ""
            if origin and srv.origin_ok(origin, self._via_https()):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Kami-Key, X-Kami-Peer")
            super().end_headers()

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send(self, data: bytes, ctype: str, cache: str = "no-store", code: int = 200,
                  extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            if ctype.startswith("text/html"):   # O0: oda sayfasi baska siteye iframe ile gomulup mikrofon izni tiklatilmasin
                self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
                self.send_header("X-Frame-Options", "SAMEORIGIN")
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(data)

        def _via_https(self) -> bool:
            """Istek Cloudflare (Worker / tunel) uzerinden HTTPS ile mi geldi? (yerel 127.0.0.1 HTTP'de Secure cerez konmaz)"""
            h = self.headers
            return (h.get("X-Forwarded-Proto") or "").lower() == "https" or bool(h.get("Cf-Connecting-Ip"))

        def _json(self, obj: Any, code: int = 200, extra_headers: dict[str, str] | None = None) -> None:
            self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                       code=code, extra_headers=extra_headers)

        def _err(self, code: int) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _ip(self) -> str:
            peer = (self.client_address[0] if self.client_address else "") or ""
            if peer in ("127.0.0.1", "::1"):
                cf = str(self.headers.get("CF-Connecting-IP") or "").strip()
                if cf:
                    return cf
            return peer

        def _cookie(self, name: str) -> str:
            raw = str(self.headers.get("Cookie") or "")
            for part in raw.split(";"):
                ck, sep, cv = part.strip().partition("=")
                if sep and ck == name:
                    return cv.strip()
            return ""

        def _key_ok(self, q: dict | None = None) -> bool:
            if not srv.locked():
                return True
            if srv.room:
                tok = self._cookie(f"kami_room_{srv.room.id}")
                if tok and srv.session_ok(tok):
                    return True
            hdr = str(self.headers.get("X-Kami-Key") or "")[:256]
            return bool(hdr) and srv.key_ok(hdr, self._ip())

        def do_GET(self):
            if self.path.startswith("/c/"):   # Kami Kapsul paylasim linki (oda kimligi gerekmez)
                from urllib.parse import parse_qs, urlsplit
                from app.core import kapsul
                u = urlsplit(self.path)
                try:
                    kapsul.serve(self, u.path.strip("/").split("/")[1:], parse_qs(u.query), srv.room.host_name if srv.room else "")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return
            r, rest = self._room()
            if not r:
                return self._err(404)
            from urllib.parse import parse_qs, urlsplit
            q = parse_qs(urlsplit(self.path).query)
            try:
                if not rest or rest == [""]:
                    # 23.11: s/*.js|css 5 dk onbellekleniyordu; guncellemeden hemen sonra Oda ESKI room.js ile acildi.
                    # Surum etiketi ekle -> her surumde adres degisir, onbellek kendiliginden gecersiz olur.
                    from app.core.extras import APP_VERSION
                    html = (paths.WEB_DIR / "room.html").read_bytes()
                    html = re.sub(rb'((?:src|href)="s/[\w.-]+\.(?:js|css))"', rb'\1?v=' + APP_VERSION.encode() + rb'"', html)
                    self._send(html, MIME[".html"])
                elif rest[0] == "manifest.webmanifest":
                    m = {"name": "Kami Oda", "short_name": "Kami Oda", "start_url": "./", "scope": "./", "display": "standalone",
                         "background_color": "#07060B", "theme_color": "#07060B", "orientation": "any",
                         "icons": [{"src": "s/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                   {"src": "s/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}
                    self._send(json.dumps(m).encode(), "application/manifest+json")
                elif rest[0] == "info":
                    st_ = srv.status()   # O2: istemci ana adres olurse calisan yedege gecebilsin
                    self._json({"host": r.host_name, "id": r.id, "locked": srv.locked(),
                                "addrs": [a for a in (st_.get("url"), st_.get("alt")) if a]})
                elif rest[0] in ("ice", "poll", "sb", "queue") and not self._key_ok(q):
                    return self._json({"ok": False, "error": "password"}, 401)
                elif rest[0] == "sb" and len(rest) == 1:
                    self._json({"sounds": soundboard_list()})
                elif rest[0] == "queue" and len(rest) == 1:
                    self._json({"ok": True, "queue": list(r.media_queue), "qv": r.queue_v})
                elif rest[0] == "sb" and len(rest) == 2:
                    data = soundboard_file(rest[1])
                    if data is None:
                        return self._err(404)
                    ctype = "audio/ogg" if data[:4] == b"OggS" else ("audio/mpeg" if data[:3] == b"ID3" else "audio/wav")
                    self._send(data, ctype, "max-age=86400")
                elif rest[0] == "ice":
                    self._json({"iceServers": srv.ice()})
                elif rest[0] == "poll":
                    pid = (q.get("id") or [""])[0][:40]
                    if not pid_ok(pid):
                        return self._err(400)
                    # O2 (U10): es anahtari baslikta (adres satirinda/ara vekil gunluklerinde gorunmesin); eski istemci icin sorgu yedegi
                    ok_ps, peer_key = r.bind_peer(pid, str(self.headers.get("X-Kami-Peer") or (q.get("ps") or [""])[0])[:64])
                    if not ok_ps:
                        return self._json({"ok": False, "error": "peer_key"}, 403)
                    cid = (q.get("cid") or [""])[0][:48]
                    kind = (q.get("kind") or ["user"])[0][:10]
                    if kind == "stream" and not hmac.compare_digest((self.headers.get("X-Kami-Key") or "").encode(), srv.host_token.encode()):
                        kind = "user"   # O0: "yayin" kimligi (sistem satiri olmadan sessiz katilim) yalniz ev sahibinin Kami'sine
                    if not r.touch(pid, (q.get("name") or ["Misafir"])[0], kind, cid):
                        with r.cv:   # O1b K1: odaya alinmayan kimligin anahtari tutulmaz -> yer acilinca ayni sekme girebilir
                            if pid not in r.peers:
                                r.peer_keys.pop(pid, None)
                        return self._json({"ok": False, "error": "full", "max": MAX_USERS}, 429)
                    try:
                        ack = int((q.get("a") or ["-1"])[0])
                    except ValueError:
                        ack = -1
                    try:
                        since = int((q.get("n") or ["0"])[0] or 0)
                    except ValueError:
                        since = 0
                    res_ = r.poll(pid, since, (q.get("rv") or [""])[0], 20.0, ack)
                    res_["ps"] = peer_key
                    res_.update(srv.ws_ticket(r.id, pid))
                    self._json(res_)
                elif rest[0] == "bridge":
                    from app.core.phone import _BRIDGE_HTML
                    self._send(_BRIDGE_HTML.encode("utf-8"), MIME[".html"])
                elif rest[0] == "deck" and len(rest) == 1:   # v1.31.2: Kami Deck tunel (trycloudflare) uzerinden de
                    from app.core.deck_page import DECK_HTML
                    self._send(DECK_HTML.encode("utf-8"), MIME[".html"])
                elif rest[0] == "portal" and len(rest) == 1:
                    from app.core.phone import _PORTAL_HTML
                    self._send(_PORTAL_HTML.encode("utf-8"), MIME[".html"])
                elif rest == ["portal", "data"]:
                    ph = getattr(srv, "phone_srv", None)
                    if not ph:
                        return self._json({"ok": False, "error": "phone_off"}, 503)
                    ptok = self._cookie("kami_portal")
                    sess_ok = bool(ptok and hasattr(ph, "session_ok") and ph.session_ok(ptok))
                    if not sess_ok:   # O1b K2: tunelde de ortak kilit
                        v_ = _phone_key(ph, str(self.headers.get("X-Kami-Key") or ""), self._ip())
                        if v_:
                            return self._json({"ok": False, "error": "locked" if v_ == 429 else "key"}, v_)
                    eh = None
                    if not sess_ok and hasattr(ph, "issue_session"):
                        eh = {"Set-Cookie": f"kami_portal={ph.issue_session()}; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if self._via_https() else "")}
                    self._json(ph.portal_data(), extra_headers=eh)
                elif rest == ["portal", "file"]:
                    ph = getattr(srv, "phone_srv", None)
                    if not ph:
                        return self._err(503)
                    ptok = self._cookie("kami_portal")
                    sess_ok = bool(ptok and hasattr(ph, "session_ok") and ph.session_ok(ptok))
                    if not sess_ok:
                        v_ = _phone_key(ph, str(self.headers.get("X-Kami-Key") or ""), self._ip())
                        if v_:
                            return self._err(v_)
                    fpath = ph.resolve_portal_file(str((q.get("p") or [""])[0]))
                    if not fpath or not os.path.isfile(fpath):
                        return self._err(404)
                    import mimetypes
                    ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
                    # Dosyanin TAMAMI RAM'e okunmuyor (buyuk videoda bellek sismesi) ve
                    # Range destekleniyor (video sarma/seek + telefonda 206 istegi).
                    fsize = os.path.getsize(fpath)
                    rng = self.headers.get("Range") or ""
                    start, end = 0, max(0, fsize - 1)
                    partial = False
                    if rng.startswith("bytes=") and fsize > 0:
                        try:
                            p1, p2 = rng[6:].split("-", 1)
                            p1s, p2s = p1.strip(), p2.strip()
                            if p1s:
                                start = max(0, min(fsize - 1, int(p1s)))
                                end = max(start, min(fsize - 1, int(p2s))) if p2s else fsize - 1
                                partial = True
                            elif p2s:
                                n = int(p2s)
                                if n > 0:
                                    start = max(0, fsize - n)
                                    end = fsize - 1
                                    partial = True
                        except ValueError:
                            partial, start, end = False, 0, fsize - 1
                    length = 0 if fsize == 0 else max(0, end - start + 1)
                    self.send_response(206 if partial else 200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    if partial:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{fsize}")
                    self.end_headers()
                    with open(fpath, "rb") as fh:
                        fh.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = fh.read(min(65536, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
                elif rest[0] == "s" and len(rest) == 2 and rest[1] in STATIC:
                    f = paths.WEB_DIR / STATIC[rest[1]]
                    self._send(f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"), "max-age=300")
                elif rest[0] == "font" and len(rest) == 2 and re.fullmatch(r"[A-Za-z-]+\.ttf", rest[1]):
                    f = paths.WEB_DIR / "fonts" / rest[1]
                    if not f.exists():
                        return self._err(404)
                    self._send(f.read_bytes(), "font/ttf", "max-age=86400")
                else:
                    self._err(404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_POST(self):
            if self.path.startswith("/c/"):   # Kapsul yorumu
                from urllib.parse import parse_qs, urlsplit
                from app.core import kapsul
                u = urlsplit(self.path)
                n = _clen(self.headers)
                try:
                    body = json.loads(self.rfile.read(min(n, 8000)) or b"{}")
                except ValueError:
                    return self._err(400)
                return kapsul.serve_post(self, u.path.strip("/").split("/")[1:], parse_qs(u.query), body if isinstance(body, dict) else {})
            r, rest = self._room()
            if r and ((len(rest) == 2 and rest[0] in ("deck", "dl")) or rest == ["send"]):   # Deck + uzaktan indirme (tunel)
                ph = getattr(srv, "phone_srv", None)
                if not ph:
                    return self._json({"ok": False, "error": "phone_off"}, 503)
                if not ph._rate_ok():
                    return self._json({"ok": False, "error": "rate"}, 429)
                n = _clen(self.headers)
                if n < 0 or n > 200000:
                    return self._json({"ok": False, "error": "size"}, 413)
                raw = self.rfile.read(n).decode("utf-8", "replace") if n else ""
                given = str(self.headers.get("X-Kami-Key") or "")
                if rest == ["send"]:
                    code, obj = ph.handle_send(raw, self.headers.get("Content-Type") or "", given, self._ip())
                    return self._json(obj, code)
                v_ = _phone_key(ph, given, self._ip())
                if v_:
                    return self._json({"ok": False, "error": "locked" if v_ == 429 else "key"}, v_)
                if not ph.on_deck:
                    return self._json({"ok": False, "error": "deck_off"}, 503)
                try:
                    b = json.loads(raw or "{}")
                except ValueError:
                    b = {}
                b = b if isinstance(b, dict) else {}
                # v2.5.3 GUVENLIK: tunel (internet) uzerinden PC'de keyfi program/klavye calistirma ve dosya silme kapali.
                # Bunlar yalniz ayni agdaki telefondan (phone.py, LAN) kullanilabilir.
                act = str(b.get("a") or b.get("action") or "")
                if rest == ["deck", "save"] or act in ("sys:hotkey", "sys:text") or (
                        act == "sys:open" and not re.match(r"^https?://", str(b.get("arg") or ""), re.I)):
                    return self._json({"ok": False, "error": "lan_only"}, 403)
                if rest[0] == "dl":
                    for k_ in ("delete_file", "delete_files", "files"):
                        if k_ in b:
                            b[k_] = False
                try:
                    code, obj = ph.on_deck("/" + "/".join(rest), b)
                except Exception as exc:
                    log.exception("Deck (tunel)")
                    code, obj = 500, {"ok": False, "error": str(exc)[:120]}
                return self._json(obj, code)
            if not r or len(rest) != 1:
                return self._err(404)
            k = rest[0]
            if k in ("upload", "control"):
                ph = getattr(srv, "phone_srv", None)
                if not ph:
                    return self._json({"ok": False, "error": "phone_off"}, 503)
                if not ph._rate_ok():
                    return self._json({"ok": False, "error": "rate"}, 429)
                v_ = _phone_key(ph, str(self.headers.get("X-Kami-Key") or ""), self._ip())
                if v_:
                    return self._json({"ok": False, "error": "locked" if v_ == 429 else "key"}, v_)
                n = _clen(self.headers)
                max_lim = 32 * 1024 * 1024 if k == "upload" else 200000
                if n <= 0 or n > max_lim:
                    return self._json({"ok": False, "error": "size"}, 413)
                raw_bytes = self.rfile.read(n)
                try:
                    b = json.loads(raw_bytes.decode("utf-8", "replace"))
                    if k == "control":
                        ok = ph.control(int(b.get("id", 0)), str(b.get("action", "")))
                        return self._json({"ok": bool(ok)})
                    import base64
                    fname = f"{int(time.time())}_{safe_upload_name(b.get('name'))}"   # O1b S2
                    data_b64 = str(b.get("data") or "")
                    if "," in data_b64[:80]:
                        data_b64 = data_b64.split(",", 1)[1]
                    inbox = paths.DATA_DIR / "phone_inbox"
                    inbox.mkdir(parents=True, exist_ok=True)
                    dest = inbox / fname
                    dest.write_bytes(base64.b64decode(data_b64))
                    kind = str(b.get("kind") or "snap")
                    if ph.on_upload:
                        ph.on_upload(str(dest), kind)
                    return self._json({"ok": True, "path": str(dest), "kind": kind})
                except Exception as exc:
                    return self._json({"ok": False, "error": str(exc)[:120]}, 400)
            n = _clen(self.headers)
            try:
                body = json.loads(self.rfile.read(min(n, 200000)) or b"{}")
            except ValueError:
                return self._err(400)
            if k == "unlock":
                pw = str((body if isinstance(body, dict) else {}).get("password") or "")[:256]
                if not srv.key_ok(pw, self._ip()):
                    return self._json({"ok": False, "error": "password"}, 401)
                tok = srv.issue_session()
                cookie = f"kami_room_{r.id}={tok}; Path=/{r.id}; HttpOnly; SameSite=Lax" + ("; Secure" if self._via_https() else "")
                return self._json({"ok": True}, extra_headers={"Set-Cookie": cookie})
            pid = str(body.get("id", ""))[:40]
            if not pid_ok(pid):
                return self._err(400)
            if not self._key_ok():
                return self._json({"ok": False, "error": "password"}, 401)
            if not r.peer_ok(pid, str(body.get("ps", ""))[:64]):   # v2.5.3: baskasinin kimligiyle sinyal/ad/ayrilma yok
                return self._json({"ok": False, "error": "peer_key"}, 403)
            if k == "sig":
                return self._json({"ok": r.signal(pid, str(body.get("to", ""))[:40], body.get("data"))})
            if k == "chat":
                p = r.peers.get(pid)
                try:
                    rep = int(body.get("reply") or 0)
                except (TypeError, ValueError):
                    rep = 0
                r.say(p["name"] if p else "Misafir", str(body.get("text", "")), "chat", rep)
            elif k in ("react", "pin"):
                p = r.peers.get(pid)
                try:
                    tn = int(body.get("n") or 0)
                except (TypeError, ValueError):
                    tn = 0
                ok = r.update(tn, p["name"] if p else "Misafir", str(body.get("emoji") or "") if k == "react" else "",
                              bool(body.get("on", True)) if k == "pin" else None)
                return self._json({"ok": ok})
            elif k == "me":
                r.set_me(pid, **{x: body[x] for x in ("muted", "deaf", "sharing", "bg") if x in body})
            elif k == "queue_add":
                p = r.peers.get(pid)
                return self._json(r.queue_add(str(body.get("title") or ""), str(body.get("url") or ""),
                                              p["name"] if p else "Misafir", str(body.get("kind") or "yt")[:16]))
            elif k == "queue_remove":
                return self._json(r.queue_remove(str(body.get("item_id") or "")))
            elif k == "queue_next":
                return self._json(r.queue_next())
            elif k == "stage_react":
                p = r.peers.get(pid)
                r.say(p["name"] if p else "Misafir", str(body.get("emoji") or "🔥")[:8], "stage_rx")
            elif k == "leave":
                r.leave(pid)
            else:
                return self._err(404)
            self._json({"ok": True})

    return H


SERVER = RoomServer()

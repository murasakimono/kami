"""Telefondan gonder (Asama 6c, 05.11 duzeltmesi): iPhone Paylas -> "Kami'ye gonder" Kestirmesi -> ayni agdaki Kami.

- Yerel agda dinler (0.0.0.0:<port>), sadece ozel ag adreslerinden gelen istekleri kabul eder.
- Anahtarli uclar "X-Kami-Key" basligi (Kestirme) ya da govdede "key" alani (tarayici sayfasi) ister.
  Anahtar URL'ye YAZILMAZ; DPAPI ile saklanir (data/phone_key.bin). Sabit zamanli karsilastirma.
- POST /send   govde: JSON (ic ice sozluk/dizi), form, duz metin - HEPSINDE ilk http(s)/magnet linkleri aranir
               (YouTube paylasimi "text" alaninda link vermeyebilir; tum govde taranir). Her istek LOGLANIR
               (anahtar haric: govde turu, alanlar, kisa ozet, sonuc).
               Yanit: Kestirme icin okunur Turkce metin ("Kuyruga eklendi: ..." / "Link bulunamadi: gelen icerik ...").
- GET  /       mobil sayfa: link gonder + baglanti testi + indirme durumu ekrani.
- GET  /test   anahtarsiz baglanti testi (tarayicidan acilir): "Kami'ye ulasildi".
- GET  /status anahtarli: aktif/son indirmeler (ad, yuzde, hiz). POST /control {id, action: pause|resume}.
Dakikada en fazla 60 istek; govde en fazla 64 KB.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs

from app.core.net import content_length, safe_upload_name

log = logging.getLogger(__name__)

MAX_BODY = 64 * 1024
LINK_RE = re.compile(r"""(?:https?://|magnet:\?)[^\s<>"'`{}|\\^\[\]]+""", re.I)

PAGE = """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Kami</title>
<style>body{font:16px -apple-system,system-ui,sans-serif;background:#15111C;color:#E7E2EF;margin:0;padding:18px}
h1{font-size:20px;color:#9D6BFF;margin:4px 0 12px}h2{font-size:16px;color:#C9B3FF;margin:22px 0 8px}
textarea,input{width:100%;box-sizing:border-box;font:inherit;padding:10px;border-radius:8px;border:1px solid #2A2236;
background:#0D0A12;color:inherit;margin:6px 0 10px}button{width:100%;padding:12px;border:0;border-radius:8px;
background:#7C4DFF;color:#fff;font:600 16px inherit;margin-bottom:8px}button.g{background:#1D1727;color:#C9B3FF}
.r{margin:6px 0 4px;min-height:1.2em}.it{background:#1D1727;border-radius:8px;padding:10px;margin:6px 0}
.it b{display:block;font-size:14px;word-break:break-all}.bar{height:5px;background:#2A2236;border-radius:3px;margin:6px 0}
.bar i{display:block;height:100%;background:#9D6BFF;border-radius:3px}.it small{color:#9A91AB}
.it button{width:auto;padding:6px 12px;font-size:13px;margin:6px 0 0}</style></head><body>
<h1>Kami'ye gönder</h1><form id="f"><textarea id="t" rows="3" placeholder="Linki yapıştır"></textarea>
<input id="k" type="password" autocomplete="off" placeholder="Anahtar (Kami > Ayarlar > Telefon)">
<button>Gönder</button></form><div class="r" id="r"></div>
<button class="g" id="tb">Bağlantı testi</button><div class="r" id="tr"></div>
<h2>İndirme durumu</h2><div id="st"><small>Anahtarı girince görünür.</small></div>
<script>const $=(i)=>document.getElementById(i),k=$('k');k.value=localStorage.kamiKey||'';
const H=()=>({'Content-Type':'application/json','X-Kami-Key':k.value,'Accept':'application/json'});
const esc=(s)=>String(s).replace(/[&<>"]/g,(c)=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
$('f').onsubmit=async(e)=>{e.preventDefault();localStorage.kamiKey=k.value;
const r=await fetch('/send',{method:'POST',headers:H(),body:JSON.stringify({text:$('t').value})}).then(x=>x.json()).catch(()=>({message:'✕ Kami\\'ye bağlanılamadı'}));
$('r').textContent=r.message||'';if(r.ok){$('t').value='';load();}};
$('tb').onclick=async()=>{$('tr').textContent='…';const t0=Date.now();
const r=await fetch('/test',{headers:{'Accept':'application/json'}}).then(x=>x.json()).catch(()=>null);
$('tr').textContent=r?('✓ Kami\\'ye ulaşıldı ('+r.host+', '+(Date.now()-t0)+' ms)'):'✕ Ulaşılamadı';};
async function load(){if(!k.value)return;localStorage.kamiKey=k.value;
const r=await fetch('/status',{headers:H()}).then(x=>x.json()).catch(()=>null);
if(!r||!r.ok){$('st').innerHTML='<small>'+esc(r&&r.message||'Durum alınamadı')+'</small>';return;}
$('st').innerHTML=r.items.length?r.items.map(d=>'<div class="it"><b>'+esc(d.name)+'</b><div class="bar"><i style="width:'+d.percent+'%"></i></div><small>'+esc(d.label)+'</small>'+
(d.can_pause?'<button data-a="pause" data-i="'+d.id+'">Duraklat</button>':'')+(d.can_resume?'<button data-a="resume" data-i="'+d.id+'">Devam</button>':'')+'</div>').join(''):'<small>Şu an indirme yok.</small>';}
$('st').onclick=async(e)=>{const b=e.target.closest('button');if(!b)return;
await fetch('/control',{method:'POST',headers:H(),body:JSON.stringify({id:+b.dataset.i,action:b.dataset.a})});load();};
k.onchange=load;load();setInterval(load,3000);</script>
</body></html>"""


def lan_ip() -> str:
    """Varsayilan rota arayuzunun yerel IP'si (paket gonderilmez: UDP connect sadece rota secer)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))   # TEST-NET-1, ulasilmaz; sadece kaynak adresi icin
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def lan_ips() -> list[str]:
    """Bilgisayarin TUM ozel IPv4 adresleri (Ethernet + Wi-Fi); varsayilan rota adresi once."""
    out = [lan_ip()]
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in out:
                out.append(ip)
    except OSError:
        pass
    keep = []
    for ip in out:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback and not a.is_link_local:
            keep.append(ip)
    return keep or ["127.0.0.1"]


def new_key() -> str:
    return secrets.token_urlsafe(18)


def find_links(body: Any, raw: str = "") -> list[str]:
    """Govdenin TAMAMINDA (ic ice JSON, dizi, form, duz metin) linkleri sirayla bulur; 'key' alani atlanir."""
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if str(k).lower() not in ("key", "x-kami-key"):
                    walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif v is not None:
            for m in LINK_RE.finditer(str(v)):
                found.append(m.group(0).rstrip(".,;:!?)»”’"))

    walk(body)
    if not found and raw:   # govde cozulemediyse ham metin
        walk(raw)
    return list(dict.fromkeys(found))


_FMT = {"mp4": "mp4", "video": "mp4", "mp3": "mp3", "ses": "mp3", "audio": "mp3", "muzik": "mp3", "müzik": "mp3",
        "sor": "ask", "ask": "ask", "seç": "ask", "sec": "ask"}


def find_format(body: Any) -> str:
    """Govdedeki istege bagli "format" alani -> mp4 | mp3 | ask ('' = yok)."""
    if isinstance(body, dict):
        for k, v in body.items():
            if str(k).lower() in ("format", "bicim", "biçim", "tur", "tür"):
                return _FMT.get(str(v).strip().lower(), "")
    return ""


def describe(body: Any, ctype: str, n: int) -> str:
    """Log + hata mesaji icin govde ozeti (anahtar gizli)."""
    def red(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: ("***" if str(k).lower() in ("key", "x-kami-key") else red(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [red(x) for x in v[:5]]
        s = str(v)
        return s if len(s) <= 80 else s[:80] + "…"
    kind = type(body).__name__
    keys = list(body.keys())[:8] if isinstance(body, dict) else []
    return f"tür={ctype or '-'} boyut={n} gövde={kind} alanlar={keys} özet={json.dumps(red(body), ensure_ascii=False)[:200]}"


class PhoneServer:
    def __init__(self, port: int, key: Callable[[], str], on_text: Callable[[str], Any],
                 status: Callable[[], list[dict[str, Any]]] = lambda: [],
                 control: Callable[[int, str], bool] = lambda i, a: False) -> None:
        self.port = port
        self.key = key
        self.on_text = on_text            # metin -> eklenen link sayisi (int) ya da {added, links}
        self.status = status
        self.control = control
        self.on_upload: Callable[[str, str], None] | None = None
        self.on_deck: Callable[[str, dict], tuple[int, dict]] | None = None   # v1.28 Kami Deck + uzaktan indirme
        self._srv: ThreadingHTTPServer | None = None
        self._hits: list[float] = []
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self.last: dict[str, Any] = {}    # son /send (Ayarlar'da gosterilir)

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

    @property
    def running(self) -> bool:
        return self._srv is not None

    def deck_rate_ok(self, ip: str) -> bool:
        """O0: /deck/* ve /dl/* icin ayri sinir (3 sn yoklama + tuslar ~30/dk; 240/dk ustu kotuye kullanim)."""
        now = time.monotonic()
        with self._lock:
            hits = [t for t in getattr(self, "_deck_hits", {}).get(ip, []) if now - t < 60]
            if len(hits) >= 240:
                return False
            hits.append(now)
            self._deck_hits = {**getattr(self, "_deck_hits", {}), ip: hits}
            return True

    def key_locked(self, ip: str) -> bool:
        """O0: 10 hatali anahtar denemesinden sonra o adres 5 dk kilitlenir (kaba kuvvet)."""
        now = time.monotonic()
        with self._lock:
            bad = [t for t in getattr(self, "_bad_keys", {}).get(ip, []) if now - t < 300]
            self._bad_keys = {**getattr(self, "_bad_keys", {}), ip: bad}
            return len(bad) >= 10

    def key_failed(self, ip: str) -> None:
        with self._lock:
            d = getattr(self, "_bad_keys", {})
            d.setdefault(ip, []).append(time.monotonic())
            self._bad_keys = d
        log.warning("Telefon: hatali anahtar ip=%s", ip)

    def check_key(self, given: str, ip: str) -> int:
        """O1b K2: X-Kami-Key isteyen TUM uclar (LAN + tunel) icin ortak kapi. 0 = gecerli, 401 = hatali, 429 = kilitli.
        Hatali deneme sayilir; 10 hatadan sonra o adres 5 dk kilitlenir (eskiden yalniz LAN /deck ve /dl'de vardi)."""
        if self.key_locked(ip):
            return 429
        exp = self.key()
        if exp and hmac.compare_digest(str(given or "").encode(), exp.encode()):
            return 0
        self.key_failed(ip)
        return 401

    def _rate_ok(self) -> bool:
        now = time.monotonic()
        with self._lock:
            self._hits = [t for t in self._hits if now - t < 60]
            if len(self._hits) >= 60:
                return False
            self._hits.append(now)
            return True

    def handle_send(self, raw: str, ctype: str, header_key: str, client: str) -> tuple[int, dict[str, Any]]:
        """/send mantigi (HTTP'den bagimsiz, test edilebilir). -> (kod, yanit)"""
        ctype = (ctype or "").lower()
        body: Any
        if "json" in ctype or raw.lstrip()[:1] in ("{", "["):
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"text": raw}
        elif "form" in ctype:
            body = {k: v[0] if len(v) == 1 else v for k, v in parse_qs(raw).items()}
        else:
            body = {"text": raw}   # Kestirme "Dosya"/duz metin olarak da gonderebilir
        desc = describe(body, ctype, len(raw))
        given = header_key or (str(body.get("key") or "") if isinstance(body, dict) else "")
        verdict = self.check_key(given, client)
        if verdict == 429:
            return 429, {"ok": False, "error": "locked", "message": "✕ Çok fazla hatalı deneme, 5 dk bekle."}
        if verdict:
            log.warning("Telefon /send REDDEDILDI (anahtar hatali/eksik) ip=%s %s", client, desc)
            self.last = {"t": time.time(), "ok": False, "error": "key", "ip": client}
            return 401, {"ok": False, "error": "key",
                         "message": "✕ Anahtar yanlış ya da eksik. Kestirme'de üstbilgi adı X-Kami-Key olmalı, "
                                    "değeri Kami > Ayarlar > Telefon'daki anahtar."}
        links = find_links(body, raw)
        if not links:
            log.warning("Telefon /send: link YOK ip=%s %s", client, desc)
            self.last = {"t": time.time(), "ok": False, "error": "no_link", "ip": client, "desc": desc}
            preview = desc.split("özet=", 1)[-1][:120]
            return 200, {"ok": False, "added": 0, "error": "no_link",
                         "message": f"✕ Link bulunamadı: gelen içerik {preview}. Kestirme'ye \"Girdideki URL'leri Al\" "
                                    "adımını ekleyip gövdeye o URL'leri koy."}
        fmt = find_format(body)
        try:
            res = self.on_text("\n".join(links), fmt)
        except Exception:
            log.exception("Telefondan gelen link eklenemedi")
            return 500, {"ok": False, "error": "internal", "message": "✕ Kami linki ekleyemedi (log'a bak)."}
        added = int(res.get("added", 0)) if isinstance(res, dict) else int(res or 0)
        log.info("Telefon /send: ip=%s %s linkler=%s eklendi=%d", client, desc, links[:3], added)
        self.last = {"t": time.time(), "ok": added > 0, "ip": client, "added": added, "link": links[0]}
        if not added:
            return 200, {"ok": False, "added": 0, "error": "not_added",
                         "message": f"✕ Link eklenemedi: {links[0][:120]}"}
        names = (res.get("names") if isinstance(res, dict) else None) or links
        more = f" (+{added - 1})" if added > 1 else ""
        if isinstance(res, dict) and res.get("asked"):
            return 200, {"ok": True, "added": added, "error": "", "asked": True,
                         "message": f"✓ Kami'de MP4/MP3 seçim penceresi açıldı: {names[0][:120]}{more}"}
        tag = {"mp3": " (MP3)", "mp4": " (MP4)"}.get(fmt, "")
        return 200, {"ok": True, "added": added, "error": "",
                     "message": f"✓ Kuyruğa eklendi{tag}: {names[0][:120]}{more}"}

    def start(self) -> bool:
        if self._srv:
            return True
        outer = self

        class H(BaseHTTPRequestHandler):
            server_version = "Kami"
            sys_version = ""

            def log_message(self, fmt, *args):   # erisim logu yazma (anahtar basliklari vb.)
                pass

            def _allowed(self) -> bool:
                try:
                    ip = ipaddress.ip_address(self.client_address[0])
                except ValueError:
                    return False
                return ip.is_private or ip.is_loopback or ip.is_link_local

            def _wants_text(self) -> bool:
                """Kestirmeler okunur metin gostersin: tarayici/fetch JSON ister, Kestirme genelde istemez."""
                acc = (self.headers.get("Accept") or "").lower()
                ua = (self.headers.get("User-Agent") or "")
                return "json" not in acc and "Safari" not in ua and "Mozilla" not in ua

            def _send(self, code: int, obj: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
                if self._wants_text() and "message" in obj:
                    data, ctype = str(obj["message"]).encode(), "text/plain; charset=utf-8"
                else:
                    data, ctype = json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8"
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                for hk, hv in (extra_headers or {}).items():
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(data)

            def _portal_cookie(self) -> str:
                raw = str(self.headers.get("Cookie") or "")
                for part in raw.split(";"):
                    ck, sep, cv = part.strip().partition("=")
                    if sep and ck == "kami_portal":
                        return cv.strip()
                return ""

            def _key_ok(self) -> bool:
                tok = self._portal_cookie()
                if tok and outer.session_ok(tok):
                    return True
                return outer.check_key(str(self.headers.get("X-Kami-Key") or ""), self.client_address[0]) == 0

            def _html(self, html: str) -> None:
                data = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if not self._allowed():
                    return self._send(403, {"ok": False, "error": "forbidden", "message": "✕ Sadece yerel ağ."})
                path = self.path.split("?")[0]
                if path == "/":
                    return self._html(PAGE)
                if path in ("/test", "/send"):   # tarayicidan acilinca baglanti testi
                    log.info("Telefon baglanti testi: ip=%s yol=%s", self.client_address[0], path)
                    info = {"ok": True, "host": socket.gethostname(), "time": time.strftime("%H:%M:%S"),
                            "message": f"✓ Kami'ye ulaşıldı ({socket.gethostname()}, {time.strftime('%H:%M:%S')})."
                                       " Link göndermek için POST /send kullan."}
                    if "json" in (self.headers.get("Accept") or "").lower():
                        return self._send(200, info)
                    return self._html(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                                      f"<body style='font:18px system-ui;background:#15111C;color:#E7E2EF;padding:20px'>"
                                      f"<h2 style='color:#9D6BFF'>{info['message']}</h2><p><a style='color:#C9B3FF' href='/'>"
                                      f"Gönderme sayfası + indirme durumu</a></p>")
                if path == "/bridge":
                    return self._html(_BRIDGE_HTML)
                if path == "/deck":
                    from app.core.deck_page import DECK_HTML
                    return self._html(DECK_HTML)
                if path == "/portal":
                    return self._html(outer.render_portal_html())
                if path == "/portal/data":
                    if not self._key_ok():
                        return self._send(401, {"ok": False, "error": "key"})
                    eh = None
                    if not outer.session_ok(self._portal_cookie()):
                        tok = outer.issue_session()
                        eh = {"Set-Cookie": f"kami_portal={tok}; Path=/; HttpOnly; SameSite=Lax"}
                    return self._send(200, outer.portal_data(), extra_headers=eh)
                if path == "/portal/file":
                    if not self._key_ok():
                        return self._send(401, {"ok": False, "error": "key"})
                    q = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    fpath = outer.resolve_portal_file(str((q.get("p") or [""])[0]))
                    if not fpath or not os.path.isfile(fpath):
                        return self._send(404, {"ok": False, "error": "not_found"})
                    import mimetypes
                    ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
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
                    if partial:
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{end}/{fsize}")
                    else:
                        self.send_response(200)
                    length = 0 if fsize == 0 else max(0, end - start + 1)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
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
                    return
                if path == "/status":
                    if not self._key_ok():
                        return self._send(401, {"ok": False, "error": "key", "message": "Anahtar yanlış ya da eksik."})
                    try:
                        items = outer.status()
                    except Exception:
                        log.exception("Telefon durum")
                        items = []
                    return self._send(200, {"ok": True, "items": items})
                return self._send(404, {"ok": False, "message": "✕ Böyle bir adres yok."})

            def do_POST(self):
                client = self.client_address[0]
                if not self._allowed():
                    log.warning("Telefon: yerel ag disi istek reddedildi ip=%s", client)
                    return self._send(403, {"ok": False, "error": "forbidden", "message": "✕ Sadece yerel ağ."})
                path = self.path.split("?")[0]
                if path.startswith(("/deck/", "/dl/")) and outer.on_deck:
                    if outer.key_locked(client):
                        return self._send(429, {"ok": False, "error": "locked", "message": "✕ Çok fazla hatalı deneme, 5 dk bekle."})
                    if not outer.deck_rate_ok(client):
                        return self._send(429, {"ok": False, "error": "rate", "message": "✕ Çok sık istek, biraz bekle."})
                    if not self._key_ok():   # hatali deneme check_key icinde sayilir
                        return self._send(401, {"ok": False, "error": "key"})
                    n = content_length(self.headers)
                    if n < 0 or n > MAX_BODY:
                        return self._send(413, {"ok": False, "error": "size"})
                    try:
                        b = json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}") if n else {}
                    except ValueError:
                        b = {}
                    try:
                        code, obj = outer.on_deck(path, b if isinstance(b, dict) else {})
                    except Exception as exc:
                        log.exception("Deck %s", path)
                        code, obj = 500, {"ok": False, "error": str(exc)[:120]}
                    return self._send(code, obj)
                if path not in ("/send", "/control", "/upload"):
                    return self._send(404, {"ok": False, "message": "✕ Böyle bir adres yok."})
                if not outer._rate_ok():
                    return self._send(429, {"ok": False, "error": "rate", "message": "✕ Çok sık istek, biraz bekle."})
                n = content_length(self.headers)
                max_lim = 32 * 1024 * 1024 if path == "/upload" else MAX_BODY
                if n <= 0 or n > max_lim:
                    log.warning("Telefon %s: gecersiz govde boyutu %s ip=%s", path, n, client)
                    return self._send(413, {"ok": False, "error": "size",
                                            "message": "✕ Gövde boş ya da çok büyük."})
                if path == "/upload":
                    if not self._key_ok():
                        return self._send(401, {"ok": False, "error": "key"})
                    import base64
                    from app import paths
                    raw_bytes = self.rfile.read(n)
                    try:
                        b = json.loads(raw_bytes.decode("utf-8", "replace"))
                        fname = f"{int(time.time())}_{safe_upload_name(b.get('name'))}"   # O1b S2
                        data_b64 = str(b.get("data") or "")
                        if "," in data_b64[:80]:
                            data_b64 = data_b64.split(",", 1)[1]
                        blob = base64.b64decode(data_b64)
                        inbox = paths.DATA_DIR / "phone_inbox"
                        inbox.mkdir(parents=True, exist_ok=True)
                        dest = inbox / fname
                        dest.write_bytes(blob)
                        kind = str(b.get("kind") or "snap")
                        if outer.on_upload:
                            outer.on_upload(str(dest), kind)
                        return self._send(200, {"ok": True, "path": str(dest), "kind": kind})
                    except Exception as exc:
                        return self._send(400, {"ok": False, "error": str(exc)[:120]})
                raw = self.rfile.read(n).decode("utf-8", "replace")
                if path == "/control":
                    if not self._key_ok():
                        return self._send(401, {"ok": False, "error": "key"})
                    try:
                        b = json.loads(raw)
                        ok = outer.control(int(b.get("id")), str(b.get("action")))
                    except (ValueError, TypeError, AttributeError):
                        ok = False
                    return self._send(200, {"ok": bool(ok)})
                code, obj = outer.handle_send(raw, self.headers.get("Content-Type") or "",
                                              str(self.headers.get("X-Kami-Key") or ""), client)
                return self._send(code, obj)

        try:
            from app.core.net import ExclusiveHTTPServer
            self._srv = ExclusiveHTTPServer.make(("0.0.0.0", self.port), H)
        except OSError as exc:
            log.warning("Telefon sunucusu acilamadi (port %s): %s", self.port, exc)
            self._srv = None
            return False
        self._srv.daemon_threads = True
        threading.Thread(target=self._srv.serve_forever, name="kami-phone", daemon=True).start()
        log.info("Telefondan gonder: %s port %s dinleniyor", ", ".join(lan_ips()), self.port)
        return True

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None

    def portal_data(self) -> dict[str, Any]:
        """Kami 2.0 D14: Jellyfin/Stremio tarzi 'Kaldigin Yerden Devam Et' (Continue Watching & Reading) verisi."""
        books: list[dict[str, Any]] = []
        videos: list[dict[str, Any]] = []
        try:
            from app.core import reader
            for b in reader.recent(15):
                cnt = max(1, int(b.get("count") or 1))
                pg = int(b.get("page") or 0)
                books.append({
                    "title": b.get("title") or os.path.basename(b.get("path", "")),
                    "path": b.get("path", ""),
                    "page": pg + 1,
                    "count": cnt,
                    "pct": min(100, int(round(((pg + 1) / cnt) * 100))),
                })
        except Exception:
            pass
        try:
            seen_paths: set[str] = set()
            def _push_media(mid: Any, name: str, path: str, pct: Any, label: str) -> None:
                ap = os.path.abspath(str(path or "")) if path else ""
                key = os.path.normcase(ap) if ap else f"id:{mid}:{name}"
                if key in seen_paths:
                    return
                seen_paths.add(key)
                videos.append({
                    "id": mid,
                    "name": name,
                    "path": ap if (ap and os.path.isfile(ap)) else "",
                    "pct": pct,
                    "label": label,
                })

            recent_fn = getattr(self, "recent_media", None)
            if callable(recent_fn):
                for m in (recent_fn() or [])[:15]:
                    nm = str(m.get("name") or "")
                    if nm:
                        _push_media(m.get("id"), nm, str(m.get("path") or ""), m.get("pct", 0), m.get("label", "Son oynatılan"))

            items = self.status() or []
            for it in items[:20]:
                nm = str(it.get("name") or "")
                pt = str(it.get("path") or "")
                if (nm or pt).lower().endswith((".mp4", ".mkv", ".webm", ".mov", ".avi", ".mp3", ".flac", ".m4a", ".wav")):
                    _push_media(it.get("id"), nm or os.path.basename(pt), pt, it.get("percent", 100), it.get("label", ""))
        except Exception:
            pass
        return {"ok": True, "books": books, "media": videos}

    def resolve_portal_file(self, req_path: str) -> str:
        """Yalnizca portal_data icindeki aktif kitap veya medya dosyalarinin akisina izin verir (path traversal korumasi)."""
        target = os.path.abspath(str(req_path or ""))
        if not target or not os.path.isfile(target):
            return ""
        data = self.portal_data()
        allowed: set[str] = set()
        for b in data.get("books") or []:
            if b.get("path"):
                allowed.add(os.path.abspath(str(b["path"])))
        for m in data.get("media") or []:
            if m.get("path"):
                allowed.add(os.path.abspath(str(m["path"])))
        return target if target in allowed else ""

    def render_portal_html(self) -> str:
        return _PORTAL_HTML


_BRIDGE_HTML = """<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kami Booth / Pad / Snap</title>
<style>
body{margin:0;background:#0e0b16;color:#f2ecff;font:15px system-ui;padding:16px}
h2{color:#c4b5fd;margin:0 0 12px}
.card{background:#171224;border:1px solid #352754;padding:14px;margin-bottom:14px;border-radius:8px}
button,input,textarea{font:inherit;border-radius:6px;border:1px solid #3d2e60;background:#0b0812;color:#fff;padding:10px 12px}
button{background:#7c4dff;border-color:#9d6bff;cursor:pointer;font-weight:600}
.pad{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:8px}
.pad button{padding:14px 6px;font-size:13px;background:#221a36}
</style></head><body>
<h2>Kami Mobil Köprü (Booth · Pad · Snap)</h2>
<div class="card"><strong>Anahtar</strong><br><input id="key" placeholder="X-Kami-Key" style="width:100%;box-sizing:border-box;margin-top:6px"></div>
<div class="card"><strong>🎙 Kami Booth (Ses Kaydı + Prompter)</strong>
<textarea id="prompter" rows="3" placeholder="Sözlerini buraya yapıştır..." style="width:100%;box-sizing:border-box;margin:8px 0"></textarea>
<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<button id="recBtn" style="display:none">Canlı Kayıt (48kHz)</button>
<input id="boothIn" type="file" accept="audio/*" capture> <span id="recSt"></span></div></div>
<div class="card"><strong>📷 Kami Snap (Fotoğrafı PC'ye Gönder)</strong><br>
<input id="snapIn" type="file" accept="image/*" capture="environment" style="margin-top:8px"></div>
<div class="card"><strong>🎛 Kami Pad (Hızlı Kısayollar)</strong>
<div class="pad">
<button onclick="padAct('rec_toggle')">🎥 Kayıt</button>
<button onclick="padAct('rec_replay')">⏱ 30sn Klip</button>
<button onclick="padAct('studio')">🎬 Studio</button>
<button onclick="padAct('picture')">🖼 Picture</button>
</div><div id="padSt" style="margin-top:6px;font-size:13px;color:#2ee6a6"></div>
<a id="deckGo" href="deck" style="display:block;margin-top:10px;color:#C9B3FF">🎛 Kami Deck: özelleştirilebilir tuşlar + uzaktan indirme yönetimi →</a>
<a id="portalGo" href="portal" style="display:block;margin-top:8px;color:#2EE6A6">🍿 Kaldığın Yerden Devam Et (iPhone / iPad Medya &amp; Okuma Portalı) →</a></div>
<script>
const kEl=document.getElementById('key');
kEl.value=localStorage.getItem('kamiKey')||'';
kEl.oninput=()=>{localStorage.setItem('kamiKey',kEl.value.trim());};
async function uploadBlob(name,kind,blob){
  const r=new FileReader();
  r.onload=async()=>{
    const res=await fetch('upload',{method:'POST',headers:{'Content-Type':'application/json','X-Kami-Key':kEl.value.trim()},
      body:JSON.stringify({name,kind,data:r.result})});
    const j=await res.json();
    document.getElementById('recSt').textContent=j.ok?'Gönderildi ✓':(j.error||'Hata');
  };
  r.readAsDataURL(blob);
}
document.getElementById('snapIn').onchange=(e)=>{const f=e.target.files[0];if(f)uploadBlob(f.name,'snap',f);};
document.getElementById('boothIn').onchange=(e)=>{const f=e.target.files[0];if(f)uploadBlob(f.name,'booth',f);};
if(window.isSecureContext&&navigator.mediaDevices&&navigator.mediaDevices.getUserMedia){
  const rb=document.getElementById('recBtn'); rb.style.display='inline-block';
  let mr=null,chunks=[];
  rb.onclick=async()=>{
    if(mr&&mr.state==='recording'){mr.stop();rb.textContent='Canlı Kayıt (48kHz)';return;}
    const st=await navigator.mediaDevices.getUserMedia({audio:{sampleRate:48000,channelCount:1}});
    mr=new MediaRecorder(st); chunks=[];
    mr.ondataavailable=e=>chunks.push(e.data);
    mr.onstop=()=>{st.getTracks().forEach(t=>t.stop());uploadBlob('booth_'+Date.now()+'.webm','booth',new Blob(chunks,{type:'audio/webm'}));};
    mr.start(); rb.textContent='Durdur ve Gönder';
  };
}
async function padAct(a){
  const res=await fetch('control',{method:'POST',headers:{'Content-Type':'application/json','X-Kami-Key':kEl.value.trim()},
    body:JSON.stringify({id:0,action:'pad:'+a})});
  const j=await res.json().catch(()=>({}));
  document.getElementById('padSt').textContent=j.ok?('Tetiklendi: '+a):('Hata: '+(j.error||res.status));
}
</script></body></html>"""

_PORTAL_HTML = """<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kami Portal — Kaldığın Yerden Devam Et</title>
<style>
body{margin:0;background:#09070F;color:#EDE9F6;font:15px system-ui,-apple-system,sans-serif;padding:18px}
h1{font-size:20px;color:#2EE6A6;margin:0 0 6px}
h2{font-size:15px;color:#C4B5FD;margin:18px 0 8px;text-transform:uppercase;letter-spacing:.05em}
.card{background:#141022;border:1px solid #2D2246;border-radius:12px;padding:12px 14px;margin-bottom:10px}
.bar{height:5px;background:#251C3A;border-radius:99px;overflow:hidden;margin:7px 0}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#9D6BFF,#2EE6A6)}
input,button,a.btn{font:inherit;border-radius:8px;border:1px solid #352754;background:#0D0A14;color:#fff;padding:8px 12px;text-decoration:none;display:inline-block}
button,a.btn.pri{background:#7C4DFF;border-color:#9D6BFF;font-weight:600;cursor:pointer}
.acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
</style></head><body>
<h1>🍿 Kami Portal — Kaldığın Yerden Devam Et</h1>
<p style="color:#9A90AB;font-size:13px;margin:0 0 12px">PC'deki Kami Player ve Kami Reader oturumların iPhone / iPad Safari ile senkron.</p>
<div class="card" style="display:flex;gap:8px">
  <input id="k" placeholder="X-Kami-Key (Kami > Ayarlar > Telefon)" style="flex:1;min-width:0">
  <button id="goBtn">Bağlan</button>
</div>
<div id="stMsg" style="font-size:12.5px;color:#F5B94A;margin-bottom:8px"></div>
<h2>📖 Okumaya Devam Et (Kami Reader)</h2>
<div id="books"><small style="color:#9A90AB">Yükleniyor…</small></div>
<h2>🎬 İzlemeye / Dinlemeye Devam Et (Kami Player)</h2>
<div id="media"><small style="color:#9A90AB">Yükleniyor…</small></div>
<script>
const kEl=document.getElementById('k'),stMsg=document.getElementById('stMsg');
kEl.value=localStorage.getItem('kamiKey')||'';
const esc=(s)=>String(s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const basePrefix=location.pathname.replace(/\\/+$/,'').replace(/\\/portal$/,'');
async function load(){
  const kv=kEl.value.trim();
  if(kv)localStorage.setItem('kamiKey',kv);
  const url=(basePrefix?basePrefix+'/portal/data':'portal/data');
  const hdr=kv?{'X-Kami-Key':kv}:{};
  const r=await fetch(url,{credentials:'same-origin',headers:hdr}).then(x=>x.json()).catch((e)=>({ok:false,error:String(e)}));
  if(!r||!r.ok){
    stMsg.textContent=r?.error==='key'||r?.error==='password'?'Lütfen Kami > Ayarlar > Telefon bölümündeki anahtarı gir.':'Kami PC sunucusuna ulaşılamadı.';
    return;
  }
  stMsg.textContent='';
  const fileBase=(basePrefix?basePrefix+'/portal/file':'portal/file');
  document.getElementById('books').innerHTML=(r.books||[]).map(b=>{
    const fUrl=b.path?(fileBase+'?p='+encodeURIComponent(b.path)+'#page='+b.page):'';
    return `<div class="card"><b>${esc(b.title)}</b><div class="bar"><i style="width:${b.pct}%"></i></div><small style="color:#2EE6A6">Sayfa ${b.page} / ${b.count} (%${b.pct})</small>${fUrl?`<div class="acts"><a class="btn pri" href="${fUrl}" target="_blank">📱 Safari'de Oku (S.${b.page})</a></div>`:''}</div>`;
  }).join('')||'<small style="color:#9A90AB">Henüz açık belge yok.</small>';
  document.getElementById('media').innerHTML=(r.media||[]).map(m=>{
    const fUrl=m.path?(fileBase+'?p='+encodeURIComponent(m.path)):'';
    return `<div class="card"><b>${esc(m.name)}</b><div class="bar"><i style="width:${m.pct}%"></i></div><small style="color:#C4B5FD">${esc(m.label||'Hazır')}</small>${fUrl?`<div class="acts"><a class="btn pri" href="${fUrl}" target="_blank">▶ Safari'de Oynat</a></div>`:''}</div>`;
  }).join('')||'<small style="color:#9A90AB">Henüz medya kaydı yok.</small>';
}
document.getElementById('goBtn').onclick=load;
kEl.onchange=load;load();setInterval(load,6000);
</script></body></html>"""

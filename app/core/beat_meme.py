"""Kami Beat B8b: meme ses paleti — yerel kitaplik (etiketli, aranabilir, lisansi gorunur), zaman cizelgesine
surukle-birak, lisansi guvenli kaynaklar.

Kitaplik: DATA_DIR/beat_meme/  index.json + files/<id>.wav (48 kHz stereo; kopyalanir/donusturulur, kullanicinin
kaynak dosyasi DEGISMEZ). Oge: {id, name, tags[], source, license, license_url, author, url, duration, path, added}.
Kaynaklar ve lisans
  - own        "Kendi dosyam" (kullanicinin kendi kaydi/dosyasi; sorumluluk kullanicida, Kami paketlemez)
  - synth      "Kami sentezi (CC0)" — numpy ile uretilir: air_horn, vinyl_scratch, boom, whoosh, laser, riser, impact
  - freesound  YALNIZ "Creative Commons 0" (arama filtresi + sonuc ikinci kez dogrulanir); API anahtari kullanicinin,
               DPAPI ile saklanir (DATA_DIR/beat_meme/freesound.key) — koda/commit'e/gunluge YAZILMAZ. Onizleme (HQ mp3)
               indirilir (orijinal dosya OAuth2 ister).
  - openverse  YALNIZ license cc0 | pdm (kamu mali); anahtarsiz.
  CC0 / kamu mali disinda bir sonuc eklenmek istenirse 'license' hatasi (reddedilir). Telifli ses paketlenmez:
  kitaplik bos gelir, ogeler kullanicinin makinesinde olusur.
Ag: requests (zaman asimi, boyut siniri MAX_BYTES). Testlerde _http (get_json / get_bytes) mock'lanir.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

SR = 48000
MAX_ITEMS = 2000
MAX_BYTES = 20 * 1024 * 1024
MAX_SEC = 30.0
SYNTH_KINDS = {"air_horn": "Air horn", "vinyl_scratch": "Vinil scratch", "boom": "Boom", "whoosh": "Whoosh",
               "laser": "Lazer", "riser": "Riser", "impact": "Impact"}
LICENSES = {"own": "Kendi dosyam", "synth": "Kami sentezi (CC0)", "cc0": "CC0 1.0 (kamu malı adanmış)",
            "pdm": "Kamu malı (Public Domain Mark)"}
LICENSE_URLS = {"cc0": "https://creativecommons.org/publicdomain/zero/1.0/",
                "pdm": "https://creativecommons.org/publicdomain/mark/1.0/"}
FREESOUND_API = "https://freesound.org/apiv2/search/text/"
OPENVERSE_API = "https://api.openverse.org/v1/audio/"
UA = "Kami/1.0 (beat meme palette)"
MEME_TRACK_NAME = "Meme sesleri"
_LOCK = threading.RLock()


class MemeError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


# ================================================================ kitaplik
def lib_dir() -> Path:
    from app import paths
    d = Path(paths.DATA_DIR) / "beat_meme"
    (d / "files").mkdir(parents=True, exist_ok=True)
    return d


def _index_path() -> Path:
    return lib_dir() / "index.json"


def _load() -> dict[str, Any]:
    try:
        d = json.loads(_index_path().read_text("utf-8"))
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"v": 1, "items": []}


def _save(d: dict[str, Any]) -> None:
    p = _index_path()
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, p)


def norm_tags(tags: Any) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,;#\s]+", tags)
    out = []
    for t in tags or []:
        s = str(t or "").strip().lower()[:24]
        if s and s not in out:
            out.append(s)
    return out[:12]


def _fold(s: Any) -> str:
    from app.core import beat_words
    return beat_words.fold(s)


def list_items(query: str = "", tag: str = "", source: str = "") -> list[dict[str, Any]]:
    """Arama (ad + etiketler, Turkce sadelestirme) + etiket / kaynak filtresi; en yeni once."""
    q = [_fold(x) for x in str(query or "").split() if _fold(x)]
    tg = str(tag or "").strip().lower()
    out = []
    for it in _load()["items"]:
        if tg and tg not in it.get("tags", []):
            continue
        if source and it.get("source") != source:
            continue
        hay = _fold(it.get("name", "") + " " + " ".join(it.get("tags", [])))
        if q and not all(w in hay for w in q):
            continue
        out.append(dict(it, license_label=LICENSES.get(it.get("license"), it.get("license"))))
    out.sort(key=lambda x: -_num(x.get("added"), 0.0))
    return out


def all_tags() -> list[dict[str, Any]]:
    cnt: dict[str, int] = {}
    for it in _load()["items"]:
        for t in it.get("tags", []):
            cnt[t] = cnt.get(t, 0) + 1
    return [{"tag": k, "n": v} for k, v in sorted(cnt.items(), key=lambda x: (-x[1], x[0]))]


def get_item(item_id: str) -> dict[str, Any] | None:
    it = next((x for x in _load()["items"] if x.get("id") == str(item_id)), None)
    if it is None:
        return None
    return dict(it, path=str(lib_dir() / "files" / it["file"]))


def _store(y, name: str, tags: list[str], source: str, license_: str, **meta: Any) -> dict[str, Any]:
    from app.core import beat_studio
    import numpy as np
    y = np.asarray(y, dtype=np.float32)
    if y.ndim == 1:
        y = np.stack([y, y], axis=1)
    y = y[: int(MAX_SEC * SR)]
    if len(y) < int(0.02 * SR):
        raise MemeError("too_short", "Ses çok kısa.")
    iid = "mm" + uuid.uuid4().hex[:8]
    fn = f"{iid}.wav"
    beat_studio._write_wav_np(str(lib_dir() / "files" / fn), y, SR)
    it = {"id": iid, "name": (str(name or "").strip() or "ses")[:60], "tags": norm_tags(tags), "source": source,
          "license": license_, "license_url": LICENSE_URLS.get(license_, ""), "author": str(meta.get("author") or "")[:80],
          "url": str(meta.get("url") or "")[:300], "remote_id": str(meta.get("remote_id") or ""),
          "duration": round(len(y) / SR, 3), "file": fn, "added": time.time()}
    with _LOCK:
        d = _load()
        if len(d["items"]) >= MAX_ITEMS:
            raise MemeError("full", f"Palet dolu (en fazla {MAX_ITEMS}).")
        d["items"].append(it)
        _save(d)
    return dict(it, path=str(lib_dir() / "files" / fn), license_label=LICENSES.get(license_, license_))


def add_file(path: str, name: str = "", tags: Any = None, t0: float = 0.0, t1: float = 0.0) -> dict[str, Any]:
    """Kullanicinin kendi dosyasi (lisans: 'Kendi dosyam'). Kaynak okunur, kopyasi kitapliga yazilir."""
    from app.core import beat_studio
    p = str(path or "")
    if not os.path.isfile(p):
        raise MemeError("file_missing", "Ses dosyası bulunamadı.")
    try:
        y, _ = beat_studio._read_audio_np(p, SR)
    except Exception:
        raise MemeError("decode", "Ses okunamadı.")
    a, b = max(0.0, _num(t0, 0.0)), _num(t1, 0.0)
    if b > a:
        y = y[int(a * SR): int(b * SR)]
    return _store(y, name or Path(p).stem, norm_tags(tags) or ["kendi"], "own", "own")


def remove(item_id: str) -> bool:
    with _LOCK:
        d = _load()
        it = next((x for x in d["items"] if x.get("id") == str(item_id)), None)
        if it is None:
            return False
        d["items"] = [x for x in d["items"] if x is not it]
        _save(d)
    try:
        (lib_dir() / "files" / it["file"]).unlink()
    except OSError:
        pass
    return True


def update(item_id: str, name: str | None = None, tags: Any = None) -> dict[str, Any]:
    with _LOCK:
        d = _load()
        it = next((x for x in d["items"] if x.get("id") == str(item_id)), None)
        if it is None:
            raise MemeError("not_found", "Palet öğesi bulunamadı.")
        if name is not None and str(name).strip():
            it["name"] = str(name).strip()[:60]
        if tags is not None:
            it["tags"] = norm_tags(tags)
        _save(d)
    return dict(it, path=str(lib_dir() / "files" / it["file"]))


# ================================================================ "kendin uret": numpy sentez
def _peak(y, db: float = -1.0):
    import numpy as np
    pk = float(np.max(np.abs(y))) or 1.0
    return (y / pk * 10 ** (db / 20.0)).astype(np.float32)


def synth(kind: str, seed: int = 0):
    """(n, 2) float32, tepe -1 dBFS. Sureler: air_horn 1.4, vinyl_scratch 0.6, boom 1.8, whoosh 1.2, laser 0.5 sn."""
    import numpy as np
    rng = np.random.default_rng(seed + 17)
    k = str(kind)
    if k == "air_horn":
        d = 1.4
        t = np.arange(int(d * SR)) / SR
        y = np.zeros_like(t)
        for f in (466.16, 554.37, 698.46):                      # Bb4 + C#5 + F5 (meme horn akoru)
            ph = 2 * np.pi * np.cumsum(f * (1 + 0.004 * np.sin(2 * np.pi * 6 * t))) / SR
            y += sum(np.sign(np.sin(h * ph)) / h ** 1.2 for h in (1, 2, 3))
        env = np.minimum(1, t / 0.02) * np.where(t > d - 0.15, (d - t) / 0.15, 1.0)
        env *= 1.0 - 0.35 * ((t > 0.35) & (t < 0.42))          # klasik "bap-bap" kesigi
        y = np.tanh(1.5 * y * env)
        out = np.stack([y, y], axis=1)
    elif k == "vinyl_scratch":
        d = 0.6
        t = np.arange(int(d * SR)) / SR
        src = rng.standard_normal(int(SR * 0.5)) * 0.3 + np.sin(2 * np.pi * 220 * np.arange(int(SR * 0.5)) / SR)
        pos = 0.12 * SR * (1 + np.sin(2 * np.pi * 3.3 * t - np.pi / 2)) + 0.05 * SR * np.sin(2 * np.pi * 9 * t)
        i0 = np.clip(pos.astype(int), 0, len(src) - 2)
        fr = pos - np.floor(pos)
        y = src[i0] * (1 - fr) + src[i0 + 1] * fr
        y *= np.minimum(1, t / 0.005) * np.minimum(1, (d - t) / 0.02)
        out = np.stack([y, np.roll(y, 23)], axis=1)
    elif k == "boom":
        d = 1.8
        t = np.arange(int(d * SR)) / SR
        f = 40 + 90 * np.exp(-t * 12)
        y = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 2.2)
        y += 0.3 * rng.standard_normal(len(t)) * np.exp(-t * 30)
        y = np.tanh(1.8 * y)
        out = np.stack([y, y], axis=1)
    elif k == "whoosh":
        d = 1.2
        n = int(d * SR)
        from app.core import beat_drop
        noise = rng.standard_normal((n, 2)).astype(np.float32)
        fx = {"type": "filter_sweep", "mode": "lpf", "points": [[0.0, 300.0], [d * 0.6, 6000.0], [d, 500.0]],
              "slope_db": 12.0, "res_db": 4.0}
        y = beat_drop.sweep_process(noise, SR, fx, 0.0).astype(np.float64)
        t = np.arange(n) / SR
        env = np.sin(np.pi * np.clip(t / d, 0, 1)) ** 2
        pan = 0.5 + 0.5 * np.sin(np.pi * (t / d - 0.5))
        out = y * env[:, None] * np.stack([1 - 0.6 * pan, 0.4 + 0.6 * pan], axis=1)
    elif k == "laser":
        d = 0.5
        t = np.arange(int(d * SR)) / SR
        f = 2400 * np.exp(-t * 7) + 180
        y = np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * np.exp(-t * 5) * 0.6
        out = np.stack([y, y], axis=1)
    elif k == "riser":
        from app.core import beat_drop
        return beat_drop.synth_riser(2.0, SR, seed + 7)
    elif k == "impact":
        from app.core import beat_drop
        return beat_drop.synth_impact(2.0, SR, seed + 11)
    else:
        raise MemeError("bad_kind", "kind: " + " | ".join(SYNTH_KINDS))
    return _peak(out)


def add_synth(kind: str, name: str = "", tags: Any = None, seed: int = 0) -> dict[str, Any]:
    y = synth(kind, int(seed or 0))
    return _store(y, name or SYNTH_KINDS.get(kind, kind), norm_tags(tags) or [kind.replace("_", " "), "sentez"],
                  "synth", "synth")


# ================================================================ uzak kaynaklar (yalniz CC0 / kamu mali)
class _Http:
    """Ag katmani (testte degistirilir)."""
    def get_json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        import requests
        try:
            r = requests.get(url, params=params, headers={"User-Agent": UA, **(headers or {})}, timeout=20)
        except requests.RequestException as exc:
            raise MemeError("network", f"Ağ hatası ({type(exc).__name__}).") from None
        if r.status_code == 401 or r.status_code == 403:
            raise MemeError("auth", "Anahtar geçersiz ya da yetki yok.")
        if r.status_code != 200:
            raise MemeError("http", f"Sunucu hatası (HTTP {r.status_code}).")
        return r.json()

    def get_bytes(self, url: str, headers: dict[str, str] | None = None) -> bytes:
        import requests
        try:
            with requests.get(url, headers={"User-Agent": UA, **(headers or {})}, timeout=30, stream=True) as r:
                if r.status_code != 200:
                    raise MemeError("http", f"İndirme hatası (HTTP {r.status_code}).")
                buf = bytearray()
                for ch in r.iter_content(65536):
                    buf += ch
                    if len(buf) > MAX_BYTES:
                        raise MemeError("too_big", "Dosya çok büyük (20 MB sınırı).")
                return bytes(buf)
        except requests.RequestException as exc:
            raise MemeError("network", f"Ağ hatası ({type(exc).__name__}).") from None


_http: Any = _Http()


def _key_store():
    from app.core.debrid import TokenStore
    return TokenStore(lib_dir() / "freesound.key")


def freesound_key_set(key: str) -> dict[str, Any]:
    k = str(key or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{20,64}", k):
        raise MemeError("bad_key", "Freesound API anahtarı biçimi geçersiz.")
    try:
        _key_store().save(k)                        # DPAPI (Windows); duz metin yazilmaz
    except Exception:
        raise MemeError("no_dpapi", "Anahtar güvenli saklanamadı (DPAPI yok).")
    return {"ok": True, "has_key": True}


def freesound_key_clear() -> dict[str, Any]:
    _key_store().clear()
    return {"ok": True, "has_key": False}


def freesound_has_key() -> bool:
    try:
        return bool(_key_store().load())
    except Exception:
        return False


def license_code(provider: str, raw: Any, version: Any = None) -> str:
    """Uzak lisans -> 'cc0' | 'pdm' | '' (izinsiz)."""
    s = str(raw or "").strip().lower()
    if provider == "freesound":
        return "cc0" if (s in ("creative commons 0", "cc0") or "publicdomain/zero" in s) else ""
    if provider == "openverse":
        return s if s in ("cc0", "pdm") else ""
    return ""


def _norm_freesound(r: dict[str, Any]) -> dict[str, Any]:
    lic = license_code("freesound", r.get("license"))
    pv = r.get("previews") or {}
    return {"provider": "freesound", "remote_id": str(r.get("id") or ""), "name": str(r.get("name") or "")[:60],
            "tags": norm_tags(r.get("tags") or []), "author": str(r.get("username") or ""),
            "url": str(r.get("url") or ""), "audio": str(pv.get("preview-hq-mp3") or pv.get("preview-lq-mp3") or ""),
            "duration": round(_num(r.get("duration"), 0.0), 3), "license": lic, "license_raw": str(r.get("license") or "")}


def _norm_openverse(r: dict[str, Any]) -> dict[str, Any]:
    lic = license_code("openverse", r.get("license"))
    tags = [t.get("name") if isinstance(t, dict) else t for t in r.get("tags") or []]
    return {"provider": "openverse", "remote_id": str(r.get("id") or ""), "name": str(r.get("title") or "")[:60],
            "tags": norm_tags(tags), "author": str(r.get("creator") or ""),
            "url": str(r.get("foreign_landing_url") or ""), "audio": str(r.get("url") or ""),
            "duration": round(_num(r.get("duration"), 0.0) / 1000.0, 3), "license": lic,
            "license_raw": f"{r.get('license') or ''} {r.get('license_version') or ''}".strip()}


def remote_search(provider: str, query: str, page: int = 1, max_sec: float = MAX_SEC) -> dict[str, Any]:
    """Uzak arama: yalniz CC0 / kamu mali sonuclar doner (filtre + ikinci dogrulama); reddedilen sayisi bildirilir."""
    q = str(query or "").strip()
    if not q:
        raise MemeError("no_query", "Arama metni gerekli.")
    pg = max(1, min(20, int(_num(page, 1))))
    if provider == "freesound":
        key = ""
        try:
            key = _key_store().load()
        except Exception:
            key = ""
        if not key:
            raise MemeError("no_key", "Freesound için API anahtarı gerekli (freesound.org/apiv2/apply) — Ayarlar'dan gir.")
        js = _http.get_json(FREESOUND_API, {"query": q, "page": pg, "page_size": 20,
                                            "filter": f'license:"Creative Commons 0" duration:[0 TO {int(max_sec)}]',
                                            "fields": "id,name,tags,license,duration,previews,username,url"},
                            {"Authorization": f"Token {key}"})
        rows = [_norm_freesound(r) for r in (js or {}).get("results") or [] if isinstance(r, dict)]
    elif provider == "openverse":
        js = _http.get_json(OPENVERSE_API, {"q": q, "page": pg, "page_size": 20, "license": "cc0,pdm"})
        rows = [_norm_openverse(r) for r in (js or {}).get("results") or [] if isinstance(r, dict)]
    else:
        raise MemeError("bad_provider", "provider: freesound | openverse")
    ok = [r for r in rows if r["license"] and r["audio"] and (not r["duration"] or r["duration"] <= max_sec)]
    return {"provider": provider, "query": q, "page": pg, "results": ok, "rejected": len(rows) - len(ok)}


def remote_add(result: dict[str, Any], name: str = "", tags: Any = None) -> dict[str, Any]:
    """Uzak sonucu indirir ve kitapliga ekler. Lisans YENIDEN dogrulanir: CC0 / kamu mali degilse reddedilir."""
    prov = str(result.get("provider") or "")
    raw = str(result.get("license_raw") or result.get("license") or "")
    lic = license_code(prov, raw.split()[0] if (prov == "openverse" and raw.strip()) else raw)
    if not lic:
        raise MemeError("license", "Yalnız CC0 / kamu malı sesler eklenebilir (bu sonucun lisansı uygun değil).")
    url = str(result.get("audio") or "")
    if not re.match(r"^https://", url):
        raise MemeError("bad_url", "Ses bağlantısı geçersiz.")
    headers = {}
    if prov == "freesound":
        try:
            key = _key_store().load()
        except Exception:
            key = ""
        if key:
            headers["Authorization"] = f"Token {key}"
    data = _http.get_bytes(url, headers)
    ext = os.path.splitext(url.split("?")[0])[1][:5] or ".bin"
    tmp = lib_dir() / f"_dl_{uuid.uuid4().hex[:6]}{ext}"
    try:
        tmp.write_bytes(data)
        from app.core import beat_studio
        try:
            y, _ = beat_studio._read_audio_np(str(tmp), SR)
        except Exception:
            raise MemeError("decode", "İndirilen ses çözülemedi.")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return _store(y, name or result.get("name") or prov, norm_tags(tags) or result.get("tags") or [prov],
                  prov, lic, author=result.get("author"), url=result.get("url"), remote_id=result.get("remote_id"))


# ================================================================ projeye yerlestirme
def meme_track(proj: dict[str, Any], track: str = "") -> dict[str, Any]:
    from app.core import beat_layers
    if track:
        tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track), None)
        if tr is None:
            raise MemeError("track_not_found", "Kanal bulunamadı.")
        return tr
    tr = next((t for t in proj.get("tracks") or [] if t.get("meme_sounds")), None)
    if tr is None:
        tracks = proj.get("tracks") or []
        tr = beat_layers.new_track(tracks, role="sample", name=MEME_TRACK_NAME)
        tr["meme_sounds"] = True
        tr["volume_db"] = -4.0
        proj["tracks"] = beat_layers.add_track(tracks, tr)
        if tr not in proj["tracks"]:
            raise MemeError("too_many_tracks", "En fazla 24 kanal.")
    return tr


def place(proj: dict[str, Any], item_id: str, at: float, track: str = "", snap: str = "") -> dict[str, Any]:
    """Palet ogesini zaman cizelgesine klip olarak koyar (varsayilan: 'Meme sesleri' kanali). Proje yerinde degisir."""
    from app.core import beat_clips, beat_warp
    it = get_item(item_id)
    if it is None or not os.path.isfile(it["path"]):
        raise MemeError("not_found", "Palet öğesi bulunamadı.")
    t = max(0.0, _num(at, 0.0))
    if snap:
        t = max(0.0, beat_warp.nearest_grid(proj, t, snap))
    tr = meme_track(proj, track)
    L = float(it.get("duration") or 0.0)
    c = beat_clips.normalize({"id": beat_clips._new_id(), "path": it["path"], "take_id": "", "src_in": 0.0,
                              "src_out": round(L, 6), "src_len": round(L, 6), "start": round(t, 6), "gain_db": 0.0,
                              "fade_in": 0.0, "fade_out": 0.0, "meme": {"id": it["id"], "license": it["license"]}})
    tr.setdefault("clips", []).append(c)
    return {"track": tr["id"], "clip_id": c["id"], "start": c["start"], "item": {k: it.get(k) for k in
                                                                             ("id", "name", "license", "duration")}}


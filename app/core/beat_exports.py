"""Kami Beat B5a: ciktilar — tam sarki, enstrumantal, akapella (efektli / kuru), canli performans (TV track),
stem'ler (+ bus'lar), TikTok/Reels kesiti.

Kurallar:
  - Tutarlilik: alternatif surumler (enstrumantal, akapella, canli) TAM SARKININ master planini (ayni EQ/glue/
    genislik + AYNI sabit kazanc) alir; her biri ayri normalize EDILMEZ (profesyonel teslimat). Yalniz sinirlayici
    her surumde tavani korur. Butun surumler tam sarkiyla ayni uzunlukta.
  - Stem'ler: her kanal ayri (efektli, post-fader, pan dahil), bus donusleri ayri; ayni uzunluk/hiza, master'siz
    ve sinirlayicisiz. Toplamlari master'siz miksin kendisidir (kirpilmasin diye gerekirse HEPSINE ayni olcek).
  - Kesit: "Nakarat" adli bolum ya da en yuksek enerjili bolum; bar'a hizali baslangic; 15/30/60 sn; fade in/out;
    tam sarkinin master'li halinden kesilir (seviye tutarli).
  - Solo yok sayilir (cikti tam sarkidir); mute'lu kanallar cikmaz.
Bicimler: WAV 24/16-bit, FLAC, MP3 320, M4A/AAC — ffmpeg ile (etiketler: baslik, sanatci, BPM, ton, yil).
"""
from __future__ import annotations

import copy
import logging
import math
import os
import re
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

SR = 48000
KINDS = ("full", "instrumental", "acapella", "live", "stems", "clip")
KIND_NAMES = {"full": "Tam şarkı", "instrumental": "Enstrümantal", "acapella": "Akapella", "live": "Canlı performans",
              "stems": "Stem'ler", "clip": "TikTok/Reels kesiti"}
SUFFIX = {"full": "", "instrumental": " (Instrumental)", "acapella": " (Acapella)", "acapella_dry": " (Acapella Dry)",
          "live": " (TV Track)"}
# bicim -> (uzanti, ffmpeg kodlayici argumanlari)
FORMATS: dict[str, tuple[str, list[str]]] = {
    "wav24": ("wav", ["-c:a", "pcm_s24le"]),
    "wav16": ("wav", ["-c:a", "pcm_s16le"]),
    "flac": ("flac", ["-c:a", "flac", "-sample_fmt", "s32"]),
    "mp3": ("mp3", ["-c:a", "libmp3lame", "-b:a", "320k"]),
    "m4a": ("m4a", ["-c:a", "aac", "-b:a", "256k"]),
}
FORMAT_NAMES = {"wav24": "WAV 24-bit", "wav16": "WAV 16-bit", "flac": "FLAC", "mp3": "MP3 320", "m4a": "M4A (AAC)"}
LOSSLESS = ("wav24", "wav16", "flac")
CLIP_LENGTHS = (15, 30, 60)
CHORUS_RE = re.compile(r"nakarat|chorus|hook|kanca", re.IGNORECASE)
BACKING_RE = re.compile(r"adlib|ad-lib|back|double|dbl|chant|harmon|koro|ikinci|ekstra", re.IGNORECASE)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- kanal siniflari
def classify(proj: dict[str, Any]) -> dict[str, str]:
    """{track_id: 'beat' | 'fx' | 'main' | 'backing'}: beat/fx rolu; vokallerde katman (double/adlib/chant) ya da
    adinda adlib/back/double... gecen kanal 'backing', digerleri 'main' (ana vokal)."""
    out = {}
    for t in proj.get("tracks") or []:
        role = str(t.get("role") or "vocal")
        tid = str(t.get("id"))
        if role == "beat":
            out[tid] = "beat"
        elif role in ("fx", "sample"):          # B8a: sample katmani (mashup/chop/drop) enstruman tarafinda
            out[tid] = "fx"
        elif t.get("layer") or t.get("layer_of") or tid == "adlib" or BACKING_RE.search(str(t.get("name") or "")):
            out[tid] = "backing"
        else:
            out[tid] = "main"
    return out


def default_live_mute(proj: dict[str, Any]) -> list[str]:
    """Canli performans surumunde kapatilacak kanallar (varsayilan: ana vokaller)."""
    return [tid for tid, c in classify(proj).items() if c == "main"]


def variant(proj: dict[str, Any], kind: str, live_mute: list[str] | None = None, dry: bool = False) -> dict[str, Any]:
    """Surumun proje kopyasi: solo'lar temizlenir, surume gore kanallar sessize alinir."""
    p = copy.deepcopy(proj)
    for t in p.get("tracks") or []:
        t["solo"] = False
    for b in p.get("buses") or []:
        if isinstance(b, dict):
            b.pop("solo", None)
    roles = {str(t.get("id")): str(t.get("role") or "vocal") for t in p.get("tracks") or []}
    if kind == "instrumental":
        for t in p["tracks"]:
            if roles[str(t["id"])] == "vocal":
                t["mute"] = True
    elif kind == "acapella":
        for t in p["tracks"]:
            if roles[str(t["id"])] != "vocal":
                t["mute"] = True
            elif dry:                         # kuru: kanal/klip efektleri, send ve atmalar yok (ses/pan/duzeltme kalir)
                t["fx"] = []
                t["denoise"] = False
                t["sends"] = {}
                t["throws"] = []
                for c in t.get("clips") or []:
                    c["fx"] = []
                    c.pop("tail_sec", None)
    elif kind == "live":
        mute = set(default_live_mute(proj) if live_mute is None else [str(x) for x in live_mute])
        for t in p["tracks"]:
            if str(t["id"]) in mute:
                t["mute"] = True
    return p


# ---------------------------------------------------------------- yardimcilar
def safe_name(s: str, fallback: str = "Kami Beat") -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s or "")).strip().rstrip(". ")
    return s[:120] or fallback


def music_dir() -> Path:
    """Kullanicinin Muzik klasoru. Windows'ta bilinen klasor API'si (OneDrive'a tasinmis 'Muzik' de dogru bulunur),
    olmazsa ~/Music."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]
            # FOLDERID_Music {4BD8D571-6D19-48D3-BE97-422220080E43}
            fid = GUID(0x4BD8D571, 0x6D19, 0x48D3, (ctypes.c_ubyte * 8)(0xBE, 0x97, 0x42, 0x22, 0x20, 0x08, 0x0E, 0x43))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0 and out.value:
                p = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
                return p
        except Exception:
            log.debug("Muzik klasoru (bilinen klasor) okunamadi", exc_info=True)
    return Path.home() / "Music"


def default_folder(proj: dict[str, Any]) -> str:
    """Muzik\\Kami Beat\\<proje adi>\\."""
    return str(music_dir() / "Kami Beat" / safe_name(proj.get("name") or "Kami Beat"))


def _ffmpeg() -> str | None:
    try:
        from app.core import kami_beat
        return kami_beat._find_ffmpeg()
    except Exception:
        return None


def tags_for(proj: dict[str, Any], opts: dict[str, Any], title: str) -> dict[str, str]:
    t = {"title": title, "artist": str(opts.get("artist") or proj.get("artist") or ""),
         "date": str(opts.get("year") or time.strftime("%Y")), "bpm": "", "key": str(proj.get("key") or "")}
    try:
        b = float(proj.get("bpm") or 0)
        t["bpm"] = str(int(round(b))) if b > 0 else ""
    except (TypeError, ValueError):
        pass
    return t


def _meta_args(fmt: str, tags: dict[str, str]) -> list[str]:
    args: list[str] = []

    def put(k, v):
        if v:
            args.extend(["-metadata", f"{k}={v}"])
    put("title", tags.get("title"))
    put("artist", tags.get("artist"))
    put("date", tags.get("date"))
    cm = " · ".join(x for x in (f"BPM {tags['bpm']}" if tags.get("bpm") else "",
                                f"Ton {tags['key']}" if tags.get("key") else "", "Kami Beat") if x)
    put("comment", cm)
    if fmt == "mp3":
        put("TBPM", tags.get("bpm"))
        put("TKEY", tags.get("key"))
    elif fmt == "flac":
        put("BPM", tags.get("bpm"))
        put("INITIALKEY", tags.get("key"))
    return args


def write_audio(path: str, data, sr: int, fmt: str, tags: dict[str, str] | None = None) -> None:
    """float32 (N,2) -> dosya (ffmpeg; etiketli). ffmpeg yoksa yalniz WAV (etiketsiz)."""
    import numpy as np
    arr = np.clip(np.asarray(data, dtype="float32"), -1.0, 1.0)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    ff = _ffmpeg()
    if fmt not in FORMATS:
        raise ValueError(f"bad_format:{fmt}")
    if not ff:
        if fmt not in ("wav24", "wav16"):
            raise RuntimeError("ffmpeg_missing")
        from app.core import beat_studio
        beat_studio._write_wav_np(path, arr, sr)
        return
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "pipe:0",
           *FORMATS[fmt][1], *_meta_args(fmt, tags or {}), path]
    p = subprocess.run(cmd, input=np.ascontiguousarray(arr).tobytes(), capture_output=True, timeout=600,
                       creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError("encode_failed: " + p.stderr.decode("utf-8", errors="replace")[-300:])


def _fit(x, n: int):
    import numpy as np
    x = np.asarray(x, dtype="float32")
    if len(x) >= n:
        return x[:n]
    return np.concatenate([x, np.zeros((n - len(x), 2), dtype="float32")])


def _measure(x) -> dict[str, Any]:
    from app.core import beat_analysis as ba
    if not len(x):
        return {"lufs": None, "peak_db": None}
    return {"lufs": ba.loudness(x).get("integrated"), "peak_db": round(ba.true_peak_db(x), 2)}


# ---------------------------------------------------------------- kesit
def clip_window(proj: dict[str, Any], master, sr: int = SR, length: float = 30.0, section: str = "") -> dict[str, Any]:
    """Kesit penceresi: istenen bolum (kimlik/ad) > 'Nakarat' adli bolum > en yuksek enerjili bolum > en yuksek
    pencere. Baslangic bar'a (4/4, izgara 0'dan) hizalanir; sarki sonunu asarsa bar bar geri cekilir."""
    import numpy as np
    n = len(master)
    dur = n / sr
    length = float(length)
    bpm = float(proj.get("bpm") or 120.0) or 120.0
    bar = 4.0 * 60.0 / bpm
    secs = [s for s in proj.get("sections") or [] if isinstance(s, dict) and float(s.get("end") or 0) > float(s.get("start") or 0)]
    pick, why = None, ""
    if section:
        key = str(section).strip().lower()
        pick = next((s for s in secs if str(s.get("id")) == section or str(s.get("name") or "").strip().lower() == key), None)
        why = "seçilen bölüm" if pick else ""
    if pick is None:
        pick = next((s for s in secs if CHORUS_RE.search(str(s.get("name") or ""))), None)
        why = "Nakarat bölümü" if pick else ""
    if pick is None and secs:
        p = (np.asarray(master, dtype="float64") ** 2).mean(axis=1)

        def energy(s):
            a, b = int(float(s["start"]) * sr), int(float(s["end"]) * sr)
            return float(p[a:b].mean()) if b > a else 0.0
        pick = max(secs, key=energy)
        why = "en yüksek enerjili bölüm"
    if pick is not None:
        t0 = float(pick["start"])
        name = str(pick.get("name") or "")
    else:
        from app.core import beat_master
        t0 = beat_master.loudest_window(master, length, sr)
        name, why = "", "en yüksek bölüm (bölüm haritası yok)"
    t0 = max(0.0, round(t0 / bar) * bar)
    while t0 + length > dur + 1e-6 and t0 - bar >= 0:
        t0 -= bar
    t1 = min(dur, t0 + length)
    return {"start": round(t0, 4), "end": round(t1, 4), "section": name, "why": why, "bar": round(bar, 4)}


def apply_fades(x, sr: int, fade_in: float, fade_out: float):
    import numpy as np
    y = np.array(x, dtype="float32", copy=True)
    n = len(y)
    fi = min(n, int(max(0.0, fade_in) * sr))
    fo = min(n, int(max(0.0, fade_out) * sr))
    if fi > 0:
        y[:fi] *= np.linspace(0.0, 1.0, fi, dtype="float32")[:, None]
    if fo > 0:
        y[n - fo:] *= np.linspace(1.0, 0.0, fo, dtype="float32")[:, None]
    return y


# ---------------------------------------------------------------- ayar
def normalize_opts(proj: dict[str, Any], opts: dict[str, Any] | None) -> dict[str, Any]:
    o = dict(opts or {})
    kinds = [k for k in (o.get("kinds") or ["full"]) if k in KINDS]
    fmt = str(o.get("format") or "wav24")
    fmt = fmt if fmt in FORMATS else "wav24"
    clip = o.get("clip") if isinstance(o.get("clip"), dict) else {}
    try:
        cl = int(float(clip.get("length") or 30))
    except (TypeError, ValueError):
        cl = 30
    cl = min(CLIP_LENGTHS, key=lambda v: abs(v - cl))
    cfmt = str(clip.get("format") or "m4a")

    def fnum(v, d, lo, hi):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return d
        return d if not math.isfinite(x) else max(lo, min(hi, x))
    live = o.get("live_mute")
    return {"kinds": kinds or ["full"], "format": fmt, "folder": str(o.get("folder") or "") or default_folder(proj),
            "acapella_dry": bool(o.get("acapella_dry")),
            "live_mute": [str(x) for x in live] if isinstance(live, list) else None,
            "stems_zip": bool(o.get("stems_zip")), "artist": str(o.get("artist") or ""), "year": str(o.get("year") or ""),
            "title": str(o.get("title") or proj.get("name") or "Kami Beat"),
            "clip": {"length": cl, "section": str(clip.get("section") or ""),
                     "fade_in": fnum(clip.get("fade_in"), 0.5, 0.3, 1.0), "fade_out": fnum(clip.get("fade_out"), 1.0, 0.3, 1.0),
                     "format": cfmt if cfmt in FORMATS else "m4a"}}


# ---------------------------------------------------------------- calistirma
def run(proj: dict[str, Any], opts: dict[str, Any] | None = None, progress: Callable[[float, str], None] | None = None,
        cancel: threading.Event | None = None, sr: int = SR) -> dict[str, Any]:
    """Secili ciktilari uretir. Dondurur {ok, folder, files:[{kind, name, path, lufs, peak_db, duration}], ...}."""
    import numpy as np
    from app.core import beat_master, beat_studio
    o = normalize_opts(proj, opts)
    prog = progress or (lambda f, t: None)
    kinds = o["kinds"]
    steps = 1 + sum(1 for k in kinds if k != "full") + (1 if "full" in kinds else 0)
    done = [0]

    def step(text: str):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        prog(min(0.99, done[0] / max(1, steps)), text)
        done[0] += 1

    folder = Path(o["folder"])
    folder.mkdir(parents=True, exist_ok=True)
    title = safe_name(o["title"])
    cfg = beat_master.normalize(proj.get("master"))
    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    info: dict[str, Any] = {}

    step("Tam şarkı hazırlanıyor (miks + master)…")
    base = variant(proj, "full")
    parts: dict[str, Any] = {} if "stems" in kinds else None   # type: ignore[assignment]
    rendered, max_len = beat_studio.render_stems(base, sr, info, str(proj.get("id") or ""))
    if not rendered or max_len == 0:
        return {"ok": False, "error": "no_playable_tracks"}
    raw = beat_studio.mix_stems(base, rendered, max_len, sr, info, parts)
    full, pl = beat_master.process(raw, cfg, base, sr, info)
    gain = float(pl["gain"])
    n = len(full)
    # ffmpeg ebur128 gercek tepe kontrolu (render_mixdown ile ayni kural): olcer tavani asiyorsa kazanc kisilir;
    # alternatif surumler bu duzeltilmis kazanci alir.
    ceiling = float(pl["ceiling"])
    tmp = folder / f".kami_tp_{uuid.uuid4().hex[:6]}.wav"
    try:
        beat_studio._write_wav_np(str(tmp), full, sr)
        mi = beat_studio.measure_lufs(str(tmp))
        pk = mi.get("peak_db") if not mi.get("approx") else None
        if isinstance(pk, (int, float)) and pk > ceiling + 0.02:
            k = 10.0 ** ((ceiling - 0.05 - float(pk)) / 20.0)
            full = (full * np.float32(k)).astype("float32")
            gain *= k
    except Exception:
        log.debug("cikti tepe olcumu yapilamadi", exc_info=True)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    ext = FORMATS[o["format"]][0]
    common = {"gain_db": round(20.0 * math.log10(max(gain, 1e-9)), 3), "master": beat_master.describe(cfg)}

    def emit(kind: str, data, name: str, fmt: str, sub: str = "", extra: dict[str, Any] | None = None):
        d = folder / sub if sub else folder
        d.mkdir(parents=True, exist_ok=True)
        path = str(d / f"{name}.{FORMATS[fmt][0]}")
        write_audio(path, data, sr, fmt, tags_for(proj, o, name))
        rec = {"kind": kind, "name": os.path.basename(path), "path": path, "format": fmt,
               "duration": round(len(data) / sr, 3), **_measure(data), **(extra or {})}
        files.append(rec)
        return rec

    if "full" in kinds:
        step("Tam şarkı yazılıyor…")
        emit("full", full, title + SUFFIX["full"], o["format"], extra={"gain_db": common["gain_db"]})

    def alt(kind: str, label: str, **kw):
        step(f"{label} hazırlanıyor…")
        p = variant(proj, kind, **kw)
        x = beat_studio.mix_array(p, sr, info, str(proj.get("id") or ""))
        if x is None or not len(x) or float(np.max(np.abs(x))) < 1e-7:
            warnings.append(f"{label}: duyulan kanal yok — atlandı.")
            return None
        y = _fit(beat_master.apply_fixed(x, pl, gain, sr), n)
        return y

    if "instrumental" in kinds:
        y = alt("instrumental", "Enstrümantal")
        if y is not None:
            emit("instrumental", y, title + SUFFIX["instrumental"], o["format"], extra={"gain_db": common["gain_db"]})
    if "acapella" in kinds:
        dry = o["acapella_dry"]
        y = alt("acapella", "Akapella", dry=dry)
        if y is not None:
            emit("acapella", y, title + SUFFIX["acapella_dry" if dry else "acapella"], o["format"],
                 extra={"gain_db": common["gain_db"], "dry": dry})
    if "live" in kinds:
        mute = o["live_mute"] if o["live_mute"] is not None else default_live_mute(proj)
        y = alt("live", "Canlı performans", live_mute=mute)
        if y is not None:
            names = {str(t.get("id")): str(t.get("name") or t.get("id")) for t in proj.get("tracks") or []}
            emit("live", y, title + SUFFIX["live"], o["format"],
                 extra={"gain_db": common["gain_db"], "muted": [names.get(m, m) for m in mute]})
    if "stems" in kinds:
        step("Stem'ler yazılıyor…")
        sfmt = o["format"] if o["format"] in LOSSLESS else "wav24"
        names = {str(t.get("id")): str(t.get("name") or t.get("id")) for t in proj.get("tracks") or []}
        bnames = {str(b.get("id")): str(b.get("name") or b.get("id")) for b in proj.get("buses") or [] if isinstance(b, dict)}
        pk = max((float(np.max(np.abs(v))) for v in (parts or {}).values() if len(v)), default=0.0)
        scale = 0.98 / pk if pk > 0.98 else 1.0
        if scale < 1.0:
            warnings.append(f"Stem'ler kırpılmasın diye hepsi aynı oranda {20 * math.log10(scale):.1f} dB kısıldı "
                            "(toplamları yine miksin kendisi).")
        stem_files = []
        order = [str(t.get("id")) for t in proj.get("tracks") or []]
        keys = [k for k in order if k in (parts or {})] + sorted(k for k in (parts or {}) if k.startswith("bus:"))
        for k in keys:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            v = _fit(parts[k] * np.float32(scale), len(raw))
            nm = f"Bus {bnames.get(k[4:], k[4:])}" if k.startswith("bus:") else names.get(k, k)
            rec = emit("stem", v, f"{title} - {safe_name(nm, k)}", sfmt, sub="Stems",
                       extra={"track": k, "scale_db": round(20 * math.log10(scale), 3)})
            stem_files.append(rec["path"])
        if o["stems_zip"] and stem_files:
            zp = folder / f"{title} (Stems).zip"
            with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as z:
                for fpath in stem_files:
                    z.write(fpath, arcname=os.path.basename(fpath))
            files.append({"kind": "stems_zip", "name": zp.name, "path": str(zp), "format": "zip", "duration": None,
                          "lufs": None, "peak_db": None})
    if "clip" in kinds:
        step("Kesit hazırlanıyor…")
        c = o["clip"]
        win = clip_window(proj, full, sr, c["length"], c["section"])
        seg = apply_fades(full[int(win["start"] * sr):int(win["end"] * sr)], sr, c["fade_in"], c["fade_out"])
        nm = f"{title} (Kesit {c['length']} sn)"
        emit("clip", seg, nm, c["format"], extra={"start": win["start"], "end": win["end"], "section": win["section"],
                                                   "why": win["why"], "fade_in": c["fade_in"], "fade_out": c["fade_out"]})
    prog(1.0, "Bitti")
    return {"ok": True, "folder": str(folder), "files": files, "warnings": warnings, "format": o["format"],
            "ext": ext, "gain_db": common["gain_db"], "master": common["master"],
            "fx_skipped": sorted(set(info.get("skipped") or [])),
            "summary": f"{len(files)} dosya çıktı: {folder}"}


# ---------------------------------------------------------------- arka plan isleri (arayuz)
_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def start(proj: dict[str, Any], opts: dict[str, Any] | None = None) -> dict[str, Any]:
    jid = "x" + uuid.uuid4().hex[:8]
    ev = threading.Event()
    job: dict[str, Any] = {"id": jid, "state": "running", "progress": 0.0, "text": "Başlıyor…", "result": None,
                           "t0": time.time(), "cancel": ev}
    with _LOCK:
        for k in [k for k, j in _JOBS.items() if j["state"] != "running" and time.time() - j["t0"] > 3600]:
            _JOBS.pop(k, None)
        _JOBS[jid] = job

    def prog(f: float, t: str) -> None:
        job["progress"] = round(float(f), 3)
        job["text"] = t

    def work() -> None:
        try:
            job["result"] = run(proj, opts, prog, ev)
            job["state"] = "done" if job["result"].get("ok") else "error"
        except Cancelled:
            job.update(state="cancelled", text="İptal edildi")
        except Exception as exc:
            log.warning("cikti isi hatasi", exc_info=True)
            job.update(state="error", text=str(exc)[:200], result={"ok": False, "error": str(exc)[:200]})
    threading.Thread(target=work, daemon=True, name=f"kb-export-{jid}").start()
    return {"ok": True, "job": jid}


def status(jid: str) -> dict[str, Any]:
    j = _JOBS.get(str(jid or ""))
    if not j:
        return {"ok": False, "error": "unknown_job"}
    return {"ok": True, "job": j["id"], "state": j["state"], "progress": j["progress"], "text": j["text"],
            "result": j["result"], "elapsed": round(time.time() - j["t0"], 1)}


def cancel(jid: str) -> dict[str, Any]:
    j = _JOBS.get(str(jid or ""))
    if not j:
        return {"ok": False, "error": "unknown_job"}
    j["cancel"].set()
    return {"ok": True}

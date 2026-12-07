"""Kami Beat B6b: beat kanali islemleri — ton / tempo degistirme + yapimci etiketi (producer tag) temizleme.

Klip alani (beat rolundeki kanallarin klipleri)
  proc: {src: KAYNAK dosya (asla degismez), semi: -6..+6, ratio: hiz carpani (yeni BPM / ilk BPM),
         tags: [{id, t0, t1, conf, on}] (KAYNAK dosya saniyesi), tag_mode: 'inst' | 'duck', inst: enstruman koku,
         v: PROC_VER}
  Islem varken klibin `path` alani islenmis kopyayi gosterir (onbellek: recordings/_beatproc/<imza>.wav); dalga
  formu, bolum analizi, bounce ve onizleme ayni dosyayi okur (TEK render yolu: beat_studio.render_track_audio).
  Onbellek silinmisse render sirasinda ayni imzayla yeniden uretilir (ensure_file). src_in/src_out islenmis
  dosyanin saniyesidir (= kaynak saniyesi / ratio). Kimlik ayarina (0 yarim ton, oran 1, etiket yok) donulunce
  path yeniden kaynak dosya olur, proc silinir.

Proje alani
  beat_kt: {bpm0, key0, key_known0, semi, ratio} — ilk degisiklikte yazilir; her islem KAYNAKTAN yeniden yapilir
  (art arda degisikliklerde kalite kaybi birikmez).

Rubber Band (pedalboard 0.9.26 time_stretch, R3 yuksek kalite)
  B4 kurali korunur: perde ve esnetme ayni cagrida verilmez (iki gecis: once perde, sonra esnetme).
  01.12-B6b olcumu: R3 sabit (skaler) parametreyle uzun tamponda zaman kaymasi biriktiriyor (60 sn sentetik beat'te
  perde -3: 55. sn'de -96 ms; esnetme 0.9: +85 ms; R2'de kayma yok). Bu yuzden her gecis CHUNK_S'lik parcalarla
  (iki yanda CTX_S baglam) islenir; her parcanin cikisi giris zarfina gore iki noktada hizalanir (gecis zarfi
  capraz korelasyonu) ve dogrusal zaman duzeltmesiyle (kubik orneklem) yerine oturtulur, parcalar XF_S capraz
  gecisle birlesir. Ilerleme + iptal parca sinirinda.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

PROC_VER = 1
SR = 48000
SEMI_MAX = 6.0
RATIO_MIN, RATIO_MAX = 0.5, 2.0
CHUNK_S = 6.0
CTX_S = 1.5
XF_S = 0.03
ALIGN_MAXLAG_S = 0.04
TAG_XF_S = 0.03
DUCK_DB = -24.0
_LOCK = threading.Lock()


class Cancelled(Exception):
    pass


class ProcError(Exception):
    def __init__(self, code: str, msg: str, **extra: Any):
        super().__init__(msg)
        self.code, self.msg, self.extra = code, msg, extra


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def _r6(x: float) -> float:
    return round(float(x), 6)


def proc_dir() -> Path:
    from app.core import beat_studio
    d = beat_studio.recordings_dir() / "_beatproc"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fsig(p: str) -> list[Any]:
    try:
        st = os.stat(p)
        return [os.path.abspath(p), int(st.st_size), round(st.st_mtime, 3)]
    except OSError:
        return [os.path.abspath(p), 0, 0]


def beat_tracks(proj: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in proj.get("tracks") or [] if isinstance(t, dict) and t.get("role") == "beat"]


def vocal_tracks(proj: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in proj.get("tracks") or [] if isinstance(t, dict) and t.get("role") != "beat"]


def normalize_proc(p: Any) -> dict[str, Any] | None:
    if not isinstance(p, dict) or not p.get("src"):
        return None
    tags = []
    for t in p.get("tags") or []:
        if not isinstance(t, dict):
            continue
        a, b = _num(t.get("t0"), -1.0), _num(t.get("t1"), -1.0)
        if a < 0 or b <= a:
            continue
        tags.append({"id": str(t.get("id") or f"g{len(tags) + 1}"), "t0": round(a, 4), "t1": round(b, 4),
                     "conf": round(max(0.0, min(1.0, _num(t.get("conf"), 1.0))), 3), "on": bool(t.get("on", True))})
    mode = str(p.get("tag_mode") or "inst")
    return {"src": str(p["src"]), "semi": round(max(-SEMI_MAX, min(SEMI_MAX, _num(p.get("semi"), 0.0))), 2),
            "ratio": round(max(RATIO_MIN, min(RATIO_MAX, _num(p.get("ratio"), 1.0))), 6), "tags": tags,
            "tag_mode": mode if mode in ("inst", "duck") else "inst", "inst": str(p.get("inst") or ""), "v": PROC_VER}


def orig_path(c: dict[str, Any]) -> str:
    p = normalize_proc(c.get("proc"))
    return p["src"] if p else str(c.get("path") or "")


def is_identity(p: dict[str, Any] | None) -> bool:
    return (p is None or (abs(p["semi"]) < 0.005 and abs(p["ratio"] - 1.0) < 1e-6
                          and not any(t["on"] for t in p["tags"])))


def proc_sig(p: dict[str, Any]) -> str:
    on = [[t["t0"], t["t1"]] for t in p["tags"] if t["on"]]
    parts = [_fsig(p["src"]), p["semi"], p["ratio"], on, p["tag_mode"] if on else "",
             _fsig(p["inst"]) if on and p["tag_mode"] == "inst" else "", PROC_VER, SR]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def proc_file(p: dict[str, Any]) -> Path:
    base = os.path.splitext(os.path.basename(p["src"]))[0][:40] or "beat"
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in base)
    return proc_dir() / f"{safe}__{proc_sig(p)}.wav"


# ---------------------------------------------------------------- Rubber Band (parcali + hizalamali)
def _onset_env(x, hop: int = 48):
    import numpy as np
    m = x.mean(axis=1) if x.ndim == 2 else x
    m = np.diff(m, prepend=m[:1])
    n = len(m) // hop
    if n < 3:
        return np.zeros(max(n, 1))
    e = np.log(1e-9 + (m[: n * hop].reshape(n, hop).astype(np.float64) ** 2).mean(axis=1))
    e = np.convolve(e, np.ones(3) / 3.0, "same")
    return np.maximum(0.0, np.diff(e, prepend=e[:1]))


def _lag(ref, out, c: int, win: int, maxlag: int) -> tuple[int | None, float]:
    import numpy as np
    a0, a1 = c - win // 2, c + win // 2
    if a0 - maxlag < 0 or a1 + maxlag > min(len(ref), len(out)) or a1 <= a0:
        return None, 0.0
    r = ref[a0:a1] - ref[a0:a1].mean()
    nr = float(np.sqrt((r * r).sum())) or 1.0
    best, bl = -1.0, 0
    for L in range(-maxlag, maxlag + 1):
        o = out[a0 + L: a1 + L]
        o = o - o.mean()
        cc = float((r * o).sum()) / (nr * (float(np.sqrt((o * o).sum())) or 1.0))
        if cc > best:
            best, bl = cc, L
    return bl, best


def stretch_pass(fn, x, sr: int, stretch: float, pitch: float, progress: Callable[[float], None] | None = None,
                 cancel: Callable[[], bool] | None = None, info: dict[str, Any] | None = None,
                 chunk_s: float = CHUNK_S, ctx_s: float = CTX_S, xf_s: float = XF_S):
    """Tek gecis (yalniz perde YA DA yalniz esnetme). Cikis uzunlugu round(n / stretch)."""
    import numpy as np
    from scipy import ndimage
    x = np.asarray(x, dtype=np.float32)
    n = len(x)
    r = float(stretch)
    C, K, X, hop = int(chunk_s * sr), int(ctx_s * sr), int(xf_s * sr), 48
    nout = int(round(n / r))
    out = np.zeros((nout + X + sr, 2), dtype=np.float32)
    env_in = _onset_env(x, hop)
    lags: list[list[float]] = []
    pos = 0
    while pos < n:
        if cancel is not None and cancel():
            raise Cancelled()
        a = max(0, pos - K)
        e = min(n, pos + C)
        b = min(n, e + K + X)
        y = np.asarray(fn(np.ascontiguousarray(x[a:b].T), sr, stretch_factor=r, pitch_shift_in_semitones=float(pitch),
                          high_quality=True, preserve_formants=False), dtype=np.float32)
        if y.ndim == 1:
            y = np.stack([y, y])
        y = y[:2].T if y.shape[0] in (1, 2) else y[:, :2]
        if y.shape[1] == 1:
            y = np.repeat(y, 2, axis=1)
        ey = _onset_env(y, hop)
        er = np.interp(np.arange(len(ey)) * r + a / hop, np.arange(len(env_in)), env_in)
        o0, o1 = (pos - a) / r / hop, (e - a) / r / hop
        pts = []
        for q in (0.2, 0.8):
            cc = int(o0 + q * (o1 - o0))
            L, qual = _lag(er, ey, cc, int(min(2.0, max(0.5, (o1 - o0) * hop / sr)) * sr / hop),
                           int(ALIGN_MAXLAG_S * sr / hop))
            if L is not None and qual > 0.3:
                pts.append((cc, L))
        if len(pts) == 2:
            (c1, l1), (c2, l2) = pts
        elif len(pts) == 1:
            (c1, l1), c2, l2 = pts[0], pts[0][0] + 1, pts[0][1]
        else:
            c1, l1, c2, l2 = 0, 0, 1, 0
        lags.append([round(l1 * hop / sr * 1000, 1), round(l2 * hop / sr * 1000, 1)])
        j = np.arange(len(y), dtype=np.float64)
        lag = (l1 + (l2 - l1) * (j / hop - c1) / max(1e-9, c2 - c1)) * hop
        if np.any(np.abs(lag) > 0.5):
            y = np.stack([ndimage.map_coordinates(y[:, ch].astype(np.float64), [j + lag], order=3, mode="nearest")
                          for ch in range(2)], axis=1).astype(np.float32)
        s0, s1 = int(round((pos - a) / r)), int(round((e - a) / r))
        op = int(round(pos / r))
        seg = y[s0: s1 + X] if e < n else y[s0:]
        seg = seg[: max(0, len(out) - op)]
        k = min(X, len(seg))
        if pos > 0 and k:
            w = np.linspace(0.0, 1.0, k, endpoint=False, dtype=np.float32)[:, None]
            out[op:op + k] = out[op:op + k] * (1.0 - w) + seg[:k] * w
            out[op + k: op + len(seg)] = seg[k:]
        else:
            out[op:op + len(seg)] = seg
        pos = e
        if progress:
            progress(min(1.0, pos / max(1, n)))
    if info is not None:
        info.setdefault("align_ms", []).extend(lags)
    return np.ascontiguousarray(out[:nout])


def key_tempo_audio(x, sr: int, semi: float, ratio: float, progress: Callable[[float], None] | None = None,
                    cancel: Callable[[], bool] | None = None, info: dict[str, Any] | None = None):
    """Iki gecis: once perde (uzunluk korunur), sonra esnetme. pedalboard yoksa ProcError."""
    from app.core import beat_tune
    fn = beat_tune.time_stretch_fn()
    if fn is None:
        raise ProcError("no_pedalboard", "Ton/tempo için pedalboard (Rubber Band) gerekli; Kami > Ayarlar > bileşenler'den kur.")
    prog = progress or (lambda f: None)
    has_p, has_s = abs(semi) >= 0.005, abs(ratio - 1.0) >= 1e-6
    w1 = 0.4 if (has_p and has_s) else 1.0
    y = x
    if has_p:
        y = stretch_pass(fn, y, sr, 1.0, semi, lambda f: prog(f * w1), cancel, info)
    if has_s:
        off = w1 if has_p else 0.0
        y = stretch_pass(fn, y, sr, ratio, 0.0, lambda f: prog(off + f * (1.0 - off)), cancel, info)
    return y


# ---------------------------------------------------------------- etiket temizligi (ses)
def tag_audio(x, sr: int, tags: list[dict[str, Any]], mode: str, inst=None, xf_s: float = TAG_XF_S):
    """Acik etiket araliklarinda beat yerine enstruman koku (ya da DUCK_DB kisma), kenarlarda dogrusal capraz gecis."""
    import numpy as np
    y = np.array(x, dtype=np.float32, copy=True)
    n = len(y)
    X = max(1, int(xf_s * sr))
    for t in tags:
        if not t.get("on", True):
            continue
        a, b = int(round(float(t["t0"]) * sr)), int(round(float(t["t1"]) * sr))
        a, b = max(0, a - X), min(n, b + X)
        if b - a < 2 * X + 1:
            continue
        w = np.ones(b - a, dtype=np.float32)
        w[:X] = np.linspace(0.0, 1.0, X, endpoint=False)
        w[-X:] = np.linspace(1.0, 0.0, X, endpoint=True)
        w = w[:, None]
        if mode == "inst" and inst is not None:
            rep = np.zeros((b - a, 2), dtype=np.float32)
            m = max(0, min(b, len(inst)) - a)
            rep[:m] = inst[a:a + m]
        else:
            rep = y[a:b] * np.float32(10.0 ** (DUCK_DB / 20.0))
        y[a:b] = y[a:b] * (1.0 - w) + rep * w
    return y


# ---------------------------------------------------------------- islenmis kopya
def render_processed(p: dict[str, Any], progress: Callable[[float, str], None] | None = None,
                     cancel: Callable[[], bool] | None = None, info: dict[str, Any] | None = None) -> str:
    """proc ayarina gore islenmis kopyayi (onbellekte yoksa) uretir; dosya yolunu doner."""
    from app.core import beat_clean, beat_studio
    fp = proc_file(p)
    if fp.is_file():
        return str(fp)
    if not os.path.isfile(p["src"]):
        raise ProcError("file_missing", "Beat kaynak dosyası diskte yok.")
    prog = progress or (lambda f, s: None)
    with _LOCK:
        if fp.is_file():
            return str(fp)
        prog(0.02, "Beat okunuyor…")
        x, _ = beat_studio._read_audio_np(p["src"], SR)
        on = [t for t in p["tags"] if t["on"]]
        if on:
            inst = None
            if p["tag_mode"] == "inst":
                if not os.path.isfile(p["inst"]):
                    raise ProcError("inst_missing", "Enstrüman kökü bulunamadı; etiket taramasını yeniden yap.")
                inst, _ = beat_studio._read_audio_np(p["inst"], SR)
            prog(0.05, "Yapımcı etiketi temizleniyor…")
            x = tag_audio(x, SR, on, p["tag_mode"], inst)
        if abs(p["semi"]) >= 0.005 or abs(p["ratio"] - 1.0) >= 1e-6:
            x = key_tempo_audio(x, SR, p["semi"], p["ratio"], lambda f: prog(0.08 + 0.88 * f, "Ton / tempo işleniyor (Rubber Band)…"),
                                cancel, info)
        tmp = fp.with_name(fp.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        beat_clean.write_wav_f32(str(tmp), x, SR)
        os.replace(tmp, fp)
    prog(1.0, "Hazır")
    return str(fp)


def ensure_file(c: dict[str, Any]) -> str:
    """Render kancasi: klip islenmis kopyayi gosteriyor ama dosya yoksa (onbellek silinmis) yeniden uretir."""
    p = normalize_proc(c.get("proc"))
    if p is None or is_identity(p):
        return str(c.get("path") or "")
    try:
        return render_processed(p)
    except Exception:
        log.warning("Beat islenmis kopyasi yeniden uretilemedi", exc_info=True)
        return str(c.get("path") or "")


# ---------------------------------------------------------------- ton / tempo
def transpose_key(key: str, semi: float) -> str:
    from app.core import beat_pitch, beat_vstmap
    k = beat_vstmap.parse_key(key)
    if k is None:
        return key
    return beat_pitch.key_name((k[0] + int(round(semi))) % 12, k[1])


def kt_state(proj: dict[str, Any]) -> dict[str, Any]:
    st = proj.get("beat_kt") if isinstance(proj.get("beat_kt"), dict) else {}
    bpm0 = _num(st.get("bpm0"), _num(proj.get("bpm"), 120.0))
    return {"bpm0": round(bpm0 if bpm0 > 0 else 120.0, 4), "key0": str(st.get("key0", proj.get("key") or "")),
            "key_known0": bool(st.get("key_known0", proj.get("key_known", False))),
            "semi": round(_num(st.get("semi"), 0.0), 2), "ratio": round(_num(st.get("ratio"), 1.0), 6)}


def kt_view(proj: dict[str, Any]) -> dict[str, Any]:
    st = kt_state(proj)
    return {"bpm": round(_num(proj.get("bpm"), 120.0), 2), "key": proj.get("key") or "", "bpm0": st["bpm0"],
            "key0": st["key0"], "semi": st["semi"], "ratio": st["ratio"], "pct": round(st["ratio"] * 100.0, 2),
            "has_beat": any(c.get("path") for tr in beat_tracks(proj) for c in tr.get("clips") or []),
            "vocal_clips": sum(1 for tr in vocal_tracks(proj) for c in tr.get("clips") or [] if c.get("path"))}


def _scale_times(proj: dict[str, Any], f: float, vocals: str, scale_lyrics: bool) -> dict[str, int]:
    """Zaman cizelgesi orantili olceklenir (beat islenmis dosyasi disinda): bolumler, izgara kokeni, dongu, beat
    kanali otomasyonu; vocals != 'keep' ise vokal klip baslangiclari + otomasyonlari; scale_lyrics ise satir capalari."""
    from app.core import beat_mixbus
    n = {"sections": 0, "vocal_clips": 0}
    for s in proj.get("sections") or []:
        for k in ("start", "end"):
            if k in s:
                s[k] = _r6(_num(s[k], 0.0) * f)
        n["sections"] += 1
    if "grid_offset" in proj:
        proj["grid_offset"] = _r6(_num(proj.get("grid_offset"), 0.0) * f)
    lp = proj.get("loop")
    if isinstance(lp, dict):
        for k in ("start", "end"):
            if k in lp:
                lp[k] = _r6(_num(lp[k], 0.0) * f)
    move_v = vocals in ("move", "stretch")
    for tr in proj.get("tracks") or []:
        if not isinstance(tr, dict):
            continue
        is_beat = tr.get("role") == "beat"
        if isinstance(tr.get("automation"), dict) and (is_beat or move_v):
            a = beat_mixbus.normalize_automation(tr["automation"])
            tr["automation"] = dict(tr["automation"], **{k: [[_r6(p[0] * f), p[1]] for p in v] for k, v in a.items()})
        if not is_beat and move_v:
            for c in tr.get("clips") or []:
                c["start"] = _r6(_num(c.get("start"), 0.0) * f)
                n["vocal_clips"] += 1
    if scale_lyrics:
        lt = proj.get("lyric_times")
        if isinstance(lt, dict):
            for a in lt.get("anchors") or []:
                if isinstance(a, dict) and "t" in a:
                    a["t"] = _r6(_num(a["t"], 0.0) * f)
    return n


def _apply_proc_to_clip(c: dict[str, Any], p: dict[str, Any], f: float, progress=None, cancel=None,
                        info: dict[str, Any] | None = None) -> None:
    """Klibe yeni proc ayarini uygular: zamanlar f ile olceklenir, path islenmis kopyaya (ya da kaynaga) doner."""
    if abs(f - 1.0) > 1e-9:
        for k in ("start", "src_in", "src_out", "src_len", "fade_in", "fade_out"):
            if k in c and c[k] is not None:
                c[k] = _r6(_num(c[k], 0.0) * f)
    if is_identity(p):
        c["path"] = p["src"]
        c.pop("proc", None)
        return
    c["path"] = render_processed(p, progress, cancel, info)
    c["proc"] = p


def set_key_tempo(proj: dict[str, Any], semi: float | None = None, bpm: float | None = None, pct: float | None = None,
                  vocals: str = "keep", progress: Callable[[float, str], None] | None = None,
                  cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Beat'in tonu (yarim ton, ilk tona gore) ve temposu (hedef BPM ya da ilk tempoya gore %). Proje yerinde degisir.
    vocals: 'keep' (varsayilan; vokal klipler yerinde kalir + uyari) | 'move' (klip baslangiclari tempoyla olceklenir)
    | 'stretch' (move + B4 'ritme oturt' yeni izgaraya). Kaynak dosya degismez."""
    st = kt_state(proj)
    beats = [c for tr in beat_tracks(proj) for c in tr.get("clips") or [] if c.get("path")]
    if not beats:
        raise ProcError("no_beat", "Beat kanalında klip yok.")
    new_semi = st["semi"] if semi is None else round(max(-SEMI_MAX, min(SEMI_MAX, float(semi))), 2)
    if bpm is not None and float(bpm) > 0:
        new_ratio = float(bpm) / st["bpm0"]
    elif pct is not None and float(pct) > 0:
        new_ratio = float(pct) / 100.0
    else:
        new_ratio = st["ratio"]
    if not (RATIO_MIN - 1e-9 <= new_ratio <= RATIO_MAX + 1e-9):
        raise ProcError("bad_tempo", f"Tempo ilk temponun %{RATIO_MIN * 100:.0f}–%{RATIO_MAX * 100:.0f} aralığında olmalı.")
    new_ratio = round(new_ratio, 6)
    vocals = vocals if vocals in ("keep", "move", "stretch") else "keep"
    f = st["ratio"] / new_ratio
    prog = progress or (lambda fr, s: None)
    info: dict[str, Any] = {}
    t0 = time.time()
    srcs: dict[str, dict[str, Any]] = {}
    for i, c in enumerate(beats):
        p = normalize_proc(c.get("proc")) or normalize_proc({"src": c.get("path")})
        p = dict(p, semi=new_semi, ratio=new_ratio)
        key = proc_sig(p)
        part = (i / len(beats), (i + 1) / len(beats))
        _apply_proc_to_clip(c, p, f, (lambda fr, s, part=part: prog(part[0] + (part[1] - part[0]) * fr, s))
                            if key not in srcs else None, cancel, info)
        srcs[key] = p
    has_vocals = any(c.get("path") for tr in vocal_tracks(proj) for c in tr.get("clips") or [])
    scaled = _scale_times(proj, f, vocals, scale_lyrics=(vocals != "keep" or not has_vocals))
    proj["bpm"] = round(st["bpm0"] * new_ratio, 3)
    key_known = st["key_known0"]
    if st["key0"]:
        proj["key"] = transpose_key(st["key0"], new_semi)
        proj["key_known"] = key_known
    proj["beat_kt"] = {"bpm0": st["bpm0"], "key0": st["key0"], "key_known0": key_known, "semi": new_semi, "ratio": new_ratio}
    if abs(new_semi) < 0.005 and abs(new_ratio - 1.0) < 1e-6:
        proj.pop("beat_kt", None)
    from app.core import beat_style, beat_tune
    sync = beat_tune.sync_scales(proj)
    relocked = beat_style.relock_delays(proj)
    warnings = []
    if has_vocals and abs(f - 1.0) > 1e-9 and vocals == "keep":
        warnings.append("Vokaller eski tempoda kaydedildi: yerlerinde bırakıldı (beat ile kayabilir). "
                        "'Vokalleri de taşı/ger' seçeneğiyle yeni tempoya taşınabilir.")
    if has_vocals and abs(new_semi - st["semi"]) >= 0.005:
        warnings.append("Vokaller eski tonda kaydedildi: perdeleri değişmedi (gerekirse ton düzeltme / yeniden kayıt).")
    stretched = []
    if vocals == "stretch" and abs(f - 1.0) > 1e-9:
        stretched = _warp_vocals(proj)
    if abs(new_ratio - 1.0) > 0.2:
        warnings.append("Tempo ilk temponun %20'sinden fazla değişti: Rubber Band yapaylığı duyulabilir.")
    return {"bpm": proj["bpm"], "key": proj.get("key") or "", "semi": new_semi, "ratio": new_ratio,
            "pct": round(new_ratio * 100.0, 2), "factor": round(f, 6), "scaled": scaled, "vocals": vocals,
            "relocked": relocked, "scales_synced": len(sync.get("updated") or []), "warnings": warnings,
            "stretched": stretched, "align_ms": info.get("align_ms", [])[:12], "seconds": round(time.time() - t0, 2)}


def _warp_vocals(proj: dict[str, Any]) -> list[dict[str, Any]]:
    """'Vokalleri de ger': B4 'ritme oturt' (warp_fix) her vokal kanalina yeni izgarada. Basarisizlik raporlanir."""
    from app.core import beat_tune
    out = []
    for tr in vocal_tracks(proj):
        if not any(c.get("path") for c in tr.get("clips") or []):
            continue
        try:
            r = beat_tune.apply_op(proj, "warp_fix", {"track": tr["id"], "grid": "1/16"})
            out.append({"track": tr["id"], "ok": True, "clips": len(r.get("clips") or [])})
        except Exception as exc:
            out.append({"track": tr["id"], "ok": False, "error": str(getattr(exc, "msg", exc))[:120]})
    return out


def new_id() -> str:
    return uuid.uuid4().hex[:8]

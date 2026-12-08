"""Kami Beat B4: ton duzeltme (klip duzeyi, nota nota) + yerlesik 'Otomatik ton' efekti + VST gam esitleme +
ton/zamanlama render'i (TEK time_stretch cagrisi, disk onbellekli).

Klip alani (yoksa eklenmez -> eski projeler aynen yuklenir)
  tune: {on, amount (0-100 duzeltme gucu), speed_ms (geri donus hizi; 0 = sert 'robot'), humanize (0-100: nota ici
         vibrato/kayma ne kadar korunur), scale ("auto" | "Am" | "La minör" | "chromatic" | [notalar]),
         formant (varsayilan True), auto_key (scale "auto" iken projenin tonu; proje tonu degisince esitlenir),
         notes: {nota_id: {"target": midi} | {"target": null} (kapali) | {"shift": yarim ton}}}
Duzeltme egrisi (cerceve basina, yarim ton)
  hedef = gamdaki en yakin nota (ya da elle hedef) + shift; a = amount/100 (elle hedefli notada 1), h = humanize/100;
  dev = cerceve perdesi - nota merkezi (vibrato/kayma); kayma = a * ((hedef - merkez) + (h - 1) * dev);
  speed_ms ile nota basinda hedefe ustel yaklasma (0 ms = aninda); sessiz / nota disi = 0. Ornek basina dogrusal.
Render (beat_studio.render_track_audio, klip okunduktan sonra, FX zincirinden ONCE)
  pb.time_stretch(x, sr, stretch_factor=<warp dizisi | 1.0>, pitch_shift_in_semitones=<dizi>,
                  high_quality=True, preserve_formants=formant)  -- ton + zamanlama TEK cagri.
  Sonuc recordings/_tune/<imza>.wav (klip imzasi: kaynak dosya, kesit, ayarlar, capa dugumleri, analiz surumu).
  pedalboard yoksa duzeltme atlanir ve info['skipped']'e acik neden yazilir (onizleme ve bounce ayni).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
from pathlib import Path
from typing import Any

from app.core import beat_pitch, beat_warp

log = logging.getLogger(__name__)

TUNE_VER = 3          # 01.12: egri sinirlari + ton/zamanlama iki gecis (eski ton onbellegi gecersiz)
PRESETS: dict[str, dict[str, Any]] = {
    "dogal": {"label": "Doğal", "amount": 60.0, "speed_ms": 60.0, "humanize": 70.0},
    "siki": {"label": "Sıkı", "amount": 90.0, "speed_ms": 20.0, "humanize": 30.0},
    "robot": {"label": "Robot/Hyperpop", "amount": 100.0, "speed_ms": 0.0, "humanize": 0.0},
}
_ALIASES = {"doğal": "dogal", "natural": "dogal", "dogal": "dogal", "hafif": "dogal",
            "sıkı": "siki", "siki": "siki", "tight": "siki", "sert": "siki",
            "robot": "robot", "hyperpop": "robot", "robot/hyperpop": "robot", "hard": "robot", "hard tune": "robot"}
DEFAULTS: dict[str, Any] = {"on": True, "amount": 60.0, "speed_ms": 60.0, "humanize": 70.0, "scale": "auto",
                            "formant": True, "notes": {}}
SKIP_NO_PB = "ton/zamanlama düzeltme atlandı: pedalboard (time_stretch) yok — ham ses çalındı"
SKIP_FX_NO_PB = "otomatik ton atlandı: pedalboard (time_stretch) yok"
_MEM: dict[str, Any] = {}
_MEM_MAX = 8
_LOCK = threading.Lock()


def _num(v: Any, d: float) -> float:
    if isinstance(v, bool):
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def preset_key(name: Any) -> str:
    s = str(name or "").strip().lower()
    return _ALIASES.get(s, s if s in PRESETS else "")


# ---------------------------------------------------------------- sema
def normalize_notes(notes: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k, e in (notes.items() if isinstance(notes, dict) else []):
        if not isinstance(e, dict) or not str(k):
            continue
        d: dict[str, Any] = {}
        if e.get("off") or ("target" in e and e.get("target") is None):
            out[str(k)] = {"target": None}
            continue
        if isinstance(e.get("target"), (int, float)) and not isinstance(e.get("target"), bool):
            d["target"] = int(round(max(24.0, min(108.0, float(e["target"])))))
        sh = _num(e.get("shift"), 0.0)
        if abs(sh) >= 0.5:
            d["shift"] = int(round(max(-24.0, min(24.0, sh))))
        if d:
            out[str(k)] = d
    return out


def normalize_tune(t: Any) -> dict[str, Any] | None:
    if not isinstance(t, dict):
        return None
    sc = t.get("scale", "auto")
    if isinstance(sc, (list, tuple)):
        pcs = beat_pitch.parse_scale(list(sc))
        sc = pcs if pcs is not None else "chromatic"
    else:
        sc = str(sc or "auto").strip() or "auto"
        if sc.lower() in ("auto", "otomatik"):
            sc = "auto"
        elif sc.lower() in beat_pitch.CHROMATIC_WORDS:
            sc = "chromatic"
    out = {"on": bool(t.get("on", True)),
           "amount": max(0.0, min(100.0, _num(t.get("amount"), DEFAULTS["amount"]))),
           "speed_ms": max(0.0, min(500.0, _num(t.get("speed_ms"), DEFAULTS["speed_ms"]))),
           "humanize": max(0.0, min(100.0, _num(t.get("humanize"), DEFAULTS["humanize"]))),
           "scale": sc, "formant": bool(t.get("formant", True)), "notes": normalize_notes(t.get("notes"))}
    if t.get("auto_key"):
        out["auto_key"] = str(t["auto_key"])
    if t.get("preset") and preset_key(t.get("preset")):
        out["preset"] = preset_key(t["preset"])
    return out


def tune_active(c: dict[str, Any]) -> bool:
    t = c.get("tune")
    if not isinstance(t, dict) or not t.get("on", True):
        return False
    if _num(t.get("amount"), DEFAULTS["amount"]) > 0:
        return True
    return any(isinstance(e, dict) and ("target" in e and e["target"] is not None or e.get("shift"))
               for e in (t.get("notes") or {}).values())


def warp_active(c: dict[str, Any]) -> bool:
    w = c.get("warp")
    return isinstance(w, dict) and bool(w.get("on", True)) and bool(w.get("anchors")) and beat_warp.is_warped(c)


def formant_active(c: dict[str, Any]) -> bool:
    """B6b: klipte (kanal ayari with_track ile tasinmis olabilir) formant kaydirma var mi."""
    from app.core import beat_formant
    return beat_formant.active(c.get("formant"))


def clip_active(c: dict[str, Any]) -> bool:
    return tune_active(c) or warp_active(c) or formant_active(c)


def sig_part(c: dict[str, Any]) -> list[Any]:
    """Onizleme imzasi icin (yalniz duyulani etkileyen kisim)."""
    out: list[Any] = []
    if tune_active(c):
        out.append(["t", normalize_tune(c.get("tune"))])
    if warp_active(c):
        xs, ys = beat_warp.knots(c)
        out.append(["w", [round(x, 5) for x in xs], [round(y, 5) for y in ys]])
    if formant_active(c) or (tune_active(c) and isinstance(c.get("formant"), dict)):
        from app.core import beat_formant
        f = beat_formant.normalize(c.get("formant")) or {}
        out.append(["f", f.get("semi", 0.0), bool(f.get("preserve", True)), beat_formant.FORMANT_VER])
    return out


# ---------------------------------------------------------------- gam
def scale_of(tune: dict[str, Any], notes: list[dict[str, Any]] | None = None) -> tuple[list[int] | None, str]:
    """(perde siniflari | None = kromatik, etiket). 'auto': auto_key (proje tonu), yoksa vokalden (KS)."""
    sc = tune.get("scale", "auto")
    if isinstance(sc, list):
        return beat_pitch.parse_scale(sc), beat_pitch.scale_label(sc)
    if sc == "auto":
        k = str(tune.get("auto_key") or "")
        if k and beat_pitch.parse_scale(k) is not None:
            return beat_pitch.parse_scale(k), k
        if notes:
            d = beat_pitch.detect_key_notes(notes)
            if d.get("key"):
                return beat_pitch.parse_scale(d["key"]), d["key"] + " (vokalden)"
        return None, "kromatik"
    if sc == "chromatic":
        return None, "kromatik"
    pcs = beat_pitch.parse_scale(sc)
    return pcs, (str(sc) if pcs is not None else "kromatik")


def note_target(nt: dict[str, Any], tune: dict[str, Any], pcs: list[int] | None) -> tuple[float | None, bool]:
    """(hedef MIDI | None = bu nota duzeltilmez, elle mi)."""
    e = (tune.get("notes") or {}).get(nt["id"])
    manual = False
    if isinstance(e, dict) and "target" in e:
        if e["target"] is None:
            return None, True
        tgt = float(e["target"])
        manual = True
    else:
        tgt = float(beat_pitch.nearest_in_scale(nt["midi"], pcs))
    if isinstance(e, dict) and e.get("shift"):
        tgt += float(e["shift"])
        manual = True
    return tgt, manual


# ---------------------------------------------------------------- egri
DEV_MAX = 1.5            # yarim ton: nota ici sapma bundan buyukse olcum hatasi (oktav sicramasi) sayilir
SHIFT_MAX_AUTO = 1.5     # otomatik gam duzeltmesi asla bundan fazla kaydirmaz (en yakin gam notasi <= 1 yarim ton)
SHIFT_MAX_MANUAL = 24.0  # elle hedef / yarim ton kaydirma siniri


def correction_frames(t, midi, notes: list[dict[str, Any]], tune: dict[str, Any], pcs: list[int] | None):
    """Cerceve basina duzeltme (yarim ton). t: cerceve zamanlari (kaynak sn), midi: cerceve perdesi (0 = sessiz)."""
    import numpy as np
    t = np.asarray(t, dtype="float64")
    m = np.asarray(midi, dtype="float64")
    shift = np.zeros(len(t))
    if not tune.get("on", True) or not len(t):
        return shift
    a0 = _num(tune.get("amount"), 60.0) / 100.0
    h = _num(tune.get("humanize"), 70.0) / 100.0
    tau = _num(tune.get("speed_ms"), 60.0) / 1000.0
    for nt in notes:
        tgt, manual = note_target(nt, tune, pcs)
        if tgt is None:
            continue
        a = 1.0 if manual else a0
        if a <= 0:
            continue
        i0, i1 = int(np.searchsorted(t, nt["t0"])), int(np.searchsorted(t, nt["t1"]))
        if i1 <= i0:
            continue
        seg = m[i0:i1]
        v = seg > 0
        c = float(nt["midi"])
        dev = np.where(v, seg - c, 0.0)
        # 01.12 (Windows'ta gercek Rubber Band ile goruldu): oktav hatali / sapkin tek kare humanize dusukken
        # -26 yarim tonluk kaydirma uretiyordu. Nota merkezinden DEV_MAX'tan uzak kare olcum hatasidir: merkezi izle.
        dev = np.where(np.abs(dev) > DEV_MAX, 0.0, dev)
        s = a * ((tgt - c) + (h - 1.0) * dev)
        if tau > 0:
            s = s * (1.0 - np.exp(-np.maximum(0.0, t[i0:i1] - nt["t0"]) / tau))
        lim = SHIFT_MAX_MANUAL if manual else SHIFT_MAX_AUTO
        shift[i0:i1] = np.clip(s, -lim, lim)
    return shift


def frames_to_samples(t, shift, s0: float, n: int, sr: int):
    import numpy as np
    st = s0 + np.arange(n, dtype="float64") / float(sr)
    if not len(t):
        return np.zeros(n)
    return np.interp(st, np.asarray(t, dtype="float64"), np.asarray(shift, dtype="float64"), left=0.0, right=0.0)


def clip_curve(c: dict[str, Any], analysis: dict[str, Any] | None = None) -> dict[str, Any]:
    """Klibin duzeltme egrisi (kaynak zamani cerceveleri) + notalar + gam. Analiz yoksa ok False."""
    import numpy as np
    tune = normalize_tune(c.get("tune")) or dict(DEFAULTS)
    an = analysis or beat_pitch.analyze_file(str(c.get("path") or ""))
    if not an.get("ok"):
        return {"ok": False, "error": an.get("error") or "no_analysis"}
    hop = float(an.get("hop") or beat_pitch.HOP / beat_pitch.ANALYSIS_SR)
    midi = np.asarray(an.get("midi") or [], dtype="float64")
    t = np.arange(len(midi)) * hop
    notes = beat_pitch.clip_notes(c, an)
    pcs, label = scale_of(tune, notes)
    shift = correction_frames(t, midi, notes, tune, pcs)
    return {"ok": True, "t": t, "midi": midi, "shift": shift, "notes": notes, "pcs": pcs, "scale": label,
            "tune": tune, "hop": hop}


# ---------------------------------------------------------------- render (klip)
def tune_dir() -> Path:
    from app.core import beat_studio
    d = beat_studio.recordings_dir() / "_tune"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fsig(p: str) -> list[Any]:
    try:
        st = os.stat(p)
        return [os.path.abspath(p), int(st.st_size), round(st.st_mtime, 3)]
    except OSError:
        return [os.path.abspath(p), 0, 0]


def render_sig(c: dict[str, Any], sr: int) -> str:
    from app.core import beat_clean
    parts = [_fsig(beat_clean.source_path(c)), _fsig(str(c.get("path") or "")), round(_num(c.get("src_in"), 0), 6),
             round(_num(c.get("src_out"), 0), 6), sr, sig_part(c), beat_pitch.SETTINGS_VER, TUNE_VER]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def time_stretch_fn():
    from app.core import beat_fx
    pb = beat_fx.pedalboard_module()
    if pb is None or not hasattr(pb, "time_stretch"):
        return None
    return pb.time_stretch


def run_stretch(fn, seg, sr: int, stretch, pitch, formant: bool):
    """time_stretch; cikis giris uzunluguna sabitlenir. seg (n, 2) float32.
    01.12 (Windows'ta gercek Rubber Band ile olculdu): degisken esnetme + degisken perde AYNI cagrida verilince bazi
    notalar 30 ms kayiyordu (yalniz perde <= 1 ms, yalniz esnetme dogru). Ikisi birden varsa iki gecis: once perde
    (kaynak zamaninda, uzunluk korunur), sonra esnetme."""
    import numpy as np
    has_p = pitch is not None and bool(np.any(np.abs(np.asarray(pitch)) > 1e-6))
    if stretch is not None and has_p:
        mid = run_stretch(fn, seg, sr, None, pitch, formant)
        return run_stretch(fn, mid, sr, stretch, None, formant)
    n = len(seg)
    x = np.ascontiguousarray(np.asarray(seg, dtype="float32").T)
    kw: dict[str, Any] = {"stretch_factor": stretch if stretch is not None else 1.0,
                          "pitch_shift_in_semitones": pitch if has_p else 0.0,
                          "high_quality": True, "preserve_formants": bool(formant)}
    y = np.asarray(fn(x, sr, **kw), dtype="float32")
    if y.ndim == 1:
        y = np.stack([y, y])
    if y.shape[0] != 2 and y.shape[-1] == 2:
        y = y.T
    y = y[:2].T
    if len(y) < n:
        y = np.concatenate([y, np.zeros((n - len(y), y.shape[1]), dtype="float32")])
    return np.ascontiguousarray(y[:n], dtype="float32")


def process_clip(c: dict[str, Any], seg, sr: int, info: dict[str, Any] | None = None):
    """Klibin kaynak kesitine (src_in..src_out, n ornek) ton + zamanlama duzeltmesi. Aktif degilse seg aynen.
    Onbellek: bellek + recordings/_tune/<imza>.wav."""
    import numpy as np
    info = {} if info is None else info
    info.setdefault("skipped", [])
    t_on, w_on, f_on = tune_active(c), warp_active(c), formant_active(c)
    if not (t_on or w_on or f_on) or not len(seg):
        return seg
    fn = time_stretch_fn() if (t_on or w_on) else None
    if fn is None and (t_on or w_on):
        if SKIP_NO_PB not in info["skipped"]:
            info["skipped"].append(SKIP_NO_PB)
        if not f_on:
            return seg
        t_on = w_on = False                      # B6b: formant numpy ile yine islenir
    sig = render_sig(c, sr) + ("" if fn is not None or not (tune_active(c) or warp_active(c)) else "_f")
    with _LOCK:
        hit = _MEM.get(sig)
    if hit is not None and len(hit) == len(seg):
        return hit
    fp = tune_dir() / f"{sig}.wav"
    if fp.is_file():
        try:
            from app.core import beat_studio
            y, _ = beat_studio._read_audio_np(str(fp), sr)
            if len(y) == len(seg):
                _remember(sig, y)
                return y
        except Exception:
            log.debug("ton onbellegi okunamadi", exc_info=True)
    n = len(seg)
    pitch = None
    formant = True
    if t_on:
        cv = clip_curve(c)
        if cv.get("ok"):
            pitch = frames_to_samples(cv["t"], cv["shift"], _num(c.get("src_in"), 0.0), n, sr)
            formant = bool(cv["tune"].get("formant", True))
            if isinstance(c.get("formant"), dict):          # B6b: klip/kanal "Formanti koru" anahtari
                formant = bool(c["formant"].get("preserve", True))
            if not np.any(np.abs(pitch) > 1e-4):
                pitch = None
        else:
            info["skipped"].append("ton düzeltme: perde analizi yok (" + str(cv.get("error")) + ")")
    stretch = beat_warp.stretch_samples(c, n, sr) if w_on else None
    y = seg
    if pitch is not None or stretch is not None:
        if pitch is None:
            pitch = np.zeros(n)
        try:
            y = run_stretch(fn, seg, sr, stretch, pitch, formant)
        except Exception as exc:
            log.warning("time_stretch basarisiz", exc_info=True)
            info["skipped"].append(f"ton/zamanlama düzeltme hatası: {exc}"[:160])
            y = seg
    if f_on:                                     # B6b: formant kaydirma (perde ve uzunluk degismez)
        from app.core import beat_formant
        try:
            y = beat_formant.shift(y, sr, beat_formant.semi_of(c.get("formant")))
        except Exception as exc:
            log.warning("formant kaydirma basarisiz", exc_info=True)
            info["skipped"].append(f"formant kaydırma hatası: {exc}"[:160])
    if y is seg:
        return seg
    try:
        from app.core import beat_clean
        tmp = fp.with_name(fp.name + f".{os.getpid()}.tmp")
        beat_clean.write_wav_f32(str(tmp), y, sr)
        os.replace(tmp, fp)
    except OSError:
        log.debug("ton onbellegi yazilamadi", exc_info=True)
    _remember(sig, y)
    return y


def _remember(sig: str, y) -> None:
    with _LOCK:
        _MEM[sig] = y
        while len(_MEM) > _MEM_MAX:
            _MEM.pop(next(iter(_MEM)))


# ---------------------------------------------------------------- yerlesik "Otomatik ton" efekti (kanal duzeyi)
def fx_process(data, sr: int, fx: dict[str, Any], pb=None):
    """beat_fx 'autotune' ozel efekti (cevrimdisi): kanalin sesi analiz edilir (YIN + nota), gam fx['scale']
    ('auto' ya da bos: vokalden), egri ornek basina, tek time_stretch cagrisi. pedalboard yoksa RuntimeError."""
    import numpy as np
    fn = getattr(pb, "time_stretch", None) if pb is not None else None
    if fn is None:
        fn = time_stretch_fn()
    if fn is None:
        raise RuntimeError(SKIP_FX_NO_PB)
    x = np.asarray(data, dtype="float32")
    n = len(x)
    if n < sr // 20:
        return x
    mono = x.mean(axis=1) if x.ndim == 2 else x
    r = beat_pitch.yin(mono, sr)
    notes = beat_pitch.segment_notes(r["t"], r["midi"], r["conf"], "fx")
    if not notes:
        return x
    tune = {"on": True, "amount": _num(fx.get("amount"), 100.0), "speed_ms": _num(fx.get("speed_ms"), 20.0),
            "humanize": _num(fx.get("humanize"), 30.0), "scale": fx.get("scale") or "auto",
            "auto_key": str(fx.get("scale") or "") if str(fx.get("scale") or "").lower() not in ("", "auto") else ""}
    t2 = normalize_tune(tune) or tune
    if t2.get("scale") not in ("auto",) and not isinstance(t2.get("scale"), list):
        t2["auto_key"] = ""
    pcs, _ = scale_of(t2, notes)
    shift = correction_frames(r["t"], r["midi"], notes, t2, pcs)
    pitch = frames_to_samples(r["t"], shift, 0.0, n, sr)
    if not np.any(np.abs(pitch) > 1e-4):
        return x
    seg = x if x.ndim == 2 else np.stack([x, x], axis=1)
    return run_stretch(fn, seg, sr, None, pitch, _num(fx.get("formant"), 1.0) >= 0.5)


def style_fx(correction: float, smooth: float, key: str, bypass: bool = False) -> dict[str, Any]:
    """Tarz onayari ton adimi yerlesik karsiligi (Graillon/MAutoPitch yoksa/yuklenemiyorsa)."""
    amt = max(0.0, min(100.0, float(correction)))
    fx = {"type": "autotune", "amount": amt, "speed_ms": 0.0 if smooth < 2.0 else round(min(200.0, float(smooth) * 2.0), 1),
          "humanize": round(max(0.0, 100.0 - amt), 1), "formant": 1.0, "scale": key or "auto", "scale_auto": True}
    if bypass:
        fx["bypass"] = True
    return fx


# ---------------------------------------------------------------- proje tonu -> VST / yerlesik gam
def track_custom(tr: dict[str, Any]) -> bool:
    st = tr.get("style") if isinstance(tr.get("style"), dict) else {}
    return bool(tr.get("preset") == "custom" or tr.get("preset_base") or st.get("fx_sig") == "mcp-ozel")


def _expected_allow(key: str, vkey: str) -> dict[str, Any]:
    from app.core import beat_vstmap
    conv = beat_vstmap._graillon_scale if vkey == "graillon" else beat_vstmap._mautopitch_scale
    return conv({"scale": key}, {}, "")


def _vst_scale_manual(fx: dict[str, Any], vkey: str) -> bool:
    """fx gami en son esitlenen tondan elle degistirilmis mi (allow_* degerleri beklenenden farkli)."""
    if "scale_key" not in fx:
        return False
    vals = fx.get("values") or {}
    exp = _expected_allow(str(fx.get("scale_key") or ""), vkey)
    return any(k in vals and bool(vals[k]) != bool(v) for k, v in exp.items())


def sync_scales(proj: dict[str, Any], force: bool = False, key: str | None = None) -> dict[str, Any]:
    """Proje tonu degisti: kanallardaki Graillon/MAutoPitch ton adimlarinin (allow_*) ve yerlesik otomatik ton
    efektlerinin gamini + klip tune 'auto' tonunu esitler (yerinde). Elle degistirilmis ('Ozel') zincirler ve
    gami elle ayarlanmis efektler EZILMEZ: flagged listesine yazilir (force=True ile yine de esitlenir)."""
    from app.core import beat_vstmap
    k = beat_vstmap.project_key(proj) if key is None else str(key or "")
    updated: list[dict[str, Any]] = []
    flagged: list[dict[str, Any]] = []
    clips = 0
    for tr in proj.get("tracks") or []:
        if not isinstance(tr, dict):
            continue
        custom = track_custom(tr)
        chains = [("track", tr.get("fx") or [])] + [(f"clip:{c.get('id')}", c.get("fx") or [])
                                                     for c in tr.get("clips") or [] if isinstance(c, dict)]
        for where, chain in chains:
            for fx in chain:
                if not isinstance(fx, dict):
                    continue
                t = str(fx.get("type") or "").lower()
                if t == "vst3":
                    vkey = str(fx.get("vst_key") or beat_vstmap.key_for(fx.get("path") or fx.get("name") or ""))
                    if vkey not in ("graillon", "mautopitch"):
                        continue
                    styled = fx.get("style_role") == "tune"
                    manual = _vst_scale_manual(fx, vkey)
                    if (custom or manual or not styled) and not force:
                        flagged.append({"track": tr.get("id"), "where": where, "plugin": fx.get("name") or vkey,
                                        "reason": "gamı elle ayarlanmış" if manual else
                                        ("zincir elle değiştirilmiş (Özel)" if custom else "tarz adımı değil (elle eklenmiş)")})
                        continue
                    r = beat_vstmap.assign_logical(fx, "scale", k)
                    if r.get("ok"):
                        fx["scale_key"] = k
                        updated.append({"track": tr.get("id"), "where": where, "plugin": fx.get("name") or vkey, "key": k or "kromatik"})
                elif t == "autotune":
                    if not fx.get("scale_auto", True) and not force:
                        flagged.append({"track": tr.get("id"), "where": where, "plugin": "Otomatik ton",
                                        "reason": f"gamı elle seçilmiş ({fx.get('scale')})"})
                        continue
                    fx["scale"] = k or "auto"
                    fx["scale_auto"] = True
                    updated.append({"track": tr.get("id"), "where": where, "plugin": "Otomatik ton", "key": k or "vokalden"})
        for c in tr.get("clips") or []:
            tn = c.get("tune") if isinstance(c, dict) else None
            if isinstance(tn, dict) and str(tn.get("scale") or "auto") == "auto":
                if k:
                    tn["auto_key"] = k
                else:
                    tn.pop("auto_key", None)
                clips += 1
    return {"key": k, "updated": updated, "flagged": flagged, "clips": clips}


def detect_scale(proj: dict[str, Any], mode: str = "beat", track_id: str = "vocal1") -> dict[str, Any]:
    """Gam bul (yazmaz): 'beat' -> beat klibinden kami_beat.detect_key; 'vocal' -> kanalin duyulan kliplerinin
    notalari + Krumhansl-Schmuckler; 'project' -> projenin bilinen tonu."""
    from app.core import beat_clips, beat_vstmap, kami_beat
    mode = str(mode or "beat").lower()
    if mode in ("project", "auto", "proje"):
        k = beat_vstmap.project_key(proj)
        return {"ok": bool(k), "mode": "project", "key": k, "error": "" if k else "key_unknown"}
    if mode in ("beat", "beatten"):
        for tr in proj.get("tracks") or []:
            if tr.get("role") != "beat":
                continue
            for c in beat_clips.stack_view(tr.get("clips") or []):
                p = str(c.get("path") or "")
                if p and os.path.isfile(p) and not c.get("muted"):
                    k = (kami_beat.detect_key(p) or {}).get("key") or ""
                    if k:
                        pk = beat_vstmap.parse_key(k)
                        return {"ok": True, "mode": "beat", "key": k, "tr": beat_pitch.key_name(pk[0], pk[1], "tr") if pk else ""}
        return {"ok": False, "mode": "beat", "error": "no_beat"}
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track_id), None)
    if tr is None:
        return {"ok": False, "mode": "vocal", "error": "track_not_found"}
    notes: list[dict[str, Any]] = []
    for c in beat_clips.stack_view(tr.get("clips") or []):
        if c.get("muted") or not c.get("path"):
            continue
        an = beat_pitch.analyze_file(str(c["path"]))
        if an.get("ok"):
            notes += beat_pitch.clip_notes(c, an)
    if not notes:
        return {"ok": False, "mode": "vocal", "error": "no_notes"}
    d = beat_pitch.detect_key_notes(notes)
    return {"ok": bool(d.get("key")), "mode": "vocal", "key": d.get("key"), "tr": d.get("tr"),
            "confidence": d.get("confidence"), "notes": len(notes)}


# ---------------------------------------------------------------- islemler (saf: proje yerinde degisir)
class OpError(Exception):
    def __init__(self, code: str, msg: str = ""):
        super().__init__(msg or code)
        self.code = code
        self.msg = msg or code


def _track(proj: dict[str, Any], tid: str) -> dict[str, Any]:
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == tid), None)
    if tr is None:
        raise OpError("track_not_found", "kanal bulunamadı")
    return tr


def target_clips(tr: dict[str, Any], clip_ids: list[str] | None = None, t0: float | None = None,
                 t1: float | None = None) -> list[dict[str, Any]]:
    """Islenecek gercek klipler: verilen kimlikler, yoksa araliga dokunan (desteliyse tum uyeleri), yoksa hepsi."""
    from app.core import beat_clips
    clips = tr.get("clips") or []
    if clip_ids:
        ids = set(str(x) for x in clip_ids)
        out = [c for c in clips if c.get("id") in ids]
        sids = {c.get("stack_id") for c in out if c.get("stack_id")}
        return out + [c for c in clips if c.get("stack_id") in sids and c not in out]
    if t0 is None and t1 is None:
        return [c for c in clips if c.get("path")]
    a = -1e9 if t0 is None else float(t0)
    b = 1e9 if t1 is None else float(t1)
    hit = []
    sids: set[str] = set()
    for c in beat_clips.stack_view(clips, expand=False):
        s, e = beat_clips.clip_bounds(c)
        if e > a and s < b and c.get("path"):
            if c.get("stack_id"):
                sids.add(c["stack_id"])
            else:
                hit.append(next(x for x in clips if x.get("id") == c.get("id")))
    hit += [c for c in clips if c.get("stack_id") in sids]
    return hit


def split_for_range(tr: dict[str, Any], t0: float, t1: float, margin: float = 0.25) -> list[str]:
    """Araligin ortasindaki parcalari ayri klip yapar (klip araliktan margin'den fazla tasiyorsa region_split).
    Dondurur: araliktaki aktif klip kimlikleri."""
    from app.core import beat_clips
    ids: list[str] = []
    for c in list(beat_clips.stack_view(tr.get("clips") or [], expand=False)):
        s, e = beat_clips.clip_bounds(c)
        if e <= t0 or s >= t1 or not c.get("path"):
            continue
        if c.get("comp"):
            ids.append(str(c["id"]))
            continue
        a = beat_warp.linear_time(c, max(s, t0))
        b = beat_warp.linear_time(c, min(e, t1))
        if (a - s > margin) or (e - b > margin):
            r = beat_clips.region_split(tr["clips"], c["id"], a if a - s > margin else s, b if e - b > margin else e)
            if r.get("mid_id"):
                tr["clips"] = r["clips"]
                ids.append(r["mid_id"])
                continue
        ids.append(str(c["id"]))
    return ids


def tune_settings(args: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    t = dict(normalize_tune(base) or DEFAULTS)
    pk = preset_key(args.get("preset"))
    if args.get("preset") and not pk:
        raise OpError("bad_preset", "önayar: Doğal, Sıkı ya da Robot/Hyperpop")
    if pk:
        t.update({k: v for k, v in PRESETS[pk].items() if k != "label"})
        t["preset"] = pk
    for k in ("amount", "speed_ms", "humanize"):
        if args.get(k) is not None:
            t[k] = float(args[k])
            t.pop("preset", None)
    for k in ("formant", "on"):
        if args.get(k) is not None:
            t[k] = bool(args[k])
    if args.get("scale") is not None:
        t["scale"] = args["scale"]
    return normalize_tune(t) or t


def apply_op(proj: dict[str, Any], op: str, a: dict[str, Any]) -> dict[str, Any]:
    """Ton/zamanlama islemleri (arayuz + MCP ortak). Proje yerinde degisir; bilgi sozlugu doner."""
    from app.core import beat_vstmap
    if op == "scale_set":
        key = str(a.get("key") or "")
        if key and beat_pitch.parse_scale(key) is None and key.lower() not in beat_pitch.CHROMATIC_WORDS:
            raise OpError("bad_key", f"ton anlaşılmadı: {key}")
        if key and key.lower() in beat_pitch.CHROMATIC_WORDS:
            key = ""
        if key:
            k = beat_vstmap.parse_key(key)
            key = beat_pitch.key_name(k[0], k[1]) if k else key
            proj["key"] = key
            proj["key_known"] = True
            proj["key_uncertain"] = False      # B8b: kullanici secti -> belirsiz degil
        else:
            proj["key_known"] = False
        return {"key": key, "sync": sync_scales(proj, force=bool(a.get("force")))}
    if op == "scale_sync":
        return {"sync": sync_scales(proj, force=bool(a.get("force")))}
    tr = _track(proj, str(a.get("track") or ""))
    if op in ("formant_set", "formant_clear"):
        return formant_op(tr, op, a)
    if op in ("tune_set", "tune_toggle", "tune_clear", "warp_fix", "warp_toggle", "warp_clear"):
        t0, t1 = a.get("t0"), a.get("t1")
        ids = a.get("clip_ids") or ([a["clip_id"]] if a.get("clip_id") else None)
        if op == "tune_set" and not ids and t0 is not None and t1 is not None and a.get("split", True):
            ids = split_for_range(tr, float(t0), float(t1))
            t0 = t1 = None
        cl = target_clips(tr, ids, t0, t1)
        if not cl:
            raise OpError("nothing_here", "seçimde klip yok")
        if op == "tune_set":
            key = beat_vstmap.project_key(proj)
            for c in cl:
                t = tune_settings(a, c.get("tune"))
                if t.get("scale") == "auto":
                    if key:
                        t["auto_key"] = key
                    else:
                        t.pop("auto_key", None)
                c["tune"] = t
            return {"clips": [c["id"] for c in cl], "tune": {k: v for k, v in cl[0]["tune"].items() if k != "notes"}}
        if op == "tune_toggle":
            on = a.get("on")
            for c in cl:
                if isinstance(c.get("tune"), dict):
                    c["tune"] = dict(c["tune"], on=(not c["tune"].get("on", True)) if on is None else bool(on))
            return {"clips": [c["id"] for c in cl]}
        if op == "tune_clear":
            for c in cl:
                c.pop("tune", None)
            return {"clips": [c["id"] for c in cl]}
        if op == "warp_toggle":
            on = a.get("on")
            for c in cl:
                if isinstance(c.get("warp"), dict):
                    c["warp"] = dict(c["warp"], on=(not c["warp"].get("on", True)) if on is None else bool(on))
            return {"clips": [c["id"] for c in cl]}
        if op == "warp_clear":
            for c in cl:
                c.pop("warp", None)
            return {"clips": [c["id"] for c in cl]}
        # warp_fix: aralik verilirse yalniz o araliktaki noktalar duzeltilir
        only = (float(a["t0"]), float(a["t1"])) if a.get("t0") is not None and a.get("t1") is not None else None
        rep = []
        seen: set[str] = set()
        for c in cl:
            if c["id"] in seen:
                continue
            seen.add(c["id"])
            st = {k: a.get(k) for k in ("grid", "amount", "window_ms", "min_ms")}
            base = beat_warp.normalize(c.get("warp")) or {}
            st = {k: (v if v is not None else base.get(k)) for k, v in st.items()}
            r = beat_warp.compute(proj, tr, c, st, allow_manual=bool(a.get("allow_manual")), only=only)
            if not r["points"]:
                continue
            c["warp"] = beat_warp.normalize(dict(r["settings"], anchors=r["anchors"], on=True))
            rep.append({"clip_id": c["id"], "source": r["source"], "before": r["before"], "after": r["after"],
                        "fixed": sum(1 for p in r["points"] if p["action"] == "fix"),
                        "manual": sum(1 for p in r["points"] if p["action"] == "manual"),
                        "far": sum(1 for p in r["points"] if p["action"] == "far"), "points": r["points"]})
        if not rep:
            raise OpError("no_points", "kelime ya da hece başlangıcı bulunamadı")
        return {"clips": rep}
    if op == "tune_note":
        c = next((x for x in tr.get("clips") or [] if x.get("id") == a.get("clip_id")), None)
        if c is None:
            raise OpError("clip_not_found", "klip bulunamadı")
        nid = str(a.get("note_id") or "")
        if not nid:
            raise OpError("bad_note", "nota kimliği yok")
        t = normalize_tune(c.get("tune"))
        if t is None:
            t = tune_settings({}, None)
            t["amount"] = 0.0                    # yalniz elle notalar duzeltilsin
            key = beat_vstmap.project_key(proj)
            if key:
                t["auto_key"] = key
        notes = dict(t.get("notes") or {})
        act = str(a.get("action") or "")
        if act == "off":
            notes[nid] = {"target": None}
        elif act in ("reset", "auto"):               # elle ayar silinir (otomatik hedef / guc)
            notes.pop(nid, None)
        elif act == "snap":                          # gama oturt: gamdaki en yakin nota, tam guc
            an = beat_pitch.analyze_file(str(c.get("path") or ""))
            nt = next((x for x in an.get("notes") or [] if x["id"] == nid), None)
            if nt is None:
                raise OpError("bad_note", "nota bulunamadı (analiz değişmiş olabilir)")
            pcs, _ = scale_of(t, beat_pitch.clip_notes(c, an))
            notes[nid] = {"target": beat_pitch.nearest_in_scale(nt["midi"], pcs)}
        else:
            e = dict(notes.get(nid) or {})
            if e.get("target", 0) is None:
                e = {}
            if a.get("target") is not None:
                e["target"] = int(round(float(a["target"])))
                e.pop("shift", None)
            if a.get("shift") is not None:
                if "target" in e:
                    e["target"] = int(e["target"]) + int(round(float(a["shift"])))
                else:
                    e["shift"] = int(e.get("shift") or 0) + int(round(float(a["shift"])))
            notes[nid] = e
        t["notes"] = notes
        t["on"] = True
        c["tune"] = normalize_tune(t)
        return {"clip_id": c["id"], "note": c["tune"]["notes"].get(nid)}
    if op == "warp_anchor":
        c = next((x for x in tr.get("clips") or [] if x.get("id") == a.get("clip_id")), None)
        if c is None:
            raise OpError("clip_not_found", "klip bulunamadı")
        w = beat_warp.normalize(c.get("warp")) or beat_warp.normalize(dict(beat_warp.DEFAULTS))
        s = float(a.get("s"))
        tgt_src = beat_warp.out_to_src(dict(c, warp=None), float(a.get("t")))     # zaman cizelgesi -> duz kaynak
        rows = [r for r in w["anchors"] if abs(r[0] - s) >= beat_warp.MIN_GAP]
        if not a.get("remove"):
            rows.append([round(s, 5), round(tgt_src, 5), "m"])
        w["anchors"] = sorted(rows, key=lambda r: r[0])
        w["on"] = True
        c["warp"] = beat_warp.normalize(w)
        return {"clip_id": c["id"]}
    raise OpError("bad_op", f"bilinmeyen işlem: {op}")


def formant_op(tr: dict[str, Any], op: str, a: dict[str, Any]) -> dict[str, Any]:
    """B6b: formant ayari. scope='track' -> kanal alani (alansiz tum klipler), yoksa secili klipler (clip_ids ya da
    t0..t1, hicbiri yoksa kanalin tum klipleri). semi (-6..+6) / preserve verilmeyen alan eski degerinde kalir.
    formant_clear alani siler (kanal ayarina / formantsiz hale doner)."""
    from app.core import beat_formant
    track_scope = str(a.get("scope") or "") == "track"
    if track_scope:
        targets = [tr]
    else:
        ids = a.get("clip_ids") or ([a["clip_id"]] if a.get("clip_id") else None)
        t0, t1 = a.get("t0"), a.get("t1")
        if not ids and t0 is not None and t1 is not None and a.get("split", True):
            ids = split_for_range(tr, float(t0), float(t1))
            t0 = t1 = None
        targets = target_clips(tr, ids, t0, t1)
        if not targets:
            raise OpError("nothing_here", "seçimde klip yok")
    for o in targets:
        if op == "formant_clear":
            o.pop("formant", None)
            continue
        cur = beat_formant.normalize(o.get("formant")) or {"semi": 0.0, "preserve": True}
        if a.get("semi") is not None:
            cur["semi"] = float(a["semi"])
        if a.get("preserve") is not None:
            cur["preserve"] = bool(a["preserve"])
        o["formant"] = beat_formant.normalize(cur)
    f = None if op == "formant_clear" else targets[0].get("formant")
    return {"scope": "track" if track_scope else "clips",
            "clips": [] if track_scope else [c["id"] for c in targets], "formant": f}


# ---------------------------------------------------------------- analiz gorunumleri (arayuz + MCP)
def clip_view(proj: dict[str, Any], tr: dict[str, Any], c: dict[str, Any], step: int = 2) -> dict[str, Any]:
    """Nota gorunumu icin: zaman cizelgesi zamanli perde egrisi (ham + duzeltilmis), notalar (hedef, elle, kapali,
    gam ici), gam ve rapor. Analiz onbellekten (ilk sefer dosyayi analiz eder)."""
    import numpy as np
    cv = clip_curve(c)
    if not cv.get("ok"):
        return {"ok": False, "error": cv.get("error")}
    mp = beat_warp.Mapper(c)
    a, b = float(c.get("src_in") or 0.0), float(c.get("src_out") or 0.0)
    t, midi, shift = cv["t"], cv["midi"], cv["shift"]
    sel = (t >= a) & (t <= b)
    idx = np.nonzero(sel)[0][::max(1, int(step))]
    tt = mp.fwd(t[idx]) if len(idx) else np.zeros(0)
    tune = cv["tune"]
    on = tune_active(c)
    notes = []
    for nt in cv["notes"]:
        tgt, manual = note_target(nt, tune, cv["pcs"])
        e = (tune.get("notes") or {}).get(nt["id"])
        notes.append({"id": nt["id"], "t0": round(float(mp.fwd(nt["t0"])), 4), "t1": round(float(mp.fwd(nt["t1"])), 4),
                      "s0": nt["t0"], "s1": nt["t1"], "midi": nt["midi"], "cents": nt["cents_dev"],
                      "name": beat_pitch.note_name(nt["midi"]), "name_tr": beat_pitch.note_name(nt["midi"], "tr"),
                      "target": tgt, "target_name": beat_pitch.note_name(tgt) if tgt is not None else "",
                      "off": tgt is None, "manual": bool(manual), "shift": (e or {}).get("shift", 0) if isinstance(e, dict) else 0,
                      "in_scale": (cv["pcs"] is None) or int(round(nt["midi"])) % 12 in cv["pcs"]})
    rep = beat_pitch.report(cv["notes"], cv["pcs"], tune.get("notes"))
    after = corrected_report(cv) if on else None
    return {"ok": True, "clip_id": c.get("id"), "track": tr.get("id"), "start": c.get("start"),
            "t": [round(float(x), 4) for x in tt], "midi": [round(float(x), 2) for x in midi[idx]],
            "corr": [round(float(x), 2) if m > 0 else 0.0 for x, m in zip(midi[idx] + shift[idx], midi[idx])],
            "notes": notes, "pcs": cv["pcs"], "scale": cv["scale"], "tune": {k: v for k, v in tune.items() if k != "notes"},
            "active": on, "report": rep, "after": after, "advice": beat_pitch.advice(rep, cv["scale"])}


def corrected_report(cv: dict[str, Any]) -> dict[str, Any]:
    """Duzeltme sonrasi beklenen sapma (egri uygulanmis perde uzerinden; nota basina ortalama |cent|)."""
    import numpy as np
    t, midi, shift = cv["t"], cv["midi"], cv["shift"]
    devs = []
    for nt in cv["notes"]:
        tgt, _ = note_target(nt, cv["tune"], cv["pcs"])
        i0, i1 = int(np.searchsorted(t, nt["t0"])), int(np.searchsorted(t, nt["t1"]))
        seg = midi[i0:i1]
        v = seg > 0
        if not v.any():
            continue
        out = seg[v] + shift[i0:i1][v]
        ref = tgt if tgt is not None else float(beat_pitch.nearest_in_scale(nt["midi"], cv["pcs"]))
        devs.append(abs(float(np.median(out)) - ref) * 100.0)
    return {"mean_abs_cents": round(sum(devs) / len(devs), 1) if devs else None, "notes": len(devs)}


def timing_view(proj: dict[str, Any], tr: dict[str, Any], grid: str = "1/16", t0: float | None = None,
                t1: float | None = None) -> dict[str, Any]:
    """Kelime basina erken/gec (ms) + ozet (simdiki eslemle; duyulan kelimeler). Elle zamanli kelimeler kilitli."""
    from app.core import beat_words
    tw = beat_words.timeline_words(proj, tr)
    rows = []
    for w in tw.get("words") or []:
        if (t0 is not None and w["t1"] <= t0) or (t1 is not None and w["t0"] >= t1):
            continue
        g = beat_warp.nearest_grid(proj, w["t0"], grid)
        rows.append({"i": w.get("i"), "w": w.get("w") or "", "t0": w["t0"], "grid_t": round(g, 4),
                     "dev_ms": round((w["t0"] - g) * 1000.0, 1), "manual": bool(w.get("manual")), "line": w.get("line"),
                     "clip_id": w.get("clip_id")})
    stats = beat_warp.deviation_stats(proj, [r["t0"] for r in rows], grid)
    late = sum(1 for r in rows if r["dev_ms"] > 15)
    early = sum(1 for r in rows if r["dev_ms"] < -15)
    return {"ok": True, "engine": tw.get("engine"), "grid": grid, "words": rows, "stats": stats, "late": late,
            "early": early, "bpm": proj.get("bpm")}


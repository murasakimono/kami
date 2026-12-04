"""Kami Beat B2 — Windows dogrulama araci (gercek pedalboard + kullanicinin VST3'leri).

Calistirma (repo kokunden, Windows):
    .venv\\Scripts\\python.exe tools\\beat_verify_windows.py            # tam dogrulama
    .venv\\Scripts\\python.exe tools\\beat_verify_windows.py --quick    # parametre tablosu + tarzlar (onizleme/bounce yok)

Yaptiklari:
  a) Kurulu her VST'yi yukler; sozlukteki (beat_vstmap) ve 12 tarzin urettigi her gercek parametreyi set_param ile
     atar, geri okur (dogru atandi mi, birim dogru mu) -> tablo. Referanstaki adlarin eklentide hala var olup
     olmadigi da denetlenir (eklenti surumu degistiyse).
  b) Sentetik vokal benzeri sinyal (hece zarfi + harmonikler + formant + sibilan gurultu) ve sentetik beat uretir;
     12 tarzin her birini VST'li ve VST'siz uygular; NaN/sonsuz yok, gercek tepe, LUFS degisimi, kazanc azaltma
     (yalniz kompresor adimi, telafisiz; 2-10 dB beklenir), sibilan bant (5-9 kHz) azalmasi (de-esser adimi),
     stereo genislik (Wider/Doubler'li tarzlarda > mono girdi). Beklenti disi isaretlenir.
  c) Efektli onizleme suresi: preview_render 15 sn pencere, her tarz icin soguk (ilk) ve sicak (eklenti havuzda)
     sure; hedef sicak <= 1.5 sn.
  d) Ornek proje bounce: -14 LUFS, gercek tepe <= -1 dBTP.
  e) Cikti: %LOCALAPPDATA%\\Kami\\data\\beat_verify\\rapor.json + kisa metin ozet (stdout).

pedalboard yoksa (bulut/Linux test ortami) "atlandi" der ve cikar (rapor yine yazilir, skipped=true).
Saf kisimlar (sinyal uretimi, metrikler, beklenti kontrolleri) tests/test_beat_b2.py'de bulutta test edilir.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SR = 48000
PREVIEW_TARGET_S = 1.5
GR_RANGE = (2.0, 10.0)
SIB_MIN_DROP_DB = 1.0
WIDTH_MIN_GAIN = 3.0          # % (beat_analysis.stereo width_pct, mono girdi = 0)
TP_CHANNEL_MAX = 0.0          # kanal zinciri sonunda limiter var: 0 dBTP ustu beklenmez
LUFS_DELTA_MAX = 2.5          # 01.12: seviye esleme -> onayar vokalin seviyesini ancak bu kadar oynatabilir
BOUNCE_LUFS, BOUNCE_LUFS_TOL, BOUNCE_TP_MAX = -14.0, 1.0, -1.0


# ======================= saf kisimlar (bulutta test edilir) =======================
def _np():
    import numpy as np
    return np


def _bandpass_noise(n: int, sr: int, lo: float, hi: float, rng) -> Any:
    np = _np()
    x = rng.standard_normal(n)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1.0 / sr)
    X[(f < lo) | (f > hi)] = 0.0
    y = np.fft.irfft(X, n)
    return y / (np.max(np.abs(y)) + 1e-12)


def synth_vocal(sr: int = SR, dur: float = 8.0, seed: int = 7, level_db: float = -18.0, sib: float = 0.6):
    """Vokal benzeri sinyal (mono -> (N,2) float32): ~5 hece/sn, 2 sn ifade + 0.5 sn ara, vurgulu heceler,
    kayan perde (f0 ~110-190 Hz), 25 harmonik formant (700/1200/2600 Hz) ile sekilli; hecelerin ~%35'inin
    basinda 5-9 kHz sibilan patlama (s/ş). Yuksek bolum seviyesi (beat_vstmap.measure_level loud_db)
    level_db'ye olceklenir."""
    np = _np()
    from app.core import beat_vstmap
    rng = np.random.default_rng(seed)
    n = int(round(sr * dur))
    t = np.arange(n) / sr
    env = np.zeros(n)
    sib_env = np.zeros(n)
    pitch_off = np.zeros(n)
    s = 0.05
    while s < dur - 0.2:
        if (s % 2.5) > 2.0:                       # ifade arasi
            s += 0.5 - (s % 2.5 - 2.0)
            continue
        ln = 0.13 + rng.uniform(0.0, 0.06)
        amp = rng.uniform(0.45, 1.0)
        a, b = int(s * sr), min(n, int((s + ln) * sr))
        w = np.sin(np.linspace(0.0, math.pi, b - a)) ** 0.7
        env[a:b] = np.maximum(env[a:b], amp * w)
        pitch_off[a:b] = rng.uniform(-15.0, 25.0)
        if rng.uniform() < 0.35:
            sl = int(rng.uniform(0.06, 0.09) * sr)
            sb = min(n, a + sl)
            sib_env[a:sb] = np.maximum(sib_env[a:sb], amp * np.hanning(sb - a))
        s += ln + rng.uniform(0.04, 0.09)
    f0 = 145.0 + 25.0 * np.sin(2 * math.pi * 0.3 * t) + pitch_off
    ph = np.cumsum(2 * math.pi * f0 / sr)
    voiced = np.zeros(n)
    for k in range(1, 26):
        fk = 150.0 * k
        form = (np.exp(-((fk - 700.0) / 300.0) ** 2) + 0.7 * np.exp(-((fk - 1200.0) / 350.0) ** 2)
                + 0.45 * np.exp(-((fk - 2600.0) / 500.0) ** 2) + 0.05)
        voiced += form / k ** 0.6 * np.sin(k * ph)
    voiced /= np.max(np.abs(voiced)) + 1e-12
    noise = _bandpass_noise(n, sr, 5000.0, 9000.0, rng)
    breath = _bandpass_noise(n, sr, 300.0, 3000.0, rng) * 0.01
    x = voiced * env + sib * noise * sib_env + breath
    m = beat_vstmap.measure_level(x, sr)
    if m.get("loud_db") is not None:
        x = x * 10.0 ** ((level_db - m["loud_db"]) / 20.0)
    x = np.clip(x, -0.99, 0.99).astype("float32")
    return np.stack([x, x], axis=1)


def synth_beat(sr: int = SR, dur: float = 8.0, bpm: float = 140.0, seed: int = 3):
    """Sentetik beat (N,2): her vurusta kick (55 Hz suzulen sinus + tik), 2. ve 4. vurusta snare (gurultu),
    1/8 hi-hat (hafif sagda), surekli alt bas."""
    np = _np()
    rng = np.random.default_rng(seed)
    n = int(round(sr * dur))
    L = np.zeros(n)
    R = np.zeros(n)
    beat = 60.0 / bpm
    kl = int(0.35 * sr)
    tk = np.arange(kl) / sr
    kick = np.sin(2 * math.pi * (45.0 * tk + 60.0 * (1 - np.exp(-tk * 30.0)) / 30.0)) * np.exp(-tk * 9.0)
    sl = int(0.18 * sr)
    snare = _bandpass_noise(sl, sr, 200.0, 6000.0, rng) * np.exp(-np.arange(sl) / sr * 22.0)
    hl = int(0.04 * sr)
    hat = _bandpass_noise(hl, sr, 7000.0, 16000.0, rng) * np.exp(-np.arange(hl) / sr * 90.0)
    i = 0
    while i * beat < dur:
        a = int(i * beat * sr)
        b = min(n, a + kl)
        L[a:b] += 0.9 * kick[:b - a]
        R[a:b] += 0.9 * kick[:b - a]
        if i % 4 in (1, 3):
            b = min(n, a + sl)
            L[a:b] += 0.5 * snare[:b - a]
            R[a:b] += 0.5 * snare[:b - a]
        for h in (0.0, 0.5):
            ha = int((i + h) * beat * sr)
            if ha < n:
                hb = min(n, ha + hl)
                L[ha:hb] += 0.12 * hat[:hb - ha]
                R[ha:hb] += 0.2 * hat[:hb - ha]
        i += 1
    t = np.arange(n) / sr
    bass = 0.25 * np.sin(2 * math.pi * 41.2 * t)
    out = np.stack([L + bass, R + bass], axis=1)
    out /= max(1.0, float(np.max(np.abs(out))) / 0.9)
    return out.astype("float32")


def frame_db(x, sr: int = SR, win: float = 0.05):
    np = _np()
    m = np.asarray(x, dtype="float64")
    if m.ndim == 2:
        m = m.mean(axis=1)
    n = int(round(win * sr))
    k = len(m) // n
    if k == 0:
        return np.zeros(0)
    fr = m[:k * n].reshape(k, n)
    return 10.0 * np.log10(np.maximum(np.mean(fr * fr, axis=1), 1e-14))


def align(inp, out, sr: int = SR, max_ms: float = 60.0) -> Any:
    """Eklenti gecikmesini (lookahead) telafi: cikisi girdiye en iyi ortusen gecikme kadar one kaydirir."""
    np = _np()
    a = np.asarray(inp, dtype="float64")
    b = np.asarray(out, dtype="float64")
    a1 = a.mean(axis=1) if a.ndim == 2 else a
    b1 = b.mean(axis=1) if b.ndim == 2 else b
    n = min(len(a1), len(b1), sr * 3)
    if n < 1024:
        return out
    mx = int(max_ms / 1000.0 * sr)
    best, lag_best = -1e30, 0
    A = a1[:n]
    for lag in range(0, mx + 1, 8):
        B = b1[lag:lag + n]
        if len(B) < n - mx:
            break
        c = float(np.dot(A[:len(B)], B))
        if c > best:
            best, lag_best = c, lag
    if lag_best == 0:
        return out
    pad = np.zeros((lag_best,) + b.shape[1:], dtype=b.dtype)
    return np.concatenate([b[lag_best:], pad]).astype("float32")


def gain_reduction_db(inp, out, sr: int = SR) -> float | None:
    """Kompresorun yuksek bolumlerdeki kazanc azaltmasi (telafisiz zincirde): girdinin en yuksek %30 pencerelerinde
    (giris dB - cikis dB) medyani. Girdi sessizse None."""
    np = _np()
    out = align(inp, out, sr)
    a, b = frame_db(inp, sr), frame_db(out, sr)
    k = min(len(a), len(b))
    if k == 0:
        return None
    a, b = a[:k], b[:k]
    act = a > max(-60.0, float(np.max(a)) - 40.0)
    if not np.any(act):
        return None
    thr = float(np.percentile(a[act], 70))
    sel = act & (a >= thr)
    return round(float(np.median(a[sel] - b[sel])), 2)


def band_rms_db(x, sr: int, lo: float, hi: float) -> float:
    np = _np()
    m = np.asarray(x, dtype="float64")
    if m.ndim == 2:
        m = m.mean(axis=1)
    X = np.fft.rfft(m)
    f = np.fft.rfftfreq(len(m), 1.0 / sr)
    p = float(np.sum(np.abs(X[(f >= lo) & (f <= hi)]) ** 2)) / max(1, len(m)) ** 2
    return 10.0 * math.log10(max(p, 1e-20))


def sibilant_drop_db(inp, out, sr: int = SR) -> float:
    """5-9 kHz bandin azalmasi, genis bant degisiminden arindirilmis (de-esser yalniz s'leri kismali):
    (bant_giris - bant_cikis) - (tum_giris - tum_cikis)."""
    bi, bo = band_rms_db(inp, sr, 5000.0, 9000.0), band_rms_db(out, sr, 5000.0, 9000.0)
    ti, to = band_rms_db(inp, sr, 20.0, 20000.0), band_rms_db(out, sr, 20.0, 20000.0)
    return round((bi - bo) - (ti - to), 2)


def width_pct(x) -> float:
    from app.core import beat_analysis
    return float(beat_analysis.stereo(x)["width_pct"])


def finite_ok(x) -> bool:
    np = _np()
    return bool(np.all(np.isfinite(np.asarray(x))))


def lufs(x) -> float | None:
    from app.core import beat_analysis
    v = beat_analysis.loudness(x).get("integrated")
    return None if v is None else round(float(v), 2)


def true_peak(x) -> float:
    from app.core import beat_analysis
    return round(float(beat_analysis.true_peak_db(x)), 2)


def style_traits(fx: list[dict[str, Any]]) -> dict[str, bool]:
    roles = [str(f.get("style_role") or "") for f in fx if not f.get("bypass")]
    return {"comp": "comp" in roles, "deess": "deess" in roles, "wide": "wide" in roles}


def check_style(m: dict[str, Any], traits: dict[str, bool]) -> list[str]:
    """Bir tarz olcumunun beklenti disi maddeleri (bos liste = temiz)."""
    flags = []
    if not m.get("finite", True):
        flags.append("NaN/sonsuz örnek")
    if m.get("tp_out") is not None and m["tp_out"] > TP_CHANNEL_MAX:
        flags.append(f"gerçek tepe {m['tp_out']:+.1f} dBTP > {TP_CHANNEL_MAX:+.0f}")
    if traits.get("comp"):
        g = m.get("gr_db")
        if g is None or not (GR_RANGE[0] <= g <= GR_RANGE[1]):
            flags.append(f"kazanç azaltma {g} dB (beklenen {GR_RANGE[0]:g}-{GR_RANGE[1]:g})")
    if traits.get("deess"):
        d = m.get("sib_drop_db")
        if d is None or d < SIB_MIN_DROP_DB:
            flags.append(f"sibilan azalma {d} dB (< {SIB_MIN_DROP_DB:g})")
    if traits.get("wide"):
        w, w0 = m.get("width_pct"), m.get("width_in_pct", 0.0)
        if w is None or w < (w0 or 0.0) + WIDTH_MIN_GAIN:
            flags.append(f"stereo genişlik %{w} (girdi %{w0}) artmadı")
    dl = m.get("lufs_delta")
    if m.get("level_matched") and dl is not None and abs(dl) > LUFS_DELTA_MAX:
        flags.append(f"seviye değişimi {dl:+.1f} LU (seviye eşlemeye rağmen > ±{LUFS_DELTA_MAX:g})")
    pw = m.get("preview_warm_s")
    if pw is not None and pw > PREVIEW_TARGET_S:
        flags.append(f"önizleme {pw:.2f} sn > {PREVIEW_TARGET_S:g} sn")
    return flags


def check_bounce(b: dict[str, Any]) -> list[str]:
    flags = []
    if b.get("lufs") is None or abs(b["lufs"] - BOUNCE_LUFS) > BOUNCE_LUFS_TOL:
        flags.append(f"bounce LUFS {b.get('lufs')} (hedef {BOUNCE_LUFS:g} ± {BOUNCE_LUFS_TOL:g})")
    if b.get("tp") is None or b["tp"] > BOUNCE_TP_MAX + 0.1:
        flags.append(f"bounce gerçek tepe {b.get('tp')} dBTP > {BOUNCE_TP_MAX:g}")
    return flags


def param_row_ok(r: dict[str, Any]) -> bool:
    return bool(r.get("ok"))


def summarize(rep: dict[str, Any]) -> str:
    lines = ["Kami Beat B2 doğrulama özeti"]
    if rep.get("skipped"):
        lines.append(f"ATLANDI: {rep.get('reason')}")
        return "\n".join(lines)
    pt = rep.get("params") or {}
    ok = sum(v.get("ok", 0) for v in pt.values())
    tot = sum(v.get("total", 0) for v in pt.values())
    lines.append(f"a) Parametre ataması: {ok}/{tot} doğru geri okundu ({len(pt)} eklenti)")
    for name, v in pt.items():
        bad = [r for r in v.get("rows") or [] if not r.get("ok")]
        miss = v.get("missing_names") or []
        if bad or miss or v.get("error"):
            lines.append(f"   ! {name}: {len(bad)} hatalı" + (f", referansta olup eklentide olmayan {len(miss)} ad" if miss else "")
                         + (f", hata: {v['error']}" if v.get("error") else ""))
            for r in bad[:4]:
                lines.append(f"       {r['name']}: istenen {r.get('want')!r} -> okunan {r.get('text')!r} ({r.get('error', '')})")
    st = rep.get("styles") or []
    fl = [s for s in st if s.get("flags")]
    lines.append(f"b/c) Tarzlar: {len(st)} ölçüm, {len(fl)} beklenti dışı")
    for s in st:
        mark = "!" if s.get("flags") else " "
        lines.append(f"   {mark} {s['id']:<15} {s['mode']:<7} GR {s.get('gr_db')!s:>6}  sib {s.get('sib_drop_db')!s:>6}  "
                     f"gen %{s.get('width_pct')!s:>5}  ΔLUFS {s.get('lufs_delta')!s:>6}  TP {s.get('tp_out')!s:>6}  "
                     f"önizleme {s.get('preview_warm_s')!s}/{s.get('preview_cold_s')!s} sn"
                     + (f"  -> {'; '.join(s['flags'])}" if s.get("flags") else ""))
    b = rep.get("bounce")
    if b:
        lines.append(f"d) Bounce: {b.get('lufs')} LUFS, {b.get('tp')} dBTP" + (f"  -> {'; '.join(b['flags'])}" if b.get("flags") else "  OK"))
    lines.append(f"Rapor: {rep.get('report_path', '')}")
    return "\n".join(lines)


# ======================= Windows kismi (gercek pedalboard) =======================
def _installed():
    from app.core import beat_studio, beat_style
    plugins = beat_studio.scan_vst3().get("plugins") or []
    return plugins, beat_style.installed_map(plugins)


def _test_values_for(key: str) -> dict[str, Any]:
    """Tarzlarin bu eklenti icin urettigi gercek degerler + kalan ana parametreler icin ara deger."""
    from app.core import beat_style, beat_vstmap
    plugins = [{"name": beat_vstmap.ref_name(key) or key, "path": f"/x/{beat_vstmap.ref_name(key)}.vst3"}]
    vals: dict[str, Any] = {}
    for p in beat_style.PRESETS:
        for kind in ("", ":double", ":adlib"):
            r = beat_style.resolve(p["id"] + kind, plugins, 50, True, 140.0, lambda _p: None, level_db=-16.0, key="Am")
            for f in r["fx"]:
                if f.get("vst_key") == key:
                    for k, v in (f.get("values") or {}).items():
                        vals.setdefault(k, v)
    for lp in beat_vstmap.logical_params(key):
        if lp["real"] in vals:
            continue
        if lp["kind"] == "bool":
            vals[lp["real"]] = True
        elif lp["kind"] == "choice" and lp["choices"]:
            vals[lp["real"]] = lp["choices"][min(1, len(lp["choices"]) - 1)]
        elif lp["kind"] == "number" and lp["min"] is not None and lp["max"] is not None:
            vals[lp["real"]] = round(lp["min"] + 0.3 * (lp["max"] - lp["min"]), 3)
    return vals


def verify_params(pb, inst: dict[str, Any]) -> dict[str, Any]:
    """Tum is VST is parcaciginda (Kami'deki gibi): JUCE mesaj is parcacigi tutarli kalsin."""
    from app.core import beat_fx
    return beat_fx.vst_run(_verify_params, pb, inst)


def _verify_params(pb, inst: dict[str, Any]) -> dict[str, Any]:
    from app.core import beat_fx, beat_vstmap
    out: dict[str, Any] = {}
    for key, plg in inst.items():
        if key not in beat_vstmap.PLUGINS:
            continue
        name = beat_vstmap.ref_name(key)
        ent: dict[str, Any] = {"path": plg.get("path"), "rows": [], "ok": 0, "total": 0, "missing_names": []}
        try:
            p = pb.load_plugin(str(plg["path"]))
        except Exception as exc:
            ent["error"] = f"yüklenemedi: {exc}"[:200]
            out[name] = ent
            continue
        table = getattr(p, "parameters", {}) or {}
        ent["missing_names"] = [k for k in beat_vstmap.reference().get(name, {}) if k not in table][:40]
        for real, v in _test_values_for(key).items():
            r = beat_vstmap.set_param(p, real, v, beat_vstmap.ref_param(name, real))
            ent["rows"].append({k: r.get(k) for k in ("name", "want", "set", "text", "kind", "how", "ok", "error")})
        ent["total"] = len(ent["rows"])
        ent["ok"] = sum(1 for r in ent["rows"] if r.get("ok"))
        out[name] = ent
    return out


def _process(fx: list[dict[str, Any]], x):
    from app.core import beat_fx
    y, info = beat_fx.process(x, SR, fx)
    return y, info


def _comp_only(fx: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Yalniz kompresor adimi, telafisiz (GR olcumu)."""
    out = []
    for f in fx:
        if f.get("style_role") != "comp" or f.get("bypass"):
            continue
        g = dict(f)
        if g.get("type") == "vst3" and isinstance(g.get("values"), dict):
            v = dict(g["values"])
            for k in ("makeup", "makeup_db", "output_gain", "out_gain_db"):
                if k in v:
                    v[k] = 0.0
            g["values"] = v
        out.append(g)
    return out


def _role_only(fx: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    return [f for f in fx if f.get("style_role") == role and not f.get("bypass")]


def verify_styles(plugins: list[dict[str, Any]], quick: bool = False, bpm: float = 140.0) -> list[dict[str, Any]]:
    from app.core import beat_studio, beat_style, beat_vstmap
    voc = synth_vocal(SR, 8.0, level_db=-18.0)
    lvl = beat_vstmap.level_info(voc, SR)        # loud_db + det_key (gercek uygulamadaki track_level gibi)
    lin = lufs(voc)
    w_in = width_pct(voc)
    rows = []
    tmp = Path(tempfile.mkdtemp(prefix="kami_b2_"))
    vpath = tmp / "vocal16.wav"
    if not quick:
        beat_studio._write_wav_np(str(vpath), synth_vocal(SR, 16.5, seed=11, level_db=-18.0), SR)
    for p in beat_style.PRESETS:
        for mode in ("vst", "builtin"):
            r = beat_style.resolve(p["id"], plugins, 50, mode == "vst", bpm, level_db=lvl, key="Am")
            fx = r["fx"]
            m: dict[str, Any] = {"id": p["id"], "mode": mode, "level_matched": r.get("level_match_db") is not None,
                                 "level_match_db": r.get("level_match_db"), "chain": [f.get("name") or f.get("type") for f in fx],
                                 "level_in_db": lvl.get("loud_db"), "lufs_in": lin, "width_in_pct": w_in}
            try:
                y, info = _process(fx, voc)
                m["skipped_fx"] = sorted(set(info.get("skipped") or []))
                m["finite"] = finite_ok(y)
                m["lufs_out"] = lufs(y)
                m["lufs_delta"] = None if (m["lufs_out"] is None or lin is None) else round(m["lufs_out"] - lin, 2)
                m["tp_out"] = true_peak(y)
                m["width_pct"] = width_pct(y)
                tr = style_traits(fx)
                if tr["comp"]:
                    yc, _ = _process(_comp_only(fx), voc)
                    m["gr_db"] = gain_reduction_db(voc, yc)
                    m["gr_target_db"] = next((f.get("style_gr") for f in fx if f.get("style_role") == "comp"), None)
                if tr["deess"]:
                    yd, _ = _process(_role_only(fx, "deess"), voc)
                    m["sib_drop_db"] = sibilant_drop_db(voc, align(voc, yd))
                if not quick:
                    track = {"id": "vocal1", "role": "vocal", "fx": fx, "clips": [{
                        "id": "c1", "take_id": "t", "path": str(vpath), "start": 0.0, "src_in": 0.0, "src_out": 16.5,
                        "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "muted": False}]}
                    ctx = {"tracks": [], "buses": [], "bpm": bpm}
                    t0 = time.perf_counter()
                    pr = beat_studio.preview_render("", "vocal1", 0.0, 15.0, "", track, {}, SR, ctx)
                    m["preview_cold_s"] = round(time.perf_counter() - t0, 3)
                    for k in ("path", "bus_path"):
                        if pr.get(k):
                            try:
                                os.remove(pr[k])
                            except OSError:
                                pass
                    t0 = time.perf_counter()
                    pr = beat_studio.preview_render("", "vocal1", 0.0, 15.0, "", track, {}, SR, ctx)
                    m["preview_warm_s"] = round(time.perf_counter() - t0, 3)
                    m["preview_ok"] = bool(pr.get("ok"))
                m["flags"] = check_style(m, tr)
            except Exception as exc:
                m["error"] = str(exc)[:200]
                m["flags"] = [f"hata: {exc}"[:200]]
            rows.append(m)
    return rows


def verify_bounce(plugins: list[dict[str, Any]], bpm: float = 140.0) -> dict[str, Any]:
    from app.core import beat_studio, beat_style, beat_vstmap
    tmp = Path(tempfile.mkdtemp(prefix="kami_b2_bounce_"))
    beat_studio.projects_dir = lambda: (tmp / "proj").mkdir(exist_ok=True) or tmp / "proj"     # kullanicinin projelerine dokunma
    beat_studio.recordings_dir = lambda: (tmp / "rec").mkdir(exist_ok=True) or tmp / "rec"
    dur = 16.0
    vb, bb = tmp / "vocal.wav", tmp / "beat.wav"
    voc = synth_vocal(SR, dur, seed=5, level_db=-17.0)
    beat_studio._write_wav_np(str(vb), voc, SR)
    beat_studio._write_wav_np(str(bb), synth_beat(SR, dur, bpm), SR)
    p = beat_studio.create_project("B2 doğrulama")["project"]
    p["bpm"] = bpm
    p["key"] = "Am"
    p["key_known"] = True
    for tr in p["tracks"]:
        if tr["id"] == "beat":
            tr["clips"] = [beat_studio._new_clip_for(str(bb), "tb", 0.0, dur)]
        elif tr["id"] == "vocal1":
            tr["clips"] = [beat_studio._new_clip_for(str(vb), "tv", 0.0, dur)]
            lv = beat_vstmap.level_info(voc, SR)
            tr["fx"] = beat_style.resolve("temiz_trap", plugins, 50, True, bpm, level_db=lv, key="Am")["fx"]
    beat_studio.save_project(p)
    out = tmp / "bounce.wav"
    t0 = time.perf_counter()
    r = beat_studio.bounce(p["id"], str(out), BOUNCE_LUFS)
    res: dict[str, Any] = {"ok": bool(r.get("ok")), "seconds": round(time.perf_counter() - t0, 2),
                           "fx_skipped": r.get("fx_skipped")}
    if r.get("ok") and out.is_file():
        y, _ = beat_studio._read_audio_np(str(out), SR)
        res["lufs"] = lufs(y)
        res["tp"] = true_peak(y)
    else:
        res["error"] = r.get("error")
    res["flags"] = check_bounce(res)
    return res


def report_path() -> Path:
    from app import paths
    d = paths.DATA_DIR / "beat_verify"
    d.mkdir(parents=True, exist_ok=True)
    return d / "rapor.json"


def main(argv: list[str] | None = None) -> int:
    for _s in (sys.stdout, sys.stderr):   # Windows konsolu cp1254: rapordaki ok/ozel karakterler cokertmesin
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Kami Beat B2 Windows doğrulama aracı")
    ap.add_argument("--quick", action="store_true", help="önizleme süresi ve bounce olmadan")
    ap.add_argument("--out", default="", help="rapor.json yolu (varsayılan %%LOCALAPPDATA%%\\Kami\\data\\beat_verify)")
    a = ap.parse_args(argv)
    rep: dict[str, Any] = {"version": 1, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "platform": sys.platform}
    try:
        import pedalboard as pb
        rep["pedalboard"] = getattr(pb, "__version__", "?")
    except Exception as exc:
        pb = None
        rep.update(skipped=True, reason=f"pedalboard yok ({type(exc).__name__}) — bu araç Windows'ta gerçek VST'lerle çalışır")
    path = Path(a.out) if a.out else report_path()
    rep["report_path"] = str(path)
    if pb is not None:
        plugins, inst = _installed()
        rep["plugins_found"] = {k: v.get("path") for k, v in inst.items()}
        rep["params"] = verify_params(pb, inst)
        rep["styles"] = verify_styles(plugins, a.quick)
        if not a.quick:
            try:
                rep["bounce"] = verify_bounce(plugins)
            except Exception as exc:
                rep["bounce"] = {"ok": False, "error": str(exc)[:200], "flags": [f"hata: {exc}"[:200]]}
        rep["summary"] = {
            "param_ok": sum(v.get("ok", 0) for v in rep["params"].values()),
            "param_total": sum(v.get("total", 0) for v in rep["params"].values()),
            "style_flags": sum(len(s.get("flags") or []) for s in rep["styles"]),
            "bounce_flags": len((rep.get("bounce") or {}).get("flags") or []),
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    txt = summarize(rep)
    try:
        print(txt)
    except UnicodeEncodeError:
        print(txt.encode("ascii", "replace").decode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

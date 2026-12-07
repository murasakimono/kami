"""Kami Beat: vokal + beat BPM esleme, perde kaydirma ve mashup miks/master motoru."""
from __future__ import annotations

import math
import os
from pathlib import Path
import struct
import subprocess
from typing import Any

from app.core import converter

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_ffmpeg(ffmpeg: str = "") -> str:
    if ffmpeg:
        return ffmpeg
    from app.engines.ytdlp_engine import find_ffmpeg
    return find_ffmpeg() or ""


def _legacy_analyze_bpm(audio_path: str, ffmpeg: str = "") -> float:
    """(B8a oncesi; yalniz karsilastirma testi icin) enerji zarfi otokorelasyonu, 40 Hz kare, tam sayi gecikme."""
    p = Path(audio_path)
    ff = _find_ffmpeg(ffmpeg)
    if not p.is_file() or not ff:
        return 0.0
    # Ilk 45 saniyeyi 8000 Hz mono s16le olarak oku
    r = subprocess.run(
        [ff, "-hide_banner", "-loglevel", "error", "-t", "45", "-i", str(p),
         "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1"],
        capture_output=True, timeout=30, creationflags=NO_WINDOW,
    )
    raw = r.stdout or b""
    if r.returncode != 0 or len(raw) < 16000:
        return 0.0
    n_samples = len(raw) // 2
    # 200 orneklik (25ms -> 40 Hz) pencerelerde RMS enerji zarfi
    win = 200
    env: list[float] = []
    samples = struct.unpack(f"<{n_samples}h", raw[:n_samples * 2])
    for i in range(0, len(samples) - win, win):
        block = samples[i:i + win]
        env.append(math.sqrt(sum(x * x for x in block) / win))
    if len(env) < 120:
        return 0.0
    # Onset farki (pozitif enerji artislari)
    onset = [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    mean_o = sum(onset) / len(onset)
    onset = [x - mean_o for x in onset]
    fps = 8000.0 / win  # 40 Hz
    min_lag = max(1, int(fps * 60.0 / 175.0))
    max_lag = min(len(onset) // 2, int(fps * 60.0 / 65.0))
    best_lag = 0
    best_score = -1.0
    for lag in range(min_lag, max_lag + 1):
        s = sum(onset[i] * onset[i + lag] for i in range(len(onset) - lag))
        if s > best_score:
            best_score = s
            best_lag = lag
    if best_lag <= 0:
        return 0.0
    bpm = 60.0 * fps / best_lag
    return round(bpm, 1)


_NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_MAJ_PROF = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MIN_PROF = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
_CAMELOT_MAJ = {"C": "8B", "C#": "3B", "D": "10B", "D#": "5B", "E": "12B", "F": "7B", "F#": "2B", "G": "9B", "G#": "4B", "A": "11B", "A#": "6B", "B": "1B"}
_CAMELOT_MIN = {"C": "5A", "C#": "12A", "D": "7A", "D#": "2A", "E": "9A", "F": "4A", "F#": "11A", "G": "6A", "G#": "1A", "A": "8A", "A#": "3A", "B": "10A"}


def _legacy_detect_key(audio_path: str, ffmpeg: str = "") -> dict[str, str]:
    """(B8a oncesi; yalniz karsilastirma testi icin) ilk ~1 sn Goertzel chroma + nokta carpim KS."""
    p = Path(audio_path)
    ff = _find_ffmpeg(ffmpeg)
    if not p.is_file() or not ff:
        return {"key": "", "camelot": ""}
    r = subprocess.run(
        [ff, "-hide_banner", "-loglevel", "error", "-t", "30", "-i", str(p),
         "-ac", "1", "-ar", "4000", "-f", "s16le", "pipe:1"],
        capture_output=True, timeout=25, creationflags=NO_WINDOW,
    )
    raw = r.stdout or b""
    if r.returncode != 0 or len(raw) < 8000:
        return {"key": "", "camelot": ""}
    n = min(len(raw) // 2, 4000 * 12)
    samples = struct.unpack(f"<{n}h", raw[:n * 2])
    # 12 yarim tonun orta oktav frekanslari (C3-B3 ve C4-B4) Goertzel enerjisi
    chroma = [0.0] * 12
    sr = 4000.0
    step_samples = samples[::2]  # 2000 Hz yeterli (~2.5s pencere)
    m = len(step_samples)
    for pc in range(12):
        total = 0.0
        for octave in (3, 4):
            midi = 12 * (octave + 1) + pc
            freq = 440.0 * (2.0 ** ((midi - 69) / 12.0))
            w = 2.0 * math.pi * freq / (sr / 2.0)
            cw = 2.0 * math.cos(w)
            s0 = s1 = 0.0
            for x in step_samples[:2048]:
                s2 = x + cw * s1 - s0
                s0, s1 = s1, s2
            total += max(0.0, s1 * s1 + s0 * s0 - cw * s1 * s0)
        chroma[pc] = math.sqrt(total)
    best_name, best_cam, best_score, best_scale = "", "", -1e9, "major"
    for root in range(12):
        rot = [chroma[(root + i) % 12] for i in range(12)]
        maj_s = sum(rot[i] * _MAJ_PROF[i] for i in range(12))
        min_s = sum(rot[i] * _MIN_PROF[i] for i in range(12))
        if maj_s > best_score:
            best_score = maj_s
            note = _NOTES[root]
            best_name, best_cam, best_scale = note, _CAMELOT_MAJ[note], "major"
        if min_s > best_score:
            best_score = min_s
            note = _NOTES[root]
            best_name, best_cam, best_scale = f"{note}m", _CAMELOT_MIN[note], "minor"
    return {"key": best_name, "camelot": best_cam, "scale": best_scale}


# ================================================================ B8a: numpy tempo / ton / vurus analizi
# Eski yol (yukarida _legacy_*): BPM 40 Hz enerji zarfi + tam sayi gecikme (cozunurluk ~+-2 BPM, yari/cift tempo
# korumasiz); ton yalniz ilk ~1 sn'lik Goertzel + nokta carpim (yanli). Yeni yol (librosa yok, yalniz numpy):
#   - onset zarfi: STFT (1024/256 @ 22050 Hz, ~86 kare/sn) log-genlik spektral akisi, yerel ortalama cikarilir
#   - tempo: zarf otokorelasyonu; aday BPM b icin tarak puani sum_k ac(k*L_b)/k (k=1..4) x log-normal on bilgi
#     (merkez 120 BPM, 1 oktav) -> yari/cift tempo tarakla, esitlikte on bilgiyle cozulur; ince ayar k=1..8 tarak
#   - vurus fazi: zarfin P aralikli toplami en buyuk faz; olcu basi: 4 fazdan alt bant (<150 Hz) akisi en guclu olan
#   - ton: STFT (8192/4096) 60-2000 Hz genlikleri perde sinifina, Krumhansl-Kessler profilleriyle PEARSON korelasyonu
AN_SR = 22050
AN_HOP = 256
AN_NFFT = 1024
BPM_MIN, BPM_MAX = 60.0, 200.0


def decode_mono(audio_path: str, sr: int = AN_SR, max_s: float = 90.0, offset: float = 0.0, ffmpeg: str = ""):
    """ffmpeg ile mono float32 (numpy). Okunamazsa None."""
    import numpy as np
    p = Path(audio_path)
    ff = _find_ffmpeg(ffmpeg)
    if not p.is_file() or not ff:
        return None
    cmd = [ff, "-hide_banner", "-loglevel", "error"]
    if offset > 0:
        cmd += ["-ss", f"{float(offset):.3f}"]
    if max_s and max_s > 0:
        cmd += ["-t", f"{float(max_s):.3f}"]
    cmd += ["-i", str(p), "-ac", "1", "-ar", str(int(sr)), "-f", "f32le", "pipe:1"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout:
        return None
    return np.frombuffer(r.stdout, dtype="<f4").astype(np.float64)


def _stft_mag(x, n_fft: int, hop: int):
    import numpy as np
    x = np.asarray(x, dtype=np.float64)
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    x = np.pad(x, (n_fft // 2, n_fft // 2))
    nf = 1 + (len(x) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(nf)[:, None]
    w = np.hanning(n_fft)
    out = []
    step = 512                                  # bellek: kare bloklari
    for i in range(0, nf, step):
        out.append(np.abs(np.fft.rfft(x[idx[i:i + step]] * w, axis=1)))
    return np.concatenate(out, axis=0) if out else np.zeros((0, n_fft // 2 + 1))


def onset_envelope(x, sr: int = AN_SR, hop: int = AN_HOP, n_fft: int = AN_NFFT, low_hz: float = 0.0,
                   linear: bool = False):
    """(zarf, kare/sn). low_hz > 0 ise yalniz o frekansin alti (kick zarfi). linear: log sikistirma yok
    (vurgu/olcu basi icin genlik farki korunur)."""
    import numpy as np
    S = _stft_mag(x, n_fft, hop)
    if low_hz > 0:
        S = S[:, : max(2, int(low_hz * n_fft / sr) + 1)]
    L = S if linear else np.log1p(100.0 * S)
    flux = np.maximum(0.0, np.diff(L, axis=0, prepend=L[:1])).sum(axis=1)
    fps = sr / hop
    k = max(1, int(round(0.5 * fps)))
    loc = np.convolve(flux, np.ones(k) / k, "same")
    env = np.maximum(0.0, flux - loc)
    return env, fps


def _autocorr(env):
    import numpy as np
    e = env - env.mean()
    n = len(e)
    f = np.fft.rfft(e, 2 * n)
    ac = np.fft.irfft(f * np.conj(f))[:n]
    ac /= np.maximum(1.0, n - np.arange(n))       # yansiz (ust uste binen kare sayisina bolunur)
    return ac / (ac[0] + 1e-12)


def _ac_at(ac, lag):
    import numpy as np
    return np.interp(lag, np.arange(len(ac)), ac, right=0.0)


def tempo_from_env(env, fps: float) -> dict[str, Any]:
    """{bpm, conf, half, double, period (kare)}; zarf kisaysa bpm=0."""
    import numpy as np
    if len(env) < fps * 4 or float(np.max(env)) <= 0:
        return {"bpm": 0.0, "conf": 0.0, "half": 0.0, "double": 0.0, "period": 0.0}
    ac = np.maximum(0.0, _autocorr(env))
    bpms = np.arange(BPM_MIN, BPM_MAX + 1e-9, 0.1)
    lags = 60.0 * fps / bpms
    comb = sum(_ac_at(ac, k * lags) / k for k in (1, 2, 3, 4))
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 1.0) ** 2)
    score = comb * prior
    i = int(np.argmax(score))
    b0 = float(bpms[i])
    # ince ayar: tarak dislerindeki (k * L) otokorelasyon tepeleri parabolle alt kareye, L = sum(w k t_k) / sum(w k^2)
    L0 = 60.0 * fps / b0
    ks, ts, ws = [], [], []
    for k in range(1, 41):
        c = k * L0
        if c + 3 >= len(ac) * 0.6:
            break
        ic = int(round(c))
        lo = max(1, ic - 2)
        j = lo + int(np.argmax(ac[lo:ic + 3]))
        if j <= 0 or j >= len(ac) - 1 or abs(j - c) > 2.5:
            continue
        y0, y1, y2 = ac[j - 1], ac[j], ac[j + 1]
        den = y0 - 2 * y1 + y2
        d = 0.5 * (y0 - y2) / den if den < 0 else 0.0
        ks.append(k)
        ts.append(j + max(-0.5, min(0.5, d)))
        ws.append(max(1e-6, y1))
    if ks:
        K_ = np.array(ks, dtype=float)
        L = float(np.sum(np.array(ws) * K_ * np.array(ts)) / np.sum(np.array(ws) * K_ * K_))
        bpm = 60.0 * fps / L if abs(L - L0) < 0.05 * L0 else b0
    else:
        bpm = b0
    if abs(bpm - round(bpm * 2.0) / 2.0) <= 0.1:    # yapimcilar tam / yarim BPM kullanir: olcum gurultusu oran bozmasin
        bpm = round(bpm * 2.0) / 2.0
    med = float(np.median(score))
    conf = float(np.clip((score[i] - med) / (score[i] + 1e-12), 0.0, 1.0))
    return {"bpm": round(bpm, 2), "conf": round(conf, 3), "half": round(bpm / 2, 2), "double": round(bpm * 2, 2),
            "period": 60.0 * fps / bpm}


def beat_phase(env, fps: float, period: float, low_env=None, accent_env=None) -> dict[str, float]:
    """Ilk vurus ve ilk olcu basi (sn). low_env (log alt bant akisi) faza katkida bulunur; olcu basi accent_env
    (dogrusal alt bant akisi: vurgu ve bas notasi degisimi genlikle korunur; yoksa low_env) ile secilir."""
    import numpy as np
    if period <= 0 or len(env) < period * 2:
        return {"first_beat": 0.0, "downbeat": 0.0, "db_index": 0, "db_conf": 0.0}
    n = len(env)
    grid = np.arange(0.0, n, period)
    # faz puani: tam bant akisi + alt bant (kick) akisi, ikisi de ortalamasina bolunur -> ara vuruslardaki
    # genis bantli hi-hat'ler fazi yarim vurus kaydirmasin
    sig = env / (float(np.mean(env)) + 1e-12)
    if low_env is not None and float(np.mean(low_env)) > 0:
        sig = sig + 2.0 * low_env / (float(np.mean(low_env)) + 1e-12)
    best, bphi = -1.0, 0.0
    for phi in np.arange(0.0, period, 0.25):
        s = float(_ac_at(sig, phi + grid).sum())
        if s > best:
            best, bphi = s, float(phi)
    src = accent_env if accent_env is not None else (env if low_env is None else low_env)
    bar = 4.0 * period
    bgrid = np.arange(0.0, n, bar)
    sc = [float(_ac_at(src, bphi + m * period + bgrid).sum()) for m in range(4)]
    m = int(np.argmax(sc))
    srt = sorted(sc, reverse=True)
    dconf = float(np.clip((srt[0] - srt[1]) / (srt[0] + 1e-12), 0.0, 1.0))
    lat = 1.0                                    # kare: akis tepesi baslangictan ~1 kare once (olculdu: 11.6 ms)
    return {"first_beat": round((bphi + lat) / fps, 4), "downbeat": round((bphi + m * period + lat) / fps, 4), "db_index": m,
            "db_conf": round(dconf, 3)}


def key_from_audio(x, sr: int = AN_SR) -> dict[str, Any]:
    """{key, camelot, scale, conf, chroma}: Pearson KS (24 ton)."""
    import numpy as np
    n_fft = 8192
    S = _stft_mag(x, n_fft, n_fft // 2)
    if not len(S):
        return {"key": "", "camelot": "", "scale": "", "conf": 0.0, "chroma": [0.0] * 12}
    f = np.fft.rfftfreq(n_fft, 1.0 / sr)
    sel = (f >= 60.0) & (f <= 2000.0)
    pcs = (np.round(12.0 * np.log2(f[sel] / 440.0) + 69.0).astype(int)) % 12
    mag = np.sqrt(S[:, sel]).sum(axis=0)
    chroma = np.bincount(pcs, weights=mag, minlength=12)
    if float(chroma.sum()) <= 0:
        return {"key": "", "camelot": "", "scale": "", "conf": 0.0, "chroma": [0.0] * 12}
    res = []
    for root in range(12):
        rot = np.roll(chroma, -root)
        for prof, sc in ((_MAJ_PROF, "major"), (_MIN_PROF, "minor")):
            res.append((float(np.corrcoef(rot, prof)[0, 1]), root, sc))
    res.sort(reverse=True)
    r1, root, sc = res[0]
    r2 = res[1][0]
    note = _NOTES[root]
    name = f"{note}m" if sc == "minor" else note
    cam = (_CAMELOT_MIN if sc == "minor" else _CAMELOT_MAJ)[note]
    conf = float(np.clip((r1 - r2) * 4.0 + max(0.0, r1 - 0.5), 0.0, 1.0))
    return {"key": name, "camelot": cam, "scale": sc, "conf": round(conf, 3), "corr": round(r1, 3),
            "chroma": [round(float(v / chroma.max()), 3) for v in chroma]}


def analyze_audio_np(x, sr: int = AN_SR) -> dict[str, Any]:
    """Mono numpy ses -> {bpm, bpm_conf, half, double, first_beat, downbeat, db_conf, key, camelot, scale, key_conf}."""
    env, fps = onset_envelope(x, sr)
    t = tempo_from_env(env, fps)
    low, _ = onset_envelope(x, sr, low_hz=150.0)
    acc, _ = onset_envelope(x, sr, low_hz=150.0, linear=True)
    ph = beat_phase(env, fps, t["period"], low, acc)
    k = key_from_audio(x, sr)
    return {"bpm": t["bpm"], "bpm_conf": t["conf"], "half": t["half"], "double": t["double"], **ph,
            "key": k["key"], "camelot": k["camelot"], "scale": k["scale"], "key_conf": k["conf"],
            "duration": round(len(x) / float(sr), 3)}


def analyze_audio(audio_path: str, max_s: float = 90.0, ffmpeg: str = "") -> dict[str, Any]:
    """Dosya -> analyze_audio_np (ilk max_s sn). Okunamazsa {bpm: 0, key: ''}."""
    x = decode_mono(audio_path, AN_SR, max_s, 0.0, ffmpeg)
    if x is None or len(x) < AN_SR:
        return {"bpm": 0.0, "bpm_conf": 0.0, "key": "", "camelot": "", "scale": "", "key_conf": 0.0,
                "first_beat": 0.0, "downbeat": 0.0, "db_conf": 0.0, "half": 0.0, "double": 0.0, "duration": 0.0}
    return analyze_audio_np(x, AN_SR)


def analyze_bpm(audio_path: str, ffmpeg: str = "") -> float:
    """Ses dosyasindan BPM (60-200; spektral akis otokorelasyonu + tarak + yari/cift tempo on bilgisi). B8a."""
    x = decode_mono(audio_path, AN_SR, 60.0, 0.0, ffmpeg)
    if x is None or len(x) < AN_SR * 4:
        return 0.0
    env, fps = onset_envelope(x, AN_SR)
    return round(float(tempo_from_env(env, fps)["bpm"]), 1)


def detect_key(audio_path: str, ffmpeg: str = "") -> dict[str, str]:
    """Muzikal ton + Camelot (ilk 60 sn chroma, Krumhansl-Kessler Pearson). B8a; ayni donus alanlari (+conf)."""
    x = decode_mono(audio_path, AN_SR, 60.0, 0.0, ffmpeg)
    if x is None or len(x) < AN_SR:
        return {"key": "", "camelot": ""}
    k = key_from_audio(x, AN_SR)
    if not k["key"]:
        return {"key": "", "camelot": ""}
    return {"key": k["key"], "camelot": k["camelot"], "scale": k["scale"], "conf": k["conf"]}



def separate_stems(audio_path: str, out_dir: str = "", model: str = "htdemucs_ft.yaml",
                   on_progress: Any = None, cancel: Any = None) -> dict[str, Any]:
    """UVR5 ile 4 kanali (vokal, davul, bas, diger) ayirir. B5b: on_progress(0..1) + cancel (threading.Event)."""
    p = Path(audio_path)
    if not p.is_file():
        return {"ok": False, "error": "Ses dosyası bulunamadı"}
    from app.core import aitools
    import threading
    dest = Path(out_dir) if out_dir else (p.parent / f"{p.stem}_stems")
    dest.mkdir(parents=True, exist_ok=True)
    res = aitools._run_json(
        ["app.tools.uvr_run", str(p), str(dest), model, aitools.models_dir("uvr"), "wav", "fast"],
        (lambda m: "p" in m and on_progress(float(m["p"]))) if on_progress else (lambda _m: None),
        cancel if cancel is not None else threading.Event(),
        "uvr",
    )
    if "error" in res:
        return {"ok": False, "error": str(res["error"])[:200]}
    return {"ok": True, "dir": str(dest), "files": res.get("done") or []}


def _atempo_chain(ratio: float) -> str:
    """FFmpeg atempo filtresi 0.5-2.0 sinirini zincirleyerek asar."""
    r = max(0.25, min(4.0, float(ratio)))
    parts: list[str] = []
    while r > 2.0:
        parts.append("atempo=2.0")
        r /= 2.0
    while r < 0.5:
        parts.append("atempo=0.5")
        r /= 0.5
    parts.append(f"atempo={r:.5f}")
    return ",".join(parts)


def mashup(
    vocal_path: str,
    beat_path: str,
    out_path: str = "",
    *,
    vocal_bpm: float = 0.0,
    beat_bpm: float = 0.0,
    pitch_semi: float = 0.0,
    vocal_offset: float = 0.0,
    auto_uvr: bool = False,
    matchering_ref: str = "",
    vocal_gain_db: float = 1.5,
    beat_gain_db: float = -1.5,
    ffmpeg: str = "",
    ctx: Any = None,
) -> dict[str, Any]:
    """Vokali beat BPM'ine esleyip perde kaydirma + opsiyonel UVR5 & Matchering master ile birlestirir."""
    vp, bp = Path(vocal_path), Path(beat_path)
    if not vp.is_file() or not bp.is_file():
        return {"ok": False, "error": "Vokal veya beat dosyası bulunamadı"}
    ff = _find_ffmpeg(ffmpeg)
    if not ff:
        return {"ok": False, "error": "ffmpeg bulunamadı"}

    if auto_uvr:
        if ctx:
            ctx.set(10, "UVR5 ile vokal ve beat ayrılıyor...")
        s1 = separate_stems(str(vp))
        s2 = separate_stems(str(bp))
        if s1.get("ok"):
            v_cand = next((f for f in s1["files"] if "vokal" in os.path.basename(f).lower() or "vocal" in os.path.basename(f).lower()), "")
            if v_cand:
                vp = Path(v_cand)
        if s2.get("ok"):
            b_cand = next((f for f in s2["files"] if "enstr" in os.path.basename(f).lower() or "no_vocals" in os.path.basename(f).lower()), "")
            if b_cand:
                bp = Path(b_cand)

    if ctx:
        ctx.set(35, "BPM ve ton ölçülüyor...")
    vbpm = float(vocal_bpm or 0) or analyze_bpm(str(vp), ff)
    bbpm = float(beat_bpm or 0) or analyze_bpm(str(bp), ff)
    vkey = detect_key(str(vp), ff)
    bkey = detect_key(str(bp), ff)
    ratio = (bbpm / vbpm) if (vbpm > 0 and bbpm > 0) else 1.0
    while ratio > 1.33:
        ratio /= 2.0
    while ratio < 0.75:
        ratio *= 2.0
    ratio = max(0.75, min(1.33, ratio))

    v_filters: list[str] = ["aresample=44100"]
    semi = float(pitch_semi or 0.0)
    if abs(semi) >= 0.05:
        pf = 2.0 ** (semi / 12.0)
        v_filters.append(f"asetrate=44100*{pf:.6f},aresample=44100")
        ratio = ratio / pf
    if abs(ratio - 1.0) >= 0.005:
        v_filters.append(_atempo_chain(ratio))
    off = float(vocal_offset or 0.0)
    if off > 0.01:
        ms = int(round(off * 1000))
        v_filters.append(f"adelay={ms}|{ms}")
    elif off < -0.01:
        v_filters.append(f"atrim=start={abs(off):.3f},asetpts=PTS-STARTPTS")
    v_filters.append(f"volume={float(vocal_gain_db):+.1f}dB")

    b_filters = [f"aresample=44100,volume={float(beat_gain_db):+.1f}dB"]
    out = Path(out_path) if out_path else converter.out_path(str(vp), "mp3", tag="mashup")
    fc = (
        f"[0:a]{','.join(v_filters)}[v];"
        f"[1:a]{','.join(b_filters)}[b];"
        "[v][b]amix=inputs=2:duration=longest:dropout_transition=2,"
        "loudnorm=I=-14:TP=-1.0:LRA=11[out]"
    )
    acodec = converter.AUDIO_ARGS.get(out.suffix.lstrip(".").lower(), ["-c:a", "libmp3lame", "-q:a", "0"])
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(vp), "-i", str(bp), "-filter_complex", fc, "-map", "[out]", *acodec, str(out)]
    if ctx:
        ctx.set(60, "Mashup miksleniyor...")
        r = ctx.run_proc(cmd, timeout=300)
    else:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=300, creationflags=NO_WINDOW)
    if r.returncode != 0:
        out.unlink(missing_ok=True)
        return {"ok": False, "error": (r.stderr or "Mashup oluşturulamadı")[:200]}

    mastered = False
    if matchering_ref and Path(matchering_ref).is_file():
        try:
            import matchering as mg
            if ctx:
                ctx.set(85, "Matchering ile master alınıyor...")
            m_out = out.with_name(f"{out.stem}_master{out.suffix}")
            mg.process(target=str(out), reference=str(matchering_ref), results=[mg.pcm24(str(m_out))])
            if m_out.is_file():
                out = m_out
                mastered = True
        except Exception:
            pass

    return {
        "ok": True, "out": str(out), "mastered": mastered,
        "vocal_bpm": vbpm, "beat_bpm": bbpm,
        "vocal_key": vkey, "beat_key": bkey,
        "ratio": round(bbpm / vbpm, 3) if (vbpm > 0 and bbpm > 0) else 1.0,
    }


def _first_onset_sec(audio_path: str, ffmpeg: str = "") -> float:
    """Ilk belirgin enerji baslangicini (saniye) bulur; beatgrid buna hizalanir."""
    ff = _find_ffmpeg(ffmpeg)
    if not ff:
        return 0.0
    try:
        r = subprocess.run(
            [ff, "-v", "error", "-t", "5", "-i", str(audio_path), "-ac", "1", "-ar", "4000", "-f", "s16le", "pipe:1"],
            capture_output=True, timeout=15, creationflags=NO_WINDOW,
        )
        raw = r.stdout or b""
        n = len(raw) // 2
        if n < 200:
            return 0.0
        samples = struct.unpack(f"<{n}h", raw[:n * 2])
        win = 200  # 50 ms
        energies = [sum(abs(s) for s in samples[i:i + win]) / win for i in range(0, n - win, win)]
        peak = max(energies) if energies else 0.0
        thresh = peak * 0.35
        for idx, e in enumerate(energies):
            if e >= thresh:
                return round(idx * 0.05, 3)
    except Exception:
        pass
    return 0.0


def build_beatgrid(audio_path: str, duration: float = 0.0, ffmpeg: str = "") -> dict[str, Any]:
    """BPM, tonalite, ilk vurusa hizali beat/downbeat zaman damgalari ve akor haritasi uretir."""
    p = Path(audio_path)
    if not p.is_file():
        return {"ok": False, "error": "Ses dosyasi bulunamadi"}
    bpm = analyze_bpm(str(p), ffmpeg=ffmpeg) or 120.0
    key_info = detect_key(str(p), ffmpeg=ffmpeg)
    dur = duration if duration > 0 else 180.0
    step = 60.0 / bpm
    offset = _first_onset_sec(str(p), ffmpeg=ffmpeg)
    beats: list[float] = []
    downbeats: list[float] = []
    t = offset
    idx = 0
    while t < dur and len(beats) < 2000:
        rt = round(t, 3)
        beats.append(rt)
        if idx % 4 == 0:
            downbeats.append(rt)
        t += step
        idx += 1

    root = key_info.get("key") or "C"
    scale = key_info.get("scale") or "major"
    if root.endswith("m"):  # "Cm" -> "C minor" (detect_key minoru 'm' ile kodlar)
        root = root[:-1]
    chords = [
        {"bar": i + 1, "start": db, "chord": f"{root} {scale}".strip()}
        for i, db in enumerate(downbeats)
    ]
    return {
        "ok": True,
        "bpm": bpm,
        "offset_sec": offset,
        "key": key_info,
        "beats": beats,
        "downbeats": downbeats,
        "chords": chords,
    }


def word_sync_lyrics(lrc_text: str, duration: float = 0.0) -> list[dict[str, Any]]:
    """Enhanced LRC (<mm:ss.xx>) varsa kelime zamanlarini korur; yoksa satiri esit boler."""
    import re
    rows: list[tuple[float, str]] = []
    for ln in (lrc_text or "").splitlines():
        m = re.match(r"^\s*\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\]\s*(.+)$", ln)
        if m:
            sec = int(m.group(1)) * 60 + float(m.group(2))
            txt = m.group(3).strip()
            if txt:
                rows.append((sec, txt))
    rows.sort(key=lambda x: x[0])
    out: list[dict[str, Any]] = []
    wt_re = re.compile(r"<(\d{1,2}):(\d{2}(?:\.\d{1,3})?)>\s*([^<\s]+)")
    for i, (start, raw_txt) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else (duration if duration > start else start + 4.0)
        explicit = wt_re.findall(raw_txt)
        clean_txt = re.sub(r"<\d{1,2}:\d{2}(?:\.\d{1,3})?>", "", raw_txt).strip()
        if explicit:
            w_items = []
            for j, (mm, ss, w) in enumerate(explicit):
                ws = round(int(mm) * 60 + float(ss), 3)
                if j + 1 < len(explicit):
                    we = round(int(explicit[j + 1][0]) * 60 + float(explicit[j + 1][1]), 3)
                else:
                    we = round(end, 3)
                w_items.append({"word": w, "start": ws, "end": max(ws, we)})
            out.append({"start": round(start, 3), "end": round(end, 3), "text": clean_txt, "words": w_items})
            continue
        span = max(0.3, min(12.0, end - start))
        words = clean_txt.split()
        if not words:
            continue
        w_dur = span / len(words)
        w_items = [
            {"word": w, "start": round(start + j * w_dur, 3), "end": round(start + (j + 1) * w_dur, 3)}
            for j, w in enumerate(words)
        ]
        out.append({"start": round(start, 3), "end": round(end, 3), "text": clean_txt, "words": w_items})
    return out

"""Kami Beat B8a: edit/mashup studyosu — cok parcali mashup katmanlari, sample cevirme asistani, chop pedi.

Mashup katmani (kanal rolu 'sample', kanal alani `mashup`):
  mashup: {orig: KAYNAK dosya (asla degismez), sha, part: full|vocals|inst, src: islenen dosya (orig ya da
           ayirma koku), bpm, bpm_conf, key, key_conf, downbeat (kaynak sn), match: bool, mult: 0.5|1|2,
           ratio_auto, semi_auto, semi_fine, tempo_fine (yuzde), nudge_beats, anchor (zaman cizelgesi olcu cizgisi),
           region?: [t0, t1] (kaynak sn; dongu), repeats}
  Klip B6b islenmis-kopya desenini kullanir: clip.proc = {src, semi, ratio} -> path = beat_beatproc.render_processed
  (onbellek recordings/_beatproc/<imza>.wav; Rubber Band R3 parcali + hizalamali). Kimlik ayarinda path = src.
  Yerlestirme: kaynagin ilk olcu basi (downbeat, d sn) islenmis dosyada d / ratio sn'dir; klip baslangici
  anchor - d/ratio + nudge (nudge = nudge_beats x proje vurusu). Ilk eklemede anchor = istenen konumun olcu cizgisi
  (klip negatife dusmesin diye gerekirse bir sonraki olcu). Eslestirme/ince ayar degisince anchor sabit kalir:
  ayni olcu basi ayni yere oturur.
  Tempo eslestirme: oran = proje BPM x m / kaynak BPM, m in {1/2, 1, 2} icinden |log2(oran)| en kucuk olan (yari/cift
  tempo akillica). Ton: kaynak tonu proje tonuna (farkli kipte goreceli majore cevrilerek) en kisa yoldan, -6..+6.
Sample cevirme: analiz (kami_beat.analyze_audio: BPM, ton, guven, olcu basi) + olcu sinirlarinda 1/2/4 olculuk dongu
  adaylari. Ozellik: olcu basina 16 alt adim x (12 chroma + 6 bant enerjisi, log); tekrar puani = adayin ayni boydaki
  baska olcu hizali parcalarla en iyi iki Pearson korelasyonunun ortalamasi; enerji = RMS (dB, parcaya gore 0..1).
  Siralama puani = 0.7 x tekrar + 0.3 x enerji.
Chop pedi (proje alani `chop`): {path: pedin caldigi dosya (eslesmis islenmis kopya ya da kaynak), orig, t0, t1
  (path saniyesi), mode: equal|onset, grid, slices: [{i, t0, t1, key, reverse, gain_db, semi}], bpm}
  'Kaydet': ped vuruslari izgaraya kuantize edilip klip dizisi olarak yazilir (klip: path + src_in/src_out, reverse,
  gain_db, perde -> klip fx 'pitchshift'); render yine TEK yoldan (beat_studio.render_track_audio).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

AN_VER = 3                      # B8b: 3'lu tempo sinifi + harmonik bastirilmis ton (eski onbellek gecersiz)
SR = 48000
LOOP_BARS = (1, 2, 4)
LOOP_TOP = 12
STEPS_PER_BAR = 16
PAD_KEYS = ["1", "2", "3", "4", "q", "w", "e", "r", "a", "s", "d", "f", "z", "x", "c", "v"]
SLICE_MIN, SLICE_MAX = 8, 16
CHOP_FADE = 0.003
_AN_LOCK = threading.Lock()


class FlipError(Exception):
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


def _r(x: float, n: int = 6) -> float:
    return round(float(x), n)


def _bpm(proj: dict[str, Any]) -> float:
    b = _num(proj.get("bpm"), 120.0)
    return b if b > 0 else 120.0


# ================================================================ eslestirme kurallari
def match_ratio(src_bpm: float, proj_bpm: float) -> tuple[float, float]:
    """(oran, m): kaynak x oran = proje x m, m in {0.5, 1, 2}; |log2(oran)| en kucuk; [0.5, 2] sinirli."""
    s, p = _num(src_bpm, 0.0), _num(proj_bpm, 0.0)
    if s <= 0 or p <= 0:
        return 1.0, 1.0
    best = min(((p * m / s, m) for m in (0.5, 1.0, 2.0)), key=lambda x: abs(math.log2(x[0])))
    return _r(max(0.5, min(2.0, best[0]))), best[1]


def match_semi(src_key: str, proj_key: str) -> int:
    """Kaynak tonundan proje tonuna en kisa yarim ton (-6..+6). Kipler farkliysa goreceli major uzerinden."""
    from app.core import beat_vstmap
    a, b = beat_vstmap.parse_key(src_key), beat_vstmap.parse_key(proj_key)
    if a is None or b is None:
        return 0
    pa = (a[0] + 3) % 12 if a[1] == "minor" else a[0]
    pb = (b[0] + 3) % 12 if b[1] == "minor" else b[0]
    if a[1] == b[1]:
        pa, pb = a[0], b[0]
    d = (pb - pa) % 12
    return d - 12 if d > 6 else d


# ================================================================ analiz (sha1 onbellekli)
def _cache_dir() -> Path:
    from app.core import beat_studio
    d = beat_studio.recordings_dir() / "_flip"
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_sha1(path: str) -> str:
    from app.core import beat_vocalref
    return beat_vocalref.file_sha1(path)


def analyze(path: str, force: bool = False, max_s: float = 240.0) -> dict[str, Any]:
    """Dosya analizi (BPM, ton, guven, olcu basi, sure) + dongu adaylari; sha1 ile onbellek."""
    from app.core import kami_beat
    p = str(path or "")
    if not os.path.isfile(p):
        raise FlipError("file_missing", "Ses dosyası bulunamadı.")
    sha = file_sha1(p)
    fp = _cache_dir() / f"{sha}.json"
    if not force and fp.is_file():
        try:
            d = json.loads(fp.read_text("utf-8"))
            if d.get("v") == AN_VER:
                return dict(d, cached=True, path=p)
        except (OSError, ValueError):
            pass
    with _AN_LOCK:
        x = kami_beat.decode_mono(p, kami_beat.AN_SR, max_s)
        if x is None or len(x) < kami_beat.AN_SR * 2:
            raise FlipError("too_short", "Ses okunamadı ya da çok kısa (en az 2 sn).")
        a = kami_beat.analyze_audio_np(x, kami_beat.AN_SR)
        loops = loop_candidates(x, kami_beat.AN_SR, a["bpm"], a["downbeat"]) if a["bpm"] > 0 else []
    d = {"v": AN_VER, "sha": sha, **a, "loops": loops, "t": time.time()}
    try:
        fp.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
    except OSError:
        pass
    return dict(d, cached=False, path=p)


def _bar_features(x, sr: int, bpm: float, downbeat: float):
    """Olcu basina (STEPS_PER_BAR, 18) ozellik dizisi + olcu RMS (dB). Dondurur (F [bars, steps, 18], rms [bars], t0s)."""
    import numpy as np
    bar = 4.0 * 60.0 / bpm
    nb = int((len(x) / sr - downbeat) // bar)
    if nb < 2:
        return None, None, None
    step = bar / STEPS_PER_BAR
    n_fft = 2048
    w = np.hanning(n_fft)
    f = np.fft.rfftfreq(n_fft, 1.0 / sr)
    sel = (f >= 60.0) & (f <= 4000.0)
    pcs = (np.round(12.0 * np.log2(f[sel] / 440.0) + 69.0).astype(int)) % 12
    edges = [20, 150, 400, 1000, 2500, 6000, 11000]
    bidx = np.digitize(f, edges) - 1
    feats = np.zeros((nb, STEPS_PER_BAR, 18))
    rms = np.zeros(nb)
    for b in range(nb):
        t0 = downbeat + b * bar
        seg = x[int(t0 * sr): int((t0 + bar) * sr)]
        rms[b] = 20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9) if len(seg) else -120.0
        for s in range(STEPS_PER_BAR):
            c = int((t0 + (s + 0.5) * step) * sr)
            fr = x[max(0, c - n_fft // 2): max(0, c - n_fft // 2) + n_fft]
            if len(fr) < n_fft:
                fr = np.pad(fr, (0, n_fft - len(fr)))
            mag = np.abs(np.fft.rfft(fr * w))
            ch = np.bincount(pcs, weights=mag[sel], minlength=12)
            be = np.array([mag[bidx == k].sum() for k in range(6)])
            feats[b, s, :12] = np.log1p(ch)
            feats[b, s, 12:] = np.log1p(be)
    t0s = [downbeat + b * bar for b in range(nb)]
    return feats, rms, t0s


def _pearson(a, b) -> float:
    import numpy as np
    a = a - a.mean()
    b = b - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 0 else 0.0


def loop_candidates(x, sr: int, bpm: float, downbeat: float, bars: tuple[int, ...] = LOOP_BARS,
                    top: int = LOOP_TOP) -> list[dict[str, Any]]:
    """Olcu sinirlarinda dongu adaylari (kaynak sn), puana gore sirali."""
    import numpy as np
    F, rms, t0s = _bar_features(x, sr, bpm, downbeat)
    if F is None:
        return []
    nb = len(t0s)
    bar = 4.0 * 60.0 / bpm
    rmax, rmin = float(rms.max()), float(max(rms.min(), rms.max() - 40.0))
    out = []
    for L in bars:
        if nb < 2 * L:
            continue
        vecs = [F[k:k + L].reshape(-1) for k in range(nb - L + 1)]
        for k in range(nb - L + 1):
            sims = [_pearson(vecs[k], vecs[j]) for j in range(nb - L + 1) if abs(j - k) >= L]
            if not sims:
                continue
            sims.sort(reverse=True)
            rep = float(np.mean(sims[:2]))
            e = float(np.mean(rms[k:k + L]))
            en = float(np.clip((e - rmin) / max(1e-6, rmax - rmin), 0.0, 1.0))
            out.append({"bars": L, "t0": _r(t0s[k], 4), "t1": _r(t0s[k] + L * bar, 4), "bar_index": k,
                        "repeat": round(max(0.0, rep), 3), "energy": round(en, 3),
                        "score": round(0.7 * max(0.0, rep) + 0.3 * en, 3)})
    # ayni boyda ust uste binen adaylardan yalniz en iyisi (cesitlilik)
    out.sort(key=lambda c: -c["score"])
    keep: list[dict[str, Any]] = []
    for c in out:
        if any(k["bars"] == c["bars"] and min(k["t1"], c["t1"]) - max(k["t0"], c["t0"]) > 1e-6 for k in keep):
            continue
        keep.append(c)
        if len(keep) >= top:
            break
    for i, c in enumerate(keep):
        c["id"] = f"L{i + 1}"
    return keep


# ================================================================ mashup katmani
def _separate(orig: str, part: str, progress=None, cancel=None) -> str:
    from app.core import beat_vocalref
    r = beat_vocalref.separate(orig, (lambda f, s="": progress(0.05 + 0.3 * f, s)) if progress else None, cancel)
    if not r.get("ok"):
        if r.get("error") == "uvr_missing":
            raise FlipError("uvr_missing", "Vokal/enstrüman ayırma için UVR gerekli. " + str(r.get("hint") or
                            "Kami > Ayarlar > Yapay zekâ araçları > UVR'yi kur."), hint=r.get("hint"))
        raise FlipError("separation_failed", f"Ayırma başarısız: {r.get('error')}")
    f = r.get("vocals") if part == "vocals" else r.get("inst")
    if not f or not os.path.isfile(f):
        raise FlipError("separation_failed", "Ayırma kökü bulunamadı.")
    return str(f)


def layer_plan(meta: dict[str, Any], proj_bpm: float, proj_key: str) -> dict[str, Any]:
    """meta -> {ratio, semi, mult, ratio_auto, semi_auto} (ince ayar dahil)."""
    from app.core import beat_beatproc as BP
    key_unc = key_uncertain(meta)
    tempo_unc = bool(meta.get("bpm_uncertain")) and not meta.get("bpm_pick")
    if meta.get("match", True):
        # 08.12: tempo belirsizse (3'lu akraba sinif, orn. 165 / 110) kullanici secmeden tempo eslemesi yapilmaz
        src_bpm = _num(meta.get("bpm_pick"), 0.0) or _num(meta.get("bpm"), 0.0)
        ra, mult = (1.0, 1.0) if tempo_unc else match_ratio(src_bpm, proj_bpm)
        # B8b: ton guveni dusukse (< KEY_UNCERTAIN) ton eslemesi otomatik yapilmaz; kullanici semi_fine ile secer
        sa = 0 if key_unc else match_semi(str(meta.get("key") or ""), proj_key)
    else:
        ra, mult, sa = 1.0, 1.0, 0
    ratio = ra * (1.0 + _num(meta.get("tempo_fine"), 0.0) / 100.0)
    semi = sa + _num(meta.get("semi_fine"), 0.0)
    return {"ratio": _r(max(BP.RATIO_MIN, min(BP.RATIO_MAX, ratio))), "semi": round(max(-BP.SEMI_MAX, min(BP.SEMI_MAX, semi)), 2),
            "mult": mult, "ratio_auto": ra, "semi_auto": sa, "key_uncertain": key_unc, "tempo_uncertain": tempo_unc,
            "bpm_alt": meta.get("bpm_alt") or 0.0}


def key_uncertain(meta: dict[str, Any]) -> bool:
    """Ton belirsiz mi (B8b): key_uncertain bayragi ya da key_conf < KEY_UNCERTAIN; eski meta (conf yok) -> belirsiz degil."""
    from app.core import kami_beat
    if not str(meta.get("key") or ""):
        return True
    if "key_uncertain" in meta:
        return bool(meta.get("key_uncertain"))
    c = meta.get("key_conf")
    return c is not None and _num(c, 1.0) < kami_beat.KEY_UNCERTAIN


def _render_layer(meta: dict[str, Any], plan: dict[str, Any], progress=None, cancel=None) -> tuple[str, dict[str, Any] | None]:
    from app.core import beat_beatproc as BP
    p = BP.normalize_proc({"src": meta["src"], "semi": plan["semi"], "ratio": plan["ratio"]})
    if BP.is_identity(p):
        return meta["src"], None
    try:
        path = BP.render_processed(p, (lambda f, s="": progress(0.4 + 0.55 * f, s)) if progress else None,
                                   (lambda: cancel.is_set()) if cancel is not None else None)
    except BP.ProcError as exc:
        raise FlipError(exc.code, exc.msg)
    return path, p


def _layer_clips(meta: dict[str, Any], plan: dict[str, Any], path: str, proc: dict[str, Any] | None,
                 proj_bpm: float) -> list[dict[str, Any]]:
    from app.core import beat_clips, beat_studio
    ratio = plan["ratio"]
    L = beat_studio.audio_duration(path) or 0.0
    nudge = _num(meta.get("nudge_beats"), 0.0) * 60.0 / proj_bpm
    anchor = _num(meta.get("anchor"), 0.0)
    reg = meta.get("region")
    out = []
    base = {"path": path, "take_id": "", "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "src_len": _r(L)}
    if proc:
        base["proc"] = proc
    if isinstance(reg, list) and len(reg) == 2:
        a, b = _num(reg[0], 0.0) / ratio, _num(reg[1], 0.0) / ratio
        b = min(b, L) if L else b
        reps = max(1, min(64, int(_num(meta.get("repeats"), 1))))
        for k in range(reps):
            st = anchor + nudge + k * (b - a)
            src_in = a + max(0.0, -st)
            out.append(beat_clips.normalize(dict(base, id=beat_clips._new_id(), src_in=_r(src_in), src_out=_r(b),
                                                 start=_r(max(0.0, st)), fade_in=0.002, fade_out=0.002)))
        return out
    d = _num(meta.get("downbeat"), 0.0) / ratio if meta.get("align", True) else 0.0
    st = anchor - d + nudge
    src_in = max(0.0, -st)
    out.append(beat_clips.normalize(dict(base, id=beat_clips._new_id(), src_in=_r(src_in), src_out=_r(L or src_in + 1.0),
                                         start=_r(max(0.0, st)))))
    return out


def mashup_add(proj: dict[str, Any], path: str, part: str = "full", match: bool = True, at: float = 0.0,
               semi_fine: float = 0.0, tempo_fine: float = 0.0, align: bool = True, nudge_beats: float = 0.0,
               name: str = "", region: tuple[float, float] | None = None, repeats: int = 1, track: str = "",
               progress: Callable[[float, str], None] | None = None, cancel: threading.Event | None = None) -> dict[str, Any]:
    """Yeni 'sample' kanali (ya da track verilirse o kanala) mashup katmani. Proje yerinde degisir."""
    from app.core import beat_layers, beat_warp
    orig = os.path.abspath(str(path or ""))
    if not os.path.isfile(orig):
        raise FlipError("file_missing", "Ses dosyası bulunamadı.")
    part = part if part in ("full", "vocals", "inst") else "full"
    prog = progress or (lambda f, s="": None)
    prog(0.02, "Analiz (BPM / ton / ölçü başı)…")
    an = analyze(orig)
    src = orig if part == "full" else _separate(orig, part, prog, cancel)
    bpm = _bpm(proj)
    bar = 4.0 * 60.0 / bpm
    at = max(0.0, _num(at, 0.0))
    org = beat_warp.grid_origin(proj, at)
    anchor = org + math.ceil((at - org) / bar - 1e-6) * bar if at > org else org
    meta: dict[str, Any] = {"orig": orig, "sha": an["sha"], "part": part, "src": src, "bpm": an["bpm"],
                            "bpm_conf": an["bpm_conf"], "key": an["key"], "key_conf": an["key_conf"],
                            "key_uncertain": bool(an.get("key_uncertain", _num(an.get("key_conf"), 1.0) < 0.4)),
                            "bpm_uncertain": bool(an.get("bpm_uncertain")), "bpm_alt": an.get("bpm_alt") or 0.0,
                            "downbeat": an["downbeat"], "match": bool(match), "semi_fine": _num(semi_fine, 0.0),
                            "tempo_fine": max(-25.0, min(25.0, _num(tempo_fine, 0.0))), "nudge_beats": _num(nudge_beats, 0.0),
                            "align": bool(align), "anchor": _r(anchor), "repeats": max(1, int(_num(repeats, 1)))}
    if region:
        a, b = sorted((_num(region[0], 0.0), _num(region[1], 0.0)))
        if b - a < 0.05:
            raise FlipError("bad_region", "Döngü bölgesi çok kısa.")
        meta["region"] = [_r(a, 4), _r(b, 4)]
    plan = layer_plan(meta, bpm, str(proj.get("key") or ""))
    if not region and meta["align"]:            # klip negatife dusmesin: olcu olcu ileri
        d = meta["downbeat"] / plan["ratio"] - meta["nudge_beats"] * 60.0 / bpm
        while meta["anchor"] - d < -1e-6:
            meta["anchor"] = _r(meta["anchor"] + bar)
    meta.update(mult=plan["mult"], ratio_auto=plan["ratio_auto"], semi_auto=plan["semi_auto"])
    prog(0.4, "Ton / tempo eşleniyor (Rubber Band)…")
    fpath, proc = _render_layer(meta, plan, prog, cancel)
    clips = _layer_clips(meta, plan, fpath, proc, bpm)
    if track:
        tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track), None)
        if tr is None:
            raise FlipError("track_not_found", "Kanal bulunamadı.")
    else:
        tracks = proj.get("tracks") or []
        stem = os.path.splitext(os.path.basename(orig))[0][:28]
        label = {"vocals": " (vokal)", "inst": " (enstrüman)"}.get(part, "")
        tr = beat_layers.new_track(tracks, role="sample", name=(name or f"{stem}{label}")[:40])
        tr["volume_db"] = -3.0
        proj["tracks"] = beat_layers.add_track(tracks, tr)
        if not any(t is tr for t in proj["tracks"]):
            raise FlipError("too_many_tracks", "En fazla 24 kanal.")
    tr["mashup"] = meta
    tr.setdefault("clips", []).extend(clips)
    prog(1.0, "Hazır")
    return {"track": tr["id"], "clips": [c["id"] for c in clips], "plan": plan, "meta": meta,
            "analysis": {k: an.get(k) for k in ("bpm", "bpm_conf", "bpm_uncertain", "bpm_alt", "key", "key_conf", "key_uncertain", "key_candidates",
                                                "downbeat", "first_beat", "db_conf")}}


def mashup_update(proj: dict[str, Any], track: str, match: bool | None = None, semi_fine: float | None = None,
                  tempo_fine: float | None = None, part: str | None = None, nudge_beats: float | None = None,
                  align: bool | None = None, progress=None, cancel=None, bpm_pick: float | None = None) -> dict[str, Any]:
    """Katman ayarini degistirir; klipler KAYNAKTAN yeniden uretilir (anchor sabit). Kanal fx/ses korunur."""
    tr = next((t for t in proj.get("tracks") or [] if t.get("id") == track), None)
    if tr is None or not isinstance(tr.get("mashup"), dict):
        raise FlipError("not_mashup", "Bu kanal bir mashup katmanı değil.")
    meta = dict(tr["mashup"])
    if match is not None:
        meta["match"] = bool(match)
    if semi_fine is not None:
        meta["semi_fine"] = _num(semi_fine, 0.0)
    if tempo_fine is not None:
        meta["tempo_fine"] = max(-25.0, min(25.0, _num(tempo_fine, 0.0)))
    if nudge_beats is not None:
        meta["nudge_beats"] = _num(nudge_beats, 0.0)
    if align is not None:
        meta["align"] = bool(align)
    if bpm_pick is not None:                          # tempo belirsizken kullanicinin sectigi kaynak BPM (0 = secimi kaldir)
        meta["bpm_pick"] = max(0.0, min(300.0, _num(bpm_pick, 0.0)))
    if part is not None and part in ("full", "vocals", "inst") and part != meta.get("part"):
        meta["part"] = part
        meta["src"] = meta["orig"] if part == "full" else _separate(meta["orig"], part, progress, cancel)
    if not os.path.isfile(meta.get("src") or ""):
        raise FlipError("file_missing", "Katmanın kaynak dosyası diskte yok.")
    bpm = _bpm(proj)
    plan = layer_plan(meta, bpm, str(proj.get("key") or ""))
    meta.update(mult=plan["mult"], ratio_auto=plan["ratio_auto"], semi_auto=plan["semi_auto"])
    fpath, proc = _render_layer(meta, plan, progress, cancel)
    tr["clips"] = _layer_clips(meta, plan, fpath, proc, bpm)
    tr["mashup"] = meta
    return {"track": tr["id"], "plan": plan, "meta": meta, "clips": [c["id"] for c in tr["clips"]]}


# ================================================================ chop pedi
def _onsets(x, sr: int, t0: float, t1: float, max_n: int = SLICE_MAX) -> list[float]:
    """[t0, t1) icinde en guclu baslangiclar (sn, artan), en az 40 ms arayla."""
    import numpy as np
    from app.core import kami_beat
    seg = x[int(t0 * sr): int(t1 * sr)]
    if len(seg) < sr * 0.1:
        return []
    env, fps = kami_beat.onset_envelope(seg, sr, 128, 512)
    if not len(env) or float(env.max()) <= 0:
        return []
    peaks = [i for i in range(1, len(env) - 1) if env[i] > 0 and env[i] >= env[i - 1] and env[i] > env[i + 1]]
    peaks.sort(key=lambda i: -env[i])
    thr = float(env.max()) * 0.12
    gap = 0.04 * fps
    chosen: list[int] = []
    for i in peaks:
        if env[i] < thr or len(chosen) >= max_n:
            break
        if all(abs(i - j) >= gap for j in chosen):
            chosen.append(i)
    return sorted(t0 + max(0.0, (i - 0.5) / fps) for i in chosen)


def chop_slices(path: str, t0: float, t1: float, mode: str = "equal", grid: str = "1/16", bpm: float = 0.0,
                count: int = 0) -> list[dict[str, Any]]:
    """Bolgeyi 8-16 dilime boler. equal: dilim = grid notasi (bpm verilirse), sayi 8..16'ya sikistirilir; ya da
    count. onset: en guclu gecisler (ilk dilim bolge basindan), 8'den azsa en uzun dilimler esit bolunur."""
    from app.core import beat_warp, kami_beat
    a, b = sorted((max(0.0, _num(t0, 0.0)), _num(t1, 0.0)))
    if b - a < 0.08:
        raise FlipError("bad_region", "Chop bölgesi çok kısa.")
    if mode == "onset":
        x = kami_beat.decode_mono(path, kami_beat.AN_SR, b + 0.5, 0.0)
        if x is None:
            raise FlipError("file_missing", "Ses okunamadı.")
        on = [t for t in _onsets(x, kami_beat.AN_SR, a, b) if t - a > 0.02 and b - t > 0.02]
        cuts = sorted(set([a] + on))[:SLICE_MAX]
        bounds = cuts + [b]
        while len(bounds) - 1 < SLICE_MIN:                       # en uzun dilimi ikiye bol
            k = max(range(len(bounds) - 1), key=lambda i: bounds[i + 1] - bounds[i])
            bounds.insert(k + 1, (bounds[k] + bounds[k + 1]) / 2.0)
    else:
        if count:
            n = int(count)
        elif bpm > 0:
            n = int(round((b - a) / beat_warp.grid_step(bpm, grid)))
        else:
            n = 16 if grid == "1/16" else 8
        n = max(SLICE_MIN, min(SLICE_MAX, n))
        bounds = [a + (b - a) * i / n for i in range(n + 1)]
    out = []
    for i in range(len(bounds) - 1):
        out.append({"i": i, "t0": _r(bounds[i], 5), "t1": _r(bounds[i + 1], 5), "key": PAD_KEYS[i] if i < 16 else "",
                    "reverse": False, "gain_db": 0.0, "semi": 0.0})
    return out


def normalize_chop(ch: Any) -> dict[str, Any] | None:
    if not isinstance(ch, dict) or not ch.get("path"):
        return None
    sl = []
    for i, s in enumerate(ch.get("slices") or []):
        if not isinstance(s, dict):
            continue
        a, b = _num(s.get("t0"), -1.0), _num(s.get("t1"), -1.0)
        if a < 0 or b <= a:
            continue
        sl.append({"i": len(sl), "t0": _r(a, 5), "t1": _r(b, 5), "key": str(s.get("key") or (PAD_KEYS[len(sl)] if len(sl) < 16 else "")),
                   "reverse": bool(s.get("reverse")), "gain_db": round(max(-24.0, min(12.0, _num(s.get("gain_db"), 0.0))), 2),
                   "semi": round(max(-12.0, min(12.0, _num(s.get("semi"), 0.0))), 2)})
    return {"path": str(ch["path"]), "orig": str(ch.get("orig") or ch["path"]), "t0": _r(_num(ch.get("t0"), 0.0), 5),
            "t1": _r(_num(ch.get("t1"), 0.0), 5), "mode": "onset" if ch.get("mode") == "onset" else "equal",
            "grid": str(ch.get("grid") or "1/16"), "slices": sl[:SLICE_MAX], "bpm": _num(ch.get("bpm"), 0.0),
            "proc": ch.get("proc") if isinstance(ch.get("proc"), dict) else None}


def chop_setup(proj: dict[str, Any], path: str, t0: float, t1: float, mode: str = "equal", grid: str = "1/16",
               match: bool = True, count: int = 0, progress=None, cancel=None) -> dict[str, Any]:
    """Chop pedini kurar. path bir kaynak dosya (t0/t1 kaynak sn). match ise once projeye eslesmis islenmis kopya
    (mashup ile ayni proc deseni) uretilir ve bolge o dosyanin saniyesine cevrilir. Proje alani `chop` yazilir."""
    orig = os.path.abspath(str(path or ""))
    if not os.path.isfile(orig):
        raise FlipError("file_missing", "Ses dosyası bulunamadı.")
    bpm = _bpm(proj)
    a, b = sorted((_num(t0, 0.0), _num(t1, 0.0)))
    fpath, proc, ratio = orig, None, 1.0
    if match:
        an = analyze(orig)
        meta = {"src": orig, "bpm": an["bpm"], "key": an["key"], "match": True}
        plan = layer_plan(meta, bpm, str(proj.get("key") or ""))
        fpath, proc = _render_layer(meta, plan, progress, cancel)
        ratio = plan["ratio"]
    a2, b2 = a / ratio, b / ratio
    sl = chop_slices(fpath, a2, b2, mode, grid, bpm if match else 0.0, count)
    ch = normalize_chop({"path": fpath, "orig": orig, "t0": a2, "t1": b2, "mode": mode, "grid": grid, "slices": sl,
                         "bpm": bpm, "proc": proc})
    proj["chop"] = ch
    return ch


def chop_set_slice(proj: dict[str, Any], i: int, reverse: bool | None = None, gain_db: float | None = None,
                   semi: float | None = None) -> dict[str, Any]:
    ch = normalize_chop(proj.get("chop"))
    if ch is None:
        raise FlipError("no_chop", "Önce chop pedini kur.")
    if not 0 <= int(i) < len(ch["slices"]):
        raise FlipError("bad_slice", "Dilim yok.")
    s = ch["slices"][int(i)]
    if reverse is not None:
        s["reverse"] = bool(reverse)
    if gain_db is not None:
        s["gain_db"] = _num(gain_db, 0.0)
    if semi is not None:
        s["semi"] = _num(semi, 0.0)
    proj["chop"] = normalize_chop(ch)
    return proj["chop"]


def chop_write(proj: dict[str, Any], hits: list[dict[str, Any]], track: str = "", grid: str = "1/16",
               choke: bool = True) -> dict[str, Any]:
    """Ped vuruslari [{slice, t}] (t: zaman cizelgesi sn) -> izgaraya kuantize klip dizisi. choke: bir sonraki
    vurusta onceki dilim kesilir (MPC 'mono'). track bos ise yeni 'sample' kanali 'Chop'."""
    from app.core import beat_clips, beat_layers, beat_studio, beat_warp
    ch = normalize_chop(proj.get("chop"))
    if ch is None:
        raise FlipError("no_chop", "Önce chop pedini kur.")
    if not os.path.isfile(ch["path"]):
        raise FlipError("file_missing", "Chop dosyası diskte yok.")
    q = []
    for h in hits or []:
        try:
            i = int(h.get("slice"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not 0 <= i < len(ch["slices"]):
            continue
        t = max(0.0, _num(h.get("t"), -1.0))
        tq = beat_warp.nearest_grid(proj, t, grid) if grid else t
        q.append((round(max(0.0, tq), 6), i))
    if not q:
        raise FlipError("no_hits", "Kaydedilecek ped vuruşu yok.")
    q.sort()
    dedup: list[tuple[float, int]] = []
    for t, i in q:                                   # ayni izgara noktasinda son vurus kazanir
        if dedup and abs(dedup[-1][0] - t) < 1e-6:
            dedup[-1] = (t, i)
        else:
            dedup.append((t, i))
    if track:
        tr = next((x for x in proj.get("tracks") or [] if x.get("id") == track), None)
        if tr is None:
            raise FlipError("track_not_found", "Kanal bulunamadı.")
    else:
        tracks = proj.get("tracks") or []
        tr = beat_layers.new_track(tracks, role="sample", name="Chop")
        proj["tracks"] = beat_layers.add_track(tracks, tr)
        if not any(t is tr for t in proj["tracks"]):
            raise FlipError("too_many_tracks", "En fazla 24 kanal.")
    L = beat_studio.audio_duration(ch["path"]) or 0.0
    made = []
    for k, (t, i) in enumerate(dedup):
        s = ch["slices"][i]
        dur = s["t1"] - s["t0"]
        if choke and k + 1 < len(dedup):
            dur = min(dur, dedup[k + 1][0] - t)
        if dur < 0.01:
            continue
        if s["reverse"]:                 # ters: dilimin SONUNDAN dur kadar (ters calinca dilim sonu basta duyulur)
            si, so = s["t1"] - dur, s["t1"]
        else:
            si, so = s["t0"], s["t0"] + dur
        c: dict[str, Any] = {"id": beat_clips._new_id(), "path": ch["path"], "take_id": "", "src_in": _r(si),
                             "src_out": _r(so), "start": _r(t), "gain_db": s["gain_db"],
                             "fade_in": CHOP_FADE, "fade_out": CHOP_FADE, "chop": i}
        if L:
            c["src_len"] = _r(L)
        if ch.get("proc"):
            c["proc"] = ch["proc"]
        if s["reverse"]:
            c["reverse"] = True
        if abs(s["semi"]) >= 0.01:
            c["fx"] = [{"type": "pitchshift", "semitones": s["semi"]}]
        c = beat_clips.normalize(c)
        tr.setdefault("clips", []).append(c)
        made.append(c["id"])
    return {"track": tr["id"], "clips": made, "hits": len(dedup)}

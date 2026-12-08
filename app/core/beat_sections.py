"""Kami Beat Asama 1c: beat analizi + bolum haritasi (intro/verse/nakarat/kopru/outro tahmini).

Yol: bar basina ozellik vektoru (log bant enerjileri + RMS) -> komsu pencere farkindan yenilik egrisi ->
tepe secimi (en az MIN_SECTION_BARS bar) -> sinirlar bar izgarasina oturur -> benzer bolumler gruplanir ->
etiket kurallari (tekrar eden + en yuksek enerjili grup = Nakarat, ilk dusuk enerji = Intro ...).
librosa varsa ozellikler MFCC + chroma ile (daha iyi tekrar algisi); yoksa saf numpy enerji/bant yedegi.
Etiketler TAHMINDIR; kullanici cift tikla yeniden adlandirir.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
import uuid
from typing import Any

log = logging.getLogger(__name__)

MIN_SECTION_BARS = 4
ANALYSIS_SR = 11025          # bolum analizi icin yeterli; 1 saatlik beat ~160 MB float32 mono
_BANDS = (0, 150, 400, 1000, 2500, 5000, 1e9)

_PROGRESS_LOCK = threading.Lock()
PROGRESS: dict[str, Any] = {"pid": "", "stage": "", "pct": 0, "running": False, "t": 0.0}


def _set_progress(pid: str, stage: str, pct: int, running: bool = True) -> None:
    with _PROGRESS_LOCK:
        PROGRESS.update({"pid": pid, "stage": stage, "pct": int(pct), "running": running, "t": time.time()})


def get_progress() -> dict[str, Any]:
    with _PROGRESS_LOCK:
        return dict(PROGRESS)


def has_librosa() -> bool:
    try:
        import librosa  # noqa: F401
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- ozellikler
def _bar_spans(n_samples: int, sr: int, bar: float, offset: float) -> list[tuple[int, int, int]]:
    """Zaman cizelgesi bar izgarasi (0'dan) ile kesisen barlar: [(bar_indeksi, s0, s1)] ornek araliklari.
    offset = sesin 0. orneginin zaman cizelgesindeki konumu. Yarisindan azi seste olan barlar atilir."""
    dur = n_samples / float(sr)
    out: list[tuple[int, int, int]] = []
    if bar <= 0 or dur <= 0:
        return out
    k0 = int(math.floor(offset / bar + 1e-9))
    k1 = int(math.ceil((offset + dur) / bar - 1e-9))
    for k in range(max(0, k0), k1):
        a = max(0.0, k * bar - offset)
        b = min(dur, (k + 1) * bar - offset)
        if b - a >= bar * 0.5:
            out.append((k, int(round(a * sr)), int(round(b * sr))))
    return out


def _bar_features_numpy(mono, sr: int, spans):
    import numpy as np
    feats = []
    win = 2048
    freqs = np.fft.rfftfreq(win, 1.0 / sr)
    band_idx = [(freqs >= lo) & (freqs < hi) for lo, hi in zip(_BANDS[:-1], _BANDS[1:])]
    hann = np.hanning(win).astype("float32")
    for _, s0, s1 in spans:
        seg = mono[s0:s1]
        rms = float(np.sqrt(np.mean(seg.astype("float64") ** 2))) if len(seg) else 0.0
        n_fr = max(1, (len(seg) - win) // win + 1)
        acc = np.zeros(len(band_idx))
        cnt = 0
        for i in range(n_fr):
            fr = seg[i * win:(i + 1) * win]
            if len(fr) < win:
                break
            sp = np.abs(np.fft.rfft(fr * hann)) ** 2
            acc += np.array([sp[m].sum() for m in band_idx])
            cnt += 1
        acc = acc / max(1, cnt)
        feats.append([20.0 * math.log10(max(rms, 1e-6))] + [10.0 * math.log10(max(v, 1e-10)) for v in acc])
    return np.asarray(feats, dtype="float64")


def _bar_features_librosa(mono, sr: int, spans):
    import librosa
    import numpy as np
    hop = 512
    mf = librosa.feature.mfcc(y=mono, sr=sr, n_mfcc=13, hop_length=hop)
    ch = librosa.feature.chroma_stft(y=mono, sr=sr, hop_length=hop)
    rms = librosa.feature.rms(y=mono, hop_length=hop)[0]
    feats = []
    for _, s0, s1 in spans:
        f0, f1 = s0 // hop, max(s0 // hop + 1, s1 // hop)
        r = float(np.mean(rms[f0:f1])) if f1 > f0 else 0.0
        feats.append(np.concatenate([[20.0 * math.log10(max(r, 1e-6))], mf[:, f0:f1].mean(axis=1),
                                     ch[:, f0:f1].mean(axis=1) * 10.0]))
    return np.asarray(feats, dtype="float64")


# ---------------------------------------------------------------- sinir + etiket
def _novelty(z, w: int = 2):
    import numpy as np
    n = len(z)
    nov = np.zeros(n)
    for k in range(1, n):
        a = z[max(0, k - w):k].mean(axis=0)
        b = z[k:min(n, k + w)].mean(axis=0)
        nov[k] = float(np.linalg.norm(a - b))
    return nov


def _pick_boundaries(nov, n: int, min_len: int) -> list[int]:
    """Guclu tepeden zayifa: her sinir iki yandaki sinirlara/uclara en az min_len bar uzaklikta olmali."""
    import numpy as np
    if n < 2 * min_len:
        return []
    vals = nov[1:]
    thr = float(np.mean(vals) + 0.5 * np.std(vals))
    cand = [k for k in range(1, n) if nov[k] >= thr and nov[k] >= nov[k - 1] and (k + 1 >= n or nov[k] >= nov[k + 1])]
    cand.sort(key=lambda k: -nov[k])
    chosen: list[int] = []
    for k in cand:
        if k < min_len or n - k < min_len:
            continue
        if all(abs(k - c) >= min_len for c in chosen):
            chosen.append(k)
    return sorted(chosen)


def _group_segments(means) -> list[int]:
    """Ortalama vektoru birbirine yakin bolumleri ayni gruba koyar (basit tek baglantili kumeleme)."""
    import numpy as np
    m = len(means)
    if m == 0:
        return []
    d = np.zeros((m, m))
    for i in range(m):
        for j in range(m):
            d[i, j] = float(np.linalg.norm(means[i] - means[j]))
    mx = float(d.max()) or 1.0
    thr = 0.3 * mx
    gid = list(range(m))

    def find(x: int) -> int:
        while gid[x] != x:
            x = gid[x]
        return x

    for i in range(m):
        for j in range(i + 1, m):
            if d[i, j] <= thr:
                gid[find(j)] = find(i)
    roots: dict[int, int] = {}
    return [roots.setdefault(find(i), len(roots)) for i in range(m)]


def label_segments(energy: list[float], groups: list[int]) -> list[str]:
    """Kurallar: (1) tekrar eden gruplar icinde ortalama enerjisi en yuksek olan = Nakarat (tekrar yoksa en
    yuksek enerjili bolum); (2) ilk bolum dusuk enerjiliyse Intro, son bolum dusuk enerjiliyse Outro;
    (3) kalan tekrar edenler Verse; ilk ve son nakarat arasindaki tekil bolum Koprü; digerleri Verse.
    Verse'ler sirayla numaralanir."""
    m = len(energy)
    if m == 0:
        return []
    labels = [""] * m
    srt = sorted(energy)
    med = srt[m // 2]
    lo_thr = med - 4.0
    members: dict[int, list[int]] = {}
    for i, g in enumerate(groups):
        members.setdefault(g, []).append(i)
    rep = {g: ix for g, ix in members.items() if len(ix) >= 2}
    if rep:
        chorus_g = max(rep, key=lambda g: sum(energy[i] for i in rep[g]) / len(rep[g]))
        chorus_ix = set(rep[chorus_g])
    else:
        chorus_ix = {max(range(m), key=lambda i: energy[i])}
    top = max(energy)
    if True:
        # tekrar eden nakarat adayi belirgin bicimde sessizse (or. tekrarli intro/outro) en yuksek enerjiye don
        if max(energy[i] for i in chorus_ix) < top - 6.0:
            chorus_ix = {max(range(m), key=lambda i: energy[i])}
    for i in chorus_ix:
        labels[i] = "Nakarat"
    if m >= 2 and not labels[0] and energy[0] <= lo_thr:
        labels[0] = "Intro"
    if m >= 3 and not labels[-1] and energy[-1] <= lo_thr:
        labels[-1] = "Outro"
    ch_sorted = sorted(chorus_ix)
    first_ch, last_ch = ch_sorted[0], ch_sorted[-1]
    for i in range(m):
        if labels[i]:
            continue
        single = len(members[groups[i]]) < 2
        labels[i] = "Köprü" if (single and first_ch < i < last_ch) else "Verse"
    nv = sum(1 for x in labels if x == "Verse")
    if nv > 1:
        k = 0
        for i in range(m):
            if labels[i] == "Verse":
                k += 1
                labels[i] = f"Verse {k}"
    return labels


def detect_sections(mono, sr: int, bpm: float, offset: float = 0.0, beats_per_bar: int = 4,
                    use_librosa: bool | None = None, min_bars: int = MIN_SECTION_BARS) -> dict[str, Any]:
    """mono: float dizi (zaman cizelgesinde offset'te baslar). Donus: {ok, sections:[{id,name,start,end}],
    engine, bars}. Bolum sinirlari zaman cizelgesi bar izgarasinda (0'dan, bpm'e gore)."""
    import numpy as np
    mono = np.asarray(mono, dtype="float32").reshape(-1)
    bpm = float(bpm or 0) or 120.0
    bar = 60.0 / bpm * max(1, int(beats_per_bar or 4))
    spans = _bar_spans(len(mono), sr, bar, float(offset or 0.0))
    if not spans:
        return {"ok": False, "error": "too_short", "sections": []}
    engine = "numpy"
    feats = None
    if use_librosa is None:
        use_librosa = has_librosa()
    if use_librosa:
        try:
            feats = _bar_features_librosa(mono, sr, spans)
            engine = "librosa"
        except Exception:
            log.debug("librosa ozellikleri alinamadi, numpy yedegi", exc_info=True)
            feats = None
    if feats is None:
        feats = _bar_features_numpy(mono, sr, spans)
    n = len(feats)
    energy_bar = feats[:, 0]
    mu = feats.mean(axis=0)
    sd = feats.std(axis=0)
    sd[sd < 1e-6] = 1.0
    z = (feats - mu) / sd
    z[:, 0] *= 1.5            # yukseklik/enerji degisimi bolum sinirinin en guclu ipucu
    bounds = _pick_boundaries(_novelty(z), n, max(1, int(min_bars)))
    edges = [0] + bounds + [n]
    segs = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)]
    means = [z[a:b].mean(axis=0) for a, b in segs]
    groups = _group_segments(means)
    # komsu ve ayni gruptaki bolumleri birlestir
    merged: list[tuple[int, int, int]] = []
    for (a, b), g in zip(segs, groups):
        if merged and merged[-1][2] == g:
            merged[-1] = (merged[-1][0], b, g)
        else:
            merged.append((a, b, g))
    energy = [float(np.mean(energy_bar[a:b])) for a, b, _ in merged]
    labels = label_segments(energy, [g for _, _, g in merged])
    first_k = spans[0][0]
    sections = []
    for (a, b, _), name, e in zip(merged, labels, energy):
        ka = spans[a][0] if a > 0 else first_k
        kb = spans[b - 1][0] + 1
        sections.append({
            "id": "s_" + uuid.uuid4().hex[:8], "name": name,
            "start": round(ka * bar, 6), "end": round(kb * bar, 6),
            "energy_db": round(e, 1),
        })
    return {"ok": True, "sections": sections, "engine": engine, "bars": n, "bar_sec": round(bar, 6)}


# ---------------------------------------------------------------- proje analizi (arka plan isi)
def _beat_source(proj: dict[str, Any]) -> dict[str, Any] | None:
    """Beat kanalindaki duyulan en uzun klip: {path, src_in, src_out, start}."""
    from app.core import beat_clips
    tr = next((t for t in proj.get("tracks", []) or [] if t.get("role") == "beat"), None)
    if not tr:
        return None
    clips = [c for c in beat_clips.stack_view(tr.get("clips") or []) if not c.get("muted") and c.get("path")]
    if not clips:
        return None
    c = max(clips, key=lambda x: float(x.get("src_out", 0)) - float(x.get("src_in", 0)))
    return {"path": str(c["path"]), "src_in": float(c.get("src_in") or 0.0),
            "src_out": float(c.get("src_out") or 0.0), "start": float(c.get("start") or 0.0)}


def _read_mono(path: str, sr: int, t_in: float = 0.0, t_len: float = 0.0):
    """Mono float32 (yalniz klibin kesiti). ffmpeg ile dogrudan mono/dusuk ornekleme (uzun beat'te bellek dostu);
    ffmpeg yoksa beat_studio okuyucusu."""
    import subprocess

    import numpy as np

    from app.core import beat_studio, kami_beat
    ff = kami_beat._find_ffmpeg()
    if ff:
        cmd = [ff, "-hide_banner", "-loglevel", "error"]
        if t_in > 0:
            cmd += ["-ss", f"{t_in:.6f}"]
        if t_len > 0:
            cmd += ["-t", f"{t_len:.6f}"]
        cmd += ["-i", path, "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1"]
        r = subprocess.run(cmd, capture_output=True, timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0 and r.stdout:
            return np.frombuffer(r.stdout, dtype="<f4").copy(), sr
    data, sr2 = beat_studio._read_audio_np(path, sr)
    mono = data.mean(axis=1)
    s0 = int(round(t_in * sr2))
    s1 = int(round((t_in + t_len) * sr2)) if t_len > 0 else len(mono)
    return mono[s0:s1], sr2


def analyze_project(pid: str, path: str = "") -> dict[str, Any]:
    """BPM + ton + bolum haritasi. Projeye YAZMAZ (arayuz sonucu tek geri-al adimi olarak uygular)."""
    import os

    from app.core import beat_studio, kami_beat
    _set_progress(pid, "Beat okunuyor", 5)
    try:
        src = None
        if not path:
            lr = beat_studio.load_project(pid)
            if not lr.get("ok"):
                return {"ok": False, "error": lr.get("error") or "not_found"}
            src = _beat_source(lr["project"])
            if not src:
                return {"ok": False, "error": "no_beat"}
            path = src["path"]
        if not os.path.isfile(path):
            return {"ok": False, "error": "file_missing"}
        _set_progress(pid, "Tempo ölçülüyor", 15)
        try:
            bpm = float(kami_beat.analyze_bpm(path) or 0.0)
        except Exception:
            bpm = 0.0
        _set_progress(pid, "Ton bulunuyor", 30)
        try:
            key = kami_beat.detect_key(path) or {}
        except Exception:
            key = {}
        _set_progress(pid, "Ses çözülüyor", 45)
        t_in = src["src_in"] if src else 0.0
        t_len = (src["src_out"] - src["src_in"]) if src and src["src_out"] > src["src_in"] else 0.0
        mono, sr = _read_mono(path, ANALYSIS_SR, t_in, t_len)
        offset = src["start"] if src else 0.0
        _set_progress(pid, "Bölümler aranıyor", 70)
        use_bpm = bpm if bpm > 0 else 120.0
        res = detect_sections(mono, sr, use_bpm, offset=offset)
        _set_progress(pid, "Bitti", 100, running=False)
        if not res.get("ok"):
            return res
        res.update({"bpm": round(bpm, 1) if bpm > 0 else 0.0, "key": key.get("key", ""),
                    "camelot": key.get("camelot", ""), "key_conf": float(key.get("conf") or 0.0),
                    "key_uncertain": bool(key.get("uncertain", False)), "key_candidates": key.get("candidates", []),
                    "path": path})
        return res
    except Exception as exc:
        log.exception("Beat analizi hatasi")
        return {"ok": False, "error": str(exc)[:140]}
    finally:
        with _PROGRESS_LOCK:
            PROGRESS["running"] = False


# ---------------- Revize R3: "Vokalden bul" (sozlerin baslangic noktasi) ----------------
def first_voiced_time(mono, sr: int, win_s: float = 0.02, hold_s: float = 0.06, rel_db: float = -24.0,
                      floor_db: float = -50.0) -> float | None:
    """Ilk sesli an (sn): pencere RMS'i (20 ms) esigi hold_s boyunca asan ilk pencere. Esik = en yuksek pencere
    seviyesinin rel_db alti, ama en az floor_db (dBFS). Hic ses yoksa None. Saf hesap."""
    import numpy as np
    x = np.asarray(mono, dtype="float64").reshape(-1)
    w = max(1, int(round(win_s * sr)))
    n = len(x) // w
    if n <= 0:
        return None
    rms = np.sqrt(np.mean(x[: n * w].reshape(n, w) ** 2, axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-12))
    top = float(np.max(db))
    if top < floor_db:
        return None
    thr = max(top + rel_db, floor_db)
    h = max(1, int(round(hold_s / win_s)))
    above = db >= thr
    run = 0
    for i, a in enumerate(above):
        run = run + 1 if a else 0
        if run >= h:
            return round((i - h + 1) * w / float(sr), 6)
    i = int(np.argmax(above))           # kisa patlama: hold saglanmadi ama ses var
    return round(i * w / float(sr), 6) if above.any() else None


def find_lyric_start(proj: dict[str, Any], max_scan_s: float = 90.0, sr: int = 16000) -> dict[str, Any]:
    """Sozlerin baslayacagi an: vokal kanallarindaki (beat disi) en erken duyulan klibin ilk sesli ani;
    vokal yoksa / sessizse bolum haritasindaki ilk Verse'un baslangici. {'ok', 'start', 'source', ...}."""
    from app.core import beat_clips
    from app.core.beat_lyrics import section_base
    cands = []
    for tr in proj.get("tracks", []) or []:
        if tr.get("role") == "beat" or tr.get("mute"):
            continue
        for c in beat_clips.stack_view(tr.get("clips") or []):
            if c.get("muted") or not c.get("path") or not os.path.isfile(str(c.get("path"))):
                continue
            cands.append((float(c.get("start") or 0.0), tr.get("id"), c))
    cands.sort(key=lambda x: x[0])
    for st, tid, c in cands[:6]:
        s_in = float(c.get("src_in") or 0.0)
        ln = max(0.0, float(c.get("src_out") or 0.0) - s_in)
        if ln <= 0:
            continue
        try:
            mono, sr2 = _read_mono(str(c["path"]), sr, s_in, min(ln, max_scan_s))
        except Exception:
            log.warning("Beat: vokal baslangici okunamadi: %s", c.get("path"), exc_info=True)
            continue
        on = first_voiced_time(mono, sr2)
        if on is not None:
            return {"ok": True, "start": round(st + on, 6), "source": "vocal", "track_id": tid, "clip_id": c.get("id")}
    verses = [s for s in proj.get("sections") or [] if section_base(s.get("name")) == "verse"]
    if verses:
        v = min(verses, key=lambda s: float(s.get("start") or 0.0))
        return {"ok": True, "start": round(float(v.get("start") or 0.0), 6), "source": "verse", "section_id": v.get("id")}
    return {"ok": False, "error": "no_vocal_or_verse"}


# ---------------- B1: bolum duzenleme (arayuzdeki beat-timeline.js splitSectionAt / mergeSectionPrev ile ayni) ----
def rename_section(sections: list[dict[str, Any]], sid: str, name: str) -> list[dict[str, Any]]:
    """Yeni liste; ad 1..40 karakter. Bulunamazsa ayni liste."""
    nm = str(name or "").strip()[:40]
    return [dict(s, name=nm) if s.get("id") == sid and nm else dict(s) for s in sections or []]


def split_section(sections: list[dict[str, Any]], sid: str, t: float, bpm: float,
                  beats_per_bar: int = 4) -> dict[str, Any]:
    """t'ye en yakin bar sinirindan ikiye boler (arayuzdeki gibi). {ok, sections, new_id} ya da {ok: False}."""
    out = [dict(s) for s in sections or []]
    i = next((k for k, s in enumerate(out) if s.get("id") == sid), -1)
    if i < 0:
        return {"ok": False, "error": "section_not_found", "sections": out}
    bar = 60.0 / (float(bpm or 0) or 120.0) * max(1, int(beats_per_bar or 4))
    tb = round(round(float(t) / bar) * bar, 6)
    a = out[i]
    if tb <= float(a.get("start") or 0) + 1e-6 or tb >= float(a.get("end") or 0) - 1e-6:
        return {"ok": False, "error": "not_inside_section", "sections": out}
    b = dict(a, id="s_" + uuid.uuid4().hex[:8], start=tb)
    a["end"] = tb
    out.insert(i + 1, b)
    return {"ok": True, "sections": out, "new_id": b["id"], "at": tb}


def merge_section_prev(sections: list[dict[str, Any]], sid: str) -> dict[str, Any]:
    """Bolumu bir oncekine katar (onceki bolumun adi kalir)."""
    out = [dict(s) for s in sections or []]
    i = next((k for k, s in enumerate(out) if s.get("id") == sid), -1)
    if i < 0:
        return {"ok": False, "error": "section_not_found", "sections": out}
    if i == 0:
        return {"ok": False, "error": "first_section", "sections": out}
    out[i - 1]["end"] = out[i].get("end")
    out.pop(i)
    return {"ok": True, "sections": out, "kept_id": out[i - 1]["id"]}


# ---------------- B6a: bolum kenarini surukleme (arayuz beat-transport.js setSectionEdge ile birebir) ----------------
SECTION_EDGE_EPS = 1e-3       # bu kadar yakin kenarlar ortak sayilir (komsu bolum birlikte kayar)


def _fnum(v: Any, d: float = 0.0) -> float:
    if isinstance(v, bool) or v is None or v == "":
        return d
    try:
        x = float(v)
    except (TypeError, ValueError):
        return d
    return x if math.isfinite(x) else d


def _r6(x: float) -> float:
    return math.floor(float(x) * 1e6 + 0.5) / 1e6


def set_section_edge(sections: list[dict[str, Any]], sid: str, edge: str, t: float, bpm: float, offset: float = 0.0,
                     snap: bool = True, song_end: float | None = None, beats_per_bar: int = 4) -> dict[str, Any]:
    """Bolumun baslangic ('start') ya da bitis ('end') kenarini t'ye tasir. Girdi degismez.
    - Komsu bolumle ortak kenar (aralarinda bosluk yoksa) birlikte kayar: bosluk / ortusme olusmaz.
      Komsuyla arada bosluk varsa yalniz bu kenar kayar, komsunun kenarini gecemez.
    - En kisa bolum 1 olcu (bar = 60/bpm * beats_per_bar): hem bu bolum hem ortak kenarli komsu icin.
    - snap: olcu basina (izgara = offset + k*bar; offset alani yoksa 0); izgara noktasi sinir disindaysa sinir
      icindeki en yakin izgara noktasi, o da yoksa sinira kirpilir.
    - Uclar: ilk bolumun basi 0'in altina, son bolumun sonu song_end'in (verildiyse) otesine gecemez.
    Dondurur: {ok, sections, t, moved: [kimlikler]} ya da {ok: False, error, sections}."""
    out = [dict(s) for s in sections or []]
    i = next((k for k, s in enumerate(out) if s.get("id") == sid), -1)
    if i < 0:
        return {"ok": False, "error": "section_not_found", "sections": out}
    if edge not in ("start", "end"):
        return {"ok": False, "error": "bad_edge", "sections": out}
    bar = 60.0 / (_fnum(bpm) if _fnum(bpm) > 0 else 120.0) * max(1, int(beats_per_bar or 4))
    off = _fnum(offset)
    s, e = _fnum(out[i].get("start")), _fnum(out[i].get("end"))
    nb = -1
    if edge == "start":
        if i > 0 and abs(_fnum(out[i - 1].get("end")) - s) < SECTION_EDGE_EPS:
            nb = i - 1
            lo = _fnum(out[nb].get("start")) + bar
        else:
            lo = _fnum(out[i - 1].get("end")) if i > 0 else 0.0
        lo = max(0.0, lo)
        hi = e - bar
    else:
        if i < len(out) - 1 and abs(_fnum(out[i + 1].get("start")) - e) < SECTION_EDGE_EPS:
            nb = i + 1
            hi = _fnum(out[nb].get("end")) - bar
        elif i < len(out) - 1:
            hi = _fnum(out[i + 1].get("start"))
        else:
            se = _fnum(song_end)
            hi = se if se > 0 else math.inf
        lo = s + bar
    if lo > hi + 1e-9:
        return {"ok": False, "error": "no_room", "sections": out}
    x = _fnum(t, s if edge == "start" else e)
    if snap:
        g = off + math.floor((x - off) / bar + 0.5) * bar
        if g > hi + 1e-9:
            g = off + math.floor((hi - off) / bar + 1e-9) * bar
        if g < lo - 1e-9:
            g = off + math.ceil((lo - off) / bar - 1e-9) * bar
        if lo - 1e-9 <= g <= hi + 1e-9:
            x = g
    x = _r6(min(max(x, lo), hi))
    out[i][edge] = x
    moved = [out[i].get("id")]
    if nb >= 0:
        out[nb]["end" if edge == "start" else "start"] = x
        moved.append(out[nb].get("id"))
    return {"ok": True, "sections": out, "t": x, "moved": moved}

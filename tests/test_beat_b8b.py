"""Kami Beat B8b: eglence studyosu — BPM/ton regresyonu (3'lu tempo, harmonik ton), hareketli efektler, meme ses
paleti, komik paket, tarz donusturucu. Ses olcumleri sentetik sinyallerle (telifli ses yok); ag mock'lanir."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from tests.test_beat_b8a import (SR, W, NOTE, _kick, _load, _project, _read, _sha, _tr, _wav, drums,  # noqa: F401
                                 progression)


# ---------------------------------------------------------------- sentetik trap / orkestral sinyaller
def _hp(z, fc=5000.0):
    from scipy.signal import butter, sosfilt
    return sosfilt(butter(4, fc, "hp", fs=SR, output="sos"), z)


def trap(dur, bpm, half=True, div=2, group=3, hat=0.3, lead=0.11, seed=1):
    """Trap/drill: kick (1 ve 3.5 ya da 1, 3) + trampet (3 ya da 2, 4) + 3'lu vurgulu hi-hat (her `group` ton
    vurgulu; 8'lik ya da 16'lik). Gercek veride 165 BPM'lik beat'i 110'a kilitleyen desen."""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    x = np.zeros(n)
    spb = 60.0 / bpm
    kicks, snares = ([0, 2.5], [2]) if half else ([0, 2], [1, 3])
    b = 0
    while lead + b * 4 * spb < dur:
        t0 = lead + b * 4 * spb
        for k in kicks:
            i = int((t0 + k * spb) * SR)
            L = max(0, min(int(0.3 * SR), n - i))
            if L:
                x[i:i + L] += _kick(L) * 0.8
        for s in snares:
            i = int((t0 + s * spb) * SR)
            L = max(0, min(int(0.15 * SR), n - i))
            if L:
                x[i:i + L] += rng.standard_normal(L) * np.exp(-np.arange(L) / SR * 25) * 0.4
        b += 1
    j = 0
    while lead + j * spb / div < dur:
        i = int((lead + j * spb / div) * SR)
        L = max(0, min(int(0.04 * SR), n - i))
        if L:
            a = hat * (1.0 if j % group == 0 else 0.3)
            x[i:i + L] += _hp(rng.standard_normal(L)) * np.exp(-np.arange(L) / SR * 70) * a
        j += 1
    return x


def orch(chs, bar_s, reps=3, noise=0.3, seed=3, harm=8):
    """Orkestral benzeri: cok harmonikli (testere) vibratolu yaylilar + kok bas + kirmizi gurultu."""
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(reps):
        for rt, mi in chs:
            r = NOTE[rt]
            n = int(bar_s * SR)
            t = np.arange(n) / SR
            vib = 1 + 0.004 * np.sin(2 * np.pi * 5.5 * t + rng.uniform(0, 6))
            ph = np.cumsum(vib) / SR
            y = np.zeros(n)
            for pc, oc, a in ((r, 4, 0.3), ((r + (3 if mi else 4)) % 12, 4, 0.25), ((r + 7) % 12, 4, 0.25),
                              (r, 5, 0.15), ((r + (3 if mi else 4)) % 12, 5, 0.12)):
                f = 440 * 2 ** ((pc + 12 * (oc + 1) - 69) / 12)
                for h in range(1, harm + 1):
                    y += a / h * np.sin(2 * np.pi * f * h * ph)
            fb = 440 * 2 ** ((r + 24 - 69) / 12)
            y += 0.5 * np.sin(2 * np.pi * fb * t) + 0.2 * np.sin(4 * np.pi * fb * t)
            out.append(y * np.minimum(1, t / 0.05) * np.minimum(1, (bar_s - t) / 0.05))
    y = np.concatenate(out)
    y /= np.max(np.abs(y))
    w = np.cumsum(rng.standard_normal(len(y)))
    w -= np.convolve(w, np.ones(400) / 400, "same")
    return 0.5 * y + noise * w / np.max(np.abs(w))


CM_PROGS = {"i-VI-III-VII": [("C", 1), ("G#", 0), ("D#", 0), ("A#", 0)],
            "i-iv-v": [("C", 1), ("F", 1), ("G", 1), ("C", 1)],
            "i-VII-VI-v": [("C", 1), ("A#", 0), ("G#", 0), ("G", 1)],
            "i-iv-VI-V": [("C", 1), ("F", 1), ("G#", 0), ("G", 0)]}


# ================================================================ 0) BPM / ton regresyonu
@pytest.mark.parametrize("half,div", [(True, 2), (True, 4), (False, 2), (False, 4)])
def test_165_triplet_hats_not_110(W, half, div):
    """Gercek veri: 165 BPM beat yeni yolda 110 (x2/3) cikiyordu. 165 ya da 82.5 bulunmali, 110 bulunmamali."""
    from app.core import kami_beat as K
    p = _wav(W / f"t{half}{div}.wav", trap(30, 165.0, half=half, div=div))
    b = K.analyze_bpm(p)
    assert min(abs(b - 165.0), abs(b - 82.5)) <= 0.3, b
    assert abs(b - 110.0) > 5 and abs(b - 55.0) > 5
    a = K.analyze_audio(p)
    assert a["tempo_tri"] == pytest.approx(1.5, abs=1e-3)          # 3'lu sinif duzeltmesi devreye girdi


def test_triplet_fix_with_orchestra_and_no_false_switch(W):
    from app.core import kami_beat as K
    bar = 4 * 60 / 165.0
    o = orch(CM_PROGS["i-VI-III-VII"], 2 * bar, reps=2, noise=0.2)
    x = 0.5 * o[: int(len(o))] + 0.8 * trap(len(o) / SR, 165.0)[: len(o)]
    b = K.analyze_bpm(_wav(W / "to.wav", x))
    assert min(abs(b - 165.0), abs(b - 82.5)) <= 0.3, b
    # duz 4/4 davul: sinif degismemeli (onceden 127 BPM'de 2/3 hatasi vardi -> artik dogru)
    for bpm in (94.5, 114.0, 127.0, 146.5):
        b = K.analyze_bpm(_wav(W / f"d{bpm}.wav", drums(30, bpm, lead=0.2)))
        assert min(abs(b - bpm), abs(b - 2 * bpm), abs(b - bpm / 2)) <= 0.4, (bpm, b)


@pytest.mark.parametrize("prog", list(CM_PROGS))
def test_cm_orchestral_key(W, prog):
    """Cm akor dizisi + gurultulu orkestral benzeri sinyal (harmonikler G/E'ye kaydirmamali)."""
    from app.core import kami_beat as K
    x = orch(CM_PROGS[prog], 2.9, reps=3, noise=0.3)
    k = K.detect_key(_wav(W / f"cm{prog}.wav", x))
    assert k["key"] == "Cm", (prog, k)
    assert {"conf", "uncertain", "candidates"} <= set(k)
    assert k["uncertain"] == (k["conf"] < K.KEY_UNCERTAIN)


def test_key_uncertain_no_auto_match(W):
    """Belirsiz tonda (conf < 0.4) mashup ton eslemesi otomatik yapilmaz; guvenli tonda yapilir."""
    from app.core import beat_flip as F
    base = {"bpm": 140.0, "key": "Em", "match": True}
    assert F.layer_plan(dict(base, key_conf=0.9), 140.0, "Am")["semi_auto"] == 5
    pl = F.layer_plan(dict(base, key_conf=0.2), 140.0, "Am")
    assert pl["semi_auto"] == 0 and pl["key_uncertain"] is True
    pl = F.layer_plan(dict(base, key_conf=0.2, semi_fine=3), 140.0, "Am")
    assert pl["semi"] == 3                                          # kullanici secer
    assert F.layer_plan(dict(base), 140.0, "Am")["semi_auto"] == 5   # eski meta (conf yok): eski davranis


def test_project_key_uncertain_flag(W):
    """Beat eklenince proje tonu + guven + belirsiz bayragi yazilir; kullanici ton secince bayrak kalkar."""
    from app.core import beat_tune
    x = orch([("C", 1), ("C", 1), ("G", 1), ("G", 1)], 2.0, reps=2, noise=0.2)
    pid = _project(W, beat=x)
    pr = _load(pid)
    assert "key_conf" in pr and "key_uncertain" in pr and isinstance(pr.get("key_candidates"), list)
    beat_tune.apply_op(pr, "scale_set", {"key": "Cm"})
    assert pr["key"] == "Cm" and pr["key_uncertain"] is False


# ================================================================ ortak
def _with_vocal(W, x, bpm=120.0, start=0.0, beat=None, key=None):
    from app.core import beat_studio as bs
    pid = _project(W, beat if beat is not None else drums(8, bpm), bpm=bpm, key=key)
    assert bs.add_take_to_track(pid, "vocal1", _wav(W / "audio" / f"voc{np.random.randint(1e9)}.wav", x), start=start).get("ok")
    pr = _load(pid)
    pr["bpm"] = bpm
    if key:
        pr["key"] = key
    _tr(pr, "vocal1")["fx"] = []                     # olcum: varsayilan vokal zinciri (limiter) karismasin
    bs.save_project(pr)
    return pid


def _render(pid, tid, t0=0.0, t1=None):
    from app.core import beat_studio as bs
    return bs.render_track_audio(_tr(_load(pid), tid), SR, t0=t0, t1=t1)


def _tone(f0, sec, amp=0.3, glide=0.0, vib=0.0):
    t = np.arange(int(sec * SR)) / SR
    f = f0 * 2 ** ((glide * t / sec + vib * np.sin(2 * np.pi * 5.5 * t)) / 12)
    ph = 2 * np.pi * np.cumsum(f) / SR
    from tests.beat_vocal_synth import _formant
    return _formant(sum(np.sin(k * ph) / k for k in range(1, 30))) * amp


def _yin_cents(y, ref_hz=None):
    from app.core import beat_pitch
    r = beat_pitch.yin(np.asarray(y, dtype=np.float64), SR)
    f = r["f0"][(r["conf"] > 0.5) & (r["f0"] > 0)] if "conf" in r else r["f0"][r["f0"] > 0]
    return f


# ================================================================ 1) hareketli efektler
def test_stutter_repeats_grid_and_bpm_sync(W):
    from app.core import beat_mcp_server as M
    rng = np.random.default_rng(3)
    v = rng.standard_normal(int(6 * SR)) * 0.2
    pid = _with_vocal(W, v, bpm=120.0)
    before = _render(pid, "vocal1")
    r = M.b8b_motion(pid, "stutter", {"track": "vocal1", "start": 2.03, "end": 2.97, "rate": "1/16"})
    assert r["repeats"] == 8 and r["step"] == pytest.approx(0.125) and r["t0"] == pytest.approx(2.0)
    pr = _load(pid)
    tr = _tr(pr, "vocal1")
    st = sorted(c["start"] for c in tr["clips"] if (c.get("motion") or {}).get("kind") == "stutter")
    assert st == pytest.approx([2.0 + k * 0.125 for k in range(8)], abs=1e-6)
    assert any(c.get("motion_mute") and c.get("muted") for c in tr["clips"])
    y = _render(pid, "vocal1")
    L = int(0.125 * SR)
    a = int(2.0 * SR)
    m = int(0.004 * SR)                                              # dilim kenar fade'i (3 ms) + capraz gecis disi
    seg0 = y[a + m: a + L - m]
    for k in range(1, 8):
        assert np.allclose(y[a + k * L + m: a + (k + 1) * L - m], seg0, atol=1e-5)     # ayni dilim, izgarada
    assert np.allclose(seg0, before[a + m: a + L - m], atol=1e-5)                      # ilk dilim = ozgun ilk adim
    assert np.allclose(y[: a - int(0.002 * SR)], before[: a - int(0.002 * SR)], atol=1e-5)
    e = int(3.0 * SR) + int(0.002 * SR)
    assert np.allclose(y[e: int(5.9 * SR)], before[e: int(5.9 * SR)], atol=1e-5)
    # BPM senkron: 100 BPM'de 1/8 = 0.3 sn
    pr["bpm"] = 100.0
    from app.core import beat_studio as bs
    bs.save_project(pr)
    r = M.b8b_motion(pid, "stutter", {"track": "vocal1", "start": 4.2, "end": 5.4, "rate": "1/8"})
    assert r["step"] == pytest.approx(0.3) and r["repeats"] == 4


def test_stutter_pitch_drop(W):
    from app.core import beat_formant, beat_mcp_server as M
    pid = _with_vocal(W, _tone(220.0, 4.0), bpm=120.0)
    r = M.b8b_motion(pid, "stutter", {"track": "vocal1", "start": 1.0, "end": 2.0, "rate": "1/8", "pitch_drop": 12})
    assert r["repeats"] == 4
    y = _render(pid, "vocal1")[:, 0]
    first = beat_formant.f0_autocorr(y[int(1.03 * SR): int(1.22 * SR)], SR)
    last = beat_formant.f0_autocorr(y[int(1.78 * SR): int(1.97 * SR)], SR)
    assert first == pytest.approx(220.0, rel=0.03) and last == pytest.approx(110.0, rel=0.04)


def _mock_words(monkeypatch, words):
    from app.core import beat_words
    monkeypatch.setattr(beat_words, "aligned_for_path", lambda path, lyrics, anchors=None, marks=None:
                        ([dict(w, li=i, heard=w["w"], line=0) for i, w in enumerate(words)], "whisper"))


def test_word_repeat_grid_lyrics_unchanged(W, monkeypatch):
    from app.core import beat_mcp_server as M, beat_studio as bs, beat_words
    rng = np.random.default_rng(5)
    v = np.zeros(int(6 * SR))
    for s, e in ((1.0, 1.3), (2.05, 2.3), (3.0, 3.4)):
        v[int(s * SR): int(e * SR)] = rng.standard_normal(int(e * SR) - int(s * SR)) * 0.3
    pid = _with_vocal(W, v, bpm=120.0)
    pr = _load(pid)
    pr["lyrics"] = "hey yeah gidiyoruz"
    bs.save_project(pr)
    _mock_words(monkeypatch, [{"w": "hey", "s": 1.0, "e": 1.3, "p": 0.9}, {"w": "yeah", "s": 2.05, "e": 2.3, "p": 0.9},
                              {"w": "gidiyoruz", "s": 3.0, "e": 3.4, "p": 0.9}])
    pr = _load(pid)
    w_before = [(w["w"], round(w["t0"], 3), round(w["t1"], 3)) for w in beat_words.timeline_words(pr, _tr(pr, "vocal1"))["words"]]
    r = M.b8b_motion(pid, "word_repeat", {"track": "vocal1", "word": "yeah", "count": 3, "grid": "1/8", "decay_db": 0})
    assert r["word"] == [2.05, 2.3]
    assert r["at"] == pytest.approx([2.5, 2.75, 3.0])            # kelimeden sonraki ilk 1/8 (0.25 sn) noktasi, aralik 0.25
    pr = _load(pid)
    assert pr["lyrics"] == "hey yeah gidiyoruz"                     # soz metni degismez
    w_after = [(w["w"], round(w["t0"], 3), round(w["t1"], 3)) for w in beat_words.timeline_words(pr, _tr(pr, "vocal1"))["words"]]
    assert w_after == w_before                                      # kelimeler paneli degismez (kopyalar sayilmaz)
    y = _render(pid, "vocal1")[:, 0]
    src = y[int(2.06 * SR): int(2.29 * SR)]
    for t in (2.5, 2.75):
        i0 = int(round((t + 0.01) * SR))
        cp = y[i0: i0 + len(src)]
        assert np.allclose(cp, src, atol=1e-4)


def test_reverse_adlib_reversed_and_swell(W):
    from app.core import beat_motion as MO, beat_studio as bs
    rng = np.random.default_rng(9)
    v = np.zeros(int(5 * SR))
    n = int(0.5 * SR)
    v[int(2.0 * SR): int(2.0 * SR) + n] = rng.standard_normal(n) * np.linspace(0.05, 0.4, n)    # artan zarf
    pid = _with_vocal(W, v, bpm=120.0)
    before = _render(pid, "vocal1")[:, 0]
    pr = _load(pid)
    r = MO.reverse_adlib(pr, "vocal1", 2.0, 2.5, mode="in_place", swell_beats=1.0, wet=0.0)
    bs.save_project(pr)
    y = _render(pid, "vocal1")[:, 0]
    a, b, m = int(2.0 * SR), int(2.5 * SR), int(0.012 * SR)
    assert np.corrcoef(y[a + m: b - m], before[a + m: b - m][::-1])[0, 1] > 0.99           # ters sinyal
    pr = _load(pid)
    pr["tracks"] = [t for t in pr["tracks"]]
    r = MO.reverse_adlib(pr, "vocal1", 2.0, 2.5, mode="before", swell_beats=1.0)
    assert r["swell"] == pytest.approx(0.5)
    bs.save_project(pr)
    y = _render(pid, "vocal1")[:, 0]
    c = next(c for c in _tr(_load(pid), "vocal1")["clips"] if (c.get("motion") or {}).get("mode") == "before")
    assert c["reverse"] and c["start"] == pytest.approx(1.5) and c["head_sec"] == pytest.approx(0.5)
    sw = y[int(1.0 * SR): int(1.5 * SR)]                        # kelimeden (ters kopya 1.5'te baslar) once kabarma
    e1, e2 = float(np.sum(sw[: len(sw) // 2] ** 2)), float(np.sum(sw[len(sw) // 2:] ** 2))
    assert e2 > 0 and e2 > 2 * e1                                # kabaran (swell): ikinci yari daha guclu
    assert float(np.max(np.abs(before[int(1.0 * SR): int(1.5 * SR)]))) == 0.0


def test_tape_curve_duration_no_clip(W):
    from app.core import beat_motion as MO
    D = 48000
    p, s = MO.tape_positions(D, "stop")
    assert s[0] == pytest.approx(1.0, abs=1e-4) and s[-1] == pytest.approx(0.0, abs=1e-4)
    assert np.all(np.diff(p) >= -1e-9) and p[-1] == pytest.approx(D / 2, rel=0.01)      # dogrusal: yarisi okunur
    p2, s2 = MO.tape_positions(D, "start")
    assert s2[0] == pytest.approx(0.0, abs=1e-4) and s2[-1] == pytest.approx(1.0, abs=1e-4)
    assert p2[-1] == pytest.approx(D - 0.5, abs=1.0) and p2[0] == pytest.approx(D / 2, rel=0.01)  # sonda gercek zaman
    x = np.stack([np.linspace(-0.9, 0.9, 2 * D)] * 2, axis=1).astype(np.float32)
    y = MO.tape_process(x, SR, "stop", 1.0)
    assert len(y) == len(x) and float(np.max(np.abs(y))) <= float(np.max(np.abs(x))) + 1e-6      # kirpma yok
    assert np.allclose(y[D:], x[D:])                                                           # rampa disi aynen
    F = int(MO.TAPE_FADE * D)
    ramp = np.interp(p[: D - F], np.arange(2 * D), x[:, 0])
    assert np.allclose(y[: D - F, 0], ramp, atol=1e-5)                                         # okuma konumu egrisi
    assert abs(float(y[D - 1, 0])) < 1e-3                                                      # sonda sessiz (tik yok)


def test_tape_stop_project_preview_equals_bounce(W):
    from app.core import beat_mcp_server as M
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    r = M.b8b_motion(pid, "tape_stop", {"at": 4.0, "bars": 0.5})
    assert r["t0"] == pytest.approx(3.0) and r["t1"] == pytest.approx(4.0) and r["bars"] == pytest.approx(0.5)
    tr = _tr(_load(pid), "beat")
    mids = [c for c in tr["clips"] if c.get("motion_fx")]
    assert mids and all(any(f["type"] == "tape" for f in c["fx"]) and c["tail_sec"] > 0 for c in mids)
    full = _render(pid, "beat")
    win = _render(pid, "beat", 3.4, 4.3)
    assert np.allclose(win, full[int(3.4 * SR): int(3.4 * SR) + len(win)], atol=1e-5)      # onizleme == bounce
    assert float(np.max(np.abs(full))) <= 1.0


def test_adlib_tag_grid_from_region_and_meme(W):
    from app.core import beat_meme, beat_mcp_server as M
    rng = np.random.default_rng(2)
    v = np.zeros(int(6 * SR))
    v[int(1.0 * SR): int(1.2 * SR)] = rng.standard_normal(int(0.2 * SR)) * 0.3
    pid = _with_vocal(W, v, bpm=120.0)
    r = M.b8b_motion(pid, "adlib_tag", {"source_track": "vocal1", "source_start": 1.0, "source_end": 1.2,
                                        "start": 2.0, "end": 6.0, "every": 4, "offset": 3})
    assert r["at"] == pytest.approx([3.5, 5.5])                       # her olcunun 4. vurusu (120 BPM: olcu 2 sn)
    tr = _tr(_load(pid), r["track"])
    assert tr["adlib_tags"] and len(tr["clips"]) == 2
    it = beat_meme.add_synth("air_horn")
    r = M.b8b_motion(pid, "adlib_tag", {"meme": it["id"], "times": [1.0, 2.0]})
    assert r["at"] == [1.0, 2.0] and r["track"] == tr["id"]


# ================================================================ 2) meme paleti
class _FakeHttp:
    def __init__(self, ov=None, fs=None, data=b""):
        self.ov, self.fs, self.data, self.calls = ov or [], fs or [], data, []

    def get_json(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        return {"results": self.fs if "freesound" in url else self.ov}

    def get_bytes(self, url, headers=None):
        self.calls.append((url, {}, dict(headers or {})))
        return self.data


def test_synth_sounds_length_peak(W):
    from app.core import beat_meme as ME
    exp = {"air_horn": 1.4, "vinyl_scratch": 0.6, "boom": 1.8, "whoosh": 1.2, "laser": 0.5, "riser": 2.0, "impact": 2.0}
    for k, d in exp.items():
        y = ME.synth(k)
        assert y.shape == (int(round(d * SR)), 2), k
        pk = float(np.max(np.abs(y)))
        assert pk <= 10 ** (-1 / 20) + 1e-4 and pk > 0.3, (k, pk)
        assert np.all(np.isfinite(y))


def test_palette_index_search_tags_license(W):
    from app.core import beat_meme as ME
    a = ME.add_synth("air_horn", tags=["horn", "meme"])
    ME.add_synth("boom")
    src = _wav(W / "kendi.wav", _tone(300, 0.8))
    sha = _sha(src)
    c = ME.add_file(src, "Benim yeah", ["yeah", "adlib"])
    assert _sha(src) == sha                                         # kaynak dosya degismez
    assert c["license"] == "own" and c["license_label"] == "Kendi dosyam" and c["duration"] == pytest.approx(0.8, abs=0.01)
    assert a["license"] == "synth" and "CC0" in a["license_label"]
    assert [x["id"] for x in ME.list_items("horn")] == [a["id"]]
    assert [x["id"] for x in ME.list_items("", "yeah")] == [c["id"]]
    assert [x["name"] for x in ME.list_items("benim yeah")] == ["Benim yeah"]
    assert {t["tag"] for t in ME.all_tags()} >= {"horn", "meme", "yeah", "adlib", "boom"}
    assert all(x["license_label"] for x in ME.list_items())        # her ogenin lisansi gorunur
    ME.update(c["id"], tags="yeah, komik")
    assert ME.get_item(c["id"])["tags"] == ["yeah", "komik"]
    assert ME.remove(a["id"]) and ME.get_item(a["id"]) is None


def test_remote_only_cc0_and_mocked_network(W, monkeypatch):
    from app.core import beat_meme as ME, vault
    ov = [{"id": "o1", "title": "Vine boom", "license": "cc0", "license_version": "1.0", "creator": "x",
           "url": "https://cdn.example/boom.wav", "foreign_landing_url": "https://example/o1", "duration": 1500,
           "tags": [{"name": "boom"}]},
          {"id": "o2", "title": "Telifli", "license": "by", "url": "https://cdn.example/a.wav", "duration": 1000},
          {"id": "o3", "title": "Eski kayıt", "license": "pdm", "url": "https://cdn.example/b.wav", "duration": 2000},
          {"id": "o4", "title": "Uzun", "license": "cc0", "url": "https://cdn.example/c.wav", "duration": 120000}]
    import io
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, (_tone(400, 0.5) * 0.5).astype(np.float32), SR, format="WAV")
    fake = _FakeHttp(ov=ov, data=buf.getvalue())
    monkeypatch.setattr(ME, "_http", fake)
    r = ME.remote_search("openverse", "boom")
    assert [x["remote_id"] for x in r["results"]] == ["o1", "o3"] and r["rejected"] == 2
    assert fake.calls[0][1]["license"] == "cc0,pdm"
    it = ME.remote_add(r["results"][0])
    assert it["license"] == "cc0" and it["source"] == "openverse" and it["duration"] == pytest.approx(0.5, abs=0.01)
    assert it["license_url"].startswith("https://creativecommons.org/publicdomain/zero")
    bad = dict(r["results"][0], license="by", license_raw="by 4.0")
    with pytest.raises(ME.MemeError) as e:
        ME.remote_add(bad)
    assert e.value.code == "license"                                 # CC0 disi reddedilir
    with pytest.raises(ME.MemeError) as e:
        ME.remote_search("freesound", "horn")
    assert e.value.code == "no_key"
    monkeypatch.setattr(vault, "protect", lambda b: b"DP" + bytes(reversed(b)), raising=False)
    monkeypatch.setattr(vault, "unprotect", lambda b: bytes(reversed(b[2:])), raising=False)
    key = "A" * 10 + "b1c2d3e4f5g6h7i8"
    ME.freesound_key_set(key)
    assert ME.freesound_has_key() and key.encode() not in (ME.lib_dir() / "freesound.key").read_bytes()
    fake.fs = [{"id": 9, "name": "horn", "license": "http://creativecommons.org/publicdomain/zero/1.0/", "duration": 1.2,
                "previews": {"preview-hq-mp3": "https://cdn.freesound.org/9.mp3"}, "username": "u", "url": "https://freesound.org/s/9/"},
               {"id": 10, "name": "attr", "license": "http://creativecommons.org/licenses/by/4.0/", "duration": 1.0,
                "previews": {"preview-hq-mp3": "https://cdn.freesound.org/10.mp3"}}]
    r = ME.remote_search("freesound", "horn")
    assert [x["remote_id"] for x in r["results"]] == ["9"] and r["rejected"] == 1
    url, params, headers = fake.calls[-1]
    assert 'license:"Creative Commons 0"' in params["filter"] and headers["Authorization"] == f"Token {key}"
    ME.freesound_key_clear()
    assert not ME.freesound_has_key()


def test_palette_place_on_timeline(W):
    from app.core import beat_mcp_server as M, beat_meme as ME
    pid = _project(W, drums(4, 120.0), bpm=120.0)
    it = ME.add_synth("laser")
    r = M.b8b_meme("place", {"item_id": it["id"], "at": 1.23, "snap": "1/4"}, pid)
    assert r["start"] == pytest.approx(1.0)
    tr = _tr(_load(pid), r["track"])
    assert tr["meme_sounds"] and tr["clips"][0]["meme"]["license"] == "synth"
    y = _render(pid, tr["id"])
    assert float(np.max(np.abs(y[int(1.0 * SR): int(1.4 * SR)]))) > 0.3


# ================================================================ 3) komik paket
def test_chipmunk_and_fry_pitch_formant_direction(W):
    from app.core import beat_formant as F, beat_mcp_server as M
    x = _tone(150.0, 3.0)
    for preset, sign in (("chipmunk", 1), ("fry", -1)):
        pid = _with_vocal(W, x, bpm=120.0)
        r = M.b8b_comedy(pid, preset, {"track": "vocal1"})
        assert r["level"] == "track" and all(f.get("comedy") == preset for f in r["fx"])
        y = _render(pid, "vocal1")[:, 0]
        seg_in, seg_out = x[int(0.5 * SR): int(2.5 * SR)], y[int(0.5 * SR): int(2.5 * SR)]
        if preset == "fry":                                         # fry darbeleri f0 olcumunu bozmasin: yalniz perde modulu
            from app.core import beat_comedy
            seg_out = beat_comedy.voice_shift(np.stack([seg_in, seg_in], 1), SR, r["fx"][0]["semitones"])[:, 0]
        f0i, f0o = F.f0_autocorr(seg_in, SR), F.f0_autocorr(seg_out, SR)
        ms = F.measure_formant_shift(seg_in, seg_out, SR)
        assert sign * (12 * np.log2(f0o / f0i)) > 4.0, (preset, f0i, f0o)        # perde yonu
        assert sign * ms["semi"] > 3.0, (preset, ms)                              # formant yonu (birlikte)
    pid = _with_vocal(W, x, bpm=120.0)
    M.b8b_comedy(pid, "fry", {"track": "vocal1"})
    y = _render(pid, "vocal1")[:, 0]
    env = np.abs(y[int(1.0 * SR): int(1.2 * SR)])
    assert float(np.std(env)) > 0.2 * float(np.mean(env))            # gicirti: genlik darbeleri


def test_robot_pitch_fixed(W):
    from app.core import beat_mcp_server as M
    x = _tone(150.0, 3.0, glide=7.0)                                  # 150 Hz -> +7 yarim ton kayma
    pid = _with_vocal(W, x, bpm=120.0)
    M.b8b_comedy(pid, "robot", {"track": "vocal1"})
    y = _render(pid, "vocal1")[:, 0]
    fi = _yin_cents(x[int(0.2 * SR): int(2.8 * SR)])
    fo = _yin_cents(y[int(0.2 * SR): int(2.8 * SR)])
    assert np.ptp(np.log2(np.percentile(fi, [5, 95]))) * 12 > 5         # giris kayiyor
    assert np.median(fo) == pytest.approx(110.0, rel=0.02)
    assert 1200 * np.ptp(np.log2(np.percentile(fo, [5, 95]))) < 30     # cikis perdesi sabit


def test_drunk_wobble(W):
    from app.core import beat_mcp_server as M
    x = _tone(200.0, 4.0)
    pid = _with_vocal(W, x, bpm=120.0)
    M.b8b_comedy(pid, "drunk", {"track": "vocal1"})
    fo = _yin_cents(_render(pid, "vocal1")[int(0.3 * SR): int(3.8 * SR), 0])
    c = 1200 * np.log2(fo / 200.0)
    lo, hi = np.percentile(c, [3, 97])
    assert hi > 30 and lo < -30 and hi < 110 and lo > -110            # ~70 cent tepe sapma


def test_hard_tune_snaps_to_semitones(W, monkeypatch):
    from app.core import beat_fx, beat_mcp_server as M
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)                # gercek pedalboard (Rubber Band)
    from app.core import beat_tune
    if beat_tune.time_stretch_fn() is None:
        pytest.skip("pedalboard time_stretch yok")
    # A3 (220 Hz) + 35 cent tiz ve vibrato: notadan sapma ~35 cent
    x = np.concatenate([_tone(220.0 * 2 ** (0.35 / 12), 1.2, vib=0.1), _tone(246.94 * 2 ** (-0.3 / 12), 1.2, vib=0.1)])
    pid = _with_vocal(W, x, bpm=120.0, key="Am")
    r = M.b8b_comedy(pid, "hard_tune", {"track": "vocal1"})
    assert r["fx"][0]["type"] == "autotune" and r["fx"][0]["speed_ms"] == 0 and r["fx"][0]["amount"] == 100
    y = _render(pid, "vocal1")[:, 0]

    def dev(sig):
        f = _yin_cents(sig)
        m = 12 * np.log2(f / 440.0) + 69
        return float(np.median(np.abs(m - np.round(m)) * 100))
    d_in = dev(np.concatenate([x[int(0.2 * SR): int(1.0 * SR)], x[int(1.4 * SR): int(2.2 * SR)]]))
    d_out = dev(np.concatenate([y[int(0.2 * SR): int(1.0 * SR)], y[int(1.4 * SR): int(2.2 * SR)]]))
    assert d_in > 25 and d_out < 8, (d_in, d_out)                   # notalar yarim tona oturur


def test_dramatic_outro_and_remove(W):
    from app.core import beat_mcp_server as M
    pid = _with_vocal(W, _tone(200.0, 8.0), bpm=120.0)
    r = M.b8b_comedy(pid, "outro", {"start": 4.0, "end": 6.0})
    assert set(r["tracks"]) >= {"beat", "vocal1"} and r["hits"][0]["kind"] == "impact"
    pr = _load(pid)
    out_clips = [c for t in pr["tracks"] for c in t["clips"] if c.get("outro")]
    assert out_clips and all(c["tail_sec"] == pytest.approx(4.0) and {f["type"] for f in c["fx"]} >= {"tape", "reverb"}
                             for c in out_clips)
    assert any(t.get("drop_fx") for t in pr["tracks"])
    r = M.b8b_comedy(pid, "chipmunk", {"track": "vocal1", "start": 1.0, "end": 2.0})
    assert r["level"] == "clip" and len(r["clips"]) == 1
    r = M.b8b_comedy(pid, "remove", {"track": "vocal1"})
    assert r["removed"] >= 1
    assert not any(f.get("comedy") for c in _tr(_load(pid), "vocal1")["clips"] for f in c.get("fx") or [])


# ================================================================ 4) tarz donusturucu
def test_style_convert_plans_deterministic(W):
    from app.core import beat_convert as CV
    pid = _with_vocal(W, _tone(200.0, 4.0), bpm=120.0, key="Am")
    pr = _load(pid)
    for t in CV.TARGETS:
        p1, p2 = CV.plan(pr, t), CV.plan(_load(pid), t)
        assert p1 == p2 and p1["steps"], t
        kinds = [s["kind"] for s in p1["steps"]]
        assert kinds[-1] == "master" and "vocal_style" in kinds
    d = CV.plan(pr, "drill")
    tk = d["steps"][0]
    assert tk["kind"] == "tempo_key" and tk["bpm"] == pytest.approx(142.0) and tk["semi"] == 0
    assert any(s["kind"] == "track_fx" and s["track"] == "beat" and any(f["type"] == "highshelf" for f in s["fx"])
               for s in d["steps"])
    n = CV.plan(pr, "nightcore")
    assert n["steps"][0]["bpm"] == pytest.approx(150.0) and n["semi"] == pytest.approx(3.86) and n["steps"][0]["vocals"] == "stretch"
    s = CV.plan(pr, "slowed+reverb")
    assert s["target"] == "slowed_reverb" and s["bpm"] == pytest.approx(102.0) and s["semi"] == pytest.approx(-2.81)
    assert CV.plan(pr, "Lo-Fi")["target"] == "lofi"
    with pytest.raises(CV.ConvertError):
        CV.plan(pr, "polka")


def test_style_convert_apply_and_undo(W, monkeypatch):
    from app.core import beat_fx, beat_mcp_server as M, beat_tune, beat_versions
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)
    if beat_tune.time_stretch_fn() is None:
        pytest.skip("pedalboard time_stretch yok")
    pid = _with_vocal(W, _tone(200.0, 4.0), bpm=120.0, key="Am")
    pre = _load(pid)
    beat_src = next(c["path"] for c in _tr(pre, "beat")["clips"])
    sha = _sha(beat_src)
    r = M.b8b_convert(pid, "hyperpop", "apply")
    pr = _load(pid)
    assert pr["bpm"] == pytest.approx(138.0) and pr["key"] == "Bm"            # beat BPM/ton degisti (+15 %, +2 yt)
    assert _tr(pr, "beat")["clips"][0].get("proc") and _sha(beat_src) == sha    # kaynak sha1 degismez
    assert _tr(pr, "vocal1")["style"]["id"] == "hyperpop"
    assert any(f.get("convert") == "hyperpop" for f in _tr(pr, "beat")["fx"])
    assert pr["master"]["tone"] == "parlak" and pr["style_convert"]["target"] == "hyperpop"
    assert any("Tarz dönüştürme öncesi" in (v.get("name") or "") for v in beat_versions.list_versions(pid))
    # ikinci donusum oncekinin modullerini birakmaz
    M.b8b_convert(pid, "drill", "apply")
    pr = _load(pid)
    assert not any(f.get("convert") == "hyperpop" for t in pr["tracks"] for f in t.get("fx") or [])
    assert pr["bpm"] == pytest.approx(142.0) and pr["key"] == "Bm"            # drill tonu korur (yalniz tempo)
    M.kb_undo(steps=1, force=True, pid=pid)
    assert _load(pid)["bpm"] == pytest.approx(138.0)                           # tek adimda geri
    M.kb_undo(steps=1, force=True, pid=pid)
    back = _load(pid)
    assert back["bpm"] == pytest.approx(120.0) and back["key"] == "Am" and back["tracks"] == pre["tracks"]
    assert _sha(beat_src) == sha


# ================================================================ 5) API + MCP + arayuz
def test_b8b_mcp_api_ui_wiring(W):
    import subprocess
    from app.core import beat_mcp_server as M
    from tests.test_beat_b8a import ROOT
    new = {"kb_motion_fx", "kb_comedy", "kb_meme", "kb_style_convert"}
    assert new <= set(M.TOOLS) and len(M.TOOLS) >= 106
    for n in new:
        assert M.TOOLS[n]["schema"]["inputSchema"]["additionalProperties"] is False
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    for name, args in (("kb_motion_fx", {"effect": "tape_start", "at": 2.0, "bars": 0.25, "pid": pid}),
                       ("kb_motion_fx", {"effect": "list", "pid": pid}),
                       ("kb_comedy", {"preset": "robot", "track": "beat", "pid": pid}),
                       ("kb_meme", {"action": "add_synth", "kind": "whoosh"}), ("kb_meme", {"action": "search", "query": "whoosh"}),
                       ("kb_style_convert", {"action": "targets"}),
                       ("kb_style_convert", {"target": "lofi", "action": "plan", "pid": pid})):
        r = M.call_tool(name, args)
        assert not r.get("isError"), (name, r)
    assert M.call_tool("kb_meme", {"action": "remote_add", "result": {"provider": "openverse", "license": "by",
                                                                      "audio": "https://x/y.wav"}}).get("isError")
    from app.ui.api import Api
    for m in ("beat_fx_motion_apply", "beat_comedy_apply", "beat_style_convert", "beat_meme_place", "beat_meme_add_synth",
              "beat_meme_remote_search", "beat_meme_remote_add", "beat_meme_add_file"):
        assert m in Api.JOB_METHODS and callable(getattr(Api, m))
    a = Api.__new__(Api)
    r = a.beat_fx_motion_apply(pid, "stutter", {"track": "beat", "start": 1.0, "end": 2.0, "rate": "1/8"})
    assert r["ok"] and r["info"]["repeats"] == 4 and r["project"]
    r = a.beat_comedy_apply(pid, "chipmunk", {"track": "beat"})
    assert r["ok"] and any(f.get("comedy") for f in _tr(r["project"], "beat")["fx"])
    r = a.beat_style_convert(pid, "drill", "plan", {})
    assert r["ok"] and r["plan"]["target"] == "drill"
    assert a.beat_meme_list()["ok"] and a.beat_comedy_presets()["ok"] and a.beat_style_convert_targets()["ok"]
    html = (ROOT / "app/ui/web/beat.html").read_text("utf-8")
    assert "beat-fun.js" in html and "funConvertBtn" in html
    js = (ROOT / "app/ui/web/beat-fun.js").read_text("utf-8")
    for s in ("beat_fx_motion_apply", "beat_comedy_apply", "beat_style_convert", "beat_meme_place", "beat_meme_remote_search",
              "dragstart", "beat_meme_key_set"):
        assert s in js
    assert "Efektler" in (ROOT / "app/ui/web/beat-timeline.js").read_text("utf-8")
    for f in ("beat-fun.js", "beat-timeline.js", "beat-comp.js", "beat-edit.js", "beat.js"):
        out = subprocess.run(["node", "--check", str(ROOT / "app/ui/web" / f)], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr


def test_tempo_uncertain_layer_plan_waits_for_pick():
    """3'lu akraba tempo belirsizse (gercek veri: 165 / 110) tempo eslemesi kullanici secene kadar yapilmaz."""
    from app.core import beat_flip as F
    meta = {"bpm": 110.0, "bpm_uncertain": True, "bpm_alt": 165.0, "key": "Cm", "key_conf": 1.0, "match": True}
    p = F.layer_plan(meta, 82.8, "Cm")
    assert p["tempo_uncertain"] and p["ratio"] == 1.0 and p["mult"] == 1.0
    meta["bpm_pick"] = 165.0
    p2 = F.layer_plan(meta, 82.8, "Cm")
    assert not p2["tempo_uncertain"] and abs(p2["ratio"] - 165.0 / (2 * 82.8)) < 0.01
    meta2 = dict(meta, bpm_uncertain=False, bpm_pick=0)
    assert not F.layer_plan(meta2, 82.8, "Cm")["tempo_uncertain"]


def test_tempo_from_env_reports_margin_fields():
    import numpy as np
    from app.core import kami_beat as KB
    fps = 100.0
    env = np.zeros(int(30 * fps)); env[::int(fps * 60 / 120)] = 1.0       # 120 BPM duz darbe
    t = KB.tempo_from_env(env, fps, env.copy(), env.copy())
    assert abs(t["bpm"] - 120.0) < 1.0 and "uncertain" in t and "tri_margin" in t
    assert t["uncertain"] is False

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

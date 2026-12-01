"""Kami Beat B4: perde analizi (YIN), nota bolutleme, otomatik gam (KS), ton duzeltme egrisi, render (time_stretch
MOCK'lu: bulutta pedalboard yok), zamanlama duzeltme (warp: monotonluk, oran kirpma, sabit kenarlar, elle zamanli
kelimeler sabit, TEK eslem: kelime zamanlari + sozle duzenleme), yerlesik otomatik ton efekti (tarz adimi dususu),
VST gam esitleme, MCP uctan uca, eski proje uyumu."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
SR = 48000
ASR = 16000


def _tone(f, dur=1.0, sr=ASR, harm=False, vib_cents=0.0, vib_hz=5.5, amp=0.3):
    t = np.arange(int(dur * sr)) / sr
    if vib_cents:
        inst = f * 2.0 ** ((vib_cents / 1200.0) * np.sin(2 * np.pi * vib_hz * t))
        ph = 2 * np.pi * np.cumsum(inst) / sr
    else:
        ph = 2 * np.pi * f * t
    if harm:
        x = sum((0.7 ** h) * np.sin(ph * (h + 1)) for h in range(6))
    else:
        x = np.sin(ph)
    return amp * x


def _melody(midis, note_dur=0.4, gap=0.06, sr=ASR, cents=0.0, harm=True):
    """Notalar arasi kisa sessizlikli melodi (her nota cents kadar kaymis)."""
    out = [np.zeros(int(0.1 * sr))]
    for m in midis:
        f = 440.0 * 2 ** ((m + cents / 100.0 - 69) / 12.0)
        x = _tone(f, note_dur, sr, harm=harm)
        ramp = int(0.005 * sr)
        x[:ramp] *= np.linspace(0, 1, ramp)
        x[-ramp:] *= np.linspace(1, 0, ramp)
        out += [x, np.zeros(int(gap * sr))]
    return np.concatenate(out)


def _cents_err(midi_frames, f):
    from app.core import beat_pitch as P
    m = midi_frames[midi_frames > 0]
    return (np.median(m) - P.hz_to_midi([f])[0]) * 100.0, len(m)


# ================================================================ 1. YIN dogrulugu
@pytest.mark.parametrize("f", [110.0, 220.0, 440.0])
@pytest.mark.parametrize("harm", [False, True])
def test_yin_pure_and_harmonic(f, harm):
    from app.core import beat_pitch as P
    r = P.yin(_tone(f, 1.0, harm=harm), ASR)
    err, n = _cents_err(r["midi"], f)
    assert abs(err) <= 10.0 and n >= 180
    assert abs(r["hop"] - 0.005) < 1e-9


def test_yin_accepts_48k_and_downsamples():
    from app.core import beat_pitch as P
    r = P.yin(_tone(220.0, 1.0, sr=SR, harm=True), SR)
    err, n = _cents_err(r["midi"], 220.0)
    assert abs(err) <= 10.0 and n >= 180


def test_yin_vibrato_mean():
    from app.core import beat_pitch as P
    r = P.yin(_tone(220.0, 2.0, harm=True, vib_cents=40.0), ASR)
    m = r["midi"][r["midi"] > 0]
    assert abs((m.mean() - P.hz_to_midi([220.0])[0]) * 100.0) <= 10.0
    assert 15.0 < m.std() * 100.0 < 45.0            # vibrato korunur (duzlestirilmez)


def test_yin_noise_and_silence_unvoiced():
    from app.core import beat_pitch as P
    rng = np.random.default_rng(0)
    assert (P.yin(rng.standard_normal(ASR) * 0.1, ASR)["midi"] > 0).mean() < 0.05
    assert (P.yin(np.zeros(ASR), ASR)["midi"] > 0).sum() == 0
    # tonun etrafindaki sessizlik sessiz, ton sesli
    x = np.concatenate([np.zeros(ASR // 2), _tone(220.0, 0.5, harm=True), np.zeros(ASR // 2)])
    r = P.yin(x, ASR)
    v = r["midi"] > 0
    assert v[(r["t"] > 0.6) & (r["t"] < 0.9)].all() and not v[(r["t"] < 0.4) | (r["t"] > 1.1)].any()


def test_octave_jump_corrected():
    from app.core import beat_pitch as P
    m = np.full(200, 57.0)
    m[100:104] += 12.0
    m[150:152] -= 12.0
    fixed = P.fix_octaves(m)
    assert np.allclose(fixed, 57.0)
    m2 = m.copy()
    m2[:20] = 0.0                                # sessizlik korunur
    assert (P.fix_octaves(m2)[:20] == 0).all()


def test_yin_speed_60s():
    from app.core import beat_pitch as P
    x = np.tile(_melody([57, 60, 62, 64]), 30)[: 60 * ASR]
    t = time.time()
    r = P.yin(x, ASR)
    assert time.time() - t < 6.0 and len(r["t"]) == int(np.ceil(len(x) / P.HOP))


# ================================================================ 2. nota bolutleme + gam
def test_segment_detuned_melody_targets():
    from app.core import beat_pitch as P
    mel = [57, 59, 60, 62, 64, 65, 67, 69]            # La minor yukari
    x = _melody(mel, cents=35.0)
    r = P.yin(x, ASR)
    notes = P.segment_notes(r["t"], r["midi"], r["conf"], "mel.wav")
    assert len(notes) == len(mel)
    pcs = P.parse_scale("Am")
    assert [P.nearest_in_scale(n["midi"], pcs) for n in notes] == mel
    assert all(25.0 <= n["cents_dev"] <= 45.0 for n in notes)
    # kimlik deterministik (kaynak + t0)
    again = P.segment_notes(r["t"], r["midi"], r["conf"], "mel.wav")
    assert [n["id"] for n in notes] == [n["id"] for n in again]
    assert notes[0]["id"] != P.segment_notes(r["t"], r["midi"], r["conf"], "baska.wav")[0]["id"]
    rep = P.report(notes, pcs)
    assert rep["notes"] == 8 and rep["out_of_scale_pct"] == 0.0 and 25 <= rep["mean_abs_cents"] <= 45


def test_vibrato_stays_one_note():
    from app.core import beat_pitch as P
    r = P.yin(_tone(220.0, 1.5, harm=True, vib_cents=40.0), ASR)
    notes = P.segment_notes(r["t"], r["midi"], r["conf"], "v")
    assert len(notes) == 1 and abs(notes[0]["midi"] - 57.0) < 0.15


def test_key_detection_krumhansl():
    from app.core import beat_pitch as P
    am = [57, 60, 64, 57, 59, 60, 62, 64, 65, 64, 62, 60, 59, 57, 64, 57, 52, 57]
    c = [60, 64, 67, 60, 62, 64, 65, 67, 69, 67, 65, 64, 62, 60, 67, 72, 60, 55, 60]
    for mel, want in ((am, "Am"), (c, "C")):
        notes = [{"id": str(i), "t0": i * 0.5, "t1": i * 0.5 + (0.9 if m % 12 == (9 if want == "Am" else 0) else 0.4),
                  "midi": float(m), "voiced_ratio": 1.0} for i, m in enumerate(mel)]
        assert P.detect_key_notes(notes)["key"] == want


def test_note_and_key_names_tr_en():
    from app.core import beat_pitch as P
    assert P.note_name(69) == "A4" and P.note_name(69, "tr") == "La4" and P.note_name(60, "tr", False) == "Do"
    assert P.key_name(9, "minor") == "Am" and P.key_name(9, "minor", "tr") == "La minör" and P.key_name(0, "major", "tr") == "Do majör"
    assert P.parse_scale("La minör") == P.parse_scale("Am") == [0, 2, 4, 5, 7, 9, 11]
    assert P.parse_scale("kromatik") is None and P.parse_scale("chromatic") is None and P.parse_scale("zzz") is None
    assert P.parse_scale(["La", "Do", "Mi"]) == [0, 4, 9] == P.parse_scale(["A", "C", "E"]) == P.parse_scale([9, 0, 4])
    assert P.nearest_in_scale(61.4, P.parse_scale("C")) == 62 and P.nearest_in_scale(61.4, None) == 61


def test_analyze_file_cache(tmp_path, monkeypatch):
    from app.core import beat_pitch as P
    from app.core import beat_studio
    monkeypatch.setattr(P, "pitch_dir", lambda: (tmp_path / "pc").mkdir(exist_ok=True) or tmp_path / "pc")
    P._MEM.clear()
    x = _melody([57, 60, 64], sr=SR)
    p = str(tmp_path / "v.wav")
    beat_studio._write_wav_np(p, np.stack([x, x], 1).astype("float32"), SR)
    a = P.analyze_file(p)
    assert a["ok"] and not a["cached"] and len(a["notes"]) == 3
    assert len(list((tmp_path / "pc").glob("*.json"))) == 1
    P._MEM.clear()
    b = P.analyze_file(p)
    assert b["cached"] and [n["id"] for n in b["notes"]] == [n["id"] for n in a["notes"]]
    clip = {"src_in": 0.5, "src_out": 2.0}
    assert len(P.clip_notes(clip, b)) == 2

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


# ================================================================ 3. ton duzeltme egrisi
def _curve_case(tune, midi_dev=None, cents=35.0):
    """Tek nota (A3 + cents), 5 ms cerceveler; dev: nota ici sapma (vibrato) dizisi."""
    from app.core import beat_tune as T
    t = np.arange(0, 1.0, 0.005)
    m = np.full(len(t), 57.0 + cents / 100.0)
    if midi_dev is not None:
        m = m + midi_dev(t)
    m[t < 0.1] = 0.0
    m[t > 0.9] = 0.0
    notes = [{"id": "n1", "t0": 0.1, "t1": 0.9, "midi": 57.0 + cents / 100.0, "voiced_ratio": 1.0}]
    full = dict(T.DEFAULTS, **tune)
    return t, m, T.correction_frames(t, m, notes, full, [0, 2, 4, 5, 7, 9, 11])


def test_curve_amount_zero_untouched():
    t, m, s = _curve_case({"amount": 0.0})
    assert np.all(s == 0.0)


def test_curve_speed_zero_is_step_and_speed_ramps():
    t, m, s = _curve_case({"amount": 100.0, "speed_ms": 0.0, "humanize": 0.0})
    inside = (t >= 0.1) & (t < 0.9)
    assert np.allclose(s[inside], -0.35, atol=1e-9) and np.all(s[~inside] == 0.0)
    t, m, s2 = _curve_case({"amount": 100.0, "speed_ms": 60.0, "humanize": 0.0})
    i0 = int(np.searchsorted(t, 0.1))
    assert abs(s2[i0]) < 0.02 and abs(s2[i0 + 2]) < abs(s2[i0 + 20]) and abs(s2[i0 + 120] + 0.35) < 0.01
    t, m, s3 = _curve_case({"amount": 50.0, "speed_ms": 0.0, "humanize": 0.0})
    assert np.allclose(s3[inside], -0.175, atol=1e-9)


def test_curve_humanize_keeps_vibrato():
    vib = lambda t: 0.4 * np.sin(2 * np.pi * 5.5 * t)
    t, m, flat = _curve_case({"amount": 100.0, "speed_ms": 0.0, "humanize": 0.0}, vib)
    t, m, keep = _curve_case({"amount": 100.0, "speed_ms": 0.0, "humanize": 100.0}, vib)
    inside = (t >= 0.1) & (t < 0.9)
    out_flat, out_keep = (m + flat)[inside], (m + keep)[inside]
    assert np.std(out_flat) < 1e-6 and abs(np.mean(out_flat) - 57.0) < 1e-6        # robot: duz hedef
    assert abs(np.std(out_keep) - np.std(m[inside])) < 1e-6                           # vibrato birebir korunur
    assert abs(np.mean(out_keep) - 57.0) < 0.05


def test_curve_manual_target_and_off():
    t, m, s = _curve_case({"amount": 30.0, "speed_ms": 0.0, "humanize": 0.0, "notes": {"n1": {"target": 59}}})
    inside = (t >= 0.1) & (t < 0.9)
    assert np.allclose((m + s)[inside], 59.0)                                        # elle hedef: tam guc
    t, m, s = _curve_case({"amount": 100.0, "notes": {"n1": {"target": None}}})
    assert np.all(s == 0.0)                                                          # kapali nota dokunulmaz
    t, m, s = _curve_case({"amount": 100.0, "speed_ms": 0.0, "humanize": 0.0, "notes": {"n1": {"shift": 2}}})
    assert np.allclose((m + s)[inside], 59.0)                                        # gama oturt + 2 yarim ton


def test_tune_normalize_and_presets():
    from app.core import beat_clips as BC
    from app.core import beat_tune as T
    assert T.normalize_tune(None) is None
    t = T.normalize_tune({"amount": 500, "speed_ms": -3, "scale": "La minör", "notes": {"a": {"off": True}, "b": {"target": 61.6},
                                                                                         "c": {"shift": 0.2}, "d": "x"}})
    assert t["amount"] == 100.0 and t["speed_ms"] == 0.0 and t["formant"] is True and t["scale"] == "La minör"
    assert t["notes"] == {"a": {"target": None}, "b": {"target": 62}}
    assert T.normalize_tune({"scale": ["A", "C", "E"]})["scale"] == [0, 4, 9]
    assert T.normalize_tune({"scale": "kromatik"})["scale"] == "chromatic"
    s = T.tune_settings({"preset": "Robot/Hyperpop"})
    assert (s["amount"], s["speed_ms"], s["humanize"]) == (100.0, 0.0, 0.0)
    assert (T.tune_settings({"preset": "doğal"})["amount"], T.tune_settings({"preset": "sıkı"})["speed_ms"]) == (60.0, 20.0)
    with pytest.raises(T.OpError):
        T.tune_settings({"preset": "yok"})
    # klip normalize: alan yoksa eklenmez, varsa sikistirilir
    c = BC.normalize({"id": "c", "path": "x", "src_in": 0, "src_out": 1})
    assert "tune" not in c and "warp" not in c
    c = BC.normalize({"id": "c", "path": "x", "src_in": 0, "src_out": 1, "tune": {"amount": 101}, "warp": "bozuk"})
    assert c["tune"]["amount"] == 100.0 and "warp" not in c


# ================================================================ 4. render (time_stretch MOCK)
class FakePB:
    """pedalboard yerine: yalniz time_stretch. Dizileri kaydeder, uzunlugu bilerek degistirir (cikis sabitlenmeli)."""

    def __init__(self, delta=-37):
        self.calls = []
        self.delta = delta

    def time_stretch(self, input_audio, samplerate, stretch_factor=1.0, pitch_shift_in_semitones=0.0, high_quality=True,
                     transient_mode="crisp", transient_detector="compound", retain_phase_continuity=True,
                     use_long_fft_window=None, use_time_domain_smoothing=False, preserve_formants=True):
        x = np.asarray(input_audio, dtype="float32")
        n = x.shape[-1]
        self.calls.append({"n": n, "shape": x.shape, "stretch": stretch_factor, "pitch": pitch_shift_in_semitones,
                           "formants": preserve_formants, "hq": high_quality, "sr": samplerate})
        y = x * 0.5
        if self.delta < 0:
            y = y[..., : n + self.delta]
        else:
            y = np.concatenate([y, np.zeros(x.shape[:-1] + (self.delta,), dtype="float32")], -1)
        return y


@pytest.fixture()
def B(tmp_path, monkeypatch):
    from app.core import beat_fx, beat_mcp_server, beat_pitch, beat_studio, beat_style, beat_tune, beat_words
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": []})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_pitch, "pitch_dir", lambda: (tmp_path / "pitch").mkdir(exist_ok=True) or tmp_path / "pitch")
    monkeypatch.setattr(beat_words, "words_dir", lambda: (tmp_path / "words").mkdir(exist_ok=True) or tmp_path / "words")
    monkeypatch.setattr(beat_words, "settings", lambda: {"whisper_model": "test-model"})
    monkeypatch.setattr(beat_words, "whisper_available", lambda: False)
    beat_words._ALIGN_CACHE.clear()
    beat_pitch._MEM.clear()
    beat_tune._MEM.clear()
    from app.core.settings import Settings
    monkeypatch.setattr(beat_mcp_server, "_settings", lambda: Settings(tmp_path / "settings.json"))
    if hasattr(beat_mcp_server._plugins, "_c"):
        monkeypatch.delattr(beat_mcp_server._plugins, "_c")
    fake = FakePB()
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", fake)
    yield fake
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def _wav(path, x, sr=SR):
    from app.core import beat_studio
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    beat_studio._write_wav_np(str(path), x, sr)
    return str(path)


def _tune_track(tmp_path, tune=None, warp=None, start=1.0):
    p = _wav(tmp_path / "mel.wav", _melody([57, 59, 60, 62, 64], sr=SR, cents=35.0))
    c = {"id": "c1", "take_id": "t1", "path": p, "src_in": 0.0, "src_out": 2.4, "start": start, "src_len": 2.4}
    if tune is not None:
        c["tune"] = tune
    if warp is not None:
        c["warp"] = warp
    return {"id": "vocal1", "role": "vocal", "clips": [c], "fx": []}


def test_render_tune_single_call_arrays_and_cache(tmp_path, B):
    from app.core import beat_studio, beat_tune
    tr = _tune_track(tmp_path, {"amount": 100, "speed_ms": 0, "humanize": 0, "scale": "Am", "formant": False})
    info = {}
    out = beat_studio.render_track_audio(tr, SR, info=info)
    assert len(B.calls) == 1                                         # tek time_stretch cagrisi
    call = B.calls[0]
    n = int(round(2.4 * SR))
    assert call["n"] == n and call["shape"] == (2, n) and call["hq"] is True and call["formants"] is False
    assert isinstance(call["pitch"], np.ndarray) and len(call["pitch"]) == n and call["pitch"].dtype == np.float64
    assert call["stretch"] == 1.0                                    # warp yok: sabit
    p = call["pitch"]
    mid = p[int(0.25 * SR):int(0.35 * SR)]                           # 1. notanin ortasi (A3 +35 cent)
    assert abs(np.median(mid) + 0.35) < 0.06
    assert np.all(p[: int(0.05 * SR)] == 0.0)                        # sessizlik: 0
    assert len(out) == int(round(3.4 * SR)) and not info["skipped"]
    # cikis giris uzunluguna sabitlendi (mock 37 ornek kisaltti) ve islenmis ses (x0.5) kullanildi
    raw = beat_studio._read_audio_np(tr["clips"][0]["path"], SR)[0]
    seg = out[int(1.0 * SR): int(1.0 * SR) + n]
    assert np.allclose(seg[: n - 37], raw[: n - 37] * 0.5, atol=1e-4) and np.all(seg[n - 37:] == 0)
    # ikinci render: onbellek (yeni cagri yok); bellek temizlense de diskten
    beat_studio.render_track_audio(tr, SR)
    beat_tune._MEM.clear()
    out2 = beat_studio.render_track_audio(tr, SR)
    assert len(B.calls) == 1 and np.allclose(out2, out, atol=1e-6)
    assert len(list((tmp_path / "rec" / "_tune").glob("*.wav"))) == 1
    # ayar degisti -> imza degisti -> yeni cagri
    tr["clips"][0]["tune"]["amount"] = 50
    beat_studio.render_track_audio(tr, SR)
    assert len(B.calls) == 2
    a, b = beat_studio.preview_key(tr, 0, 3), beat_studio.preview_key(dict(tr, clips=[dict(tr["clips"][0], tune=None)]), 0, 3)
    assert a != b and beat_studio.preview_needs_render(tr, {}, 0, 3)


def test_preview_equals_bounce_and_skip_reason(tmp_path, B, monkeypatch):
    from app.core import beat_fx, beat_studio, beat_tune
    tr = _tune_track(tmp_path, {"amount": 90, "speed_ms": 20, "humanize": 30, "scale": "Am"})
    full = beat_studio.render_track_audio(tr, SR)
    win = beat_studio.render_track_audio(tr, SR, t0=1.5, t1=2.5)
    assert np.allclose(full[int(1.5 * SR):int(2.5 * SR)], win, atol=1e-6)
    # pedalboard yok: duzeltme atlanir, iki yolda da ayni acik neden + ham ses
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    beat_tune._MEM.clear()
    i1, i2 = {}, {}
    f2 = beat_studio.render_track_audio(tr, SR, info=i1)
    w2 = beat_studio.render_track_audio(tr, SR, t0=1.5, t1=2.5, info=i2)
    assert beat_tune.SKIP_NO_PB in i1["skipped"] and i1["skipped"] == i2["skipped"]
    raw = beat_studio._read_audio_np(tr["clips"][0]["path"], SR)[0]
    assert np.allclose(f2[SR:SR + len(raw)], raw, atol=1e-6) and np.allclose(f2[int(1.5 * SR):int(2.5 * SR)], w2, atol=1e-6)


def test_tune_off_and_old_project_no_call(tmp_path, B):
    from app.core import beat_studio
    tr = _tune_track(tmp_path, {"on": False, "amount": 100})
    beat_studio.render_track_audio(tr, SR)
    tr2 = _tune_track(tmp_path)
    old = beat_studio.render_track_audio(tr2, SR)
    assert B.calls == [] and not beat_studio.preview_needs_render(tr2, {}, 0, 3)
    assert len(old) == int(round(3.4 * SR))


def test_comp_virtual_clip_carries_member_tune(tmp_path, B):
    from app.core import beat_clips as BC
    from app.core import beat_studio
    tr = _tune_track(tmp_path, {"amount": 100, "speed_ms": 0, "humanize": 0, "scale": "Am"})
    c1 = dict(tr["clips"][0], stack_id="s1", stack_active=True)
    c2 = dict(c1, id="c2", stack_active=False, tune=None)
    c2.pop("tune")
    c1["comp"] = [{"s0": 1.0, "s1": 1.6, "clip": "c2", "take": ""}]
    tr["clips"] = [c2, c1]
    v = BC.stack_view(tr["clips"])
    assert len(v) == 3 and "tune" in v[0] and "tune" not in v[1] and "tune" in v[2]
    beat_studio.render_track_audio(tr, SR)
    assert len(B.calls) == 2 and all(isinstance(c["pitch"], np.ndarray) for c in B.calls)


# ================================================================ 5. yerlesik otomatik ton (kanal) + tarz dususu + gam esitleme
def test_autotune_fx_process_and_skip(B, monkeypatch):
    from app.core import beat_fx
    x = _melody([57, 60, 64], sr=SR, cents=35.0).astype("float32")
    data = np.stack([x, x], 1)
    fx = {"type": "autotune", "amount": 100, "speed_ms": 0, "humanize": 0, "formant": 1, "scale": "Am"}
    out, info = beat_fx.process(data, SR, [fx])
    assert len(B.calls) == 1 and len(out) == len(data) and info["applied"] == 1
    p = B.calls[0]["pitch"]
    assert len(p) == len(data) and abs(np.median(p[int(0.2 * SR):int(0.4 * SR)]) + 0.35) < 0.06
    assert B.calls[0]["formants"] is True
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    out2, info2 = beat_fx.process(data, SR, [fx])
    assert np.allclose(out2, data) and any("otomatik ton" in s for s in info2["skipped"])
    # canli monitor zinciri: cevrimdisi efekt atlanir + acik not
    plugins, borrowed, skipped = beat_fx.build_plugins(B, [fx])
    assert plugins == [] and skipped and "çevrimdışı" in skipped[0]
    assert "autotune" in beat_fx.schema_public() and beat_fx.FX_SCHEMA["autotune"]["custom"]


def test_style_tune_falls_back_to_builtin(monkeypatch, tmp_path):
    from app.core import beat_fx, beat_style
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    plugins = [{"name": "Graillon 3", "path": "/vst/Graillon 3.vst3"}, {"name": "MAutoPitch", "path": "/vst/MAutoPitch.vst3"}]
    monkeypatch.setattr(beat_fx, "is_unloadable", lambda p: "main thread" if "Graillon" in str(p) or "MAuto" in str(p) else "")
    r = beat_style.resolve("hyperpop", plugins, 50, True, 140, lambda p: [], key="Am")
    tune = r["fx"][0]
    assert tune["type"] == "autotune" and not tune.get("bypass")
    assert (tune["amount"], tune["speed_ms"], tune["humanize"], tune["scale"]) == (100.0, 0.0, 0.0, "Am")
    st = next(s for s in r["steps"] if s["role"] == "tune")
    assert st["engine"] == "builtin" and "Otomatik ton" in st["note"]
    r2 = beat_style.resolve("temiz_trap", [], 50, True, 140, lambda p: [])
    assert r2["fx"][0]["type"] == "autotune" and r2["fx"][0]["bypass"] is True


def test_sync_scales_vst_builtin_and_custom_flag():
    from app.core import beat_tune, beat_vstmap
    g = {"type": "vst3", "path": "/vst/Graillon 3.vst3", "name": "Graillon 3", "vst_key": "graillon", "style_role": "tune",
         "values": beat_vstmap._graillon_scale({"scale": "Am"}, {}, "")}
    m = {"type": "vst3", "path": "/vst/MAutoPitch.vst3", "name": "MAutoPitch", "vst_key": "mautopitch", "style_role": "tune",
         "values": {}}
    at = {"type": "autotune", "amount": 100, "scale": "Am", "scale_auto": True}
    at_manual = {"type": "autotune", "amount": 100, "scale": "Dm", "scale_auto": False}
    g_custom = dict(g, values=dict(g["values"]))
    proj = {"key": "Em", "key_known": True, "tracks": [
        {"id": "v1", "fx": [g, m, at, at_manual], "clips": [{"id": "c", "tune": {"scale": "auto", "auto_key": "Am"}},
                                                           {"id": "d", "tune": {"scale": "Dm"}}]},
        {"id": "v2", "preset": "custom", "preset_base": "clean_rap", "fx": [g_custom], "clips": []}]}
    r = beat_tune.sync_scales(proj)
    want = set(beat_vstmap.scale_notes("Em"))
    assert {k[6:] for k, v in g["values"].items() if k.startswith("allow_") and v} == want
    assert {k for k, v in m["values"].items() if v is True} == want and g["scale_key"] == "Em"
    assert at["scale"] == "Em" and at_manual["scale"] == "Dm"
    assert proj["tracks"][0]["clips"][0]["tune"]["auto_key"] == "Em" and "auto_key" not in proj["tracks"][0]["clips"][1]["tune"]
    assert g_custom["values"]["allow_a"] is True and not g_custom["values"].get("allow_f_sharp")    # Ozel zincir ezilmedi
    assert any(f["track"] == "v2" and "Özel" in f["reason"] for f in r["flagged"])
    assert any("elle seçilmiş" in f["reason"] for f in r["flagged"])
    # kullanici Graillon gamini elle degistirdi -> sonraki esitleme ezmez, isaretler; force ile ezer
    g["values"]["allow_c_sharp"] = True
    proj["key"] = "Am"
    r2 = beat_tune.sync_scales(proj)
    assert any("elle ayarlanmış" in f["reason"] for f in r2["flagged"]) and g["scale_key"] == "Em"
    beat_tune.sync_scales(proj, force=True)
    assert g["scale_key"] == "Am" and at_manual["scale"] == "Am"


def test_add_beat_updates_vst_scale(tmp_path, B, monkeypatch):
    from app.core import beat_studio, kami_beat
    pr = beat_studio.create_project("B4")["project"]
    v = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    v["fx"] = [{"type": "autotune", "amount": 100, "scale": "auto", "scale_auto": True}]
    beat_studio.save_project(pr)
    p = _wav(tmp_path / "beat.wav", np.zeros(SR))
    monkeypatch.setattr(kami_beat, "analyze_bpm", lambda path: 140.0)
    monkeypatch.setattr(kami_beat, "detect_key", lambda path: {"key": "F#m"})
    r = beat_studio.add_take_to_track(pr["id"], "beat", p)
    v2 = next(t for t in r["project"]["tracks"] if t["id"] == "vocal1")
    assert r["project"]["key"] == "F#m" and v2["fx"][0]["scale"] == "F#m"


# ================================================================ 6. zamanlama duzeltme (warp) + TEK eslem
def test_enforce_monotonic_and_ratio_clip():
    from app.core import beat_warp as Wp
    rng = np.random.default_rng(4)
    for _ in range(50):
        xs = np.sort(rng.uniform(0.05, 9.95, 30)).tolist()
        xs = [0.0] + xs + [10.0]
        ys = [x + rng.normal(0, 0.15) for x in xs]
        fixed = [bool(rng.random() < 0.2) for _ in xs]
        for i in range(len(xs)):
            if fixed[i]:
                ys[i] = xs[i]
        out = Wp.enforce(xs, ys, fixed)
        assert out[0] == 0.0 and out[-1] == 10.0
        for i in range(len(xs) - 1):
            dx, dy = xs[i + 1] - xs[i], out[i + 1] - out[i]
            assert dy > 0 and 0.8 - 1e-6 <= dx / dy <= 1.25 + 1e-6
        assert all(out[i] == xs[i] for i in range(len(xs)) if fixed[i])


def test_clip_edges_fixed_and_split_keeps_inner_anchors():
    from app.core import beat_clips as BC
    from app.core import beat_warp as Wp
    c = BC.normalize({"id": "c", "path": "x", "src_in": 0.0, "src_out": 4.0, "start": 2.0,
                      "warp": {"anchors": [[1.0, 1.05], [2.0, 1.95], [3.0, 3.02]]}})
    assert Wp.src_to_out(c, 0.0) == 2.0 and abs(Wp.src_to_out(c, 4.0) - 6.0) < 1e-12
    assert abs(Wp.src_to_out(c, 1.0) - 3.05) < 1e-9 and abs(Wp.out_to_src(c, 3.05) - 1.0) < 1e-9
    ts = np.linspace(0, 4, 401)
    assert np.all(np.diff(Wp.src_to_out(c, ts)) > 0)                     # monoton
    left, right = BC.split([c], "c", 4.0)                                # duz eksende 2.0 sn
    assert Wp.src_to_out(left, 2.0) == pytest.approx(4.0) and Wp.src_to_out(right, 2.0) == pytest.approx(4.0)
    assert Wp.src_to_out(left, 1.0) == pytest.approx(3.05) and Wp.src_to_out(right, 3.0) == pytest.approx(5.02)
    st = Wp.stretch_samples(c, 4 * 1000, 1000)
    assert len(st) == 4000 and st[500] == pytest.approx(1.0 / 1.05) and st[1500] == pytest.approx(1.0 / 0.9)
    assert Wp.stretch_samples(BC.normalize({"src_in": 0, "src_out": 1}), 100, 100) is None


def _pts(ss, manual=()):
    return [{"s": s, "w": f"w{i}", "li": i, "manual": i in manual} for i, s in enumerate(ss)]


def test_compute_pull_manual_far_small():
    from app.core import beat_warp as Wp
    proj = {"bpm": 120.0, "tracks": [], "sections": []}
    clip = {"id": "c", "path": "", "src_in": 0.0, "src_out": 3.0, "start": 1.0}
    # dogrusal zamanlar 1.10 (-25 ms), 1.36 (-15), 1.60 (-25: elle), 1.92 (+45), 2.30 (+50 > pencere 40), 2.503 (+3 < min)
    r = Wp.compute(proj, {}, clip, {"grid": "1/16", "amount": 100, "window_ms": 48, "min_ms": 8},
                   points=_pts([0.10, 0.36, 0.60, 0.92, 1.30, 1.503], manual=(2,)))
    acts = [p["action"] for p in r["points"]]
    assert acts == ["fix", "fix", "manual", "fix", "far", "small"]
    new = dict(clip, warp={"on": True, "anchors": r["anchors"]})
    got = [Wp.src_to_out(new, s) for s in (0.10, 0.36, 0.60, 0.92, 1.30, 1.503)]
    assert got[0] == pytest.approx(1.125, abs=1e-6) and got[1] == pytest.approx(1.375, abs=1e-6)
    assert got[2] == pytest.approx(1.60, abs=1e-6)                       # elle zamanli kelime yerinde
    assert got[3] == pytest.approx(1.875, abs=1e-6)
    assert got[4] == pytest.approx(2.30, abs=1e-6) and got[5] == pytest.approx(2.503, abs=1e-6)
    assert r["after"]["mean_abs_ms"] < r["before"]["mean_abs_ms"]
    # elle zaman yalniz acik izinle duzelir; amount 50 yari yol
    r2 = Wp.compute(proj, {}, clip, {"amount": 50, "window_ms": 90}, points=_pts([0.10, 0.60], manual=(1,)), allow_manual=True)
    new2 = dict(clip, warp={"on": True, "anchors": r2["anchors"]})
    assert Wp.src_to_out(new2, 0.60) == pytest.approx(1.6125, abs=1e-6) and Wp.src_to_out(new2, 0.10) == pytest.approx(1.1125, abs=1e-6)
    # oran kirpma: cok yakin iki noktayi zit yonde cekmek -> zayiflatilir
    r3 = Wp.compute(proj, {}, clip, {"amount": 100, "window_ms": 90, "grid": "1/16"}, points=_pts([0.20, 0.23]))
    xs, ys = Wp.knots(dict(clip, warp={"anchors": r3["anchors"]}))
    assert all(0.8 - 1e-6 <= (xs[i + 1] - xs[i]) / (ys[i + 1] - ys[i]) <= 1.25 + 1e-6 for i in range(len(xs) - 1))


def test_render_warp_and_tune_two_passes(tmp_path, B):
    """01.12: degisken esnetme + perde ayni Rubber Band cagrisinda notalari 30 ms kaydiriyordu (Windows'ta olculdu)
    -> iki gecis: once yalniz perde (kaynak zamaninda), sonra yalniz esnetme."""
    from app.core import beat_studio
    tr = _tune_track(tmp_path, {"amount": 100, "speed_ms": 0, "humanize": 0, "scale": "Am"},
                     {"anchors": [[0.5, 0.53], [1.5, 1.47]]})
    out = beat_studio.render_track_audio(tr, SR)
    assert len(B.calls) == 2
    n = int(round(2.4 * SR))
    p1, s1 = B.calls[0]["pitch"], B.calls[0]["stretch"]
    p2, st = B.calls[1]["pitch"], B.calls[1]["stretch"]
    assert isinstance(p1, np.ndarray) and len(p1) == n and not isinstance(s1, np.ndarray) and float(s1) == 1.0
    assert isinstance(st, np.ndarray) and len(st) == n and not isinstance(p2, np.ndarray) and float(p2) == 0.0
    assert st[int(0.2 * SR)] == pytest.approx(0.5 / 0.53) and st[int(1.0 * SR)] == pytest.approx(1.0 / 0.94)
    assert len(out) == int(round(3.4 * SR))                              # klip uzunlugu degismedi


def _words_proj(tmp_path, monkeypatch, starts, warp=None, manual=None, start=1.0):
    from app.core import beat_studio, beat_words
    pr = beat_studio.create_project("B4W")["project"]
    p = _wav(tmp_path / "rap.wav", _melody([57, 57, 57, 57, 57], note_dur=0.2, gap=0.08, sr=SR))
    tr = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    c = {"id": "c1", "take_id": "t1", "path": p, "src_in": 0.0, "src_out": 1.5, "start": start, "src_len": 1.5}
    if warp:
        c["warp"] = warp
    tr["clips"] = [c]
    tr["takes"] = [{"id": "t1", "path": p, "label": "Take 1"}]
    if manual:
        tr["words_manual"] = manual
    pr["lyrics"] = "bir iki üç dört"
    pr["bpm"] = 120.0
    toks = ["bir", "iki", "uc", "dort"]
    words = [{"w": w, "s": s, "e": s + 0.15, "p": 0.95} for w, s in zip(toks, starts)]
    monkeypatch.setattr(beat_words, "whisper_available", lambda: True)
    monkeypatch.setattr(beat_words, "run_whisper", lambda *a, **k: {"words": [dict(x) for x in words], "lang": "tr"})
    assert beat_words.transcribe_track(pr, "vocal1")["engine"] == "whisper"
    beat_studio.save_project(pr)
    return pr, tr


def test_word_times_follow_warp_and_manual_locked(tmp_path, monkeypatch, B):
    from app.core import beat_tune, beat_warp, beat_words
    pr, tr = _words_proj(tmp_path, monkeypatch, [0.10, 0.36, 0.62, 0.92], start=1.05)
    w0 = beat_words.timeline_words(pr, tr)["words"]
    assert [w["t0"] for w in w0] == [pytest.approx(1.05 + w["s"], abs=1e-4) for w in w0]
    src = [w["s"] for w in w0]
    # kullanici 'üç'u elle simdiki yerine oturtmus -> warp onu oynatmaz
    from app.core import beat_wordedit
    beat_wordedit.apply_op(pr, "mark", {"track": "vocal1", "li": 2, "t0": w0[2]["t0"]})
    info = beat_tune.apply_op(pr, "warp_fix", {"track": "vocal1", "grid": "1/16", "amount": 100, "window_ms": 90, "min_ms": 0})
    rep = info["clips"][0]
    assert rep["source"] == "words" and rep["manual"] == 1 and rep["after"]["mean_abs_ms"] < rep["before"]["mean_abs_ms"]
    c = tr["clips"][0]
    w1 = beat_words.timeline_words(pr, tr)["words"]
    for w in w1:                                                        # B3 kelime zamanlari = TEK eslem
        assert w["t0"] == pytest.approx(round(beat_warp.src_to_out(c, w["s"]), 4), abs=2e-4)
    grid = lambda t: round(t / 0.125) * 0.125
    for k in (1, 3):
        assert w1[k]["t0"] == pytest.approx(grid(1.05 + src[k]), abs=3e-3)
    # 1. kelime klip basina cok yakin: oran siniri (0.8-1.25) cekmeyi zayiflatir ama yine izgaraya yaklasir
    assert abs(w1[0]["t0"] - grid(1.05 + src[0])) < abs(w0[0]["t0"] - grid(1.05 + src[0]))
    assert w1[2]["t0"] == pytest.approx(w0[2]["t0"], abs=1e-3)          # elle zamanli: sabit
    tv = beat_tune.timing_view(pr, tr, "1/16")
    assert tv["stats"]["mean_abs_ms"] < 15 and any(r["manual"] for r in tv["words"])
    # elle kelime zamani warp'li klipte dogru kaynak noktasina yazilir (ters eslem)
    beat_wordedit.apply_op(pr, "mark", {"track": "vocal1", "li": 0, "t0": w1[0]["t0"], "override": True})
    mk = next(m for m in tr["words_manual"] if m["li"] == 0)
    assert mk["s"] == pytest.approx(beat_warp.out_to_src(c, w1[0]["t0"]), abs=1e-4) and abs(mk["s"] - src[0]) < 2e-3


def test_word_delete_cuts_right_source_range_on_warped_clip(tmp_path, monkeypatch, B):
    from app.core import beat_wordedit, beat_words
    warp = {"anchors": [[0.30, 0.34], [0.92, 0.88]]}
    pr, tr = _words_proj(tmp_path, monkeypatch, [0.10, 0.38, 0.66, 0.94], warp=warp)
    ws = beat_words.timeline_words(pr, tr)["words"]
    iki = next(w for w in ws if w["w"] == "iki")
    from app.core import beat_warp
    assert iki["t0"] == pytest.approx(round(beat_warp.src_to_out(tr["clips"][0], iki["s"]), 4), abs=2e-4)
    assert abs(iki["t0"] - (1.0 + iki["s"])) > 0.01                     # warp duyulan yeri kaydirdi
    beat_wordedit.apply_op(pr, "delete", {"track": "vocal1", "t0": iki["t0"], "t1": iki["t1"]})
    cl = sorted(tr["clips"], key=lambda c: c["src_in"])
    assert len(cl) == 2
    assert cl[0]["src_out"] == pytest.approx(iki["s"], abs=2e-3)        # kesim kelimenin KAYNAKTAKI yerinden
    assert cl[1]["src_in"] == pytest.approx(iki["e"], abs=6e-3)
    left = [w["w"] for w in beat_words.timeline_words(pr, tr)["words"]]
    assert left == ["bir", "üç", "dört"]
    assert pr["lyrics"] == "bir iki üç dört"


# ================================================================ 7. arayuz + API
def test_ui_wiring_and_js_syntax():
    import re as _re
    node = shutil.which("node")
    if node:
        for f in sorted(WEB.glob("beat*.js")):
            p = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=60)
            assert p.returncode == 0, f"{f.name}: {p.stderr}"
    html = (WEB / "beat.html").read_text(encoding="utf-8")
    assert html.index("beat-comp.js") < html.index("beat-tune.js") < html.index('src="beat.js"')
    assert 'id="pane-tune"' in html and 'data-side="tune"' in html and 'id="tnBody"' in html and 'id="tnTrack"' in html
    js = (WEB / "beat-tune.js").read_text(encoding="utf-8")
    from app.ui.api import Api
    for name in set(_re.findall(r"api\(\)\??\.(\w+)", js)):
        assert hasattr(Api, name), name
    for job in _re.findall(r'runJob\("(\w+)"', js):
        assert job in Api.JOB_METHODS and hasattr(Api, job), job
    assert ".lyrics =" not in js and "lyrics:" in js                      # yalniz okur, yazmaz
    for preset in ("Doğal", "Sıkı", "Robot/Hyperpop", "Ritme oturt", "Beat'ten bul", "Vokalden bul", "Formant koru"):
        assert preset in js, preset
    bj = (WEB / "beat.js").read_text(encoding="utf-8")
    assert "BeatTune.create" in bj and "TUNE?.afterRender()" in bj and '"tune"' in bj
    tl = (WEB / "beat-timeline.js").read_text(encoding="utf-8")
    assert "kb-tune-badge" in tl and "onTuneOpen" in tl
    fxj = (WEB / "beat-fx.js").read_text(encoding="utf-8")
    assert "clipCorrected(c)" in fxj and "c.tune || null, c.warp || null" in fxj


def test_api_tune_op_and_view(tmp_path, B):
    from app.ui.api import Api
    tr = _tune_track(tmp_path)
    part = {"id": "x", "tracks": [tr], "bpm": 120, "key": "Am", "key_known": True, "lyrics": "", "sections": []}
    api = Api.__new__(Api)
    r = api.beat_tune_op(part, "tune_set", {"track": "vocal1", "clip_id": "c1", "preset": "sıkı"})
    assert r["ok"] and r["tracks"][0]["clips"][0]["tune"]["amount"] == 90.0 and r["tracks"][0]["clips"][0]["tune"]["auto_key"] == "Am"
    part["tracks"] = r["tracks"]
    v = api.beat_tune_view(part, "vocal1", "c1")
    assert v["ok"] and len(v["notes"]) == 5 and v["pcs"] == [0, 2, 4, 5, 7, 9, 11] and v["active"]
    assert v["report"]["mean_abs_cents"] > 25 and v["after"]["mean_abs_cents"] < v["report"]["mean_abs_cents"]
    assert v["notes"][0]["t0"] >= 1.0 and v["notes"][0]["target_name"] == "A3"
    nid = v["notes"][1]["id"]
    r2 = api.beat_tune_op(part, "tune_note", {"track": "vocal1", "clip_id": "c1", "note_id": nid, "action": "off"})
    assert r2["tracks"][0]["clips"][0]["tune"]["notes"][nid] == {"target": None}
    bad = api.beat_tune_op(part, "tune_set", {"track": "yok", "preset": "doğal"})
    assert not bad["ok"] and bad["error"] == "track_not_found"
    r3 = api.beat_tune_op(part, "scale_set", {"key": "La minör"})
    assert r3["ok"] and r3["key"] == "Am" and r3["key_known"]
    d = api.beat_scale_detect(part, "vocal", "vocal1")
    assert d["ok"] and d["key"] and d["notes"] == 5


# ================================================================ 8. MCP uctan uca + eski proje uyumu
def _call(M, _tool, **args):
    r = M.call_tool(_tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{_tool}: {txt}"
    return json.loads(txt)


def _err(M, _tool, **args):
    r = M.call_tool(_tool, args)
    assert r.get("isError"), r
    return r["content"][0]["text"]


def test_mcp_b4_scenario(tmp_path, monkeypatch, B):
    from app.core import beat_mcp_server as M
    from app.core import beat_studio, beat_tune, beat_warp
    from app.core import beat_pitch
    # 4 kelimelik rap satiri + uzun melodik klip (5 nota, +35 cent)
    pr, tr = _words_proj(tmp_path, monkeypatch, [0.10, 0.36, 0.62, 0.92], start=1.05)
    p2 = _wav(tmp_path / "mel2.wav", _melody([57, 59, 60, 62, 64, 65, 67, 69], sr=SR, cents=35.0))
    pr = beat_studio.load_project(pr["id"])["project"]
    v = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    v["clips"].append({"id": "c2", "take_id": "t2", "path": p2, "src_in": 0.0, "src_out": 3.8, "start": 4.0, "src_len": 3.8})
    v["takes"].append({"id": "t2", "path": p2, "label": "Take 2"})
    pr["sections"] = [{"id": "s1", "name": "Verse", "start": 0.0, "end": 4.0}, {"id": "s2", "name": "Nakarat", "start": 4.0, "end": 8.0}]
    beat_studio.save_project(pr)
    M.set_current(pr["id"], "ui")
    for t in ("kb_pitch_analyze", "kb_scale", "kb_tune", "kb_tune_note", "kb_timing_analyze", "kb_timing_fix"):
        assert t in M.TOOLS and M.TOOLS[t]["schema"]["description"]
    a = _call(M, "kb_pitch_analyze", track="vocal1", section="Nakarat")
    assert a["report"]["notes"] == 8 and a["report"]["mean_abs_cents"] > 25 and a["vocal_key"]
    assert a["notes"][0]["note"] == "A3" and a["notes"][0]["note_tr"] == "La3" and "cent" in a["summary"]
    s = _call(M, "kb_scale", action="set", key="La minör")
    assert s["key"] == "Am" and _call(M, "kb_scale")["key"] == "Am"
    fv = _call(M, "kb_scale", action="from_vocal", apply=False)
    assert fv["key"] and fv["applied"] is False
    # "nakarati sert tune et" (bolum = klip c2 tamami)
    t = _call(M, "kb_tune", track="vocal1", section="Nakarat", preset="Robot/Hyperpop")
    assert t["clips"] == ["c2"] and t["tune"]["amount"] == 100.0 and t["tune"]["speed_ms"] == 0.0
    a2 = _call(M, "kb_pitch_analyze", track="vocal1", clip_id="c2")
    assert a2["clips"][0]["after_cents"] < 5.0                          # duzeltme sonrasi sapma dustu
    # aralik klibin ortasindaysa o kisim ayri klip olur
    t2 = _call(M, "kb_tune", track="vocal1", start=5.0, end=6.0, preset="Doğal")
    assert len(t2["clips"]) == 1 and t2["clips"][0] != "c2"
    pr3 = M.load()
    cl = [c for c in pr3["tracks"][1]["clips"] if c["path"] == p2]
    assert len(cl) == 3 and sum(1 for c in cl if c["tune"]["amount"] == 60.0) == 1
    # tek nota: kapat / hedef
    nid = a2["notes"][2]["id"]
    _call(M, "kb_tune_note", track="vocal1", note_id=nid, action="off")
    cnow = next(c for c in M.load()["tracks"][1]["clips"] if nid in (c.get("tune") or {}).get("notes", {}))
    assert cnow["tune"]["notes"][nid] == {"target": None}
    _call(M, "kb_tune_note", track="vocal1", note_id=nid, target="C4")
    cnow = next(c for c in M.load()["tracks"][1]["clips"] if nid in (c.get("tune") or {}).get("notes", {}))
    assert cnow["tune"]["notes"][nid] == {"target": 60}
    assert "nota" in _err(M, "kb_tune_note", track="vocal1", note_id=nid, target="xyz").lower()
    # zamanlama: analiz -> 1. satiri oturt; elle zamanli kelime kilitli
    _call(M, "kb_word_time", track="vocal1", text="üç", start=_call(M, "kb_words", track="vocal1")["words"][2]["t0"])
    ta = _call(M, "kb_timing_analyze", track="vocal1", section="Verse")
    assert ta["stats"]["count"] == 4 and any(w["manual"] for w in ta["words"])
    fx = _call(M, "kb_timing_fix", track="vocal1", line=0, amount=100, min_ms=0)
    row = fx["clips"][0]
    assert row["manual_locked"] == 1 and row["after_ms"] < row["before_ms"] and "kilitli" in fx["summary"]
    ta2 = _call(M, "kb_timing_analyze", track="vocal1", section="Verse")
    assert ta2["stats"]["mean_abs_ms"] < ta["stats"]["mean_abs_ms"]
    w_manual = next(w for w in ta2["words"] if w["manual"])
    assert w_manual["t0"] == pytest.approx(next(w for w in ta["words"] if w["manual"])["t0"], abs=1e-3)
    summ = _call(M, "kb_summary", detail="full")
    vt = next(x for x in summ["tracks"] if x["id"] == "vocal1")
    assert any("timing_fix" in c for c in vt["clip_list"]) and any("tune" in c for c in vt["clip_list"])
    # A/B ve geri al
    _call(M, "kb_timing_fix", track="vocal1", clip_id="c1", action="toggle", on=False)
    assert M.load()["tracks"][1]["clips"][0]["warp"]["on"] is False
    _call(M, "kb_undo", force=True)
    assert M.load()["tracks"][1]["clips"][0]["warp"]["on"] is True
    # bounce: tune'lu klipler tek yoldan (mock time_stretch cagrildi), soz metni hic degismedi
    n0 = len(B.calls)
    beat_studio.render_track_audio(M.load()["tracks"][1], SR)
    assert len(B.calls) > n0
    assert M.load()["lyrics"] == "bir iki üç dört"


def test_old_project_loads_and_renders_same(tmp_path, B):
    from app.core import beat_studio
    pr = beat_studio.create_project("Eski")["project"]
    p = _wav(tmp_path / "x.wav", _melody([57, 60], sr=SR))
    v = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    v["clips"] = [{"id": "c1", "take_id": "t1", "path": p, "src_in": 0.0, "src_out": 1.0, "start": 0.5}]
    v["fx"] = []
    raw = json.loads(json.dumps(pr))
    beat_studio.save_project(pr)
    ld = beat_studio.load_project(pr["id"])["project"]
    c = ld["tracks"][1]["clips"][0]
    assert "tune" not in c and "warp" not in c
    a = beat_studio.render_track_audio(ld["tracks"][1], SR)
    b = beat_studio.render_track_audio(raw["tracks"][1], SR)
    assert np.array_equal(a, b) and B.calls == []


# ================================================================ 9. Windows dogrulama aracinin saf kisimlari
def test_verify_tool_pure_parts_and_skip(tmp_path, monkeypatch):
    import importlib
    from app.core import beat_fx, beat_pitch
    V = importlib.import_module("tools.beat_verify_b4")
    mel = V.synth_melody()
    c = V.mean_abs_cents(mel, V.SR, beat_pitch.parse_scale("Am"))
    assert 28.0 <= c <= 42.0
    x, starts, grid = V.synth_offgrid()
    d = V.grid_dev_ms(x, V.SR)
    assert d is not None and 10.0 <= d <= 50.0 and len(starts) == 16
    assert V.check_tune({"preset": "robot", "before_cents": 35, "after_cents": 4, "finite": True, "same_len": True, "click_ratio": 1.2}) == []
    assert V.check_tune({"preset": "robot", "before_cents": 35, "after_cents": 20})
    assert V.check_timing({"before_ms": 30, "after_ms": 5}) == [] and V.check_timing({"before_ms": 30, "after_ms": 31})
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    assert V.main(["--out", str(tmp_path)]) == 0
    rep = json.loads((tmp_path / "b4_rapor.json").read_text("utf-8"))
    assert rep["skipped"] and "ATLANDI" in V.summarize(rep)
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def test_verify_tool_runs_with_mock(tmp_path, B, monkeypatch):
    import importlib
    from app.core import beat_studio
    V = importlib.import_module("tools.beat_verify_b4")
    rep = V.verify(tmp_path)
    assert len(rep["tune"]) == 3 and len(rep["timing"]) == 2 and rep["style"]["engine"] == "autotune"
    assert all(r["same_len"] for r in rep["tune"] + rep["timing"])
    assert len(B.calls) >= 6 and "SONUÇ" in V.summarize(rep)         # mock duzeltmez: sorun listelenir ama cokmez


def test_curve_ignores_octave_error_frames_and_is_bounded():
    """01.12 Windows (gercek Rubber Band): humanize dusukken oktav hatali kare -26 yarim ton kaydirma uretiyordu."""
    import numpy as np
    from app.core import beat_tune as T
    t = np.arange(200) * 0.005
    m = np.full(200, 57.3)                     # La'dan +30 cent
    m[50:53] = 33.3                            # oktav hatasi (-24)
    m[120] = 81.3                              # +24
    notes = [{"id": "n1", "t0": 0.0, "t1": 1.0, "midi": 57.3}]
    for preset in ("robot", "siki", "dogal"):
        tune = dict(T.tune_settings({"preset": preset}), scale="Am")
        sh = T.correction_frames(t, m, notes, tune, [9, 11, 0, 2, 4, 5, 7])
        assert np.max(np.abs(sh)) <= T.SHIFT_MAX_AUTO + 1e-9
        assert abs(sh[51] - sh[60]) < 0.05 and abs(sh[120] - sh[110]) < 0.05     # sapkin kare merkezi izler
    tune = dict(T.tune_settings({"preset": "robot"}), scale="Am", notes={"n1": {"target": 69}})
    sh = T.correction_frames(t, m, notes, tune, [9, 11, 0, 2, 4, 5, 7])
    assert np.max(sh) == pytest.approx(69 - 57.3, abs=0.01)                      # elle hedef: buyuk kaydirma serbest


def test_env_lags_measures_true_shift():
    """Dogrulama araci: zarf korelasyonu gercek kaymayi olcer (esik tespiti perde kaydirmada yanilir)."""
    import numpy as np
    import importlib
    V = importlib.import_module("tools.beat_verify_b4")
    sr = 48000
    x = np.zeros(sr * 2)
    t = np.arange(int(0.1 * sr)) / sr
    b = np.sin(2 * np.pi * 220 * t) * np.exp(-t * 25)
    for s in (0.3, 0.8, 1.3):
        x[int(s * sr):int(s * sr) + len(b)] += b
    y = np.concatenate([np.zeros(int(0.004 * sr)), x[:-int(0.004 * sr)]])     # 4 ms gec
    lg = V.env_lags_ms(x, y, sr, [0.3, 0.8, 1.3])
    assert len(lg) == 3 and all(abs(v - 4.0) <= 0.6 for v in lg)

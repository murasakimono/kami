"""Kami Beat B5a: master (platform hedefleri, referansa gore, ton/glue/genislik, rapor, onizleme), ciktilar
(tam / enstrumantal / akapella / canli / stem / kesit; tutarlilik kurali), bus efekt duzenleme (zincir, solo,
onayar, ekleme), MCP araclari uctan uca. DSP yalniz numpy; pedalboard yok (testler numpy yolu)."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
SR = 48000
HAS_FF = bool(shutil.which("ffmpeg"))


# ================================================================ yardimcilar
def _pink(n, seed=1, amp=0.3):
    rng = np.random.default_rng(seed)
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    X[1:] /= np.sqrt(f[1:])
    X[0] = 0
    y = np.fft.irfft(X, n)
    return y / np.max(np.abs(y)) * amp


def _stereo_pink(sec=20.0, seed=1, amp=0.3):
    n = int(sec * SR)
    L = _pink(n, seed, amp)
    R = 0.8 * L + 0.2 * _pink(n, seed + 7, amp)
    return np.stack([L, R], axis=1).astype("float32")


def _shape(x, fn):
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    return np.fft.irfft(X * fn(f)[:, None], len(x), axis=0).astype("float32")


def _bass_up_treble_down(f):
    return np.where(f < 250, 2.0, 1.0) * np.where(f > 6000, 0.5, 1.0)


def _tone(freq, sec, amp=0.2, t0=0.0, t1=None):
    n = int(sec * SR)
    t = np.arange(n) / SR
    y = amp * np.sin(2 * np.pi * freq * t)
    if t0 or t1 is not None:
        m = (t >= t0) & (t < (t1 if t1 is not None else sec))
        y = y * m
    return y


def _wav(path: Path, x) -> str:
    from app.core import beat_studio
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    beat_studio._write_wav_np(str(path), x, SR)
    return str(path)


def _band_energy_db(x, f0, bw=20.0):
    x = np.asarray(x, dtype="float64")
    m = x.mean(axis=1) if x.ndim == 2 else x
    X = np.abs(np.fft.rfft(m * np.hanning(len(m)))) ** 2
    f = np.fft.rfftfreq(len(m), 1 / SR)
    sel = (f > f0 - bw) & (f < f0 + bw)
    return 10 * math.log10(float(X[sel].sum()) + 1e-30)


@pytest.fixture()
def W(tmp_path, monkeypatch):
    from app import paths
    from app.core import beat_fx, beat_mcp_server, beat_studio, beat_style
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": []})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(beat_mcp_server, "_plugins", lambda: [])
    (tmp_path / "data").mkdir()
    return tmp_path


def _song_project(tmp: Path, sec=24.0, sections=True, send_db=None):
    """beat (100 Hz + 3 kHz tonlari), ana vokal (1 kHz), adlib/back (1.5 kHz), double katmani (2.2 kHz)."""
    from app.core import beat_studio as bs
    a = tmp / "audio"
    a.mkdir(exist_ok=True)
    beat = _tone(100, sec, 0.12) + _tone(3000, sec, 0.05)
    files = {"beat": _wav(a / "beat.wav", beat), "main": _wav(a / "main.wav", _tone(1000, sec, 0.10, 2.0, sec - 2)),
             "adlib": _wav(a / "adlib.wav", _tone(1500, sec, 0.05, 4.0, sec - 4)),
             "dbl": _wav(a / "dbl.wav", _tone(2200, sec, 0.04, 2.0, sec - 2))}
    p = bs.create_project("Gece Sürüşü")["project"]
    p["tracks"].append({"id": "dbl1", "name": "Double", "role": "vocal", "layer": "double", "layer_of": "vocal1",
                        "volume_db": 0.0, "pan": 0.0, "mute": False, "solo": False, "clips": [], "fx": [], "takes": []})
    for t in p["tracks"]:
        t["fx"] = []
        t["volume_db"] = 0.0
        t["pan"] = 0.0
    if send_db is not None:
        p["tracks"][1]["sends"] = {"reverb": send_db}
    if sections:
        p["sections"] = [{"id": "s1", "name": "Verse", "start": 0.0, "end": 9.9},
                         {"id": "s2", "name": "Nakarat", "start": 9.9, "end": sec}]
    bs.save_project(p)
    pid = p["id"]
    for tid, key in (("beat", "beat"), ("vocal1", "main"), ("adlib", "adlib"), ("dbl1", "dbl")):
        r = bs.add_take_to_track(pid, tid, files[key], start=0.0)
        assert r.get("ok"), r
    p = bs.load_project(pid)["project"]
    p["bpm"] = 120.0                                     # ton dosyalarindan tahmin edilen BPM yerine bilinen deger
    bs.save_project(p)
    return pid, files


# ================================================================ 1. referans esleme
def test_reference_match_reduces_band_diff(W):
    from app.core import beat_master as bm, beat_reference as br
    mix = _stereo_pink(24.0)
    ref = _shape(mix, _bass_up_treble_down) * 1.5
    rp = _wav(W / "ref.wav", ref)
    out, pl = bm.process(mix, {"mode": "reference", "ref_path": rp, "amount": 100}, None)
    assert len(out) == len(mix)
    pr, pm, po = br.band_profile(ref), br.band_profile(mix), br.band_profile(out)
    before = {k: pr[k] - pm[k] for k in pr}
    after = {k: pr[k] - po[k] for k in pr}
    assert max(abs(v) for v in before.values()) > 6.0, before
    for k, v in after.items():
        assert abs(v) <= 1.5, (k, after)
    assert "referans EQ" in pl["stages"] and pl["ref"]["path"] == rp
    # rapor: once/sonra bant farki
    rep = bm.report(out, SR, {"mode": "reference", "ref_path": rp}, pl)
    assert rep["reference"]["before"][0]["diff_db"] != 0.0
    assert all(abs(n["diff_db"]) < 1.5 for n in rep["reference"]["after"])


def test_amount_zero_is_flat_and_curve_limits(W):
    from app.core import beat_master as bm
    mix = _stereo_pink(12.0, seed=3)
    ref = _shape(mix, lambda f: np.where((f > 400) & (f < 900), 10 ** (30 / 20), 1.0))   # +30 dB tepe
    ma, ra = bm.analyze_signal(mix), bm.analyze_signal(ref)
    gm0, gs0 = bm.match_curves(ma, ra, 0.0)
    assert float(np.max(np.abs(gm0))) == 0.0 and float(np.max(np.abs(gs0))) == 0.0
    pl = bm.plan(mix, {"mode": "reference", "ref_path": _wav(W / "r.wav", ref), "amount": 0})
    assert pl["gm"] is None and pl["gs"] is None
    assert np.array_equal(bm.color(mix, pl), mix), "amount=0 -> renk adimi birebir"
    gm, gs = bm.match_curves(ma, ra, 100.0)
    assert float(np.max(gm)) <= bm.MATCH_LIMIT_DB + 1e-9 and float(np.max(gm)) > 9.0
    assert float(np.max(np.abs(gs))) <= bm.SIDE_LIMIT_DB + 1e-9
    f = bm.freqs()
    assert float(np.max(gm[f > bm.F_HI])) <= 0.0 and float(np.max(gm[f < bm.F_LO])) <= 0.0, "kenarlar yalniz kisar"


def test_fir_linear_phase_and_length():
    from app.core import beat_master as bm
    g = bm.tone_curve("parlak")
    h = bm.design_fir(g)
    assert len(h) == bm.FIR_TAPS and np.allclose(h, h[::-1]), "simetrik = dogrusal faz"
    x = np.zeros((48000, 2))
    x[20000] = 1.0
    y = bm.fir_apply(x, h)
    assert y.shape == x.shape
    assert int(np.argmax(np.abs(y[:, 0]))) == 20000, "gecikme telafili"
    # kucuk sinyal: uzunluk korunur
    z = bm.apply_ms_eq(np.ones((100, 2), dtype="float32") * 0.1, g, None)
    assert z.shape == (100, 2)


def test_ms_separation():
    from app.core import beat_master as bm
    x = _stereo_pink(6.0, seed=5)
    gs = bm.width_curve(100.0)
    y = bm.apply_ms_eq(x, None, gs)
    m0, s0 = bm._ms(x)
    m1, s1 = bm._ms(y)
    assert np.allclose(m0, m1, atol=1e-5), "yan egrisi orta kanala dokunmaz"
    assert not np.allclose(s0, s1, atol=1e-4)
    # genislik: 120 Hz alti yan kanal kisilir, ustu acilir
    def band(sig, lo, hi):
        X = np.abs(np.fft.rfft(sig)) ** 2
        f = np.fft.rfftfreq(len(sig), 1 / SR)
        return 10 * math.log10(X[(f > lo) & (f < hi)].sum())
    assert band(s1, 20, 60) < band(s0, 20, 60) - 6.0
    assert band(s1, 1000, 8000) > band(s0, 1000, 8000) + 3.0
    assert bm._flat(bm.width_curve(50.0) - bm.width_curve(50.0)) and abs(float(bm.width_curve(50.0)[-1])) < 0.01


# ================================================================ 2. platform hedefleri
@pytest.mark.parametrize("preset,cfg", [("genel", {}), ("spotify", {}), ("apple", {}), ("yuksek", {}),
                                        ("ozel", {"target_lufs": -18.0, "ceiling_db": -2.0}), ("spotify", {"ceiling_db": -2.0})])
def test_platform_targets(preset, cfg):
    from app.core import beat_analysis as ba, beat_master as bm
    rng = np.random.default_rng(7)
    mix = _stereo_pink(12.0, seed=9, amp=0.2)
    # vurgular: tepe/gercek tepe zorlasin
    for i in range(0, len(mix), SR // 2):
        mix[i:i + 200] += rng.standard_normal((200, 2)).astype("float32") * 0.6
    c = bm.normalize({"preset": preset, **cfg})
    out, pl = bm.process(mix, c)
    lu = ba.loudness(out)["integrated"]
    tp = ba.true_peak_db(out)
    assert abs(lu - c["target_lufs"]) <= 0.5, (preset, lu)
    assert tp <= c["ceiling_db"] + 0.05, (preset, tp)
    if preset == "apple":
        assert c["target_lufs"] == -16.0


def test_normalize_defaults_and_advice():
    from app.core import beat_master as bm, beat_studio as bs
    assert bm.normalize(None) == bm.DEFAULT == bs.MASTER_DEFAULT
    assert bm.normalize({"preset": "nope", "mode": "x", "tone": "?", "glue": 500, "width": -3})["preset"] == "genel"
    c = bm.normalize({"preset": "spotify", "ceiling_db": 0.0})
    assert c["ceiling_db"] == -1.0, "platform tavani asilamaz"
    assert bm.normalize({"preset": "spotify", "ceiling_db": -2})["ceiling_db"] == -2.0
    assert any("dinamiği" in a for a in bm.advice({"preset": "yuksek"}))
    assert any("-2 dBTP" in a for a in bm.advice({"preset": "yuksek"}))
    assert bm.advice({"preset": "spotify"}) == []
    assert "Apple Music" in bm.describe({"preset": "apple"}) and "-16" in bm.describe({"preset": "apple"})
    assert all(p.get("desc") for p in bm.PLATFORMS)


def test_old_project_bounce_unchanged(W, monkeypatch):
    """master alani olmayan (eski) proje: bounce = mix_array -> master_to_target(-14, -1) birebir."""
    from app.core import beat_studio as bs
    pid, _ = _song_project(W)
    raw = json.loads(bs._proj_file(pid).read_text("utf-8"))
    raw.pop("master", None)
    bs._proj_file(pid).write_text(json.dumps(raw), "utf-8")
    monkeypatch.setattr(bs, "measure_lufs", lambda p: {"ok": True, "lufs": -14.0, "peak_db": -1.0, "approx": True})
    proj = bs.load_project(pid)["project"]
    assert proj["master"] == bs.MASTER_DEFAULT
    expect = bs.master_to_target(bs.mix_array(proj, SR), SR, -14.0, -1.0)
    out = W / "b.wav"
    r = bs.bounce(pid, str(out))
    assert r["ok"] and r["master"]["target_lufs"] == -14.0 and r["master"]["stages"] == []
    got, _ = bs._read_audio_np(str(out), SR)
    assert got.shape == expect.shape
    # soundfile yoksa _write_wav_np ffmpeg ile (16-bit) yazar: nicemleme payi 2^-15
    assert float(np.max(np.abs(got - np.clip(expect, -1, 1)))) < 4e-5, "nicemleme disinda ayni"
    # eski cagiranlar: target_lufs=-14 ile de ayni
    r2 = bs.bounce(pid, str(W / "b2.wav"), target_lufs=-14.0)
    got2, _ = bs._read_audio_np(r2["path"], SR)
    assert float(np.max(np.abs(got2 - got))) < 1e-7


def test_master_to_target_ex_matches():
    from app.core import beat_studio as bs
    mix = _stereo_pink(6.0, seed=2, amp=0.5)
    a = bs.master_to_target(mix, SR, -12.0, -1.0)
    b, info = bs.master_to_target_ex(mix, SR, -12.0, -1.0)
    assert np.array_equal(a, b) and info["gain"] > 0


# ================================================================ 3. ton / glue / genislik / rapor
def test_style_chain_deterministic_and_glue():
    from app.core import beat_master as bm, beat_analysis as ba
    mix = _stereo_pink(10.0, seed=4, amp=0.3)
    mix[SR * 5:] *= 0.3
    cfg = {"mode": "style", "tone": "vurus", "glue": 100, "width": 70}
    a, pa = bm.process(mix, cfg)
    b, pb_ = bm.process(mix, cfg)
    assert np.array_equal(a, b), "deterministik"
    assert pa["glue_thr"] is not None and len(pa["stages"]) == 3
    # glue: yuksek bolumde ~3 dB'e kadar kazanc azaltma (numpy)
    thr = bm.glue_threshold(mix, 100)
    y = bm.glue_np(mix, thr)
    loud_gr = 10 * math.log10(float((mix[SR:SR * 4] ** 2).mean()) / float((y[SR:SR * 4] ** 2).mean()))
    quiet_gr = 10 * math.log10(float((mix[SR * 6:SR * 9] ** 2).mean()) / float((y[SR * 6:SR * 9] ** 2).mean()))
    assert 1.5 < loud_gr < 4.0 and quiet_gr < 0.3, (loud_gr, quiet_gr)
    # platform modunda renk yok
    assert bm.plan(mix, {"mode": "platform", "tone": "parlak", "glue": 80})["stages"] == []
    assert bm.plan(mix, {"mode": "style", "tone": "parlak", "bypass": True})["stages"] == []


def test_lra_known_signal():
    from app.core import beat_master as bm
    n = 12 * SR
    rng = np.random.default_rng(1)
    a = rng.standard_normal((n, 2)) * 0.1
    b = rng.standard_normal((n, 2)) * 0.1 * 10 ** (-10 / 20)
    v = bm.lra(np.concatenate([a, b]).astype("float32"))
    assert 9.0 <= v <= 11.0, v
    assert bm.lra(a.astype("float32")) < 1.0
    assert bm.lra(a[:SR]) is None


def test_platform_predictions_text():
    from app.core import beat_master as bm
    r = {p["id"]: p for p in bm.predict(-12.8, -1.0)}
    assert r["spotify"]["text"] == "Spotify bunu 1.2 dB kısar." and r["spotify"]["change_db"] == -1.2
    assert r["apple"]["text"] == "Apple Music bunu 3.2 dB kısar."
    q = {p["id"]: p for p in bm.predict(-18.0, -6.0)}
    assert q["apple"]["text"] == "Apple Music +2.0 dB açar." and q["apple"]["change_db"] == 2.0
    assert "açmaz" in q["youtube"]["text"] and q["youtube"]["change_db"] == 0.0
    t = {p["id"]: p for p in bm.predict(-18.0, -1.5)}
    assert "tepe payı" in t["spotify"]["text"] and t["spotify"]["change_db"] == 0.5
    assert "dokunmaz" in {p["id"]: p for p in bm.predict(-14.0, -1.0)}["spotify"]["text"]


def test_report_fields():
    from app.core import beat_master as bm
    mix = _stereo_pink(8.0, seed=6)
    out, pl = bm.process(mix, {"preset": "spotify"})
    r = bm.report(out, SR, {"preset": "spotify"}, pl)
    assert abs(r["lufs"] + 14.0) < 0.5 and r["true_peak_db"] <= -0.95
    assert r["plr"] == round(r["true_peak_db"] - r["lufs"], 2) and r["lra"] is not None
    assert len(r["platforms"]) == len(bm.PREDICT_IDS) and r["summary"].startswith("Spotify")


def test_ref_analysis_cache(W):
    from app.core import beat_master as bm
    rp = _wav(W / "ref.wav", _stereo_pink(8.0))
    a = bm.ref_analysis(rp)
    b = bm.ref_analysis(rp)
    assert a["cached"] is False and b["cached"] is True
    assert np.allclose(a["m"], b["m"], rtol=1e-6) and list(bm.cache_dir().glob("*.json"))
    with pytest.raises(FileNotFoundError):
        bm.ref_analysis(str(W / "yok.wav"))


def test_master_preview_and_project_reference(W):
    from app.core import beat_master as bm, beat_studio as bs
    pid, f = _song_project(W, sec=16.0)
    rp = _wav(W / "ref.wav", _shape(_stereo_pink(16.0), _bass_up_treble_down))
    proj = bs.load_project(pid)["project"]
    proj["reference"] = {"path": rp, "gain_db": 0.0, "start": 0.0}
    proj["master"] = bm.normalize({"mode": "reference", "preset": "spotify"})
    assert bm.resolve_ref(proj["master"], proj) == (rp, 0.0), "proje A/B referansi kullanilir"
    r = bm.preview(proj, -1.0, 6.0)
    assert r["ok"] and os.path.isfile(r["master_path"]) and os.path.isfile(r["raw_path"]) and os.path.isfile(r["ref_path"])
    assert r["dur"] == 6.0 and r["report"]["reference"] and r["cached"] is False
    r2 = bm.preview(proj, 2.0, 6.0)
    assert r2["cached"] is True and r2["start"] == 2.0
    # onizleme == bounce: ayni plan, ayni master'li ses
    proj["master"]["mode"] = "platform"
    bs.save_project(proj)
    full = bm.render_full(bs.load_project(pid)["project"])
    out = W / "b.wav"
    bs.bounce(pid, str(out))
    got, _ = bs._read_audio_np(str(out), SR)
    assert float(np.max(np.abs(got[:len(full["mst"])] - np.clip(full["mst"], -1, 1)))) < 2e-3


# ================================================================ 4. ciktilar
def _read(path):
    from app.core import beat_studio as bs
    x, _ = bs._read_audio_np(path, SR)
    return x


@pytest.mark.skipif(not HAS_FF, reason="ffmpeg yok")
def test_exports_versions_consistency(W):
    from app.core import beat_exports as bx, beat_studio as bs
    pid, _ = _song_project(W, sec=24.0)
    proj = bs.load_project(pid)["project"]
    proj["tracks"][1]["solo"] = True                     # solo yok sayilir
    bs.save_project(proj)
    proj = bs.load_project(pid)["project"]
    r = bx.run(proj, {"kinds": ["full", "instrumental", "acapella", "live"], "folder": str(W / "out"), "artist": "Metehan"})
    assert r["ok"], r
    by = {x["kind"]: x for x in r["files"]}
    assert by["full"]["name"] == "Gece Sürüşü.wav" and by["instrumental"]["name"] == "Gece Sürüşü (Instrumental).wav"
    assert by["acapella"]["name"] == "Gece Sürüşü (Acapella).wav" and by["live"]["name"] == "Gece Sürüşü (TV Track).wav"
    X = {k: _read(v["path"]) for k, v in by.items()}
    n = len(X["full"])
    assert all(len(v) == n for v in X.values()), "hepsi ayni uzunlukta"
    full, inst, aca, live = X["full"], X["instrumental"], X["acapella"], X["live"]
    ref = _band_energy_db(full, 100)
    assert _band_energy_db(full, 1000) > ref - 20
    assert _band_energy_db(inst, 1000) < ref - 60 and _band_energy_db(inst, 1500) < ref - 60, "enstrumantalde vokal yok"
    assert _band_energy_db(inst, 100) > ref - 1
    assert _band_energy_db(aca, 100) < ref - 60 and _band_energy_db(aca, 3000) < ref - 60, "akapellada beat yok"
    assert _band_energy_db(aca, 1000) > _band_energy_db(full, 1000) - 1
    assert _band_energy_db(live, 1000) < ref - 60, "canli surumde ana vokal yok"
    assert _band_energy_db(live, 1500) > _band_energy_db(full, 1500) - 1, "adlib var"
    assert _band_energy_db(live, 2200) > _band_energy_db(full, 2200) - 1, "double var"
    assert by["live"]["muted"] == ["Ana Vokal"]
    # tutarlilik: ayni kazanc (ayri normalize yok) -> enstrumantal = ham enstrumantal * G
    gains = {x["gain_db"] for x in r["files"]}
    assert len(gains) == 1
    G = 10 ** (r["gain_db"] / 20)
    raw_inst = bs.mix_array(bx.variant(proj, "instrumental"), SR)
    m = min(len(raw_inst), n)
    ratio = float(np.dot(inst[:m, 0], raw_inst[:m, 0]) / np.dot(raw_inst[:m, 0], raw_inst[:m, 0]))
    assert abs(ratio - G) / G < 2e-3, (ratio, G)
    assert by["instrumental"]["lufs"] < by["full"]["lufs"], "enstrumantal ayrica -14'e cekilmez"
    assert abs(by["full"]["lufs"] + 14.0) < 0.5


@pytest.mark.skipif(not HAS_FF, reason="ffmpeg yok")
def test_exports_stems_sum_to_mix(W):
    from app.core import beat_exports as bx, beat_studio as bs
    pid, _ = _song_project(W, sec=12.0, send_db=-6.0)
    proj = bs.load_project(pid)["project"]
    r = bx.run(proj, {"kinds": ["stems"], "folder": str(W / "out"), "stems_zip": True})
    assert r["ok"], r
    stems = [x for x in r["files"] if x["kind"] == "stem"]
    names = sorted(x["name"] for x in stems)
    assert "Gece Sürüşü - Bus Reverb.wav" in names and "Gece Sürüşü - Ana Vokal.wav" in names
    assert all(Path(x["path"]).parent.name == "Stems" for x in stems)
    assert any(x["kind"] == "stems_zip" and os.path.isfile(x["path"]) for x in r["files"])
    arrs = [_read(x["path"]) for x in stems]
    assert len({len(a) for a in arrs}) == 1, "ayni uzunluk / hiza"
    total = np.sum(arrs, axis=0)
    scale = 10 ** (stems[0]["scale_db"] / 20)
    mix = bs.mix_array(bx.variant(proj, "full"), SR)
    m = min(len(mix), len(total))
    err = float(np.max(np.abs(total[:m] / scale - mix[:m])))
    assert err < 2e-4 * len(stems), err
    assert float(np.max(np.abs(mix))) > 0.05


@pytest.mark.skipif(not HAS_FF, reason="ffmpeg yok")
def test_exports_clip_bar_aligned_and_tags(W):
    from app.core import beat_exports as bx, beat_studio as bs
    pid, _ = _song_project(W, sec=30.0)
    proj = bs.load_project(pid)["project"]
    r = bx.run(proj, {"kinds": ["clip", "full"], "format": "mp3", "folder": str(W / "o"), "artist": "Metehan", "year": "2026",
                      "clip": {"length": 15, "format": "wav24", "fade_in": 0.5, "fade_out": 1.0}})
    assert r["ok"], r
    clip = next(x for x in r["files"] if x["kind"] == "clip")
    assert clip["start"] == 10.0 and clip["section"] == "Nakarat" and clip["why"] == "Nakarat bölümü"
    assert abs(clip["duration"] - 15.0) < 1e-3
    x = _read(clip["path"])
    assert abs(len(x) / SR - 15.0) < 1e-3
    assert float(np.max(np.abs(x[:24]))) < 0.01 and float(np.max(np.abs(x[-24:]))) < 0.01, "fade in/out"
    assert float(np.max(np.abs(x[SR * 5:SR * 6]))) > 0.05
    full = next(x for x in r["files"] if x["kind"] == "full")
    assert full["name"].endswith(".mp3")
    pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", full["path"]],
                        capture_output=True, text=True, encoding="utf-8")
    tags = {k.lower(): v for k, v in json.loads(pr.stdout)["format"]["tags"].items()}
    assert tags["title"] == "Gece Sürüşü" and tags["artist"] == "Metehan" and tags.get("tbpm") == "120"
    assert "date" in tags or "year" in tags


def test_clip_window_rules():
    from app.core import beat_exports as bx
    m = np.zeros((40 * SR, 2), dtype="float32")
    m[22 * SR:30 * SR] = 0.5
    proj = {"bpm": 120.0, "sections": [{"id": "a", "name": "Verse", "start": 0.0, "end": 21.3},
                                        {"id": "b", "name": "Köprü", "start": 21.3, "end": 40.0}]}
    w = bx.clip_window(proj, m, SR, 30, "")
    assert w["section"] == "Köprü" and w["why"] == "en yüksek enerjili bölüm"
    assert abs(w["start"] / 2.0 - round(w["start"] / 2.0)) < 1e-9, "bar hizali"
    assert w["end"] <= 40.0 and w["end"] - w["start"] == 30.0 - (w["start"] + 30.0 - min(40.0, w["start"] + 30.0))
    w2 = bx.clip_window(proj, m, SR, 15, "Verse")
    assert w2["start"] == 0.0 and w2["why"] == "seçilen bölüm"
    w3 = bx.clip_window({"bpm": 120.0}, m, SR, 15, "")
    assert w3["section"] == "" and 15.0 <= w3["start"] <= 24.0


def test_classify_and_variants(W):
    from app.core import beat_exports as bx
    proj = {"tracks": [{"id": "beat", "role": "beat", "name": "Beat"}, {"id": "vocal1", "role": "vocal", "name": "Ana Vokal"},
                       {"id": "adlib", "role": "vocal", "name": "Adlib / Back Vokal"},
                       {"id": "v2", "role": "vocal", "name": "Vokal 2"}, {"id": "hb", "role": "vocal", "name": "Harmoni"},
                       {"id": "d1", "role": "vocal", "name": "Double", "layer": "double"}, {"id": "f", "role": "fx", "name": "Riser"}]}
    c = bx.classify(proj)
    assert c == {"beat": "beat", "vocal1": "main", "adlib": "backing", "v2": "main", "hb": "backing", "d1": "backing", "f": "fx"}
    assert bx.default_live_mute(proj) == ["vocal1", "v2"]
    v = bx.variant({**proj, "tracks": [dict(t, fx=[{"type": "gain"}], sends={"reverb": 0}, clips=[{"fx": [1]}]) for t in proj["tracks"]]},
                   "acapella", dry=True)
    assert all(t["mute"] for t in v["tracks"] if t["role"] != "vocal")
    assert all(t["fx"] == [] and t["sends"] == {} and t["clips"][0]["fx"] == [] for t in v["tracks"] if t["role"] == "vocal")
    assert bx.safe_name('a:b/c?. ') == "a_b_c_" and bx.safe_name("") == "Kami Beat"
    o = bx.normalize_opts({"name": "X"}, {"kinds": ["full", "zzz"], "format": "ogg", "clip": {"length": 40, "fade_in": 5}})
    assert o["kinds"] == ["full"] and o["format"] == "wav24" and o["clip"]["length"] == 30 and o["clip"]["fade_in"] == 1.0
    assert o["folder"].endswith(os.path.join("Music", "Kami Beat", "X"))


def test_export_cancel_and_job(W, monkeypatch):
    import threading
    from app.core import beat_exports as bx, beat_studio as bs
    pid, _ = _song_project(W, sec=6.0)
    proj = bs.load_project(pid)["project"]
    ev = threading.Event()
    ev.set()
    with pytest.raises(bx.Cancelled):
        bx.run(proj, {"kinds": ["full"], "folder": str(W / "c")}, cancel=ev)
    monkeypatch.setattr(bx, "write_audio", lambda path, data, sr, fmt, tags=None: bs._write_wav_np(path, data, sr))
    j = bx.start(proj, {"kinds": ["full"], "folder": str(W / "j")})
    import time
    for _ in range(300):
        st = bx.status(j["job"])
        if st["state"] != "running":
            break
        time.sleep(0.1)
    assert st["state"] == "done" and st["progress"] == 1.0 and st["result"]["files"][0]["lufs"] is not None
    assert bx.status("yok")["ok"] is False and bx.cancel(j["job"])["ok"]


# ================================================================ 5. bus fx
def test_bus_chain_edit_reaches_render_and_preview_sig(W):
    from app.core import beat_mixbus as mb, beat_studio as bs
    pid, _ = _song_project(W, sec=6.0, send_db=0.0)
    proj = bs.load_project(pid)["project"]
    parts: dict = {}
    rendered, ml = bs.render_stems(proj, SR, {}, pid)
    mix_a = bs.mix_stems(proj, rendered, ml, SR, {}, parts)
    bus_a = parts["bus:reverb"]
    assert float(np.max(np.abs(bus_a))) > 1e-3
    tr = proj["tracks"][1]
    ctx = {"tracks": proj["tracks"], "buses": proj["buses"], "bpm": proj["bpm"]}
    sig_a = bs._preview_ctx_sig(tr, ctx, 0, 5, SR)
    proj["buses"][0]["fx"] = proj["buses"][0]["fx"] + [{"type": "gain", "gain_db": -12.0}]
    rendered, ml = bs.render_stems(proj, SR, {}, pid)
    parts2: dict = {}
    mix_b = bs.mix_stems(proj, rendered, ml, SR, {}, parts2)
    r = float(np.sqrt((parts2["bus:reverb"] ** 2).mean() / (bus_a ** 2).mean()))
    assert abs(20 * math.log10(r) + 12.0) < 0.2 and not np.allclose(mix_a, mix_b)
    sig_b = bs._preview_ctx_sig(tr, {**ctx, "buses": proj["buses"]}, 0, 5, SR)
    assert sig_a != sig_b, "bus fx degisince onizleme imzasi degisir"
    # bus solo: yalniz bus donusu (kuru kanallar yok)
    proj["buses"][0]["solo"] = True
    rendered, ml = bs.render_stems(proj, SR, {}, pid)
    parts3: dict = {}
    mix_c = bs.mix_stems(proj, rendered, ml, SR, {}, parts3)
    assert set(parts3) == {"bus:reverb"} and np.allclose(mix_c, parts3["bus:reverb"][:len(mix_c)], atol=1e-6)
    assert mb.bus_solo_active(proj["buses"]) and mb.live_bus_ids(proj["buses"]) == {"reverb"}
    sig_c = bs._preview_ctx_sig(proj["tracks"][1], {**ctx, "buses": proj["buses"]}, 0, 5, SR)
    proj["buses"][0].pop("solo")
    proj["buses"][1]["solo"] = True                      # baska bus solo: reverb send'i susar
    assert mb.active_sends(proj["tracks"][1], proj["buses"]) == {}
    assert bs._preview_ctx_sig(proj["tracks"][1], {**ctx, "buses": proj["buses"]}, 0, 5, SR) != sig_c


def test_bus_presets_and_ids():
    from app.core import beat_mixbus as mb
    assert [p["name"] for p in mb.BUS_PRESETS] == ["Kısa oda", "Büyük salon", "Plate", "1/4 delay", "1/8 noktalı delay", "Slap"]
    d = mb.bus_preset_fx("delay_18d", [], 100.0)
    assert d["engine"] == "builtin" and abs(d["fx"][0]["delay_seconds"] - 0.45) < 1e-6 and d["fx"][0]["sync"] == "1/8d"
    pl = [{"name": "ValhallaSupermassive", "path": "C:/VST3/ValhallaSupermassive.vst3"}, {"name": "MDelay", "path": "C:/VST3/MDelay.vst3"}]
    v = mb.bus_preset_fx("buyuk_salon", pl, 120.0, param_lookup=lambda p: None)
    assert v["engine"] == "vst" and v["fx"][0]["vst_key"] == "supermassive" and v["fx"][0]["values"]["mix"] == 100.0
    md = mb.bus_preset_fx("slap", pl, 120.0, param_lookup=lambda p: None)
    assert md["fx"][0]["values"]["delay_tap_1"] == 125.0 and md["fx"][0]["sync"] == "1/16"
    with pytest.raises(KeyError):
        mb.bus_preset_fx("yok")
    assert mb.new_bus_id([{"id": "reverb"}, {"id": "bus1"}]) == "bus2"
    nb = mb.normalize_buses([{"id": "a", "solo": True}, {"id": "b"}])
    assert nb[0]["solo"] is True and "solo" not in nb[1]


# ================================================================ 6. MCP (surec ici) + arayuz baglantisi
def _call(M, _tool, **args):
    r = M.call_tool(_tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{_tool}: {txt}"
    return json.loads(txt)


def _err(M, _tool, **args):
    r = M.call_tool(_tool, args)
    assert r.get("isError"), r
    return r["content"][0]["text"]


@pytest.mark.skipif(not HAS_FF, reason="ffmpeg yok")
def test_mcp_master_export_scenario(W):
    """'Spotify için master'la ve enstrümantal + akapella çıkar' + 'şu şarkıya benzet' + bus efektleri, yalniz MCP ile."""
    from app.core import beat_analysis as ba, beat_mcp_server as M, beat_reference as br, beat_studio as bs
    pid, _ = _song_project(W, sec=16.0, send_db=-8.0)
    M.set_current(pid, "ui")
    pl = _call(M, "kb_platforms")
    assert {p["id"] for p in pl["platforms"]} >= {"spotify", "apple", "youtube", "yuksek", "ozel"}
    g = _call(M, "kb_master")
    assert g["settings"]["preset"] == "genel"
    s = _call(M, "kb_master", preset="spotify")
    assert s["settings"]["target_lufs"] == -14.0 and "Spotify" in s["summary"]
    rep = _call(M, "kb_master_report")
    assert abs(rep["lufs"] + 14.0) < 0.5 and rep["true_peak_db"] <= -0.95 and len(rep["platforms"]) == 7
    ex = _call(M, "kb_export", kinds=["instrumental", "acapella"], folder=str(W / "teslim"))
    names = sorted(f["name"] for f in ex["files"])
    assert names == ["Gece Sürüşü (Acapella).wav", "Gece Sürüşü (Instrumental).wav"] and ex["state"] == "done"
    assert len({f["gain_db"] for f in ex["files"]}) == 1
    # "su sarkiya benzet": referansa gore
    ref = _shape(_stereo_pink(16.0, seed=11, amp=0.4), _bass_up_treble_down)
    rp = _wav(W / "benzet.wav", ref)
    assert "referans dosyası gerekli" in _err(M, "kb_master", mode="reference")
    m = _call(M, "kb_master", mode="reference", ref_path=rp, amount=100)
    assert m["settings"]["mode"] == "reference" and m["settings"]["preset"] == "spotify"
    rr = _call(M, "kb_master_report", preview=True, dur=5)
    assert rr["reference"]["after"] and os.path.isfile(rr["preview"]["master_path"]) and os.path.isfile(rr["preview"]["ref_path"])
    assert abs(rr["lufs"] + 14.0) < 0.6
    b = _call(M, "kb_bounce")
    assert b["master"]["stages"] == ["referans EQ"] and os.path.isfile(b["path"])
    # bus fx: ekle (onayar), solo, efekt ekle/ayarla/sirala/bypass/kaldir, kaldir
    lst = _call(M, "kb_bus_fx", action="list")
    assert [x["id"] for x in lst["buses"]] == ["reverb", "delay"] and lst["buses"][0]["senders"] == ["vocal1"]
    a = _call(M, "kb_bus_fx", action="add", preset="plate", name="Plate Bus")
    assert a["bus"] == "bus1" and len(a["buses"]) == 3
    _call(M, "kb_bus_fx", action="add")
    _call(M, "kb_bus_fx", action="fx_add", bus="bus1", fx={"type": "highpass", "cutoff_hz": 300})
    _call(M, "kb_bus_fx", action="fx_set", bus="bus1", param="cutoff_hz", value=500, index=1)
    _call(M, "kb_bus_fx", action="fx_move", bus="bus1", index=1, to=0)
    _call(M, "kb_bus_fx", action="fx_bypass", bus="bus1", index=0, bypass=True)
    proj = bs.load_project(pid)["project"]
    b1 = next(x for x in proj["buses"] if x["id"] == "bus1")
    assert b1["fx"][0]["type"] == "highpass" and b1["fx"][0]["cutoff_hz"] == 500 and b1["fx"][0]["bypass"] is True
    assert "En fazla 4" in _err(M, "kb_bus_fx", action="add")
    _call(M, "kb_bus_fx", action="set", bus="Plate Bus", solo=True, volume_db=-3)
    assert next(x for x in bs.load_project(pid)["project"]["buses"] if x["id"] == "bus1")["solo"] is True
    _call(M, "kb_track_set", track="vocal1", sends={"bus1": -10})
    _call(M, "kb_bus_fx", action="remove", bus="bus1")
    proj = bs.load_project(pid)["project"]
    assert "bus1" not in proj["tracks"][1]["sends"] and len(proj["buses"]) == 3
    _call(M, "kb_undo")
    assert any(x["id"] == "bus1" for x in bs.load_project(pid)["project"]["buses"]), "kb_undo bus'i geri getirir"


def test_ui_wiring_static():
    """Arayuz: master paneli, cikti penceresi, bus FX rafi baglantilari ve JS sozdizimi."""
    html = (WEB / "beat.html").read_text("utf-8")
    js = (WEB / "beat.js").read_text("utf-8")
    mjs = (WEB / "beat-master.js").read_text("utf-8")
    for el in ("masterPanel", "mstPreset", "mstMode", "mstReport", "exportDlg", "expRun", "beat-master.js"):
        assert el in html, el
    for call in ("beat_master_info", "beat_master_preview", "beat_master_report", "beat_export_start", "beat_export_status",
                 "beat_export_cancel", "beat_open_folder"):
        assert call in mjs, call
    assert "beat_bus_preset" in js and "data-busfx" in js and "data-bussolo" in js and "master: PROJ?.master" in js
    from app.ui.api import Api
    for m in ("beat_master_info", "beat_master_preview", "beat_master_report", "beat_bus_preset", "beat_export_start",
              "beat_export_status", "beat_export_cancel", "beat_export_tracks", "beat_pick_folder", "beat_open_folder"):
        assert callable(getattr(Api, m)), m
    assert {"beat_master_preview", "beat_master_report", "beat_bus_preset"} <= Api.JOB_METHODS
    node = shutil.which("node")
    if node:
        for f in sorted(WEB.glob("beat*.js")):
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
            assert r.returncode == 0, (f.name, r.stderr)


# ================================================================ 7. Windows dogrulama araci (saf kisimlar + hizli calisma)
def test_verify_tool_quick(W):
    import importlib
    V = importlib.import_module("tools.beat_verify_b5a")
    assert V.check_platform(-14.2, -1.0, -14.0, -1.0) == []
    assert len(V.check_platform(-13.0, -0.5, -14.0, -1.0)) == 2
    assert V.check_ref({"low": 4.0}, {"low": 0.5}) == [] and V.check_ref({"low": 1.0}, {"low": 1.5})
    out = W / "verify"
    out.mkdir()
    rc = V.main(["--quick", "--out", str(out)])
    rep = json.loads((out / "b5a_rapor.json").read_text("utf-8"))
    assert rc == 0, V.summarize(rep)
    assert rep["platforms"] and rep["reference_match"]["after"] and len(rep["bus_presets"]) == 2
    assert "SORUN YOK" in V.summarize(rep)


# ================================================================ 8. MCP stdio senaryosu (gercek sunucu sureci)
@pytest.mark.skipif(not HAS_FF, reason="ffmpeg yok")
def test_mcp_stdio_spotify_instrumental_acapella(tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_beat_mcp_scenario import Server
    data = tmp_path / "data"
    a = tmp_path / "audio"
    a.mkdir()
    beat = _wav(a / "beat.wav", _tone(100, 12.0, 0.12) + _tone(3000, 12.0, 0.05))
    voc = _wav(a / "voc.wav", _tone(1000, 12.0, 0.1, 1.0, 11.0))
    srv = Server(data)
    try:
        srv.tool("kb_new", name="Stdio Şarkı", bpm=120)
        srv.tool("kb_add_audio", path=beat, track="beat", start=0)
        srv.tool("kb_add_audio", path=voc, track="vocal1", start=0)
        m = srv.tool("kb_master", preset="spotify")
        assert m["settings"]["preset"] == "spotify"
        ex = srv.tool("kb_export", kinds=["full", "instrumental", "acapella"], folder=str(tmp_path / "out"))
        names = sorted(f["name"] for f in ex["files"])
        assert names == ["Stdio Şarkı (Acapella).wav", "Stdio Şarkı (Instrumental).wav", "Stdio Şarkı.wav"]
        full = next(f for f in ex["files"] if f["kind"] == "full")
        assert abs(full["lufs"] + 14.0) < 0.5 and full["peak_db"] <= -0.95
        assert len({f["gain_db"] for f in ex["files"]}) == 1
        rep = srv.tool("kb_master_report")
        assert "Spotify" in rep["summary"]
    finally:
        assert srv.close() == 0

"""Kami Beat B5b: "Bu sarkidaki vokal gibi" (parmak izi, zincir kurma, dogrulama), surum gecmisi, bulut (Drive
esitleme klasoru) yedegi, MCP araclari. DSP yalniz numpy; pedalboard ve UVR yok (UVR mock'lanir)."""
from __future__ import annotations

import json
import math
import os
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beat_vocal_synth as S  # noqa: E402

SR = 48000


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


def _wav(path: Path, x) -> str:
    from app.core import beat_studio
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    beat_studio._write_wav_np(str(path), x, SR)
    return str(path)


# ================================================================ 1) parmak izi
@pytest.fixture(scope="module")
def FP():
    from app.core import beat_vocalref as V
    x = S.vocal(20, seed=5)
    out = {"x": x, "dry": V.fingerprint(x, SR, 120)}
    for k, y in {"shelf": S.shelf(x, 4000, 6), "comp": S.compress(x), "rev": S.reverb(x, 1.2, -8),
                 "delay": S.delay(x, 0.375, 0.3, -8), "sat": S.saturate(x, 18), "steps": S.vocal(20, seed=5, tune="steps"),
                 "wide": S.widen(x)}.items():
        out[k] = V.fingerprint(y, SR, 120)
    return out


def test_fingerprint_dry_baseline(FP):
    d = FP["dry"]
    assert d["rev_class"] == "kuru" and not d["delay"]["on"]
    assert d["tune_class"] == "dogal" and d["in15"] < 0.6
    assert not d["double"] and d["side_db"] < -60
    assert set(d["conf"]) >= {"tone", "dyn", "space", "delay", "sat", "tune", "width"}
    assert all(0.0 <= v <= 1.0 for v in d["conf"].values())
    assert len(d["bands"]) == 28 and d["bands"][0][0] == pytest.approx(49.6, abs=0.2)


def test_fingerprint_shelf_brightness(FP):
    d, s = FP["dry"], FP["shelf"]
    assert 2.5 <= s["bright_db"] - d["bright_db"] <= 6.0       # +6 dB raf 4 kHz: 3-8 kHz yaklasik +3..+5
    assert 3.5 <= s["air_db"] - d["air_db"] <= 7.0             # 10-16 kHz neredeyse tam +6
    assert s["centroid_hz"] > d["centroid_hz"] * 1.1
    assert abs(s["dyn_db"] - d["dyn_db"]) < 0.4               # EQ yogunlugu degistirmez


def test_fingerprint_compression_density(FP):
    d, c = FP["dry"], FP["comp"]
    assert d["dyn_db"] - c["dyn_db"] >= 1.2                    # heceler arasi seviye farki daraldi
    assert c["st_var_db"] < d["st_var_db"]


def test_fingerprint_reverb_amount_and_class(FP):
    d, r = FP["dry"], FP["rev"]
    assert r["rev_tail_db"] - d["rev_tail_db"] >= 25
    assert r["rev_class"] in ("plate", "buyuk_salon") and 0.8 <= r["rt_s"] <= 2.0     # RT 1.2 sn
    assert not r["delay"]["on"]
    assert abs(r["dyn_db"] - d["dyn_db"]) < 0.5                # reverb kuyrugu yogunluk olcutunu bozmaz


def test_fingerprint_delay_note_120bpm_dotted_eighth(FP):
    dl = FP["delay"]["delay"]
    assert dl["on"] and abs(dl["ms"] - 375.0) <= 3.0 and dl["note"] == "1/8d"
    assert -11.0 <= dl["level_db"] <= -4.0                     # gercek ilk yanki -8 dB (+ geri besleme)
    assert FP["delay"]["rev_class"] == "kuru"                  # yanki ters tarakla cikarilir: reverb sanilmaz


def test_fingerprint_saturation(FP):
    d, s = FP["dry"], FP["sat"]
    assert s["sat_idx"] - d["sat_idx"] >= 1.5
    assert s["crest_db"] < d["crest_db"] - 3


def test_fingerprint_tune_hardness(FP):
    st = FP["steps"]
    assert st["tune_class"] == "robot" and st["in15"] >= 0.85
    assert FP["dry"]["tune_class"] == "dogal"


def test_fingerprint_width_double(FP):
    w = FP["wide"]
    assert w["double"] and w["side_db"] > -15 and w["lr_corr"] < 0.95


def test_delay_note_mapping_and_nearest():
    from app.core import beat_vocalref as V
    assert V.nearest_note(0.375, 120) == "1/8d"
    assert V.nearest_note(0.5, 120) == "1/4"
    assert V.nearest_note(0.25, 120) == "1/8"
    assert V.nearest_note(0.31, 120) == ""
    assert V.note_lengths(0) == {}


def test_compare_sentences_turkish(FP):
    from app.core import beat_vocalref as V
    c = V.compare(FP["shelf"], FP["dry"])
    txt = " ".join(c["lines"])
    assert "Referansın vokali seninkinden" in txt and "parlak" in txt
    row = next(r for r in c["rows"] if r["key"] == "bright_db")
    assert row["diff"] > 2 and row["word"] in ("biraz", "belirgin")
    c2 = V.compare(FP["comp"], FP["dry"])
    assert any("sıkıştırılmış" in ln for ln in c2["lines"])
    c3 = V.compare(FP["delay"], FP["dry"])
    assert any("delay var: 1/8d" in ln for ln in c3["lines"])


# ================================================================ 1b) esleme EQ efekti + zincir kurma
def test_match_eq_fx_single_render_path():
    from app.core import beat_fx
    n = SR * 2
    rng = np.random.default_rng(1)
    x = np.stack([rng.standard_normal(n), rng.standard_normal(n)], 1).astype("float32") * 0.1
    fx = {"type": "match_eq", "curve": [[1000.0, 0.0], [4000.0, 6.0], [16000.0, 6.0]], "strength_pct": 100.0}
    y, info = beat_fx.process(x, SR, [fx])
    assert y.shape == x.shape and info["applied"] == 1
    X, Y = np.abs(np.fft.rfft(x[:, 0])), np.abs(np.fft.rfft(y[:, 0]))
    f = np.fft.rfftfreq(n, 1 / SR)
    hi = (f > 6000) & (f < 12000)
    lo = (f > 200) & (f < 600)
    g_hi = 20 * math.log10(Y[hi].mean() / X[hi].mean())
    g_lo = 20 * math.log10(Y[lo].mean() / X[lo].mean())
    assert 5.0 <= g_hi <= 7.0 and abs(g_lo) < 0.5
    flat, _ = beat_fx.process(x, SR, [{"type": "match_eq", "curve": [], "strength_pct": 100}])
    assert np.array_equal(flat, x)
    assert "match_eq" in beat_fx.LIVE_SKIP and "match_eq" in beat_fx.schema_public()
    pl, _, sk = beat_fx.build_plugins(object(), [fx])
    assert pl == [] and any("eşleme" in s for s in sk)


@pytest.fixture(scope="module")
def BUILT():
    from app.core import beat_fx, beat_vocalref as V
    beat_fx._PB_OVERRIDE = False
    try:
        x = S.vocal(20, seed=5)
        ref_sig = S.delay(S.reverb(S.compress(S.shelf(x, 4000, 6)), 1.0, -10), 0.375, 0.3, -12)
        ref = V.fingerprint(ref_sig, SR, 120)
        dry = V.fingerprint(x, SR, 120)
        plan = V.build(ref, dry, x, SR, 100, 120, None, True, None, "", True, "Test Şarkı")
    finally:
        beat_fx._PB_OVERRIDE = None
    return {"ref": ref, "dry": dry, "plan": plan, "x": x}


def test_chain_build_reduces_distance_every_main_metric(BUILT):
    p = BUILT["plan"]
    b, a = p["before"], p["after"]
    for k in ("tone", "bright_db", "air_db", "dyn_db", "rev_tail_db", "delay"):
        assert a[k] < b[k] - 0.3 or a[k] <= 0.25, (k, b[k], a[k])
    assert p["report"]["total_after"] < p["report"]["total_before"] - 0.4
    assert p["engine"] == "numpy-benzetim" and len(p["rounds"]) <= 2
    assert p["report"]["lines"][0].startswith("Toplam uzaklık")


def test_chain_build_limits_level_match_and_order(BUILT):
    p = BUILT["plan"]
    t = p["targets"]
    assert t["eq_curve"] and all(abs(v) <= 8.0 for _, v in t["eq_curve"])
    assert all(v == 0.0 for f, v in t["eq_curve"] if f < 100)
    roles = [f.get("style_role") for f in p["fx"]]
    assert roles[0] == "eq_clean" and roles[-1] == "limit"
    assert roles.index("eq_match") < roles.index("comp") < roles.index("limit")
    me = next(f for f in p["fx"] if f["type"] == "match_eq")
    assert me["curve"] == t["eq_curve"]
    assert p["level_match_db"] is not None                    # seviye esleme (pedalboard yok: benzetimle)
    if abs(p["level_match_db"]) >= 0.3:
        g = next(f for f in p["fx"] if f.get("style_role") == "autogain")
        assert g["gain_db"] == p["level_match_db"] and roles.index("autogain") == len(roles) - 2
    assert p["sends"]["reverb"] <= -3 and p["sends"]["delay"] <= -4
    assert p["bus"]["delay"]["preset"] == "delay_18d" and p["bus"]["reverb"]["preset"] in ("plate", "kisa_oda", "buyuk_salon")
    assert t["comp_gr"] >= 3 and t["tune"] is None and not t["double"]
    assert p["name"] == "Referans: Test Şarkı"


def test_chain_build_deterministic(BUILT):
    from app.core import beat_fx, beat_vocalref as V
    beat_fx._PB_OVERRIDE = False
    try:
        p2 = V.build(BUILT["ref"], BUILT["dry"], BUILT["x"], SR, 100, 120, None, True, None, "", True, "Test Şarkı")
    finally:
        beat_fx._PB_OVERRIDE = None
    assert p2["targets"] == BUILT["plan"]["targets"] and p2["after"] == BUILT["plan"]["after"]


def test_chain_amount_zero_is_gentle(BUILT):
    from app.core import beat_fx, beat_vocalref as V
    beat_fx._PB_OVERRIDE = False
    try:
        t = V.plan_targets(BUILT["ref"], BUILT["dry"], BUILT["x"], SR, 0.0, 120, True)
    finally:
        beat_fx._PB_OVERRIDE = None
    assert all(v == 0.0 for _, v in t["eq_curve"]) and t["deess_db"] == 0.0


def test_chain_tune_only_when_reference_is_tuned():
    from app.core import beat_fx, beat_vocalref as V
    beat_fx._PB_OVERRIDE = False
    try:
        x = S.vocal(20, seed=5)
        ref = V.fingerprint(S.vocal(20, seed=6, tune="steps"), SR, 120)
        dry = V.fingerprint(x, SR, 120)
        t = V.plan_targets(ref, dry, x, SR, 100, 120, True)
        assert t["tune"] and t["tune"]["preset"] == "robot"
        steps = V.steps_for(t)
        assert steps[0]["role"] == "tune" and not steps[0]["bypass"]
        t2 = V.plan_targets(dry, dry, x, SR, 100, 120, True)
        assert t2["tune"] is None and t2["reverb"] is None and t2["delay"] is None
    finally:
        beat_fx._PB_OVERRIDE = None


# ================================================================ 1c) ayirma (UVR mock) + projeye uygulama
def _vocal_project(W, sec=20.0, seed=5):
    from app.core import beat_studio as bs
    a = W / "audio"
    x = S.vocal(sec, seed=seed)
    files = {"vocal": _wav(a / "vokal.wav", x),
             "beat": _wav(a / "beat.wav", 0.05 * np.sin(2 * np.pi * 100 * np.arange(int(sec * SR)) / SR))}
    p = bs.create_project("Gece Sürüşü")["project"]
    for t in p["tracks"]:
        t["fx"] = []
    bs.save_project(p)
    pid = p["id"]
    for tid, key in (("beat", "beat"), ("vocal1", "vocal")):
        assert bs.add_take_to_track(pid, tid, files[key], start=0.0).get("ok")
    return pid, files, x


def _ref_song(W, x):
    voc = S.delay(S.reverb(S.compress(S.shelf(x, 4000, 6)), 1.0, -10), 0.375, 0.3, -12)
    inst = 0.05 * np.random.default_rng(2).standard_normal(len(voc)).astype("float32")
    song = _wav(W / "ref" / "Modern Şarkı.wav", voc + inst)
    return song, voc, inst


@pytest.fixture()
def UVR(W, monkeypatch):
    """separate_stems sahte: vokal + enstruman stem'i yazar, cagrilari sayar."""
    from app.core import aitools, kami_beat
    calls = []
    stems = {}

    def fake(audio_path, out_dir="", model="", on_progress=None, cancel=None):
        calls.append(audio_path)
        if on_progress:
            on_progress(0.5)
        os.makedirs(out_dir, exist_ok=True)
        v = _wav(Path(out_dir) / "Modern Şarkı (Vokal).wav", stems["voc"])
        i = _wav(Path(out_dir) / "Modern Şarkı (Enstrumantal).wav", stems["inst"])
        return {"ok": True, "dir": out_dir, "files": [i, v]}
    monkeypatch.setattr(kami_beat, "separate_stems", fake)
    monkeypatch.setattr(aitools, "installed", lambda name: True)
    return {"calls": calls, "stems": stems}


def test_separation_cached_by_sha(W, UVR):
    from app.core import beat_vocalref as V
    x = S.vocal(12, seed=5)
    song, voc, inst = _ref_song(W, x)
    UVR["stems"].update(voc=voc, inst=inst)
    prog = []
    r1 = V.separate(song, lambda f, s: prog.append(f))
    assert r1["ok"] and not r1["cached"] and "Vokal" in r1["vocals"] and "Enstrumantal" in r1["inst"]
    assert Path(r1["dir"]).parent == W / "data" / "beat_vocalref" and Path(r1["dir"]).name == V.file_sha1(song)
    assert prog and max(prog) <= 1.0
    r2 = V.separate(song)
    assert r2["ok"] and r2["cached"] and len(UVR["calls"]) == 1
    f1 = V.ref_fingerprint(song, 120)
    f2 = V.ref_fingerprint(song, 120)
    assert f1["mode"] == "stem" and not f1["cached"] and f2["cached"] and len(UVR["calls"]) == 1


def test_uvr_missing_clear_message_and_rough_fallback(W, monkeypatch):
    from app.core import aitools, kami_beat, beat_vocalref as V
    monkeypatch.setattr(aitools, "installed", lambda name: False)
    monkeypatch.setattr(kami_beat, "separate_stems", lambda *a, **k: pytest.fail("UVR yokken cagrildi"))
    x = S.vocal(12, seed=5)
    song, _, _ = _ref_song(W, x)
    r = V.separate(song)
    assert not r["ok"] and r["error"] == "uvr_missing" and "UVR" in r["hint"] and "kur" in r["hint"]
    f = V.ref_fingerprint(song, 120)
    assert f["ok"] and f["mode"] == "mix" and f["fp"]["mode"] == "mix"
    assert f["fp"]["conf"]["tone"] <= 0.5 and f["fp"]["conf"]["width"] == 0.0
    assert V.ref_fingerprint(song, 120, allow_mix=False)["error"] == "uvr_missing"


def test_analyze_apply_preset_on_project(W, UVR):
    from app.core import beat_studio as bs, beat_style, beat_vocalref as V
    pid, files, x = _vocal_project(W)
    song, voc, inst = _ref_song(W, x)
    UVR["stems"].update(voc=voc, inst=inst)
    proj = bs.load_project(pid)["project"]
    proj["reference"] = {"path": song, "gain_db": 0.0, "start": 0.0}
    proj["bpm"] = 120.0
    bs.save_project(proj)
    before_src = Path(files["vocal"]).read_bytes()
    res = V.analyze(proj, "vocal1", "", 100.0)
    assert res["ok"] and res["mode"] == "stem" and res["reliable"] and res["ref_name"] == "Modern Şarkı"
    assert res["plan"]["report"]["total_after"] < res["plan"]["report"]["total_before"]
    assert "Referansın vokali" in res["summary"]
    sv = V.save_preset(res)
    assert sv["ok"] and sv["preset"]["name"] == "Referans: Modern Şarkı" and sv["preset"]["genre"] == "Referans"
    assert any(p["id"] == sv["preset"]["id"] for p in beat_style.list_presets([])["presets"])
    r2 = beat_style.resolve(sv["preset"]["id"])
    assert r2["ok"] and any(f["type"] == "match_eq" for f in r2["fx"])
    out = V.apply_plan(proj, "vocal1", res, sv["preset"]["id"], set_buses=True, open_double=False)
    tr = next(t for t in proj["tracks"] if t["id"] == "vocal1")
    assert tr["style"]["name"] == "Referans: Modern Şarkı" and tr["style"]["id"] == sv["preset"]["id"]
    assert tr["style"]["vocal_ref"]["sha"] == res["sha"]
    assert any(f["type"] == "match_eq" for f in tr["fx"])
    assert tr["sends"]["reverb"] == res["plan"]["sends"]["reverb"] and "delay" in tr["sends"]
    dbus = next(b for b in proj["buses"] if b["id"] == "delay")
    assert dbus["fx"][0]["type"] == "delay" and dbus["fx"][0]["sync"] == "1/8d"
    assert out["done"] and bs.save_project(proj)["ok"]
    assert Path(files["vocal"]).read_bytes() == before_src          # kaynak ses dosyasina dokunulmadi
    pv = V.previews(res, bs.load_project(pid)["project"], dur=6.0)
    assert pv["ok"] and all(os.path.isfile(pv[k]) for k in ("before", "after", "ref"))
    from app.core import beat_analysis as ba
    lv = [ba.loudness(bs._read_audio_np(pv[k])[0]).get("integrated") for k in ("before", "after", "ref")]
    assert max(lv) - min(lv) < 1.0                                  # A/B seviye esit


def test_analyze_errors(W):
    from app.core import beat_studio as bs, beat_vocalref as V
    pid, _, _ = _vocal_project(W, 6.0)
    proj = bs.load_project(pid)["project"]
    assert V.analyze(proj, "vocal1")["error"] == "no_reference"
    assert V.analyze(proj, "yok", "/x.wav")["error"] == "track_not_found"


def test_job_progress_and_cancel(W):
    from app.core import beat_vocalref as V
    import threading

    def slow(prog, ev: threading.Event):
        for i in range(50):
            prog(i / 50, "çalışıyor")
            if ev.is_set():
                return {"ok": False, "error": "cancelled"}
            time.sleep(0.02)
        return {"ok": True}
    jid = V.start_job(slow)
    time.sleep(0.1)
    st = V.job_status(jid)
    assert st["state"] == "running" and 0 <= st["pct"] <= 100
    assert V.cancel_job(jid)["ok"]
    for _ in range(100):
        st = V.job_status(jid)
        if st["state"] != "running":
            break
        time.sleep(0.02)
    assert st["state"] == "cancelled" and st["result"]["error"] == "cancelled"
    assert V.job_status("yok")["state"] == "lost"

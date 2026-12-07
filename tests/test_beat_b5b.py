"""Kami Beat B5b: "Bu sarkidaki vokal gibi" (parmak izi, zincir kurma, dogrulama), surum gecmisi, bulut (Drive
esitleme klasoru) yedegi, MCP araclari. DSP yalniz numpy; pedalboard ve UVR yok (UVR mock'lanir)."""
from __future__ import annotations

import json
import re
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


# ================================================================ 2) surum gecmisi
def _simple_project(W, name="Sürüm Testi", sec=6.0):
    from app.core import beat_studio as bs
    a = W / "audio"
    v = _wav(a / f"{name}_vokal.wav", S.vocal(sec, seed=4))
    b = _wav(a / f"{name}_beat.wav", 0.05 * np.sin(2 * np.pi * 110 * np.arange(int(sec * SR)) / SR))
    p = bs.create_project(name)["project"]
    pid = p["id"]
    assert bs.add_take_to_track(pid, "beat", b, start=0.0)["ok"]
    assert bs.add_take_to_track(pid, "vocal1", v, start=0.0)["ok"]
    return pid, {"vocal": v, "beat": b}


def test_versions_manual_auto_interval_and_dedupe(W, monkeypatch):
    from app.core import beat_studio as bs, beat_versions as BV
    t0 = 1_800_000_000.0
    monkeypatch.setattr(BV, "_NOW", lambda: t0)
    pid, _ = _simple_project(W)
    items = BV.read_index(pid)
    assert len(items) == 1 and items[0]["source"] == "auto"          # ilk kayitta otomatik surum
    p = bs.load_project(pid)["project"]
    p["bpm"] = 95.0
    bs.save_project(p)
    assert len(BV.read_index(pid)) == 1                               # 10 dk dolmadi
    monkeypatch.setattr(BV, "_NOW", lambda: t0 + 601)
    bs.save_project(p)                                                # degisiklik var + 10 dk -> otomatik
    items = BV.read_index(pid)
    assert len(items) == 2 and items[-1]["source"] == "auto"
    monkeypatch.setattr(BV, "_NOW", lambda: t0 + 1300)
    bs.save_project(bs.load_project(pid)["project"])                  # icerik ayni -> yazilmaz
    assert len(BV.read_index(pid)) == 2
    m = BV.save(pid, "Mix v1")
    assert m["ok"] and m["version"]["named"] and m["version"]["source"] == "manual" and m["version"]["name"] == "Mix v1"
    m2 = BV.save(pid)
    assert m2["version"]["name"] == "Sürüm 2"
    lv = BV.list_versions(pid)
    assert lv[0]["id"] == m2["version"]["id"] and lv[0]["when"] and lv[0]["source_label"] == "Elle"
    assert "kanal" in lv[0]["summary"] and "klip" in lv[0]["summary"]
    assert BV.find(pid, "mix v1")["id"] == m["version"]["id"]
    assert BV.find(pid, "son")["id"] == m2["version"]["id"]
    v = BV.load_version(pid, m["version"]["id"])
    assert v["bpm"] == 95.0 and v["id"] == pid


def test_versions_retention_policy():
    from app.core import beat_versions as BV
    now = 1_800_000_000.0
    items = [{"id": f"a{h}", "t": now - h * 3600, "named": False} for h in range(0, 24 * 5)]   # 5 gun, saatte 1
    items.append({"id": "named_old", "t": now - 30 * 86400, "named": True})
    keep, drop = BV.retention(items, now)
    ids = {e["id"] for e in keep}
    assert "named_old" in ids
    assert all(f"a{h}" in ids for h in range(0, 24))                  # son 24 saat tamami
    old = [e for e in keep if not e.get("named") and now - e["t"] >= 86400]
    days = [time.strftime("%Y-%m-%d", time.localtime(e["t"])) for e in old]
    assert len(days) == len(set(days)) and 3 <= len(days) <= 5         # gunde 1
    assert len(keep) + len(drop) == len(items)
    many = [{"id": f"m{i}", "t": now - i, "named": False} for i in range(260)] + \
           [{"id": f"n{i}", "t": now - 10_000 - i, "named": True} for i in range(5)]
    k2, d2 = BV.retention(many, now)
    assert len(k2) == 200 and all(e["id"].startswith("n") is False or e["named"] for e in k2)
    assert {f"n{i}" for i in range(5)} <= {e["id"] for e in k2}       # adlilar silinmez
    assert all(not e["named"] for e in d2)


def test_versions_retention_deletes_files(W, monkeypatch):
    from app.core import beat_versions as BV
    pid, _ = _simple_project(W, "Saklama")
    base = 1_800_000_000.0
    for d in range(4):
        for h in (1, 5, 9):
            BV.save(pid, "", "auto", now=base + d * 86400 + h * 3600, dedupe=False)
    named = BV.save(pid, "Adlı", "manual", now=base)["version"]
    monkeypatch.setattr(BV, "_NOW", lambda: base + 10 * 86400)
    BV.save(pid, "", "auto", now=base + 10 * 86400, dedupe=False)
    items = BV.read_index(pid)
    files = {p.stem for p in BV.versions_dir(pid).glob("*.json")} - {"index"}
    assert files == {e["id"] for e in items}                          # silinenlerin dosyasi da gitti
    assert any(e["id"] == named["id"] for e in items)
    assert len([e for e in items if e["source"] == "auto"]) <= 6


def test_versions_diff_summary_fields(W):
    from app.core import beat_studio as bs, beat_versions as BV
    pid, _ = _simple_project(W, "Fark")
    a = bs.load_project(pid)["project"]
    a["bpm"] = 120.0
    for t in a["tracks"]:
        t["fx"] = []
    b = json.loads(json.dumps(a))
    v1 = next(t for t in b["tracks"] if t["id"] == "vocal1")
    v1["fx"] = [{"type": "compressor", "threshold_db": -20.0, "ratio": 4.0}, {"type": "highpass", "cutoff_hz": 90.0}]
    v1["volume_db"] = -3.0
    v1["pan"] = 0.2
    v1["sends"] = {"reverb": -12.0}
    v1["clips"][0]["tune"] = {"on": True, "amount": 90}
    v1["clips"][0]["comp"] = [{"t0": 0, "t1": 1, "take": 1}]
    v1["throws"] = [{"t0": 1.0, "t1": 1.4, "kind": "delay"}]
    v1["clips"].append(dict(v1["clips"][0], id="c_yeni", start=3.0))
    b["tracks"].append({"id": "dbl", "name": "Double", "role": "vocal", "clips": [], "fx": []})
    b["sections"] = [{"id": "s1", "name": "Nakarat", "start": 0.0, "end": 4.0}]
    b["master"] = dict(a["master"], preset="apple", target_lufs=-16.0)
    b["lyric_times"] = {"bars_per_line": 1, "anchors": [{"line": 0, "t": 1.5, "text": "gizli söz"}], "start": 0.5}
    b["lyrics"] = "gizli söz metni"
    b["bpm"] = 140.0
    a2 = json.loads(json.dumps(b))
    next(t for t in a2["tracks"] if t["id"] == "vocal1")["fx"][0]["ratio"] = 8.0
    d = BV.diff(a, b)
    txt = "\n".join(d["lines"])
    assert not d["same"]
    assert "Kanal eklendi: Double" in txt
    assert "klip 1 → 2" in txt and "eklenen efekt" in txt and "Compressor" in txt
    assert "seviye +0.0 → -3.0 dB" in txt and "pan" in txt and "send: reverb -12" in txt
    assert "ton/zamanlama" in txt and "comp değişti" in txt and "efekt atma 0 → 1" in txt
    assert "Bölümler: 0 → 1" in txt and "Master:" in txt and "target_lufs" in txt
    assert "Söz zamanlaması değişti" in txt and "BPM: 120.0 → 140.0" in txt
    assert "gizli söz" not in txt and "Söz metni farklı (metin gösterilmez)" in txt
    d2 = BV.diff(b, a2)
    assert any("oran 4 → 8" in ln for ln in d2["lines"])
    assert BV.diff(a, json.loads(json.dumps(a)))["same"]


def test_versions_restore_pre_version_undo_and_rev(W):
    from app.core import beat_mcp_server as M, beat_studio as bs, beat_sync, beat_versions as BV
    pid, _ = _simple_project(W, "Geri Dön")
    v1 = BV.save(pid, "Mix v1")["version"]
    p = bs.load_project(pid)["project"]
    bpm0 = p["bpm"]
    p["bpm"] = 150.0
    p["tracks"][1]["volume_db"] = -6.0
    bs.save_project(p)
    rev0 = beat_sync.rev_of(bs.load_project(pid)["project"])
    r = BV.restore(pid, v1["id"])
    assert r["ok"] and r["rev"] > rev0
    cur = bs.load_project(pid)["project"]
    assert cur["bpm"] == bpm0 and cur["tracks"][1]["volume_db"] == 0.0 and cur["id"] == pid
    items = BV.read_index(pid)
    pre = next(e for e in items if e["id"] == r["pre_version"])
    assert pre["source"] == "pre_restore" and "Mix v1" in pre["summary"]
    assert BV.load_version(pid, pre["id"])["bpm"] == 150.0
    M.set_current(pid)
    u = M.kb_undo(pid=pid)                                          # tek geri al adimi
    assert "Sürüme dönüldü" in u["summary"]
    assert bs.load_project(pid)["project"]["bpm"] == 150.0
    assert BV.restore(pid, "yok")["error"] == "version_not_found"


def test_versions_copy_as_new(W):
    from app.core import beat_studio as bs, beat_versions as BV
    pid, _ = _simple_project(W, "Kaynak")
    v1 = BV.save(pid, "Mix v1")["version"]
    r = BV.copy_as_new(pid, v1["id"])
    assert r["ok"] and r["pid"] != pid and "Mix v1" in r["name"]
    assert bs.load_project(r["pid"])["ok"] and bs.load_project(pid)["project"]["name"] == "Kaynak"


def test_versions_protect_referenced_recordings_from_cleanup(W, monkeypatch):
    from app.core import beat_ideas, beat_shelf, beat_studio as bs, beat_versions as BV
    pid, files = _simple_project(W, "Koruma")
    idea = beat_ideas.add_idea(files["vocal"], "fikir")["item"]
    ip = idea["file"]
    p = bs.load_project(pid)["project"]
    p["tracks"][1]["takes"].append({"id": "t_idea", "path": ip})
    p["tracks"][1]["clips"].append({"id": "c_idea", "path": ip, "take_id": "t_idea", "src_in": 0, "src_out": 1, "start": 8})
    bs.save_project(p)
    BV.save(pid, "Fikirli sürüm")
    p = bs.load_project(pid)["project"]                               # projeden cikar: yalniz surum kullaniyor
    p["tracks"][1]["clips"] = [c for c in p["tracks"][1]["clips"] if c["id"] != "c_idea"]
    p["tracks"][1]["takes"] = [t for t in p["tracks"][1]["takes"] if t["id"] != "t_idea"]
    bs.save_project(p)
    assert BV.is_referenced(ip)
    r = beat_ideas.remove_idea(idea["id"])
    assert r["ok"] and r.get("file_kept") and os.path.isfile(ip)
    other = beat_ideas.add_idea(files["beat"], "kullanilmayan")["item"]
    r2 = beat_ideas.remove_idea(other["id"])
    assert r2["ok"] and not r2.get("file_kept") and not os.path.isfile(other["file"])
    it = beat_shelf.add_local_file(files["beat"], "Raf")["item"]
    p = bs.load_project(pid)["project"]
    p["tracks"][0]["clips"][0]["path"] = it["file"]
    bs.save_project(p)
    BV.save(pid, "Raf beat'li")
    rs = beat_shelf.remove_item(it["id"], delete_file=True)
    assert rs.get("file_kept") and os.path.isfile(it["file"])


def test_versions_bounce_and_listen(W):
    from app.core import beat_studio as bs, beat_versions as BV
    pid, _ = _simple_project(W, "Bounce")
    v1 = BV.save(pid, "Mix v1")["version"]
    p = bs.load_project(pid)["project"]
    p["tracks"][1]["volume_db"] = -8.0
    bs.save_project(p)
    r = bs.bounce(pid, str(W / "rec" / "b.wav"))
    assert r["ok"]
    src = [e for e in BV.read_index(pid) if e["source"] == "bounce"]
    assert [e["name"] for e in src][-2:] == ["Bounce öncesi", "Bounce: b.wav"]
    ls = BV.listen(pid, v1["id"], 0.0, 4.0)
    assert ls["ok"] and os.path.isfile(ls["version"]) and os.path.isfile(ls["current"])
    from app.core import beat_analysis as ba
    a = ba.loudness(bs._read_audio_np(ls["version"])[0])["integrated"]
    b = ba.loudness(bs._read_audio_np(ls["current"])[0])["integrated"]
    assert abs(a - b) < 0.5
    ls2 = BV.listen(pid, v1["id"], 0.0, 4.0)
    assert ls2.get("version_cached") and ls2.get("current_cached")
    c = BV.compare(pid, v1["id"], "current")
    assert c["ok"] and any("seviye" in ln for ln in c["lines"])


# ================================================================ 3) bulut (esitleme klasoru) yedegi
class _St(dict):
    def get(self, k, d=None):
        return super().get(k, d)


def test_cloud_drive_folder_detection(W, monkeypatch):
    from app.core import beat_cloud as C
    g = W / "drives" / "G"
    (g / "My Drive").mkdir(parents=True)
    h = W / "drives" / "H"
    (h / "Drive'ım").mkdir(parents=True)
    home = W / "home"
    (home / "Google Drive").mkdir(parents=True)
    reg = W / "drives" / "R"
    (reg / "My Drive").mkdir(parents=True)
    c = C.drive_candidates(roots=[str(W / "drives" / "X"), str(g), str(h)], home=str(home), registry=[str(reg)])
    paths_ = [x["path"] for x in c]
    assert paths_[0] == os.path.join(str(reg), "My Drive") and "kayıt defteri" in c[0]["how"]
    assert os.path.join(str(g), "My Drive") in paths_ and os.path.join(str(h), "Drive'ım") in paths_
    assert str(home / "Google Drive") in paths_
    mac = home / "Library" / "CloudStorage" / "GoogleDrive-a@b.c" / "My Drive"
    mac.mkdir(parents=True)
    assert any(x["path"] == str(mac) for x in C.drive_candidates(roots=[], home=str(home), registry=[]))
    st = C.status(_St(beat_cloud_dir=""), roots=[str(g)], home=str(W / "bos"), registry=[])
    assert st["ok"] and st["dir"] == os.path.join(str(g), "My Drive") and st["source"].startswith("otomatik")
    st2 = C.status(_St(beat_cloud_dir=str(W / "secili")), roots=[str(g)], home=str(W / "bos"), registry=[])
    assert not st2["ok"] and "bulunamadı" in st2["message"]
    st3 = C.status(_St(beat_cloud_dir=""), roots=[], home=str(W / "bos"), registry=[])
    assert not st3["ok"] and "Google Drive klasörü bulunamadı" in st3["message"]
    od = W / "home2" / "OneDrive"
    od.mkdir(parents=True)
    assert C.other_sync_dirs(str(W / "home2"), env={})[0]["kind"] == "onedrive"


def test_cloud_pack_manifest_incremental_no_secrets(W):
    from app.core import beat_cloud as C, beat_studio as bs, beat_versions as BV
    pid, files = _simple_project(W, "Bulut Proje")
    BV.save(pid, "Mix v1")
    # gizli dosyalar (DATA_DIR'de) asla pakete girmez
    (W / "data" / "settings.json").write_text('{"rd_token": "GIZLI-TOKEN-123"}', "utf-8")
    (W / "data" / "realdebrid.bin").write_bytes(b"DPAPI-GIZLI")
    p = bs.load_project(pid)["project"]
    p["tracks"][1]["clips"].append(dict(p["tracks"][1]["clips"][0], id="c_x", path=str(W / "data" / "realdebrid.bin")))
    bs.save_project(p)
    cloud = W / "Drive"
    cloud.mkdir()
    r1 = C.backup_now(pid, str(cloud), keep=10)
    assert r1["ok"] and r1["assets_new"] == 2 and r1["assets_reused"] == 0 and r1["files"] == 2
    pack = Path(r1["path"])
    assert pack.parent == cloud / "Kami Beat Yedek" / "Bulut Proje" and pack.suffix == ".kbeatpack"
    with zipfile.ZipFile(pack) as z:
        names = z.namelist()
        blob = b"".join(z.read(n) for n in names)
        man = json.loads(z.read("manifest.json"))
    assert {"manifest.json", "project.json", "versions/index.json"} <= set(names)
    assert not any(n.endswith((".bin", "settings.json")) for n in names)
    assert b"GIZLI-TOKEN-123" not in blob and b"DPAPI-GIZLI" not in blob
    assert man["format"] == "kbeatpack" and man["v"] == 1 and man["project_id"] == pid
    for f in man["files"]:
        a = cloud / "Kami Beat Yedek" / "Bulut Proje" / f["key"]
        assert a.is_file() and a.stat().st_size == f["size"] and C._sha1(str(a)) == f["sha1"]
        assert f["key"] == f"assets/{f['sha1']}.wav" and f["orig"] in (files["vocal"], files["beat"])
    assert not list((cloud / "Kami Beat Yedek").rglob("*.tmp"))                # atomik: yarim dosya kalmadi
    time.sleep(1.1)
    r2 = C.backup_now(pid, str(cloud), keep=10)                                 # artimli: ses tekrar kopyalanmaz
    assert r2["ok"] and r2["assets_new"] == 0 and r2["assets_reused"] == 2 and r2["bytes_copied"] == 0
    assert len(list((cloud / "Kami Beat Yedek" / "Bulut Proje" / "assets").iterdir())) == 2
    lb = C.list_backups(str(cloud))
    assert len(lb["backups"]) == 2 and lb["backups"][0]["project"] == "Bulut Proje"


def test_cloud_atomic_write_and_retention(W, monkeypatch):
    from app.core import beat_cloud as C
    pid, files = _simple_project(W, "Saklama Bulut")
    cloud = W / "Drive"
    cloud.mkdir()
    seen = []
    real = os.replace

    def spy(a, b):
        seen.append((str(a), str(b)))
        return real(a, b)
    monkeypatch.setattr(C.os, "replace", spy)
    stamps = iter([f"2026-12-01 10.00.{i:02d}" for i in range(10)])
    real_ft = time.strftime
    monkeypatch.setattr(C.time, "strftime", lambda fmt, *a: next(stamps) if fmt == "%Y-%m-%d %H.%M.%S" else real_ft(fmt, *a))
    for i in range(5):
        r = C.backup_now(pid, str(cloud), keep=3)
        assert r["ok"]
    pd = cloud / "Kami Beat Yedek" / "Saklama Bulut"
    assert len(list(pd.glob("*.kbeatpack"))) == 3
    assert any(Path(a).name.startswith(".~") and b.endswith(".kbeatpack") for a, b in seen)   # gecici ad -> atomik
    # bir sesi projeden cikar -> eski paketler budaninca kullanilmayan asset silinir
    from app.core import beat_studio as bs
    p = bs.load_project(pid)["project"]
    p["tracks"][0]["clips"] = []
    p["tracks"][0]["takes"] = []
    p["tracks"][0]["path"] = ""
    bs.save_project(p)
    for i in range(3):
        assert C.backup_now(pid, str(cloud), keep=3)["ok"]
    assert sorted(p.name for p in pd.glob("*.kbeatpack"))[0].endswith("10.00.05.kbeatpack")
    assert len(list((pd / "assets").iterdir())) == 1


def test_cloud_restore_other_root_windows_paths(W, monkeypatch):
    from app.core import beat_cloud as C, beat_studio as bs, beat_versions as BV
    pid, files = _simple_project(W, "Taşınan")
    BV.save(pid, "Mix v1")
    cloud = W / "Drive"
    cloud.mkdir()
    r = C.backup_now(pid, str(cloud))
    assert r["ok"]
    # baska PC: paketteki ozgun yollar Windows yolu olsun (manifest + proje JSON'u yeniden yazilir)
    pack = Path(r["path"])
    with zipfile.ZipFile(pack) as z:
        items = {n: z.read(n) for n in z.namelist()}
    man = json.loads(items["manifest.json"])
    proj = json.loads(items["project.json"])
    win = {}
    for f in man["files"]:
        w = "C:\\Users\\eski\\AppData\\Local\\Kami\\beat_recordings\\" + Path(f["orig"]).name
        win[f["orig"]] = w
        f["orig"] = w
        f["name"] = Path(w.replace("\\", "/")).name
    txt = json.dumps(proj)
    for a, b in win.items():
        txt = txt.replace(json.dumps(a)[1:-1], json.dumps(b)[1:-1])
    items["manifest.json"] = json.dumps(man).encode()
    items["project.json"] = txt.encode()
    with zipfile.ZipFile(pack, "w") as z:
        for n, b in items.items():
            z.writestr(n, b)
    newrec = W / "pc2rec"
    monkeypatch.setattr(bs, "recordings_dir", lambda: newrec.mkdir(exist_ok=True) or newrec)
    rr = C.restore(str(pack), "new")
    assert rr["ok"] and rr["pid"] != pid and not rr["missing"] and rr["versions"] >= 1
    np_ = bs.load_project(rr["pid"])["project"]
    clip_paths = [c["path"] for t in np_["tracks"] for c in t.get("clips") or []]
    assert clip_paths and all(p.startswith(str(newrec / "restored" / "Taşınan")) and os.path.isfile(p) for p in clip_paths)
    assert not any("\\" in p for p in clip_paths) or os.name == "nt"
    assert np_["name"] == "Taşınan (yedekten)"
    assert BV.read_index(rr["pid"])
    # ustune yaz: once surum kaydi
    p0 = bs.load_project(pid)["project"]
    p0["bpm"] = 99.0
    bs.save_project(p0)
    ro = C.restore(str(pack), "overwrite", pid)
    assert ro["ok"] and ro["pid"] == pid and bs.load_project(pid)["project"]["bpm"] != 99.0
    assert any(e["source"] == "pre_restore" for e in BV.read_index(pid))
    assert C.restore(str(W / "yok.kbeatpack"))["error"] == "bad_pack"


def test_cloud_auto_bounce_and_daily(W, monkeypatch):
    from app.core import beat_cloud as C, beat_studio as bs
    pid, _ = _simple_project(W, "Otomatik")
    cloud = W / "Drive"
    cloud.mkdir()
    st = _St(beat_cloud_dir=str(cloud), beat_cloud_auto_bounce=True, beat_cloud_auto_daily=True, beat_cloud_keep=10)
    monkeypatch.setattr(C, "_settings", lambda s=None: st)
    r = bs.bounce(pid, str(W / "rec" / "o.wav"))
    assert r["ok"] and r["cloud_backup"]["ok"]
    assert C.maybe_auto(pid, "daily") is None                       # az once yedeklendi
    assert C.maybe_auto(pid, "daily", now=time.time() + 90000)["ok"]
    st["beat_cloud_auto_bounce"] = False
    assert C.maybe_auto(pid, "bounce") is None


# ================================================================ 4) arayuz + API
WEB = ROOT / "app" / "ui" / "web"


def test_ui_wiring_static():
    import shutil
    import subprocess
    html = (WEB / "beat.html").read_text("utf-8")
    js = (WEB / "beat.js").read_text("utf-8")
    vjs = (WEB / "beat-vref.js").read_text("utf-8")
    for el in ("vrefPanel", "vrefOpen", "vrefAnalyze", "vrefCancel", "vrefAB", "vrefApply", "vrefBus", "verDlg", "verBtn",
               "verSave", "verList", "verDiff", "verListen", "verRestore", "verCopy", "cloudDlg", "cloudBtn", "cloudNow",
               "cloudPick", "cloudAutoBounce", "cloudAutoDaily", "cloudList", "cloudFromFile", "beat-vref.js"):
        assert f'"{el}"' in html or el in html, el
        assert el == "beat-vref.js" or f"#{el}" in vjs, el
    assert html.index("beat-vref.js") < html.index('src="beat.js"')
    assert "BeatVref.create" in js and "VREF?.onProject()" in js
    from app.ui.api import Api
    calls = set(re.findall(r"api\(\)\?\.(beat_[a-z_]+)", vjs)) | set(re.findall(r'runJob\("(beat_[a-z_]+)"', vjs))
    assert len(calls) >= 20
    for c in calls:
        assert callable(getattr(Api, c, None)), c
    jobs = set(re.findall(r'runJob\("([a-z_]+)"', vjs))
    assert jobs and jobs <= Api.JOB_METHODS, jobs - Api.JOB_METHODS
    for t in ("Bu şarkıdaki vokal gibi", "Sürüm kaydet", "Şimdi yedekle", "Yedekten geri yükle", "Geri dön",
              "Yeni proje olarak aç", "Dinle (A/B)"):
        assert t in html, t
    node = shutil.which("node")
    if node:
        for f in sorted(WEB.glob("beat*.js")):
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
            assert r.returncode == 0, (f.name, r.stderr)


def test_api_vocal_like_versions_cloud_flow(W, UVR):
    import types
    from app.ui.api import Api
    from app.core import beat_studio as bs
    pid, files, x = _vocal_project(W)
    song, voc, inst = _ref_song(W, x)
    UVR["stems"].update(voc=voc, inst=inst)
    p = bs.load_project(pid)["project"]
    p["bpm"] = 120.0
    bs.save_project(p)
    cloud = W / "Drive"
    cloud.mkdir()

    class F:
        _beat_plugins = lambda self: []
        _vref_cache = Api._vref_cache
        _manager = types.SimpleNamespace(settings=_St(beat_cloud_dir=str(cloud), beat_cloud_keep=10))
    f = F()
    assert Api.beat_vocal_like_apply(f, pid)["error"] == "no_analysis"
    st = Api.beat_vocal_like_start(f, pid, "vocal1", song, 100.0, True)
    for _ in range(600):
        s = Api.beat_vocal_like_status(f, st["job"])
        if s["state"] != "running":
            break
        time.sleep(0.1)
    r = s["result"]
    assert s["state"] == "done" and r["ok"] and "bands" not in r["ref"] and r["plan"]["fx"]
    pv = Api.beat_vocal_like_preview(f, pid, "vocal1", 5.0)
    assert pv["ok"] and os.path.isfile(pv["after"])
    ap = Api.beat_vocal_like_apply(f, pid, "vocal1", True, False)
    assert ap["ok"] and ap["project"]["tracks"][1]["style"]["name"] == "Referans: Modern Şarkı"
    assert Api.beat_version_save(f, pid, "Mix v1")["ok"]
    vl = Api.beat_versions_list(f, pid)["versions"]
    assert vl[0]["name"] == "Mix v1"
    assert Api.beat_version_diff(f, pid, vl[-1]["id"], "current")["ok"]
    cs = Api.beat_cloud_status(f)
    assert cs["ok"] and cs["dir"] == str(cloud)
    b = Api.beat_cloud_backup(f, pid)
    assert b["ok"] and Api.beat_cloud_list(f, "Gece Sürüşü")["backups"]
    assert Api.beat_cloud_tick(f, pid)["ok"]


# ================================================================ 5) MCP uctan uca senaryo (ayri surec, gercek stdio)
def test_mcp_scenario_vocal_like_versions_backup(tmp_path, monkeypatch):
    """'Vokalimi su sarkidaki gibi yap' -> 'dunku surume don' -> 'bu projeyi Drive'a yedekle' yalniz MCP araclariyla."""
    import subprocess
    from app import paths
    from app.core import beat_versions as BV
    data = tmp_path / "data"
    data.mkdir()
    a = tmp_path / "audio"
    x = S.vocal(16, seed=5)
    vocal = _wav(a / "kuru_vokal.wav", x)
    beat = _wav(a / "beat.wav", 0.05 * np.sin(2 * np.pi * 100 * np.arange(len(x)) / SR))
    song, _, _ = _ref_song(tmp_path, x)
    drive = tmp_path / "G" / "My Drive"
    drive.mkdir(parents=True)
    env = dict(os.environ, KAMI_DATA_DIR=str(data), PYTHONPATH=str(ROOT))
    p = subprocess.Popen([sys.executable, "-m", "app.core.beat_mcp_server"], cwd=str(ROOT), env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    n = [0]

    def rpc(method, params=None):
        n[0] += 1
        p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}}) + "\n").encode())
        p.stdin.flush()
        line = p.stdout.readline()
        assert line, p.stderr.read().decode(errors="replace")[-1500:]
        return json.loads(line)

    def tool(_tool, **args):
        r = rpc("tools/call", {"name": _tool, "arguments": args})
        txt = r["result"]["content"][0]["text"]
        assert not r["result"].get("isError"), f"{_tool}: {txt}"
        body = json.loads(txt)
        assert body.get("state") != "running", body
        return body
    try:
        assert rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]["serverInfo"]["name"] == "kami-beat"
        names = {t["name"] for t in rpc("tools/list")["result"]["tools"]}
        assert {"kb_vocal_like", "kb_vocal_compare", "kb_versions", "kb_backup"} <= names
        pid = tool("kb_new", name="Senaryo B5b", bpm=120)["pid"]
        tool("kb_add_audio", path=beat, track="beat", start=0)
        tool("kb_add_audio", path=vocal, track="vocal1", start=0)
        cmp_ = tool("kb_vocal_compare", ref=song, track="vocal1", wait=55)
        assert cmp_["mode"] == "mix" and "UVR" in cmp_["warning"] and cmp_["rows"]
        vl = tool("kb_vocal_like", ref=song, track="vocal1", action="apply", wait=55)
        assert vl["applied"] and vl["preset_name"] == "Referans: Modern Şarkı" and vl["verify"]
        assert "UVR" in vl["warning"]
        proj = json.loads((data / "beat_projects" / f"{pid}.kbeat.json").read_text("utf-8"))
        v1 = next(t for t in proj["tracks"] if t["id"] == "vocal1")
        assert v1["style"]["name"] == "Referans: Modern Şarkı" and any(f["type"] == "match_eq" for f in v1["fx"])
        assert tool("kb_versions", action="save", name="Mix v1")["name"] == "Mix v1"
        # dunden kalan bir surum (test sureci ayni veri klasorune yazar)
        monkeypatch.setattr(paths, "DATA_DIR", data)
        old = json.loads(json.dumps(proj))
        next(t for t in old["tracks"] if t["id"] == "vocal1")["volume_db"] = -9.0
        BV.save(pid, "Dünkü mix", "manual", old, now=time.time() - 86400 - 3600, dedupe=False)
        lst = tool("kb_versions", action="list")
        assert any(v["name"] == "Dünkü mix" for v in lst["versions"])
        cv = tool("kb_versions", action="compare", version="dün")
        assert any("seviye" in ln for ln in cv["lines"])
        rs = tool("kb_versions", action="restore", version="dün")
        assert rs["restored"] == "Dünkü mix"
        proj = json.loads((data / "beat_projects" / f"{pid}.kbeat.json").read_text("utf-8"))
        assert next(t for t in proj["tracks"] if t["id"] == "vocal1")["volume_db"] == -9.0
        tool("kb_undo")
        proj = json.loads((data / "beat_projects" / f"{pid}.kbeat.json").read_text("utf-8"))
        assert next(t for t in proj["tracks"] if t["id"] == "vocal1")["volume_db"] != -9.0
        st = tool("kb_backup", action="set", cloud_dir=str(drive))
        assert st["found"] and st["dir"] == str(drive)
        b = tool("kb_backup", action="now", wait=55)
        assert os.path.isfile(b["path"]) and b["files"] >= 2 and "Kami Beat Yedek" in b["path"]
        with zipfile.ZipFile(b["path"]) as z:
            assert json.loads(z.read("manifest.json"))["project_id"] == pid
        assert tool("kb_backup", action="list")["backups"]
    finally:
        p.stdin.close()
        p.wait(timeout=30)
    assert p.returncode == 0


# ================================================================ 6) Windows dogrulama araci (saf kisimlar + hizli calisma)
def test_verify_tool_quick(W):
    import importlib
    T = importlib.import_module("tools.beat_verify_b5b")
    assert T.check_vocal_like({"tone": 2.0, "dyn_db": 1.0}, {"tone": 0.5, "dyn_db": 0.8}) == []
    assert len(T.check_vocal_like({"tone": 1.0, "dyn_db": 0.5}, {"tone": 1.0, "dyn_db": 1.5})) == 2
    assert T.pack_secret_names(["project.json", "assets/ab.wav", "x/settings.json", "rd.bin"]) == ["x/settings.json", "rd.bin"]
    out = W / "verify"
    out.mkdir()
    real_data = W / "data"
    rc = T.main(["--quick", "--out", str(out)])
    rep = json.loads((out / "b5b_rapor.json").read_text("utf-8"))
    assert rc == 0, T.summarize(rep)
    assert rep["vocal_like"]["total_after"] < rep["vocal_like"]["total_before"]
    assert rep["versions"]["restore_ok"] and rep["versions"]["copy_ok"]
    assert rep["cloud"]["second"]["assets_new"] == 0 and rep["cloud"]["restore"]["ok"]
    assert all((out / n).is_file() for n in ("vref_once.wav", "vref_sonra.wav", "vref_referans_vokal.wav"))
    assert not (out / "_gecici_veri").exists() and not (out / "_bulut").exists()
    assert not list((real_data / "beat_projects").glob("*.kbeat.json")) if (real_data / "beat_projects").exists() else True
    assert "SORUN YOK" in T.summarize(rep)


def test_separate_stem_label_ignores_source_name(tmp_path, monkeypatch):
    """Beat adinda 'Instrumental' gecse de vokal koku bulunur (yalniz kok etiketine bakilir)."""
    from app import paths
    from app.core import beat_vocalref as V, kami_beat
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    src = tmp_path / "Dark Rap Instrumental 2025 (2).mp3"
    src.write_bytes(b"x" * 64)

    def fake_sep(path, out_dir, model="", on_progress=None, **kw):
        os.makedirs(out_dir, exist_ok=True)
        stem = Path(path).stem
        fs = [os.path.join(out_dir, f"{stem} (Vokal).wav"), os.path.join(out_dir, f"{stem} (Enstrumantal).wav")]
        for f in fs:
            open(f, "wb").write(b"RIFF")
        return {"ok": True, "files": fs}
    monkeypatch.setattr(kami_beat, "separate_stems", fake_sep)
    monkeypatch.setattr(V, "uvr_status", lambda: {"installed": True})
    r = V.separate(str(src))
    assert r.get("ok"), r
    assert r["vocals"].endswith("(Vokal).wav") and r["inst"].endswith("(Enstrumantal).wav")

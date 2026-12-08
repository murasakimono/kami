"""Kami Beat B8a: edit/mashup studyosu — BPM/ton tespiti, mashup eslestirme, dongu adaylari, chop pedi, ters klip,
drop araclari (supurme, break, riser/impact, pompa, saturasyon), geri alinabilirlik, API/MCP/arayuz kablolamasi.
Ses olcumleri sentetik sinyallerle (gercek sarki yok). UVR mock'lanir; Rubber Band gercek pedalboard ile (yoksa
ilgili testler atlanir)."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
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


@pytest.fixture()
def UVR(W, monkeypatch):
    from app.core import aitools, kami_beat
    calls = []

    def fake(audio_path, out_dir="", model="", on_progress=None, cancel=None):
        calls.append(audio_path)
        os.makedirs(out_dir, exist_ok=True)
        x, _ = _read(audio_path)
        stem = Path(audio_path).stem
        v = _wav(Path(out_dir) / f"{stem} (Vocals).wav", x * 0.25)
        i = _wav(Path(out_dir) / f"{stem} (Instrumental).wav", x * 0.75)
        return {"ok": True, "dir": out_dir, "files": [i, v]}
    monkeypatch.setattr(kami_beat, "separate_stems", fake)
    monkeypatch.setattr(aitools, "installed", lambda name: True)
    return calls


def _wav(path: Path, x, sr: int = SR) -> str:
    from app.core import beat_studio
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    beat_studio._write_wav_np(str(path), x, sr)
    return str(path)


def _read(p):
    from app.core import beat_studio
    return beat_studio._read_audio_np(str(p), SR)


def _sha(p: str) -> str:
    return hashlib.sha1(Path(p).read_bytes()).hexdigest()


def _pb():
    from app.core import beat_tune
    return beat_tune.time_stretch_fn()


# ---------------------------------------------------------------- sentetik sesler
def _kick(L):
    tt = np.arange(L) / SR
    return np.sin(2 * np.pi * (50 + 80 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 8)


def drums(dur, bpm, lead=0.0, seed=1, accent=True):
    """kick (1, 3; 1. vurus vurgulu) + trampet (2, 4) + ara hi-hat. Mono."""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    x = np.zeros(n)
    spb = 60.0 / bpm
    k = 0
    while lead + k * spb < dur:
        i = int((lead + k * spb) * SR)
        L = min(int(0.25 * SR), n - i)
        if k % 4 in (0, 2):
            x[i:i + L] += _kick(L) * (0.8 if (k % 4 == 0 and accent) else 0.45)
        else:
            H = min(int(0.12 * SR), n - i)
            x[i:i + H] += rng.standard_normal(H) * np.exp(-np.arange(H) / SR * 30) * 0.3
        j = i + int(spb / 2 * SR)
        H = max(0, min(int(0.03 * SR), n - j))
        x[j:j + H] += rng.standard_normal(H) * np.exp(-np.arange(H) / SR * 90) * 0.12
        k += 1
    return x


NOTE = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}


def chord(root: str, minor: bool, dur: float):
    r = NOTE[root]
    n = int(dur * SR)
    t = np.arange(n) / SR
    y = np.zeros(n)
    for pc in (r, (r + (3 if minor else 4)) % 12, (r + 7) % 12):
        for octv, a in ((4, 0.25), (5, 0.15)):
            f = 440 * 2 ** ((pc + 12 * (octv + 1) - 69) / 12)
            y += a * (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t))
    y += 0.35 * np.sin(2 * np.pi * 440 * 2 ** ((r + 36 - 69) / 12) * t)
    return y * np.minimum(1, t / 0.01) * np.minimum(1, (dur - t) / 0.02)


def progression(chs, bar_s, reps=2):
    y = np.concatenate([chord(rt, m, bar_s) for _ in range(reps) for rt, m in chs])
    return y / np.max(np.abs(y)) * 0.5


def _project(W, beat=None, bpm=None, key=None, name="B8a"):
    from app.core import beat_studio as bs
    p = bs.create_project(name)["project"]
    pid = p["id"]
    if beat is not None:
        assert bs.add_take_to_track(pid, "beat", _wav(W / "audio" / "beat.wav", beat), start=0.0).get("ok")
    pr = bs.load_project(pid)["project"]
    if bpm is not None:
        pr["bpm"] = bpm
    if key is not None:
        pr["key"] = key
    bs.save_project(pr)
    return pid


def _load(pid):
    from app.core import beat_studio as bs
    return bs.load_project(pid)["project"]


def _tr(pr, tid):
    return next(t for t in pr["tracks"] if t["id"] == tid)


# ================================================================ 1) BPM / ton tespiti
@pytest.mark.parametrize("bpm", [90.0, 120.0, 128.5, 140.0])
def test_bpm_downbeat_vs_legacy(W, bpm):
    from app.core import kami_beat as K
    lead = 0.37
    p = _wav(W / f"d{bpm}.wav", drums(30, bpm, lead=lead))
    a = K.analyze_audio(p)
    new_err = abs(a["bpm"] - bpm)
    old = K._legacy_analyze_bpm(p)
    old_err = min(abs(old - bpm), abs(old * 2 - bpm), abs(old / 2 - bpm)) if old else 99.0
    assert new_err <= 0.3, (bpm, a["bpm"])
    assert new_err <= max(old_err, 0.05)                 # eski yoldan kotu degil (oktav hatasi bagislanmis haliyle bile)
    assert K.analyze_bpm(p) == pytest.approx(bpm, abs=0.3)          # ayni API (float)
    assert abs(a["first_beat"] - lead) < 0.015 and abs(a["downbeat"] - lead) < 0.015   # vurgulu 1. vurus
    assert a["bpm_conf"] > 0.8


def test_legacy_octave_error_fixed(W):
    """Olcum: eski yol 140 BPM'i yari tempo (≈70) veriyordu; yeni yol 140."""
    from app.core import kami_beat as K
    p = _wav(W / "d140.wav", drums(30, 140.0, lead=0.37))
    assert abs(K._legacy_analyze_bpm(p) - 70.0) < 2.0
    assert K.analyze_bpm(p) == pytest.approx(140.0, abs=0.3)


@pytest.mark.parametrize("name,chs", [
    ("Am", [("A", True), ("D", True), ("E", False), ("A", True)]),
    ("C", [("C", False), ("F", False), ("G", False), ("C", False)]),
    ("F#m", [("F#", True), ("B", True), ("C#", False), ("F#", True)]),
    ("D#", [("D#", False), ("G#", False), ("A#", False), ("D#", False)]),
])
def test_key_detection(W, name, chs):
    from app.core import kami_beat as K
    p = _wav(W / f"k{name}.wav", progression(chs, 2.0, reps=3))
    k = K.detect_key(p)
    assert k["key"] == name and k["camelot"] and k["conf"] > 0.3
    assert set(k) >= {"key", "camelot", "scale"}


def test_ratio_choice_half_double_and_semis():
    from app.core import beat_flip as F
    assert F.match_ratio(70, 140) == (1.0, 0.5)               # yari tempo sample: hiz degismez
    assert F.match_ratio(140, 70) == (1.0, 2.0)
    r, m = F.match_ratio(90, 140)
    assert m == 0.5 and r == pytest.approx(70 / 90, abs=1e-5)     # 1.556 yerine 0.778 (en yakin oran)
    r, m = F.match_ratio(150, 85)
    assert m == 2.0 and r == pytest.approx(170 / 150, abs=1e-5)
    assert F.match_ratio(0, 120) == (1.0, 1.0)
    assert F.match_semi("Em", "Am") == 5 and F.match_semi("Am", "C") == 0 and F.match_semi("C", "Am") == 0
    assert F.match_semi("G", "C") == 5 and F.match_semi("E", "F") == 1 and F.match_semi("B", "C") == 1
    assert F.match_semi("", "Am") == 0


# ================================================================ 2) mashup katmani
def _sample(W, bpm=93.0, lead=0.5, name="smp.wav"):
    y = progression([("E", True), ("A", True), ("B", False), ("E", True)], 4 * 60 / bpm, reps=2)
    d = drums(len(y) / SR, bpm, lead=lead)
    n = min(len(y), len(d))
    return _wav(W / "audio" / name, y[:n] * 0.6 + d[:n] * 0.5)


@pytest.mark.skipif(_pb() is None, reason="pedalboard time_stretch yok")
def test_mashup_add_match_align_update_undo(W, monkeypatch):
    from app.core import beat_beatproc as BP, beat_fx, beat_mcp_server as M
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)               # gercek pedalboard (Rubber Band)
    pid = _project(W, drums(16, 140.0), bpm=140.0, key="Am")
    sp = _sample(W)
    sha0 = _sha(sp)
    r = M.b8_mashup_add(pid, sp, {"at": 0.0})
    pr = _load(pid)
    tr = _tr(pr, r["track"])
    assert tr["role"] == "sample" and tr["mashup"]["orig"] == os.path.abspath(sp)
    meta, plan = tr["mashup"], r["plan"]
    assert meta["bpm"] == pytest.approx(93.0, abs=0.3) and meta["key"] == "Em"
    assert plan["mult"] == 0.5 and plan["ratio"] == pytest.approx(70.0 / meta["bpm"], abs=1e-4)
    assert plan["semi"] == 5.0
    c = tr["clips"][0]
    p = BP.normalize_proc(c["proc"])
    assert p["src"] == os.path.abspath(sp) and c["path"] == str(BP.proc_file(p)) and os.path.isfile(c["path"])
    assert BP.proc_sig(p) in c["path"]
    assert _sha(sp) == sha0                                     # kaynak dokunulmaz
    bar = 4 * 60 / 140.0
    # ilk olcu basi (kaynak 0.5 sn) islenmis dosyada 0.5/oran sn -> zaman cizelgesinde olcu cizgisine (anchor)
    assert c["start"] + meta["downbeat"] / plan["ratio"] == pytest.approx(meta["anchor"], abs=1e-4)
    assert (meta["anchor"] / bar) == pytest.approx(round(meta["anchor"] / bar), abs=1e-6)
    # islenmis dosyada vurus 0.5/oran sn'de: render'da anchor'da kick tepe yakin
    from app.core import beat_studio as bs
    y = bs.render_track_audio(tr)
    e = np.abs(y[:, 0])
    a = int(meta["anchor"] * SR)
    assert e[a - int(0.03 * SR): a + int(0.06 * SR)].max() > 0.3 * e.max()
    # eslesme kapat -> kaynak dosya, proc yok; anchor sabit
    M.b8_mashup_update(pid, r["track"], {"match": False})
    tr2 = _tr(_load(pid), r["track"])
    c2 = tr2["clips"][0]
    assert "proc" not in c2 and c2["path"] == os.path.abspath(sp)
    assert c2["start"] + tr2["mashup"]["downbeat"] == pytest.approx(meta["anchor"], abs=1e-4)
    # ince ayar + kaydirma
    M.b8_mashup_update(pid, r["track"], {"match": True, "semi_fine": -1, "nudge_beats": 0.5})
    tr3 = _tr(_load(pid), r["track"])
    assert BP.normalize_proc(tr3["clips"][0]["proc"])["semi"] == 4.0
    assert tr3["clips"][0]["start"] == pytest.approx(c["start"] + 0.5 * 60 / 140.0, abs=1e-4)
    # geri al (gunluk): 3 adim -> katman yok
    M.kb_undo(steps=3, force=True, pid=pid)
    assert not any(t.get("mashup") for t in _load(pid)["tracks"])
    assert _sha(sp) == sha0


@pytest.mark.skipif(_pb() is None, reason="pedalboard time_stretch yok")
def test_mashup_vocals_part_separation_mock_cached(W, UVR, monkeypatch):
    from app.core import beat_fx, beat_mcp_server as M
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)
    pid = _project(W, drums(12, 120.0), bpm=120.0, key="Em")
    sp = _sample(W, bpm=120.0, lead=0.0)
    r = M.b8_mashup_add(pid, sp, {"part": "vocals"})
    tr = _tr(_load(pid), r["track"])
    assert tr["mashup"]["part"] == "vocals" and "(Vocals)" in tr["mashup"]["src"]
    assert tr["mashup"]["bpm"] == pytest.approx(120.0, abs=0.3)          # BPM tam miksten
    assert len(UVR) == 1
    M.b8_mashup_update(pid, r["track"], {"part": "inst"})
    tr = _tr(_load(pid), r["track"])
    assert "(Instrumental)" in tr["mashup"]["src"] and len(UVR) == 1      # sha1 onbellegi: ikinci ayirma yok
    # ayni tempo/ton: kimlik -> klip dogrudan kok dosyasi
    assert tr["clips"][0]["path"] == tr["mashup"]["src"] and "proc" not in tr["clips"][0]


def test_mashup_without_uvr_clear_error(W, monkeypatch):
    from app.core import beat_mcp_server as M, beat_vocalref
    monkeypatch.setattr(beat_vocalref, "uvr_status", lambda: {"installed": False, "hint": "Kami > Ayarlar > UVR'yi kur."})
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    sp = _sample(W, bpm=120.0)
    with pytest.raises(M.ToolError, match="UVR"):
        M.b8_mashup_add(pid, sp, {"part": "vocals"})
    assert not any(t.get("mashup") for t in _load(pid)["tracks"])        # hata: hicbir sey yazilmadi
    from app.ui.api import Api
    a = Api.__new__(Api)
    r = a.beat_mashup_add(pid, sp, {"part": "vocals"})
    assert not r["ok"] and r.get("need_tool") == "uvr"


# ================================================================ 3) dongu adaylari
def test_loop_candidates_find_repeating_two_bar_pattern(W):
    from app.core import beat_flip as F
    bpm = 100.0
    bar = 4 * 60 / bpm
    rng = np.random.default_rng(5)
    intro = []
    for k in range(3):                                         # tekrar etmeyen giris: rastgele akor + gurultu
        rt = ["C#", "G", "D#"][k]
        intro.append(chord(rt, False, bar) * 0.5 + rng.standard_normal(int(bar * SR)) * 0.05 * (k + 1))
    A = chord("A", True, bar) * 0.5 + drums(bar, bpm, seed=2)[: int(bar * SR)]
    B = chord("F", False, bar) * 0.5 + drums(bar, bpm, seed=2, accent=False)[: int(bar * SR)] * 0.6
    n = int(bar * SR)
    pat = np.concatenate([A[:n], B[:n]])
    y = np.concatenate([np.concatenate([s[:n] for s in intro]), np.tile(pat, 4)])
    p = _wav(W / "loop.wav", y)
    a = F.analyze(p)
    assert a["bpm"] == pytest.approx(bpm, abs=0.5)
    two = [c for c in a["loops"] if c["bars"] == 2]
    assert two, a["loops"]
    best = two[0]
    pat0 = 3 * bar
    assert best["t0"] >= pat0 - 0.05 and best["repeat"] > 0.9          # tekrar eden bolgede, yuksek tekrar
    assert abs(((best["t0"] - pat0) / bar) - round((best["t0"] - pat0) / bar)) < 0.03   # olcu sinirinda
    intro_c = [c for c in a["loops"] if c["t1"] <= pat0 + 0.05]
    assert all(c["score"] < best["score"] for c in intro_c)
    assert [c["id"] for c in a["loops"]][:2] == ["L1", "L2"]
    b = F.analyze(p)
    assert b["cached"] and b["loops"] == a["loops"]


# ================================================================ 4) chop pedi
def _hits_audio(W, times, dur=2.4):
    x = np.zeros(int(dur * SR))
    for t in times:
        i = int(t * SR)
        L = min(int(0.2 * SR), len(x) - i)
        x[i:i + L] += _kick(L) * np.exp(-np.arange(L) / SR * 25) * 0.8
    return _wav(W / "hits.wav", x)


def test_chop_equal_onset_quantized_write_reverse_pitch(W):
    from app.core import beat_flip as F, beat_studio as bs, beat_warp
    pid = _project(W, bpm=120.0)
    times = [0.0, 0.31, 0.5, 0.74, 1.0, 1.26, 1.5, 1.77, 2.02]
    p = _hits_audio(W, times)
    pr = _load(pid)
    ch = F.chop_setup(pr, p, 0.0, 2.0, "equal", "1/16", match=False)
    assert len(ch["slices"]) == 16 and all(abs((s["t1"] - s["t0"]) - 0.125) < 1e-4 for s in ch["slices"])
    assert [s["key"] for s in ch["slices"][:4]] == ["1", "2", "3", "4"] and ch["slices"][15]["key"] == "v"
    ch8 = F.chop_setup(pr, p, 0.0, 2.0, "equal", "1/8", match=False)
    assert len(ch8["slices"]) == 8
    cho = F.chop_setup(pr, p, 0.0, 2.0, "onset", match=False)
    starts = [s["t0"] for s in cho["slices"]]
    for t in times[1:8]:
        assert min(abs(t - s) for s in starts) < 0.015, (t, starts)
    assert 8 <= len(cho["slices"]) <= 16
    F.chop_set_slice(pr, 2, reverse=True, gain_db=-3, semi=2)
    hits = [{"slice": 0, "t": 4.02}, {"slice": 2, "t": 4.13}, {"slice": 1, "t": 4.49}, {"slice": 99, "t": 5.0}]
    r = F.chop_write(pr, hits, "", "1/16", choke=True)
    tr = _tr(pr, r["track"])
    assert tr["role"] == "sample" and len(r["clips"]) == 3
    g = beat_warp.grid_step(120.0, "1/16")
    cs = sorted(tr["clips"], key=lambda c: c["start"])
    for c in cs:
        assert abs(c["start"] / g - round(c["start"] / g)) < 1e-6
    assert [round(c["start"], 4) for c in cs] == [4.0, 4.125, 4.5]
    assert cs[0]["src_out"] - cs[0]["src_in"] == pytest.approx(0.125, abs=1e-5)        # choke: sonraki vurusa kadar
    s2 = cho["slices"][2]
    assert cs[1].get("reverse") and cs[1]["gain_db"] == -3 and cs[1]["fx"][0] == {"type": "pitchshift", "semitones": 2.0}
    assert cs[1]["src_out"] == pytest.approx(s2["t1"], abs=1e-5)                         # ters: dilim sonundan
    with pytest.raises(F.FlipError):
        F.chop_write(pr, [{"slice": 99, "t": 1.0}])
    # render: tek yol (kaynak dosya + src_in/src_out + reverse)
    y = bs.render_track_audio(tr)
    assert len(y) >= int(4.5 * SR)


# ================================================================ 5) ters klip render
def test_reverse_clip_render_preview_split(W):
    from app.core import beat_clips, beat_studio as bs
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(int(2.0 * SR)) * 0.2).astype(np.float32) * np.linspace(0, 1, int(2.0 * SR), dtype=np.float32)
    p = _wav(W / "ramp.wav", x)
    src, _ = _read(p)
    c = beat_clips.normalize({"id": "c1", "path": p, "src_in": 0.5, "src_out": 1.5, "start": 1.0, "reverse": True})
    assert c["reverse"] is True
    assert "reverse" not in beat_clips.normalize(dict(c, reverse=False))
    tr = {"id": "s", "role": "sample", "clips": [c], "fx": []}
    y = bs.render_track_audio(tr)
    a, b = int(0.5 * SR), int(1.5 * SR)
    seg = y[int(1.0 * SR): int(1.0 * SR) + (b - a)]
    assert np.allclose(seg, src[a:b][::-1], atol=1e-6)
    # pencereli onizleme == tam render; ters klip onizlemede Python'a gider
    w = bs.render_track_audio(tr, t0=1.3, t1=1.8)
    assert np.allclose(w, y[int(1.3 * SR): int(1.8 * SR)], atol=1e-6)
    assert bs.preview_needs_render(tr, {}, 1.0, 2.0)
    assert bs.preview_key(tr, 1.0, 2.0) != bs.preview_key({**tr, "clips": [dict(c, reverse=False)]}, 1.0, 2.0)
    # bolme: iki parca birlikte ayni sesi verir
    parts = beat_clips.split([c], "c1", 1.4, "c2")
    y2 = bs.render_track_audio({**tr, "clips": parts})
    assert np.allclose(y2, y, atol=1e-6)
    # JS bolme ayni (node)
    js = ("const fs=require('fs');global.window=global;eval(fs.readFileSync(process.argv[1],'utf8'));"
          "const r=window.BeatClips.split([{id:'c1',path:'p',src_in:0.5,src_out:1.5,start:1.0,reverse:true}],'c1',1.4,'c2');"
          "console.log(JSON.stringify(r.map(c=>[c.src_in,c.src_out,c.start,!!c.reverse])));")
    out = subprocess.run(["node", "-e", js, str(ROOT / "app/ui/web/beat-clips.js")], capture_output=True, text=True)
    if out.returncode == 0:
        import json
        got = json.loads(out.stdout)
        want = [[p_["src_in"], p_["src_out"], p_["start"], bool(p_.get("reverse"))] for p_ in parts]
        assert got == want


# ================================================================ 6) drop araclari
def test_sidechain_pump_envelope_bpm_sync_and_windowed(W):
    from app.core import beat_drop as D, beat_studio as bs, beat_style
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    pr = _load(pid)
    noise = np.ones(int(8 * SR), dtype=np.float32) * 0.5
    p = _wav(W / "pad.wav", noise)
    from app.core import beat_layers
    tr = beat_layers.new_track(pr["tracks"], role="sample", name="Pad")
    tr["clips"] = [{"id": "cp", "path": p, "src_in": 0.0, "src_out": 8.0, "src_len": 8.0, "start": 0.0}]
    pr["tracks"].append(tr)
    r = D.add_pump(pr, tr["id"], depth_db=10.0, release_ms=200.0, rate=1.0)
    fx = r["fx"]
    assert fx["bpm"] == 120.0 and fx["origin"] == 0.0 and fx["bpm_lock"]
    beats = np.arange(0, 8, 0.5)
    g = D.pump_gain_db(fx, beats)
    assert np.allclose(g, -10.0, atol=1e-6)                           # her vurus aninda tam derinlik
    assert np.all(D.pump_gain_db(fx, beats + 0.2) > -0.1)             # bir sonraki vurustan once geri donmus
    mid = D.pump_gain_db(fx, beats[:-1] + 0.04)
    assert np.all((mid < -3.0) & (mid > -10.0))
    pre = D.pump_gain_db(fx, beats[1:] - 0.0015)                      # atak rampasi (3 ms) vurustan once
    assert np.all((pre < -2.0) & (pre > -8.0))
    y = bs.render_track_audio(tr)
    for t in (1.0, 2.5):
        assert 20 * np.log10(abs(y[int(t * SR), 0]) / 0.5) == pytest.approx(-10.0, abs=0.05)
    w = bs.render_track_audio(tr, t0=2.3, t1=3.1)                     # pencereli onizleme == bounce
    assert np.allclose(w, y[round(2.3 * SR): round(3.1 * SR)], atol=1e-6)
    # BPM degisince kilit yenilenir
    pr["bpm"] = 100.0
    assert beat_style.relock_delays(pr) >= 1 and _tr(pr, tr["id"])["fx"][0]["bpm"] == 100.0
    # kick'e gore: beat kanalinin kick anlari
    r2 = D.add_pump(pr, tr["id"], source="kick", key_track="beat")
    hits = np.array(r2["fx"]["hits"])
    kicks = np.arange(0, 8, 0.5)[np.arange(16) % 4 % 2 == 0]           # kick 1. ve 3. vuruslarda
    for k in kicks:
        assert np.min(np.abs(hits - k)) < 0.02
    with pytest.raises(D.DropError):
        D.add_pump(pr, "beat", source="kick", key_track="beat")


def test_filter_sweep_automation_outside_identical_inside_filtered(W):
    from app.core import beat_drop as D, beat_studio as bs
    pid = _project(W, bpm=120.0)
    pr = _load(pid)
    t = np.arange(int(8 * SR)) / SR
    lo, hi = 0.3 * np.sin(2 * np.pi * 110 * t), 0.3 * np.sin(2 * np.pi * 8000 * t)
    p = _wav(W / "two.wav", lo + hi)
    pr["tracks"][0]["clips"] = [{"id": "cb", "path": p, "src_in": 0.0, "src_out": 8.0, "src_len": 8.0, "start": 0.0}]
    r = D.add_sweep(pr, "beat", 2.1, 5.9, "lpf")
    assert (r["t0"], r["t1"]) == (2.0, 6.0)                         # izgaraya (1/4) oturdu
    fx = r["fx"]
    assert fx["points"] == [[2.0, 20000.0], [6.0, 300.0]]
    tr = pr["tracks"][0]
    dry = bs.render_track_audio({**tr, "fx": []})
    y = bs.render_track_audio(tr)
    assert np.array_equal(y[: int(1.9 * SR)], dry[: int(1.9 * SR)])            # oncesi birebir
    assert np.array_equal(y[int(6.1 * SR):], dry[int(6.1 * SR):])              # sonrasi birebir (drop: filtre acilir)

    def band(seg, f):
        sp = np.abs(np.fft.rfft(seg[:, 0] * np.hanning(len(seg))))
        fr = np.fft.rfftfreq(len(seg), 1 / SR)
        return sp[np.argmin(np.abs(fr - f))]
    s0, s1 = y[int(2.2 * SR): int(2.6 * SR)], y[int(5.4 * SR): int(5.8 * SR)]
    d0, d1 = dry[int(2.2 * SR): int(2.6 * SR)], dry[int(5.4 * SR): int(5.8 * SR)]
    assert 20 * np.log10(band(s1, 8000) / band(d1, 8000)) < -30          # sonda 8 kHz bastirildi
    assert abs(20 * np.log10(band(s0, 8000) / band(d0, 8000))) < 1.5      # basta acik
    assert abs(20 * np.log10(band(s1, 110) / band(d1, 110))) < 1.5        # bas korunur
    # pencereli == bounce (mutlak STFT izgarasi); pencere sonunda STFT ileri bakisi icin ek isleme (CHUNK_POST gibi)
    w = bs.render_track_audio(tr, t0=3.0, t1=4.0 + bs.CHUNK_POST)
    assert np.allclose(w[:SR], y[3 * SR: 4 * SR], atol=1e-5)
    r2 = D.add_sweep(pr, "beat", 0, 2, "hpf")
    assert r2["fx"]["points"][0][1] < r2["fx"]["points"][1][1]              # hpf varsayilan 'up'


def test_riser_impact_lengths_grid_no_clip(W):
    from app.core import beat_drop as D, beat_studio as bs
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    pr = _load(pid)
    src0 = _sha(pr["tracks"][0]["clips"][0]["path"])
    r = D.add_riser_impact(pr, 8.05, "both", bars=2)
    assert r["at"] == 8.0
    tr = _tr(pr, r["track"])
    assert tr["drop_fx"] and tr["role"] == "sample" and tr["name"] == "Drop FX"
    ris = next(c for c in r["clips"] if c["kind"] == "riser")
    imp = next(c for c in r["clips"] if c["kind"] == "impact")
    assert ris["start"] == pytest.approx(4.0, abs=1e-6) and ris["end"] == pytest.approx(8.0, abs=1e-4)  # 2 olcu, drop'ta biter
    assert imp["start"] == pytest.approx(8.0, abs=1e-6)
    for c in r["clips"]:
        assert Path(c["path"]).parent == bs.projects_dir() / f"{pid}.files" / "drop"
        x, _ = _read(c["path"])
        pk = 20 * np.log10(np.max(np.abs(x)))
        assert pk < -0.5                                                   # kirpma yok
    xr, _ = _read(ris["path"])
    assert len(xr) == pytest.approx(4.0 * SR, abs=2)
    q = len(xr) // 4
    rms = [float(np.sqrt(np.mean(xr[i * q:(i + 1) * q] ** 2))) for i in range(4)]
    assert rms == sorted(rms)                                              # kabarir
    xi, _ = _read(imp["path"])
    assert np.argmax(np.abs(xi[:, 0])) < int(0.2 * SR)                     # vurus basta
    assert _sha(pr["tracks"][0]["clips"][0]["path"]) == src0
    # erken drop: riser basi kirpilir, klip 0'dan baslar
    r2 = D.add_riser_impact(pr, 1.0, "riser", bars=2)
    c2 = next(c for c in _tr(pr, r2["track"])["clips"] if c["id"] == r2["clips"][0]["clip_id"])
    assert c2["start"] == 0.0 and c2["src_in"] == pytest.approx(3.0, abs=1e-6)


def test_break_automation_keeps_existing(W):
    from app.core import beat_drop as D, beat_mixbus
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    pr = _load(pid)
    pr["tracks"][0]["automation"] = {"volume": [[0.0, -2.0], [10.0, -2.0]], "pan": []}
    r = D.add_break(pr, None, 4.02, 6.0, "cut")
    assert r["tracks"] == ["beat"] and (r["t0"], r["t1"]) == (4.0, 6.0)
    vol = beat_mixbus.normalize_automation(pr["tracks"][0]["automation"])["volume"]
    v = lambda t: beat_mixbus.value_at(vol, t)
    assert v(3.0) == -2.0 and v(4.5) == -40.0 and v(5.98) == -40.0 and v(6.5) == -2.0 and v(10.0) == -2.0
    g = beat_mixbus.fader_gain(pr["tracks"][0], int(5 * SR), 10, SR)
    assert np.all(g < 0.012)
    D.add_break(pr, ["beat"], 7.0, 7.5, "dip")
    vol = beat_mixbus.normalize_automation(pr["tracks"][0]["automation"])["volume"]
    assert beat_mixbus.value_at(vol, 7.2) == -12.0 and beat_mixbus.value_at(vol, 4.5) == -40.0


def test_saturation_region_split_and_track(W):
    from app.core import beat_drop as D, beat_studio as bs
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    pr = _load(pid)
    r = D.add_saturation(pr, "beat", 10.0, 2.0, 4.0)
    assert r["level"] == "clip" and len(r["clips"]) == 1
    tr = pr["tracks"][0]
    mid = next(c for c in tr["clips"] if c["id"] == r["clips"][0])
    assert mid["fx"][-1]["type"] == "distortion" and mid["fx"][-1]["drive_db"] == 10.0
    assert len(tr["clips"]) == 3
    r2 = D.add_saturation(pr, "beat", 5.0)
    assert r2["level"] == "track" and tr["fx"][-1]["type"] == "distortion"


def test_drop_tools_via_mcp_undo_and_tempo_scaling(W):
    from app.core import beat_beatproc as BP, beat_mcp_server as M
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    before = _load(pid)["tracks"]
    M.kb_drop("sweep", start=2, end=4, pid=pid)
    M.kb_drop("break", start=4, end=5, pid=pid)
    M.kb_drop("riser_impact", at=6, bars=1, pid=pid)
    M.kb_drop("pump", track="beat", depth_db=6, pid=pid)
    M.kb_drop("saturate", track="beat", start=1, end=2, pid=pid)
    pr = _load(pid)
    types = [f["type"] for f in pr["tracks"][0]["fx"]]
    assert types == ["filter_sweep", "pump"] and any(t.get("drop_fx") for t in pr["tracks"])
    with pytest.raises(M.ToolError):
        M.kb_drop("sweep", pid=pid)                                       # bolge yok
    # tempo olcekleme: supurme noktalari beat ile birlikte
    f = 1.0 / 1.25
    n = BP._scale_times(pr, f, "keep", False)
    assert n is not None and pr["tracks"][0]["fx"][0]["points"][0][0] == pytest.approx(2.0 * f)
    M.kb_undo(steps=5, force=True, pid=pid)
    assert _load(pid)["tracks"] == before


# ================================================================ 7) MCP + API + arayuz
def test_mcp_tools_api_and_ui_wiring(W):
    from app.core import beat_mcp_server as M
    assert {"kb_mashup", "kb_sample_flip", "kb_chop", "kb_drop"} <= set(M.TOOLS) and len(M.TOOLS) >= 102          # B8b: +4 (106)
    for n in ("kb_mashup", "kb_sample_flip", "kb_chop", "kb_drop"):
        assert M.TOOLS[n]["schema"]["inputSchema"]["additionalProperties"] is False
    pid = _project(W, drums(8, 120.0), bpm=120.0)
    p = _hits_audio(W, [0.0, 0.5, 1.0, 1.5, 2.0])
    r = M.call_tool("kb_sample_flip", {"action": "analyze", "path": p, "pid": pid})
    assert not r.get("isError")
    r = M.call_tool("kb_chop", {"action": "setup", "path": p, "start": 0.0, "end": 2.0, "match": False, "pid": pid})
    assert not r.get("isError")
    r = M.call_tool("kb_chop", {"action": "write", "hits": [{"slice": 0, "t": 1.0}], "pid": pid})
    assert not r.get("isError")
    assert M.call_tool("kb_mashup", {"action": "list", "pid": pid}).get("isError") in (None, False)
    from app.ui.api import Api
    for m in ("beat_mashup_add", "beat_mashup_update", "beat_sample_analyze", "beat_chop_setup", "beat_chop_write",
              "beat_drop_apply"):
        assert m in Api.JOB_METHODS and callable(getattr(Api, m))
    a = Api.__new__(Api)
    r = a.beat_drop_apply(pid, "break", {"start": 2, "end": 3})
    assert r["ok"] and r["project"]["tracks"][0]["automation"]["volume"]
    r = a.beat_chop_slice(pid, 0, reverse=True)
    assert r["ok"] and r["chop"]["slices"][0]["reverse"]
    html = (ROOT / "app/ui/web/beat.html").read_text("utf-8")
    assert "beat-edit.js" in html and 'value="sample"' in html
    js = (ROOT / "app/ui/web/beat-edit.js").read_text("utf-8")
    for s in ("beat_mashup_add", "beat_sample_analyze", "beat_chop_setup", "beat_chop_write", "beat_drop_apply", "keydown"):
        assert s in js
    tl = (ROOT / "app/ui/web/beat-timeline.js").read_text("utf-8")
    assert "Drop araçları" in tl
    for f in ("beat-edit.js", "beat-timeline.js", "beat-clips.js", "beat-fx.js", "beat.js"):
        out = subprocess.run(["node", "--check", str(ROOT / "app/ui/web" / f)], capture_output=True, text=True)
        assert out.returncode == 0, out.stderr

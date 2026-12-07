"""Kami Beat B6b: formant kaydirma, beat ton/tempo, yapimci etiketi temizleme, "sarkiyi bitir".
Ses olcumleri sentetik sinyallerle (gercek vokal/beat yok). UVR (vokal ayirma) mock'lanir; Rubber Band gercek
pedalboard ile (yoksa ilgili testler atlanir)."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import signal as ss

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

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


def _sha(p: str) -> str:
    return hashlib.sha1(Path(p).read_bytes()).hexdigest()


def vowel(f0=150.0, F=((700, 80), (1200, 90), (2500, 120)), dur=2.0, glide=0.0, sr=SR):
    """Sentetik vokal: testere dis (glottal) + seri formant rezonatorleri; glide: perde kaymasi (yarim ton/sn)."""
    n = int(sr * dur)
    t = np.arange(n) / sr
    f = f0 * 2.0 ** (glide * t / 12.0) * (1 + 0.002 * np.sin(2 * np.pi * 5 * t))
    x = ss.sawtooth(np.cumsum(2 * np.pi * f / sr), 0.95)
    for fc, bw in F:
        r = np.exp(-np.pi * bw / sr)
        a = [1, -2 * r * np.cos(2 * np.pi * fc / sr), r * r]
        x = ss.lfilter([sum(a)], a, x)
    return (x / np.max(np.abs(x)) * 0.7).astype(np.float32)


def drums(dur=12.0, bpm=120.0, lead=0.0, seed=1):
    """Sentetik beat: kick (her vurus) + hat (ara) + bas/akor; lead sn bastaki sessizlik. (n, 2)."""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.zeros(n)
    spb = 60.0 / bpm
    for k in range(int((dur - lead) / spb)):
        i = int((lead + k * spb) * SR)
        L = min(int(0.25 * SR), n - i)
        tt = np.arange(L) / SR
        x[i:i + L] += np.sin(2 * np.pi * (50 + 80 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 8) * 0.6
        j = i + int(spb / 2 * SR)
        H = max(0, min(int(0.04 * SR), n - j))
        x[j:j + H] += rng.standard_normal(H) * np.exp(-np.arange(H) / SR * 80) * 0.2
    pad = 0.12 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.25 * t))
    x += np.where(t >= lead, pad, 0.0)
    return np.stack([x, x * 0.9], axis=1).astype(np.float32)


def _project(W, beat=None, vocal=None, vocal_at=4.0, name="B6b"):
    from app.core import beat_studio as bs
    p = bs.create_project(name)["project"]
    bs.save_project(p)
    pid = p["id"]
    if beat is not None:
        assert bs.add_take_to_track(pid, "beat", _wav(W / "audio" / "beat.wav", beat), start=0.0).get("ok")
    if vocal is not None:
        assert bs.add_take_to_track(pid, "vocal1", _wav(W / "audio" / "vokal.wav", vocal), start=vocal_at).get("ok")
    return pid


def _load(pid):
    from app.core import beat_studio as bs
    return bs.load_project(pid)["project"]


def _pb():
    from app.core import beat_tune
    return beat_tune.time_stretch_fn()


# ================================================================ 1) formant
@pytest.mark.parametrize("f0", [110.0, 150.0, 220.0])
def test_formant_shift_measured(f0):
    """Olcum: f0 degismez (< %0.1), zarf hedef kadar kayar (+-0.35 yarim ton), zarf sekli korunur (corr > 0.95)."""
    from app.core import beat_formant as F
    x = vowel(f0)
    cut = slice(SR // 4, -SR // 4)
    for s in (3.0, -3.0, 6.0, -6.0):
        y = F.shift(np.stack([x, x], axis=1), SR, s)[:, 0]
        m = F.measure_formant_shift(x[cut], y[cut], SR)
        assert abs(m["f0_out"] / m["f0_ref"] - 1.0) < 0.001, (f0, s, m)
        assert abs(m["semi"] - s) <= 0.35, (f0, s, m)
        assert m["corr"] > 0.95, (f0, s, m)
        assert 0.7 < float(np.std(y) / np.std(x)) < 1.4                  # seviye makul kalir


def test_formant_identity_silence_and_stereo():
    from app.core import beat_formant as F
    x = vowel(150.0, dur=1.0)
    assert F.shift(np.stack([x, x], 1), SR, 0.0)[:, 0] is not None
    assert np.array_equal(F.shift(np.stack([x, x], 1), SR, 0.0), np.stack([x, x], 1))
    assert np.max(np.abs(F.envelope_shift_mono(np.zeros(SR), SR, 4.0))) < 1e-9
    st = np.stack([x, vowel(150.0, F=((500, 80), (900, 90), (2400, 120)), dur=1.0)], 1)
    y = F.shift(st, SR, 2.0)
    assert y.shape == st.shape and not np.allclose(y[:, 0], y[:, 1])
    assert F.normalize({"semi": 9}) == {"semi": 6.0, "preserve": True} and F.normalize("x") is None


def test_formant_in_single_render_path(W):
    """Klip formanti tek render yoluna girer (bounce == onizleme), onbellek anahtari formanti icerir; kanal ayari
    alansiz kliplere gecer, klibin kendi alani onu ezer; kaynak dosya degismez."""
    from app.core import beat_formant as F, beat_studio as bs, beat_tune
    v = vowel(150.0, dur=3.0)
    pid = _project(W, vocal=v, vocal_at=1.0)
    pr = _load(pid)
    tr = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    tr["fx"] = []
    src = tr["clips"][0]["path"]
    h0 = _sha(src)
    dry = bs.render_track_audio(tr)
    k0 = bs.preview_key(tr, 0.0, 4.0)
    beat_tune.apply_op(pr, "formant_set", {"track": "vocal1", "semi": 4.0})
    c = tr["clips"][0]
    assert c["formant"] == {"semi": 4.0, "preserve": True}
    assert bs.track_has_correction(tr)
    wet = bs.render_track_audio(tr)
    assert wet.shape == dry.shape and not np.allclose(wet, dry, atol=1e-3)
    a = int(1.0 * SR)
    expect = F.shift(dry[a:a + len(v)], SR, 4.0)
    assert np.allclose(wet[a:a + len(v)], expect, atol=2e-4)
    assert bs.preview_key(tr, 0.0, 4.0) != k0
    assert list(beat_tune.tune_dir().glob("*.wav"))                    # islenmis kopya onbellekte
    m = F.measure_formant_shift(dry[a + SR // 4: a + len(v) - SR // 4, 0], wet[a + SR // 4: a + len(v) - SR // 4, 0], SR)
    assert abs(m["semi"] - 4.0) <= 0.35
    # pencereli render (onizleme) == tam render
    win = bs.render_track_audio(tr, t0=1.5, t1=3.0)
    assert np.allclose(win, wet[int(1.5 * SR): int(3.0 * SR)], atol=1e-5)
    # kanal duzeyi: alansiz klip kanal ayarini alir; klibin kendi alani ezer
    beat_tune.apply_op(pr, "formant_clear", {"track": "vocal1"})
    assert "formant" not in c
    r = beat_tune.apply_op(pr, "formant_set", {"track": "vocal1", "scope": "track", "semi": -3.0, "preserve": False})
    assert r["scope"] == "track" and tr["formant"] == {"semi": -3.0, "preserve": False}
    t_lvl = bs.render_track_audio(tr)
    assert np.allclose(t_lvl[a:a + len(v)], F.shift(dry[a:a + len(v)], SR, -3.0), atol=2e-4)
    c["formant"] = {"semi": 0.0, "preserve": True}
    assert np.allclose(bs.render_track_audio(tr), dry, atol=1e-6)        # klip alani (0) kanal ayarini ezer
    assert _sha(src) == h0


def test_formant_preserve_switch_reaches_rubber_band(W, monkeypatch):
    """'Formanti koru' anahtari perde kaydirmada Rubber Band'e giden preserve_formants'i belirler."""
    from app.core import beat_tune
    seen = []

    def fake_fn(x, sr, **kw):
        seen.append(kw)
        return x
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: fake_fn)
    monkeypatch.setattr(beat_tune, "clip_curve", lambda c, analysis=None: {"ok": True, "t": [0.0, 1.0], "shift": [2.0, 2.0],
                                                                            "tune": {"formant": True}})
    seg = np.stack([vowel(150, dur=1.0)] * 2, 1)
    c = {"id": "c1", "path": str(_wav(W / "a.wav", seg)), "src_in": 0.0, "src_out": 1.0,
         "tune": {"on": True, "amount": 80}, "formant": {"semi": 0.0, "preserve": False}}
    beat_tune.process_clip(c, seg, SR)
    assert seen and seen[-1]["preserve_formants"] is False
    c2 = dict(c, formant={"semi": 0.0, "preserve": True})
    beat_tune.process_clip(c2, seg, SR)
    assert seen[-1]["preserve_formants"] is True
    # formant alanli klipte preserve imzaya girer (onbellek karismaz)
    assert beat_tune.render_sig(c, SR) != beat_tune.render_sig(c2, SR)


def test_formant_without_pedalboard_still_renders(W, monkeypatch):
    from app.core import beat_formant as F, beat_tune
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: None)
    seg = np.stack([vowel(150, dur=1.0)] * 2, 1)
    c = {"id": "c1", "path": str(_wav(W / "a.wav", seg)), "src_in": 0.0, "src_out": 1.0, "formant": {"semi": 2.0}}
    info = {}
    y = beat_tune.process_clip(c, seg, SR, info)
    assert np.allclose(y, F.shift(seg, SR, 2.0), atol=1e-5) and not info["skipped"]


def test_kb_formant_tool(W):
    from app.core import beat_mcp_server as M
    pid = _project(W, vocal=vowel(150, dur=2.0), vocal_at=0.5)
    M.set_current(pid)
    r = M.kb_formant(track="vocal1", semi=-2.5, preserve=True)
    assert r["ok"] and r["formant"]["semi"] == -2.5 and "derin" in r["summary"] and len(r["clips"]) == 1
    assert _load(pid)["tracks"][1]["clips"][0]["formant"]["semi"] == -2.5
    r = M.kb_formant(track="vocal1", scope="track", semi=1.0)
    assert r["scope"] == "track" and _load(pid)["tracks"][1]["formant"]["semi"] == 1.0
    r = M.kb_formant(track="vocal1", action="remove")
    assert "formant" not in _load(pid)["tracks"][1]["clips"][0]
    with pytest.raises(M.ToolError):
        M.kb_formant(track="vocal1")
    M.kb_undo(force=True)
    assert _load(pid)["tracks"][1]["clips"][0]["formant"]["semi"] == -2.5


# ================================================================ 2) beat ton / tempo
def _onsets(z, sr=SR):
    e = np.convolve(np.abs(z[:, 0] if z.ndim == 2 else z), np.ones(96) / 96, "same")
    th = 0.5 * e.max()
    idx = np.where((e[1:] > th) & (e[:-1] <= th))[0]
    out, last = [], -sr
    for i in idx:
        if i - last > 0.2 * sr:
            out.append(i)
            last = i
    return np.array(out) / sr


def test_key_tempo_project_scaling_cache_and_undo(W, monkeypatch):
    """Ton/tempo: kopya onbellekte (kaynak dokunulmaz), BPM + ton guncellenir, bolum/dongu/beat klibi orantili,
    vokal yerinde + uyari, relock, surum, kb_undo; orijinale donus kaynagi geri getirir. Rubber Band sahte (hiz)."""
    from app.core import beat_beatproc as BP, beat_mcp_server as M, beat_tune, beat_versions

    def fake_fn(x, sr, stretch_factor=1.0, pitch_shift_in_semitones=0.0, **kw):     # hizli sahte: dogrusal yeniden ornek
        n = x.shape[1]
        m = int(round(n / float(stretch_factor)))
        src = np.linspace(0, n - 1, m)
        return np.stack([np.interp(src, np.arange(n), ch) for ch in x]).astype(np.float32)
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: fake_fn)
    pid = _project(W, beat=drums(12.0), vocal=vowel(150, dur=2.0), vocal_at=4.0)
    pr = _load(pid)
    pr["key"], pr["key_known"] = "Am", True
    pr["sections"] = [{"id": "s1", "name": "Verse", "start": 0.0, "end": 6.0}, {"id": "s2", "name": "Nakarat", "start": 6.0, "end": 12.0}]
    pr["loop"] = {"on": True, "start": 2.0, "end": 4.0}
    pr["lyric_times"] = {"bars_per_line": 1, "anchors": [{"line": 0, "t": 4.0, "text": "x"}]}
    pr["tracks"][0]["automation"] = {"volume": [[6.0, -3.0]], "pan": []}
    beat_tune.apply_op(pr, "tune_set", {"track": "vocal1", "preset": "dogal"})      # B4 otomatik gam: proje tonu
    assert pr["tracks"][1]["clips"][0]["tune"]["auto_key"] == "Am"
    from app.core import beat_studio as bs
    bs.save_project(pr)
    src = pr["tracks"][0]["clips"][0]["path"]
    h0 = _sha(src)
    M.set_current(pid)
    v = M.kb_beat_key_tempo(action="info")
    assert v["bpm"] == 120 and v["key"] == "Am" and v["vocal_clips"] == 1
    r = M.kb_beat_key_tempo(semi=2, bpm=132, wait=30)
    assert r["state"] == "done" and r["bpm"] == 132 and r["key"] == "Bm" and r["ratio"] == pytest.approx(1.1)
    assert any("eski tempoda" in w for w in r["warnings"]) and any("eski tonda" in w for w in r["warnings"])
    p = _load(pid)
    c = p["tracks"][0]["clips"][0]
    assert c["proc"]["src"] == src and c["path"] != src and Path(c["path"]).parent == BP.proc_dir()
    assert os.path.isfile(c["path"]) and _sha(src) == h0
    assert c["src_out"] == pytest.approx(12.0 / 1.1, abs=1e-4)
    assert bs.audio_duration(c["path"]) == pytest.approx(12.0 / 1.1, abs=0.01)
    assert [s["end"] for s in p["sections"]] == pytest.approx([6.0 / 1.1, 12.0 / 1.1], abs=1e-5)
    assert p["loop"]["start"] == pytest.approx(2.0 / 1.1, abs=1e-5)
    assert p["tracks"][0]["automation"]["volume"][0][0] == pytest.approx(6.0 / 1.1, abs=1e-5)
    assert p["tracks"][1]["clips"][0]["start"] == pytest.approx(4.0)            # vokal yerinde
    assert p["tracks"][1]["clips"][0]["tune"]["auto_key"] == "Bm"               # ton duzeltme yeni tonu kullanir
    assert p["lyric_times"]["anchors"][0]["t"] == pytest.approx(4.0)            # vokal varken capalar vokale bagli
    assert p["beat_kt"] == {"bpm0": 120.0, "key0": "Am", "key_known0": True, "semi": 2.0, "ratio": 1.1}
    names = [x["name"] for x in beat_versions.list_versions(pid)]
    assert "Ton/Tempo öncesi" in names
    # tek render yolu: beat kanali islenmis dosyayi okur; onbellek silinse de ayni imzayla yeniden uretilir
    out1 = bs.render_track_audio(p["tracks"][0])
    os.remove(c["path"])
    out2 = bs.render_track_audio(p["tracks"][0])
    assert os.path.isfile(c["path"]) and np.allclose(out1, out2, atol=1e-6)
    # art arda degisiklik kaynaktan yeniden yapilir (birikme yok): 'move' vokal baslangicini olcekler
    r = M.kb_beat_key_tempo(pct=90, vocals="move", wait=30)
    p = _load(pid)
    assert r["bpm"] == pytest.approx(108) and r["key"] == "Bm"
    assert p["tracks"][1]["clips"][0]["start"] == pytest.approx(4.0 * 1.1 / 0.9, abs=1e-4)
    assert p["tracks"][0]["clips"][0]["src_out"] == pytest.approx(12.0 / 0.9, abs=1e-4)
    assert p["sections"][1]["end"] == pytest.approx(12.0 / 0.9, abs=1e-4)
    # orijinale don
    M.kb_beat_key_tempo(semi=0, pct=100, wait=30)
    p = _load(pid)
    c = p["tracks"][0]["clips"][0]
    assert c["path"] == src and "proc" not in c and p["bpm"] == 120 and p["key"] == "Am" and "beat_kt" not in p
    assert p["sections"][1]["end"] == pytest.approx(12.0, abs=1e-4)
    # geri al: bir onceki (108 BPM) duruma
    M.kb_undo(force=True)
    assert _load(pid)["bpm"] == pytest.approx(108)
    assert _sha(src) == h0


@pytest.mark.skipif(_pb() is None, reason="pedalboard yok")
def test_key_tempo_rubber_band_timing_and_pitch():
    """Gercek Rubber Band: parcali + hizalamali isleme vuruslari yeni izgarada tutar, perde dogru kayar."""
    from app.core import beat_beatproc as BP
    x = drums(30.0)
    info = {}
    y = BP.key_tempo_audio(x, SR, 0.0, 1.1, info=info)
    assert len(y) == round(len(x) / 1.1)
    o, ref = _onsets(y), _onsets(x) / 1.1
    m = min(len(o), len(ref))
    err = np.abs(o[:m] - ref[:m]) * 1000
    assert m >= len(ref) - 1 and err.max() < 8.0, err.max()             # yalniz esnetme: < 8 ms (birikme yok)
    t = np.arange(SR * 8) / SR
    tone = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32)
    z = BP.key_tempo_audio(tone, SR, 2.0, 0.9)
    assert len(z) == round(len(tone) / 0.9)
    f, P = ss.welch(z[SR:-SR, 0], SR, nperseg=16384)
    assert f[np.argmax(P)] == pytest.approx(220 * 2 ** (2 / 12), rel=0.01)
    y2 = BP.key_tempo_audio(x, SR, 2.0, 0.9)
    o2, ref2 = _onsets(y2), _onsets(x) / 0.9
    m2 = min(len(o2), len(ref2))
    assert np.abs(o2[:m2] - ref2[:m2]).max() * 1000 < 25.0             # perde + esnetme (iki gecis)


def test_key_tempo_cancel_leaves_project(W, monkeypatch):
    from app.core import beat_beatproc as BP, beat_mcp_server as M, beat_tune
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: (lambda x, sr, **kw: x))
    pid = _project(W, beat=drums(14.0))
    M.set_current(pid)
    before = _load(pid)
    import threading
    ev = threading.Event()
    ev.set()
    with pytest.raises(M.ToolError, match="İptal"):
        M.b6b_key_tempo(pid, semi=1, prog=None, cancel=ev)
    after = _load(pid)
    assert after["tracks"] == before["tracks"] and after["bpm"] == before["bpm"]
    with pytest.raises(M.ToolError):
        M.kb_beat_key_tempo(pct=300, wait=10)
    assert BP.transpose_key("F#m", -1) == "Fm" and BP.transpose_key("C", 3) == "D#"


# ================================================================ 3) yapimci etiketi
@pytest.fixture()
def UVR(W, monkeypatch):
    from app.core import aitools, kami_beat
    stems: dict = {}
    calls = []

    def fake(audio_path, out_dir="", model="", on_progress=None, cancel=None):
        calls.append(audio_path)
        os.makedirs(out_dir, exist_ok=True)
        v = _wav(Path(out_dir) / "beat (Vocals).wav", stems["voc"])
        i = _wav(Path(out_dir) / "beat (Instrumental).wav", stems["inst"])
        return {"ok": True, "dir": out_dir, "files": [i, v]}
    monkeypatch.setattr(kami_beat, "separate_stems", fake)
    monkeypatch.setattr(aitools, "installed", lambda name: True)
    return {"stems": stems, "calls": calls}


TAG_AT = (2.0, 9.5, 17.0)
ONEOFF_AT = 13.0


def _tag_beat(dur=24.0):
    """Beat + 3 kez tekrarlayan etiket (ayni 'ses') + 1 kez farkli vokal olayi. (karisik, enstruman, vokal kok)."""
    inst = drums(dur, seed=3)
    n = len(inst)
    voc = np.zeros(n, dtype=np.float32)
    tag = vowel(170.0, F=((650, 80), (1100, 90), (2600, 120)), dur=0.9, glide=-4.0) * 0.8
    for t in TAG_AT:
        i = int(t * SR)
        voc[i:i + len(tag)] += tag
    other = vowel(240.0, F=((400, 80), (2000, 90), (2900, 120)), dur=1.4, glide=3.0) * 0.6
    i = int(ONEOFF_AT * SR)
    voc[i:i + len(other)] += other
    mix = inst + np.stack([voc, voc], 1)
    stem_v = np.stack([voc, voc], 1) + 0.01 * inst                      # ayirma sizintisi
    return mix.astype(np.float32), inst, stem_v.astype(np.float32)


def test_tag_scan_finds_repeating_tags(W, UVR):
    from app.core import beat_beatproc as BP, beat_mcp_server as M
    mix, inst, stem_v = _tag_beat()
    UVR["stems"].update(voc=stem_v, inst=inst)
    pid = _project(W, beat=mix)
    M.set_current(pid)
    r = M.kb_producer_tag(action="scan", wait=30)
    assert r["state"] == "done"
    cands = r["candidates"]
    on = [c for c in cands if c["on"]]
    for t in TAG_AT:
        hit = [c for c in on if c["t0"] - 0.2 <= t <= c["t0"] + 0.2]
        assert hit and hit[0]["conf"] >= 0.75 and hit[0]["repeats"] >= 2 and hit[0]["t1"] >= t + 0.85, (t, cands)
    false_pos = [c for c in on if not any(c["t0"] - 0.2 <= t <= c["t0"] + 0.2 for t in TAG_AT)]
    assert not false_pos, false_pos                                     # tek seferlik farkli olay acik degil
    odd = [c for c in cands if c["t0"] - 0.2 <= ONEOFF_AT <= c["t0"] + 0.2]
    assert odd and not odd[0]["on"] and odd[0]["conf"] < 0.5
    assert len(UVR["calls"]) == 1
    M.kb_producer_tag(action="scan", wait=30)                           # ayirma onbellekte (sha1)
    assert len(UVR["calls"]) == 1
    # kullanicinin isaretledigi ornek: tek seferlik olay isaretlenirse o yuksek guven alir
    sc = BP.tag_scan(_load(pid), example=(ONEOFF_AT, ONEOFF_AT + 1.4))
    odd = [c for c in sc["candidates"] if c["t0"] - 0.2 <= ONEOFF_AT <= c["t0"] + 0.2][0]
    assert odd["on"] and odd["example_sim"] >= 0.8
    lst = M.kb_producer_tag(action="list")
    assert len(lst["candidates"]) == len(sc["candidates"])


def test_tag_apply_instrument_stem_and_undo(W, UVR):
    from app.core import beat_beatproc as BP, beat_mcp_server as M, beat_studio as bs
    mix, inst, stem_v = _tag_beat()
    UVR["stems"].update(voc=stem_v, inst=inst)
    pid = _project(W, beat=mix)
    M.set_current(pid)
    src = _load(pid)["tracks"][0]["clips"][0]["path"]
    h0 = _sha(src)
    M.kb_producer_tag(action="scan", wait=30)
    r = M.kb_producer_tag(action="apply")
    assert r["tags_on"] == 3 and r["mode"] == "inst"
    p = _load(pid)
    c = p["tracks"][0]["clips"][0]
    assert c["path"] != src and c["proc"]["src"] == src and len([t for t in c["proc"]["tags"] if t["on"]]) == 3
    y = bs.render_track_audio(p["tracks"][0])
    n = min(len(y), len(mix))
    for t in TAG_AT:
        a, b = int((t + 0.05) * SR), int((t + 0.85) * SR)
        res_db = 10 * np.log10(np.mean((y[a:b] - inst[a:b]) ** 2) / np.mean((mix[a:b] - inst[a:b]) ** 2))
        assert res_db < -30, res_db                                     # etiket enerjisi > 30 dB azaldi
    tags = c["proc"]["tags"]
    mask = np.zeros(n, bool)
    for t in tags:
        if t["on"]:
            mask[max(0, int((t["t0"] - 0.05) * SR)): int((t["t1"] + 0.05) * SR)] = True
    srcd, _ = bs._read_audio_np(src, SR)
    assert np.array_equal(y[:n][~mask], srcd[:n][~mask])               # aralik disi birebir kaynak
    assert _sha(src) == h0
    # kis modu: aralik yaklasik DUCK_DB kadar kisik
    r = M.b6b_tag_apply(pid, [dict(t) for t in tags], "duck")
    y2 = bs.render_track_audio(_load(pid)["tracks"][0])
    a, b = int((TAG_AT[0] + 0.1) * SR), int((TAG_AT[0] + 0.8) * SR)
    d = 20 * np.log10(np.std(y2[a:b]) / np.std(mix[a:b]))
    assert d == pytest.approx(BP.DUCK_DB, abs=0.5)
    # temizle -> kaynaga don; geri al -> kis modu
    M.kb_producer_tag(action="clear")
    c = _load(pid)["tracks"][0]["clips"][0]
    assert c["path"] == src and "proc" not in c
    M.kb_undo(force=True)
    assert _load(pid)["tracks"][0]["clips"][0]["proc"]["tag_mode"] == "duck"


def test_tag_and_tempo_combined_keep_source_time(W, UVR, monkeypatch):
    """Etiket araliklari KAYNAK saniyesinde tutulur: tempo degisince zaman cizelgesindeki yerleri olceklenir."""
    from app.core import beat_beatproc as BP, beat_mcp_server as M, beat_tune

    def fake_fn(x, sr, stretch_factor=1.0, pitch_shift_in_semitones=0.0, **kw):
        n = x.shape[1]
        m = int(round(n / float(stretch_factor)))
        return np.stack([np.interp(np.linspace(0, n - 1, m), np.arange(n), ch) for ch in x]).astype(np.float32)
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: fake_fn)
    mix, inst, stem_v = _tag_beat()
    UVR["stems"].update(voc=stem_v, inst=inst)
    pid = _project(W, beat=mix)
    M.set_current(pid)
    M.kb_producer_tag(action="scan", wait=30)
    M.kb_producer_tag(action="apply")
    M.kb_beat_key_tempo(pct=80, wait=30)
    p = _load(pid)
    c = p["tracks"][0]["clips"][0]
    assert c["proc"]["ratio"] == 0.8 and len([t for t in c["proc"]["tags"] if t["on"]]) == 3
    t0 = next(t for t in c["proc"]["tags"] if t["on"])["t0"]
    assert BP.to_timeline(c, t0) == pytest.approx(t0 / 0.8, abs=1e-4)
    assert BP.from_timeline(c, BP.to_timeline(c, t0)) == pytest.approx(t0, abs=1e-6)


def test_tag_scan_without_uvr_clear_error(W, monkeypatch):
    from app.core import aitools, beat_beatproc as BP, beat_mcp_server as M, kami_beat
    monkeypatch.setattr(aitools, "installed", lambda name: False)
    monkeypatch.setattr(kami_beat, "separate_stems", lambda *a, **k: pytest.fail("UVR yokken cagrildi"))
    pid = _project(W, beat=drums(6.0))
    M.set_current(pid)
    with pytest.raises(BP.ProcError) as ei:
        BP.tag_scan(_load(pid))
    assert ei.value.code == "uvr_missing" and "UVR" in ei.value.msg and "kur" in ei.value.msg
    with pytest.raises(M.ToolError, match="UVR"):
        M.kb_producer_tag(action="scan", wait=10)
    with pytest.raises(BP.ProcError, match="Enstrüman"):           # inst kok yokken 'inst' modu sessizce yanlis yapmaz
        BP.tag_apply(_load(pid), [{"t0": 1.0, "t1": 2.0, "on": True}], "inst")


# ================================================================ 4) sarkiyi bitir
def _finish_project(W, lead=1.0, beat_dur=40.0, vocal_dur=6.0, vocal_at=2.0):
    from app.core import beat_studio as bs
    pid = _project(W, beat=drums(beat_dur, lead=lead), vocal=vowel(150, dur=vocal_dur), vocal_at=vocal_at)
    pr = _load(pid)
    for t in pr["tracks"]:
        if t["role"] != "beat":
            t["fx"] = []
    pr["lyrics"] = "[Verse]\nbirinci satır\nikinci satır"
    bs.save_project(pr)
    return pid


def test_finish_check_items_deterministic(W):
    from app.core import beat_finish as BF
    pid = _finish_project(W)
    pr = _load(pid)
    lyr = pr["lyrics"]
    r1 = BF.finish_check(pr)
    r2 = BF.finish_check(_load(pid))
    assert r1 == r2                                                     # deterministik
    st = {i["id"]: i for i in r1["items"]}
    assert set(st) == {"beat_end", "lead_silence", "vocal_chain", "levels", "master_target", "lyrics"}
    assert st["beat_end"]["status"] == "fix"
    bar = 2.0
    assert st["beat_end"]["plan"]["end"] == pytest.approx(BF.bar_ceil(pr, 8.0) + 2 * bar, abs=1e-6)
    assert st["lead_silence"]["status"] == "fix" and 0.9 <= st["lead_silence"]["plan"]["shift"] <= 1.0
    assert st["vocal_chain"]["status"] == "fix" and st["vocal_chain"]["plan"]["tracks"] == {"vocal1": "clean_rap"}
    assert st["master_target"]["status"] == "ask" and any(c["id"] == "spotify" for c in st["master_target"]["choices"])
    assert st["lyrics"]["status"] == "info" and "zaman" in st["lyrics"]["detail"] and st["lyrics"]["fix"] is None
    assert st["levels"]["status"] in ("ok", "warn", "fix")
    assert "lead_silence" in r1["fixable"] and "lyrics" not in r1["fixable"]
    assert _load(pid)["lyrics"] == lyr                                  # kontrol yazmaz


def test_finish_apply_end_to_end(W):
    from app.core import beat_clips, beat_finish as BF, beat_mcp_server as M, beat_versions
    pid = _finish_project(W)
    M.set_current(pid)
    lyr = _load(pid)["lyrics"]
    r = M.kb_finish_song(action="apply", platform="spotify", kinds=["instrumental"], folder=str(W / "out"), wait=50)
    assert r["state"] == "done" and r["lyrics_unchanged"]
    p = _load(pid)
    assert p["lyrics"] == lyr
    beat = p["tracks"][0]["clips"][0]
    voc = p["tracks"][1]["clips"][0]
    assert voc["start"] == pytest.approx(2.0 - 0.95, abs=0.03)                   # bastaki sessizlik kirpildi
    e = beat_clips.clip_bounds(beat)[1]
    last_v = beat_clips.clip_bounds(voc)[1]
    assert e == pytest.approx(BF.bar_ceil(p, last_v) + 2 * BF.bar_len(p), abs=1e-4)
    assert beat["fade_out"] >= 1.5
    assert p["tracks"][1]["fx"] and p["tracks"][1]["preset"] == "clean_rap"
    assert p["master"]["preset"] == "spotify" and p["master"]["target_set"]
    assert "Şarkıyı bitir öncesi" in [v["name"] for v in beat_versions.list_versions(pid)]
    assert r["bounce"]["ok"] and os.path.isfile(r["bounce"]["path"])
    assert r["exports"]["files"] and all(os.path.isfile(f["path"]) for f in r["exports"]["files"])
    after = {i["id"]: i["status"] for i in r["after"]}
    assert after["beat_end"] == "ok" and after["lead_silence"] == "ok" and after["vocal_chain"] == "ok"
    assert after["master_target"] == "ok"
    M.kb_undo(force=True)                                               # duzeltmeler tek adimda geri alinir
    assert _load(pid)["tracks"][1]["fx"] == []


def test_finish_levels_fix_and_raw_clipping_report(W):
    from app.core import beat_finish as BF, beat_studio as bs
    pid = _finish_project(W, lead=0.0)
    pr = _load(pid)
    for t in pr["tracks"]:
        t["volume_db"] = 18.0
    bs.save_project(pr)
    hot = vowel(150, dur=1.0) * 3.0                                     # ham kayitta kirpma
    bs.add_take_to_track(pid, "adlib", _wav(W / "audio" / "hot.wav", np.clip(hot, -1, 1)), start=3.0)
    pr = _load(pid)
    st = {i["id"]: i for i in BF.finish_check(pr)["items"]}
    assert st["levels"]["status"] == "fix" and st["levels"]["plan"]["gain_db"] < -10
    assert st["levels"]["raw_clipping"] and st["levels"]["raw_clipping"][0]["runs"] > 0
    done = BF.finish_fix(pr, ["levels"])
    assert done[0]["id"] == "levels"
    assert all(t["volume_db"] < 18.0 for t in pr["tracks"])
    peak = BF._mix_peak(pr)
    assert peak == pytest.approx(BF.PEAK_TARGET_DB, abs=0.6)
    # master hedefi degeri verilmezse uygulanmaz (sorulur)
    d2 = BF.finish_fix(pr, [{"id": "master_target"}])
    assert d2[0].get("skipped") and BF.finish_check(pr, measure_levels=False)["items"][4]["status"] == "ask"


# ================================================================ 5) arayuz baglantisi (API + JS)
def test_api_methods_and_ui_wiring(W, monkeypatch):
    import shutil
    import subprocess
    import types
    from app.core import aitools, beat_mcp_server as M, beat_tune
    from app.ui.api import Api
    monkeypatch.setattr(aitools, "installed", lambda name: False)
    for n in ("beat_set_beat_key_tempo", "beat_tag_scan", "beat_tag_apply", "beat_finish_check", "beat_finish_apply"):
        assert n in Api.JOB_METHODS
    assert {"kb_formant", "kb_beat_key_tempo", "kb_producer_tag", "kb_finish_song"} <= set(M.TOOLS) and len(M.TOOLS) >= 97   # B7: +kb_coach (98)
    monkeypatch.setattr(beat_tune, "time_stretch_fn", lambda: (lambda x, sr, stretch_factor=1.0, **kw: x[:, : int(round(x.shape[1] / stretch_factor))]))
    pid = _project(W, beat=drums(8.0), vocal=vowel(150, dur=2.0), vocal_at=1.0)
    api = types.SimpleNamespace()
    for k in ("_b6b_state", "_b6b_prog"):
        setattr(api, k, types.MethodType(getattr(Api, k), api))
    info = Api.beat_beat_kt_info(api, pid)
    assert info["ok"] and info["bpm"] == 120 and info["has_beat"]
    r = Api.beat_set_beat_key_tempo(api, pid, 1, 126, None, "keep")
    assert r["ok"] and r["project"]["bpm"] == 126 and r["info"]["semi"] == 1
    assert Api.beat_b6b_progress(api)["kind"] == "key_tempo" and not Api.beat_b6b_progress(api)["running"]
    sc = Api.beat_tag_scan(api, pid)                                   # bulutta UVR yok -> acik hata + arac
    assert not sc["ok"] and sc["error"] == "uvr_missing" and sc["need_tool"] == "uvr" and "UVR" in sc["message"]
    ch = Api.beat_finish_check(api, pid)
    assert ch["ok"] and {i["id"] for i in ch["items"]} >= {"beat_end", "master_target"}
    fa = Api.beat_finish_apply(api, pid, ["vocal_chain", {"id": "master_target", "value": "youtube"}], None, False)
    assert fa["ok"] and fa["project"]["master"]["preset"] == "youtube"
    web = ROOT / "app" / "ui" / "web"
    html = (web / "beat.html").read_text("utf-8")
    assert '<script src="beat-b6b.js"></script>' in html and 'id="finishBtn"' in html
    assert html.index("beat-b6b.js") < html.index('src="beat.js"')
    bj = (web / "beat.js").read_text("utf-8")
    assert "B6B?.openKeyTempo(b)" in bj and "B6B?.openTag(b)" in bj and "onFormant:" in bj and "B6B?.afterRender()" in bj
    tl = (web / "beat-timeline.js").read_text("utf-8")
    assert 'data-act="formant"' in tl and "opts.onFormant?.(" in tl
    fx = (web / "beat-fx.js").read_text("utf-8")
    assert "c.formant || tr?.formant" in fx and "c.formant || null" in fx
    b6 = (web / "beat-b6b.js").read_text("utf-8")
    for s in ("beat_set_beat_key_tempo", "beat_tag_scan", "beat_tag_apply", "beat_finish_check", "beat_finish_apply",
              "beat_b6b_progress", "beat_b6b_cancel", "host.serverMutate(", "host.edit(label"):
        assert s in b6, s
    node = shutil.which("node")
    if node:
        for f in ("beat-b6b.js", "beat.js", "beat-timeline.js", "beat-fx.js", "beat-master.js"):
            p = subprocess.run([node, "--check", str(web / f)], capture_output=True, text=True, encoding="utf-8", timeout=60)
            assert p.returncode == 0, (f, p.stderr)
        js = subprocess.run([node, "-e", "global.window={};require(process.argv[1]);const T=window.BeatB6b.transposeKey;"
                             "console.log(JSON.stringify([T('Am',2),T('F#m',-1),T('Bb',1),T('C',-1)]))", str(web / "beat-b6b.js")],
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
        from app.core import beat_beatproc as BP
        assert js.returncode == 0, js.stderr
        assert __import__("json").loads(js.stdout) == [BP.transpose_key(k, s) for k, s in (("Am", 2), ("F#m", -1), ("Bb", 1), ("C", -1))]

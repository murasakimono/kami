"""Kami Beat B3: kelime zamanlari (Whisper mock'lu) + soz metnine hizalama + sinir inceltme + enerji yedegi,
akilli comping (sanal klipler, capraz gecis, deterministik kimlik, onizleme == bounce, oneri DP'si), sozle duzenleme
(sil / tasi / kopyala: kaynak dokunulmaz, varsayilan bosluk birakir), efekt atma (bus'a yalniz aralikta send),
kelime ses ayari, MCP araclari uctan uca, eski proje uyumu, JS <-> Python comp esdegerligi.
Whisper GERCEKTEN calistirilmaz: aitools._run_json / beat_words.run_whisper mock'lanir."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
SR = 48000
LYRICS = "[Nakarat]\nGece yarısı sokaklar ıssız\nBenim adım Metehan, unutma\n"


def _wav(path: Path, x: np.ndarray, sr: int = SR) -> str:
    from app.core import beat_studio
    x = np.asarray(x, dtype="float32")
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    beat_studio._write_wav_np(str(path), x, sr)
    return str(path)


def _words_audio(spans, seconds=4.0, noise_db=-80.0, amp=0.3, f0=200.0, seed=1, clip_word=None, sr=SR):
    """spans = [(s, e)] kelime araliklari (sn): her kelime harmonik ton (5 ms atak/birakma), arada gurultu tabani."""
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    out = rng.standard_normal(n) * (10 ** (noise_db / 20.0))
    for k, (s, e) in enumerate(spans):
        a, b = int(s * sr), int(e * sr)
        t = np.arange(b - a) / sr
        env = np.minimum(1.0, np.minimum(t, (b - a) / sr - t) / 0.005)
        tone = sum((0.6 / h) * np.sin(2 * np.pi * f0 * h * t) for h in range(1, 5)) * env * amp
        if clip_word == k:
            tone = np.clip(tone * 6.0, -1.0, 1.0)
        out[a:b] += tone
    return out


@pytest.fixture()
def W(tmp_path, monkeypatch):
    """Yalitilmis veri: proje/kayit/kelime onbellegi tmp'de, Whisper 'kurulu degil' (testler gerekirse degistirir)."""
    from app.core import beat_fx, beat_mcp_server, beat_studio, beat_style, beat_words
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": []})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    monkeypatch.setattr(beat_words, "words_dir", lambda: (tmp_path / "words").mkdir(exist_ok=True) or tmp_path / "words")
    monkeypatch.setattr(beat_words, "settings", lambda: {"whisper_model": "test-model"})
    monkeypatch.setattr(beat_words, "whisper_available", lambda: False)
    beat_words._ALIGN_CACHE.clear()
    from app.core.settings import Settings
    monkeypatch.setattr(beat_mcp_server, "_settings", lambda: Settings(tmp_path / "settings.json"))
    if hasattr(beat_mcp_server._plugins, "_c"):
        monkeypatch.delattr(beat_mcp_server._plugins, "_c")
    yield beat_words
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def _fake_whisper(monkeypatch, table: dict[str, list[dict]]):
    """beat_words.run_whisper yerine: dosya adina gore sabit kelimeler. Cagrilari kaydeder."""
    from app.core import beat_words
    calls = []

    def fake(path, prompt, lang, model, on_p, cancel):
        calls.append({"path": path, "prompt": prompt, "lang": lang, "model": model})
        if on_p:
            on_p(1.0)
        return {"words": [dict(w) for w in table[Path(path).name]], "lang": lang}
    monkeypatch.setattr(beat_words, "whisper_available", lambda: True)
    monkeypatch.setattr(beat_words, "run_whisper", fake)
    return calls


# ================================================================ 1. hizalama
def test_fold_turkish():
    from app.core.beat_words import fold
    assert fold("Issız,") == "issiz" and fold("İSTANBUL") == "istanbul" and fold("Gıcık!") == "gicik"
    assert fold("ÇĞÖŞÜ") == "cgosu" and fold("—") == ""


def test_align_misspelled_missing_extra():
    from app.core import beat_words
    rec = [("gece", 0.5, 0.8), ("yarisi", 0.85, 1.2), ("sokaklar", 1.25, 1.7), ("yeah", 1.75, 1.95), ("isiz", 2.0, 2.4),
           ("benim", 3.0, 3.3), ("metehan", 3.75, 4.3), ("unutma", 4.35, 4.8)]
    words = [{"w": w, "s": s, "e": e, "p": 0.9} for w, s, e in rec]
    out = beat_words.align_to_lyrics(words, LYRICS)
    shown = [o["w"] for o in out]
    # kullanicinin yazimi gosterilir (metin DEGISMEZ), Whisper'in yazimi 'heard'
    assert shown == ["Gece", "yarısı", "sokaklar", "yeah", "ıssız", "Benim", "adım", "Metehan,", "unutma"]
    by = {o["w"]: o for o in out}
    assert by["yarısı"]["heard"] == "yarisi" and by["yarısı"]["s"] == 0.85 and by["yarısı"]["line"] == 0
    assert by["yeah"].get("extra") is True and by["yeah"]["li"] is None
    assert by["ıssız"]["s"] == 2.0 and not by["ıssız"].get("est")
    adim = by["adım"]                                   # okunmus ama taninmamis: komsulardan enterpolasyon
    assert adim.get("est") is True and 3.3 <= adim["s"] < adim["e"] <= 3.75 and adim["line"] == 1
    assert by["Metehan,"]["line"] == 1 and by["unutma"]["li"] == 7


def test_align_partial_take_semiglobal():
    from app.core import beat_words
    words = [{"w": w, "s": s, "e": s + 0.3, "p": 0.8} for w, s in (("benim", 0.2), ("adım", 0.6), ("metehan", 1.0), ("unutma", 1.4))]
    out = beat_words.align_to_lyrics(words, LYRICS)
    assert [o["w"] for o in out] == ["Benim", "adım", "Metehan,", "unutma"]
    assert all(o["line"] == 1 and not o.get("est") for o in out)      # okunmayan 1. satir icin tahmini kelime YOK


def test_align_no_lyrics_pause_lines():
    from app.core import beat_words
    words = [{"w": "a", "s": 0.0, "e": 0.3}, {"w": "b", "s": 0.35, "e": 0.6}, {"w": "c", "s": 1.5, "e": 1.8}]
    out = beat_words.align_to_lyrics(words, "")
    assert [o["line"] for o in out] == [0, 0, 1] and [o["w"] for o in out] == ["a", "b", "c"]


def test_lyrics_never_modified_by_alignment():
    from app.core import beat_words
    txt = str(LYRICS)
    beat_words.align_to_lyrics([{"w": "gece", "s": 0, "e": 0.3}], txt)
    assert txt == LYRICS


# ================================================================ 2. sinir inceltme + enerji yedegi
def test_refine_boundaries_snaps_to_energy_minimum():
    from app.core import beat_words
    sr = 16000
    x = _words_audio([(0.20, 0.50), (0.60, 0.90)], seconds=1.2, sr=sr, noise_db=-70)
    words = [{"w": "bir", "s": 0.25, "e": 0.47, "p": 0.9}, {"w": "iki", "s": 0.64, "e": 0.95, "p": 0.9}]
    out = beat_words.refine_boundaries(words, x, sr)
    a, b = out
    assert 0.188 <= a["s"] <= 0.205, a                 # ses 0.20'de basliyor: cukur oncesinde
    assert 0.495 <= a["e"] <= 0.535, a                 # kelime 0.50'de bitiyor: kesim sessizlikte
    assert 0.575 <= b["s"] <= 0.605, b
    assert a["s"] <= (0.25 + 0.47) / 2 and a["e"] >= (0.25 + 0.47) / 2      # kelime icine kesme yok
    assert a["rs"] == 0.25 and a["re"] == 0.47


def test_energy_segments_fallback():
    from app.core import beat_words
    sr = 16000
    x = _words_audio([(0.2, 0.45), (0.7, 0.95), (1.3, 1.6)], seconds=2.0, sr=sr, noise_db=-75)
    seg = beat_words.energy_segments(x, sr)
    assert len(seg) == 3
    for (s, e), g in zip([(0.2, 0.45), (0.7, 0.95), (1.3, 1.6)], seg):
        assert abs(g["s"] - s) < 0.04 and abs(g["e"] - e) < 0.04
        assert g["w"] == "" and g["est"] is True and g["seg"] == "energy"


# ================================================================ 3. transkript + onbellek + kanal
def test_runner_passes_prompt_and_probability(tmp_path, monkeypatch, W):
    """studio_words_run arguman dizisi: 9. arguman ipucu dosyasi (soz metni); cikti kelimelerinde p."""
    from app.core import aitools, beat_words
    src = _wav(tmp_path / "v.wav", _words_audio([(0.2, 0.5)], seconds=1.0))
    seen = {}

    def fake_run(args, on_msg, cancel, tool=""):
        seen["args"] = list(args)
        seen["prompt"] = Path(args[9]).read_text("utf-8")
        Path(args[2]).write_text(json.dumps({"lang": "tr", "words": [{"w": "gece", "s": 0.2, "e": 0.5, "p": 0.93}]}), "utf-8")
        on_msg({"p": 1.0})
        return {"done": 1}
    monkeypatch.setattr(aitools, "_run_json", fake_run)
    monkeypatch.setattr(aitools, "models_dir", lambda name: str(tmp_path / "m"))
    r = beat_words.run_whisper(src, "Gece yarısı", "tr", "test-model", None, __import__("threading").Event())
    assert r["words"][0]["p"] == 0.93
    a = seen["args"]
    assert a[0] == "app.tools.studio_words_run" and a[1] == src and a[5] == "tr" and a[6] == "test-model"
    assert seen["prompt"] == "Gece yarısı" and len(a) == 10


def test_studio_words_run_compat_signature():
    """Studio'nun 8 argumanli cagrisi hala gecerli (ipucu istege bagli); p alani Studio'yu bozmaz."""
    src = (ROOT / "app/tools/studio_words_run.py").read_text(encoding="utf-8")
    assert "args[:8]" in src and "len(args) > 8" in src and '"p": round(' in src and "initial_prompt" in src


def test_transcribe_cache_and_whisper_mock(tmp_path, monkeypatch, W):
    from app.core import beat_words
    src = _wav(tmp_path / "t1.wav", _words_audio([(0.3, 0.6), (0.7, 1.0)], seconds=1.5))
    calls = _fake_whisper(monkeypatch, {"t1.wav": [{"w": "gece", "s": 0.32, "e": 0.58, "p": 0.9},
                                                   {"w": "yarisi", "s": 0.72, "e": 0.98, "p": 0.7}]})
    r = beat_words.transcribe_file(src, prompt="Gece yarısı")
    assert r["ok"] and r["engine"] == "whisper" and not r["cached"] and len(r["words"]) == 2
    assert calls[0]["prompt"] == "Gece yarısı" and calls[0]["lang"] == "tr" and calls[0]["model"] == "test-model"
    r2 = beat_words.transcribe_file(src)
    assert r2["cached"] and len(calls) == 1                      # onbellek
    files = list((tmp_path / "words").glob("*.json"))
    assert len(files) == 1
    d = json.loads(files[0].read_text("utf-8"))
    assert d["engine"] == "whisper" and d["words"][0]["p"] == 0.9 and "rs" in d["words"][0]
    os.utime(src, ns=(1, 1))                                     # dosya degisti -> yeni anahtar
    beat_words.transcribe_file(src)
    assert len(calls) == 2


def _proj_with_takes(tmp_path, spans_list, lyrics=LYRICS, start=2.0, noise=None, clip_word=None, names=None):
    """3 take'lik deste (dongu kaydi gibi ayni aralik) -> proje (kaydedilmis)."""
    from app.core import beat_clips as BC
    from app.core import beat_studio
    pr = beat_studio.create_project("B3")["project"]
    tr = next(t for t in pr["tracks"] if t["id"] == "vocal1")
    sid = "s_test"
    clips = []
    for k, spans in enumerate(spans_list):
        nd = (noise or [-80.0] * len(spans_list))[k]
        cw = (clip_word or {}).get(k)
        name = (names or [f"take{k + 1}.wav" for k in range(len(spans_list))])[k]
        p = _wav(tmp_path / name, _words_audio(spans, seconds=4.0, noise_db=nd, seed=k + 3, clip_word=cw))
        tr.setdefault("takes", []).append({"id": f"t{k + 1}", "path": p, "label": f"Take {k + 1}"})
        clips.append(BC.normalize({"id": f"c{k + 1}", "take_id": f"t{k + 1}", "path": p, "src_in": 0.0, "src_out": 4.0,
                                   "start": start, "stack_id": sid, "stack_active": k == len(spans_list) - 1, "src_len": 4.0}))
    tr["clips"] = clips
    pr["lyrics"] = lyrics
    pr["bpm"] = 120.0
    assert beat_studio.save_project(pr)["ok"]
    return beat_studio.load_project(pr["id"])["project"]


SPANS = [(0.20, 0.50), (0.60, 0.90), (1.00, 1.40), (1.50, 1.85)]
TOKS = ["gece", "yarisi", "sokaklar", "issiz"]


def _table(spans_by_take, probs, toks=TOKS):
    out = {}
    for k, (spans, ps) in enumerate(zip(spans_by_take, probs)):
        out[f"take{k + 1}.wav"] = [{"w": w, "s": s + 0.01, "e": e - 0.01, "p": p} for w, (s, e), p in zip(toks, spans, ps)]
    return out


def test_timeline_words_follow_clip_edits(tmp_path, monkeypatch, W):
    from app.core import beat_clips as BC
    from app.core import beat_words
    pr = _proj_with_takes(tmp_path, [SPANS])
    tr = pr["tracks"][1]
    tr["clips"] = [dict(tr["clips"][0], stack_id=None)]
    tr["clips"] = [BC.normalize(tr["clips"][0])]
    _fake_whisper(monkeypatch, _table([SPANS], [[0.9] * 4]))
    r = beat_words.transcribe_track(pr, "vocal1")
    assert r["ok"] and r["engine"] == "whisper" and r["words"] == 4 and "need_tool" not in r
    tw = beat_words.timeline_words(pr, tr)["words"]
    assert [w["w"] for w in tw] == ["Gece", "yarısı", "sokaklar", "ıssız"]
    assert abs(tw[0]["t0"] - (2.0 + tw[0]["s"])) < 1e-6
    # klip tasindi + basi kirpildi: kelimeler kendiliginden dogru yerde
    c = BC.trim_start(BC.move([tr["clips"][0]], "c1", 5.0)[0], 5.55)
    tr["clips"] = [c]
    tw2 = beat_words.timeline_words(pr, tr)["words"]
    assert [w["w"] for w in tw2] == ["yarısı", "sokaklar", "ıssız"]
    assert abs(tw2[0]["t0"] - (5.0 + tw2[0]["s"])) < 1e-6
    assert pr["lyrics"] == LYRICS


def test_whisper_missing_energy_fallback(tmp_path, W):
    from app.core import beat_words
    pr = _proj_with_takes(tmp_path, [SPANS, SPANS])
    r = beat_words.transcribe_track(pr, "vocal1")
    assert r["ok"] and r["engine"] == "energy" and r["need_tool"] == "whisper" and "Whisper" in r["hint"]
    tw = beat_words.timeline_words(pr, pr["tracks"][1])
    assert tw["engine"] == "energy" and len(tw["words"]) == 4
    assert all(w["w"] == "" and w["seg"] == "energy" and w["est"] for w in tw["words"])


# ================================================================ 4. comp: sanal klipler + render
def _const_wav(tmp_path, name, val, seconds=4.0):
    return _wav(tmp_path / name, np.full(int(seconds * SR), val, dtype="float32"))


def _comp_track(tmp_path):
    from app.core import beat_clips as BC
    pa, pb = _const_wav(tmp_path, "a.wav", 0.5), _const_wav(tmp_path, "b.wav", 0.5)
    clips = [BC.normalize({"id": "A", "take_id": "ta", "path": pa, "src_in": 0, "src_out": 4, "start": 1.0, "stack_id": "S",
                           "stack_active": False, "src_len": 4.0}),
             BC.normalize({"id": "B", "take_id": "tb", "path": pb, "src_in": 0, "src_out": 4, "start": 1.0, "stack_id": "S",
                           "stack_active": True, "src_len": 4.0})]
    return clips


def test_comp_virtual_clips_crossfade_and_ids(tmp_path):
    from app.core import beat_clips as BC
    from app.core import beat_studio
    clips = _comp_track(tmp_path)
    c2 = BC.comp_set(clips, "S", 2.0, 3.0, "A")
    holder = next(c for c in c2 if c["id"] == "B")
    assert holder["comp"] == [{"s0": 1.0, "s1": 2.0, "clip": "A", "take": "ta"}]   # tutucunun KAYNAK zamaninda
    v = BC.stack_view(c2)
    assert [x["id"] for x in v] == ["B~0", "B~1", "B~2"] and [x["comp_src"] for x in v] == ["B", "A", "B"]
    assert v == BC.stack_view(c2)                                    # deterministik
    h = BC.XFADE / 2
    assert abs(v[0]["src_out"] - (1.0 + h)) < 1e-6 and v[0]["fade_out"] == BC.XFADE
    assert abs(v[1]["start"] - (2.0 - h)) < 1e-6 and v[1]["fade_in"] == BC.XFADE and v[1]["fade_out"] == BC.XFADE
    assert BC.stack_view(c2, expand=False)[0]["id"] == "B"
    # capraz gecis toplami: ayni seviyeli iki take -> sinirda kesintisiz (dogrusal fade toplam 1)
    tr = {"id": "v", "clips": c2, "fx": []}
    y = beat_studio.render_track_audio(tr, SR)
    seg = y[int(1.05 * SR):int(4.95 * SR), 0]
    assert np.max(np.abs(seg - 0.5)) < 3e-3
    # onizleme (pencereli) == bounce (tam) ayni render yolu
    w = beat_studio.render_track_audio(tr, SR, None, 1.8, 3.2, 0.0)
    full = y[int(round(1.8 * SR)):int(round(3.2 * SR))]
    assert w.shape == full.shape and np.max(np.abs(w - full)) < 1e-6


def test_comp_follows_stack_move_and_split(tmp_path):
    from app.core import beat_clips as BC
    clips = BC.comp_set(_comp_track(tmp_path), "S", 2.0, 3.0, "A")
    moved = [dict(c, start=c["start"] + 1.0) for c in clips]          # deste birlikte tasindi
    v = BC.stack_view(moved)
    assert abs(v[1]["start"] - (3.0 - BC.XFADE / 2)) < 1e-6
    tl = BC.comp_timeline(moved, "S")
    assert [(round(x["t0"], 3), round(x["t1"], 3), x["clip_id"]) for x in tl] == [(2.0, 3.0, "B"), (3.0, 4.0, "A"), (4.0, 6.0, "B")]
    # bolme sonrasi (yeni kimlikli parcalar): take_id ile dogru take bulunur
    sp = BC.split(BC.split(clips, "A", 2.5, "A2"), "B", 2.5, "B2")
    sp = [dict(c, stack_id="S2") if c["id"] in ("A2", "B2") else c for c in sp]
    v2 = BC.stack_view(sp)
    assert any(x.get("comp_src") == "A2" for x in v2)


def test_comp_clear_flatten_and_old_projects(tmp_path):
    from app.core import beat_clips as BC
    clips = _comp_track(tmp_path)
    assert BC.stack_view(clips) == BC.stack_view(clips, expand=False)     # comp yok: eski davranis birebir
    assert "comp" not in BC.normalize(clips[0])
    c2 = BC.comp_set(clips, "S", 2.0, 3.0, "A")
    assert BC.has_comp(c2, "S") and not BC.has_comp(BC.comp_clear(c2, "S"), "S")
    assert BC.comp_set(c2, "S", 2.0, 3.0, "B") == BC.comp_clear(c2, "S")  # tutucu secilince varsayilana doner
    flat = BC.comp_flatten(c2, "S", ["f1", "f2", "f3"])
    assert [c["id"] for c in flat] == ["f1", "f2", "f3"] and not any(c.get("stack_id") for c in flat)
    assert [c["path"].endswith(n) for c, n in zip(flat, ("b.wav", "a.wav", "b.wav"))] == [True] * 3


def test_old_project_loads_and_renders_same(tmp_path, W):
    from app.core import beat_mixbus, beat_studio
    pr = beat_studio.create_project("Eski")["project"]
    p = _wav(tmp_path / "v.wav", _words_audio(SPANS))
    pr["tracks"][1]["clips"] = [{"id": "c1", "take_id": "", "path": p, "src_in": 0, "src_out": 4, "start": 0}]
    beat_studio.save_project(pr)
    ld = beat_studio.load_project(pr["id"])["project"]
    tr = ld["tracks"][1]
    assert "comp" not in tr["clips"][0] and "throws" not in tr
    assert beat_mixbus.active_sends(tr, ld["buses"]) == {}
    y = beat_studio.render_track_audio(tr, SR)
    assert y.shape[0] == 4 * SR


# ================================================================ 5. JS <-> Python comp esdegerligi
_NODE = r"""
global.window = {};
require(process.argv[2]);
const B = window.BeatClips;
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(cases.map(([fn, args]) => B[fn](...args))));
"""


def test_js_python_comp_equivalence(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    from app.core import beat_clips as BC
    base = [BC.normalize({"id": "A", "take_id": "ta", "path": "a", "src_in": 0.5, "src_out": 4.2, "start": 1.0, "stack_id": "S",
                          "stack_active": False, "fade_in": 0.02}),
            BC.normalize({"id": "B", "take_id": "tb", "path": "b", "src_in": 0.0, "src_out": 3.0, "start": 1.3, "stack_id": "S",
                          "stack_active": False}),
            BC.normalize({"id": "C", "take_id": "tc", "path": "c", "src_in": 0.1, "src_out": 4.1, "start": 1.1, "stack_id": "S",
                          "stack_active": True, "fade_out": 0.05, "gain_db": -2})]
    c1 = BC.comp_set(base, "S", 1.7, 2.33, "A")
    c2 = BC.comp_set(c1, "S", 2.9, 4.6, "B")
    c3 = BC.comp_set(c2, "S", 2.0, 2.2, "C")
    cases = [["comp_set", [base, "S", 1.7, 2.33, "A"]], ["comp_set", [c1, "S", 2.9, 4.6, "B"]], ["comp_set", [c2, "S", 2.0, 2.2, "C"]],
             ["comp_set", [c2, "S", 0.0, 9.0, "A"]], ["comp_set", [c2, "S", 2.0, 2.005, "A"]], ["comp_set", [c2, "nope", 1, 2, "A"]],
             ["stack_view", [c1]], ["stack_view", [c2]], ["stack_view", [c3]], ["stack_view", [base]],
             ["comp_timeline", [c3, "S"]], ["comp_clear", [c3, "S"]], ["has_comp", [c3, "S"]], ["has_comp", [base, "S"]],
             ["comp_flatten", [c3, "S", ["x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8"]]],
             ["comp_set_many", [base, "S", [{"t0": 1.5, "t1": 2.0, "clip_id": "A"}, {"t0": 3.0, "t1": 3.5, "clip_id": "B"}]]],
             ["norm_comp", [[{"s0": 1, "s1": 0.5, "clip": "A"}, {"s0": 0.2, "s1": 0.7, "clip": "B"}, "x", {"s0": 0, "s1": 1}]]],
             ["normalize", [dict(c3[2])]]]
    runner = tmp_path / "run.js"
    runner.write_text(_NODE, encoding="utf-8")
    p = subprocess.run([node, str(runner), str(WEB / "beat-clips.js")], input=json.dumps(cases), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    js = json.loads(p.stdout)
    py = json.loads(json.dumps([getattr(BC, fn)(*args) for fn, args in cases]))
    for (fn, _), a, b in zip(cases, py, js):
        assert a == b, f"{fn}: py={a} js={b}"


# ================================================================ 6. oneri DP'si
def test_viterbi_prefers_clear_take_without_needless_switch():
    from app.core import beat_comp
    S = lambda v: {"score": v}  # noqa: E731
    # take 2 net; 3. yuvada take 1 azicik iyi -> gecis cezasi yuzunden degismez
    rows = [[S(0.5), S(0.9)], [S(0.5), S(0.9)], [S(0.92), S(0.88)], [S(0.5), S(0.9)]]
    assert beat_comp.viterbi(rows) == [1, 1, 1, 1]
    # belirgin farkta degisir
    rows[2] = [S(0.95), S(0.3)]
    assert beat_comp.viterbi(rows) == [1, 1, 0, 1]
    # kelime olmayan take secilemez
    assert beat_comp.viterbi([[None, S(0.1)], [S(0.9), S(0.2)]]) == [1, 0]


def test_suggest_end_to_end(tmp_path, monkeypatch, W):
    from app.core import beat_comp, beat_words
    # take1 gurultulu + belirsiz, take2 net ama 3. kelimesi kirpik (clipping), take3 orta
    spans = [SPANS, SPANS, SPANS]
    pr = _proj_with_takes(tmp_path, spans, noise=[-40.0, -80.0, -70.0], clip_word={1: 2})
    _fake_whisper(monkeypatch, _table(spans, [[0.4, 0.45, 0.4, 0.42], [0.95, 0.96, 0.9, 0.95], [0.7, 0.7, 0.85, 0.3]]))
    assert beat_words.transcribe_track(pr, "vocal1")["ok"]
    r = beat_comp.suggest(pr, "vocal1", "s_test")
    assert r["ok"], r
    takes = [w["take"] for w in r["words"]]
    assert takes[0] == 2 and takes[1] == 2 and takes[3] == 2
    assert takes[2] == 3, r["words"][2]                  # kirpik kelime yerine take 3
    assert "kırpma yok" in r["words"][2]["reason"]
    assert "daha net" in r["words"][0]["reason"]
    assert r["switches"] == 2 and len(r["parts"]) == 3
    p = r["parts"]
    assert p[0]["t0"] == 2.0 and p[-1]["t1"] == 6.0 and p[1]["clip_id"] == "c3"
    # gecis noktasi kelimeler arasi sessizlikte (kelime 2: 0.60-0.90, kelime 3: 1.00-1.40; +2.0 sn konum)
    assert 2.9 <= p[0]["t1"] <= 3.0 and 3.4 <= p[1]["t1"] <= 3.5
    assert set(r["weights"]) == {"clarity", "level", "timing", "noise"} and all(r["weight_notes"].values())


# ================================================================ 7. sozle duzenleme
def _plain_track(tmp_path):
    from app.core import beat_clips as BC
    p = _wav(tmp_path / "plain.wav", _words_audio(SPANS))
    return p, [BC.normalize({"id": "c1", "take_id": "t1", "path": p, "src_in": 0, "src_out": 4, "start": 2.0, "src_len": 4.0}),
               BC.normalize({"id": "c9", "take_id": "t9", "path": p, "src_in": 0, "src_out": 1, "start": 8.0})]


def test_delete_leaves_gap_by_default(tmp_path):
    from app.core import beat_wordedit as WE
    p, clips = _plain_track(tmp_path)
    mt = os.stat(p).st_mtime_ns
    r = WE.delete_range(clips, 2.6, 2.9, ids=["n1"])
    assert r["ok"] and r["removed"] == 1 and r["shift"] == 0.0
    c = {x["id"]: x for x in r["clips"]}
    assert c["c1"]["src_out"] == 0.6 and c["c1"]["fade_out"] == WE.FADE
    assert c["n1"]["start"] == 2.9 and c["n1"]["src_in"] == 0.9 and c["n1"]["fade_in"] == WE.FADE
    assert c["c9"]["start"] == 8.0                                   # kaydirma YOK
    assert os.stat(p).st_mtime_ns == mt                              # kaynak dokunulmadi
    r2 = WE.delete_range(clips, 2.6, 2.9, close_gap=True, ids=["n1"])
    c2 = {x["id"]: x for x in r2["clips"]}
    assert c2["n1"]["start"] == 2.6 and c2["c9"]["start"] == 7.7 and r2["shift"] == 0.3


def test_delete_on_stack_and_comp_refusal(tmp_path):
    from app.core import beat_clips as BC
    from app.core import beat_wordedit as WE
    clips = _comp_track(tmp_path)
    r = WE.delete_range(clips, 2.0, 2.5, ids=["r1", "s9", "r2"])
    assert r["ok"] and r["removed"] == 2
    left = [c for c in r["clips"] if c.get("stack_id") == "S"]
    right = [c for c in r["clips"] if c.get("stack_id") == "s9"]
    assert len(left) == 2 and len(right) == 2 and sum(c["stack_active"] for c in right) == 1
    comp = BC.comp_set(clips, "S", 2.0, 3.0, "A")
    bad = WE.delete_range(comp, 2.0, 2.5)
    assert not bad["ok"] and bad["error"] == "comp_stack" and bad["clips"] == comp


def test_move_and_copy_range(tmp_path):
    from app.core import beat_clips as BC
    from app.core import beat_wordedit as WE
    p, clips = _plain_track(tmp_path)
    r = WE.move_range(clips, 3.0, 3.4, 10.3, ids=["m1", "m2"], snap={"bpm": 120, "division": 4})
    assert r["ok"] and r["delta"] == 7.5                              # 10.3 -> 10.5 (1/4 izgara)
    c = {x["id"]: x for x in r["clips"]}
    assert c["m1"]["start"] == 10.5 and c["m1"]["src_in"] == 1.0 and c["m1"]["src_out"] == 1.4
    assert c["c1"]["src_out"] == 1.0 and c["m2"]["start"] == 3.4    # sol + sag yerinde, arada bosluk
    cp = WE.move_range(clips, 3.0, 3.4, 12.0, copy=True, ids=["k1"])
    assert cp["ok"] and len(cp["clips"]) == 3 and {x["id"] for x in cp["clips"]} >= {"c1", "c9", "k1"}
    k = next(x for x in cp["clips"] if x["id"] == "k1")
    assert k["start"] == 12.0 and k["src_in"] == 1.0
    # comp'lu destede kopyalama sanal kliplerle calisir, tasima acik hata
    comp = BC.comp_set(_comp_track(tmp_path), "S", 2.0, 3.0, "A")
    ok = WE.move_range(comp, 1.5, 3.5, 6.0, copy=True, ids=["q1", "q2", "q3"])
    assert ok["ok"] and len(ok["new_ids"]) == 3
    assert WE.move_range(comp, 1.5, 3.5, 6.0)["error"] == "comp_stack"


def test_gain_range_keeps_existing_automation():
    from app.core import beat_mixbus, beat_wordedit as WE
    a = {"volume": [[0.0, -2.0], [10.0, -2.0]], "pan": [[1, 0.5]]}
    out = WE.gain_range(a, 4.0, 4.5, 3.0)
    v = out["volume"]
    assert beat_mixbus.value_at(v, 3.0) == -2.0 and beat_mixbus.value_at(v, 4.2) == 1.0
    assert beat_mixbus.value_at(v, 5.0) == -2.0 and out["pan"] == [[1.0, 0.5]]
    assert [3.98, -2.0] in v and [4.52, -2.0] in v and [0.0, -2.0] in v and [10.0, -2.0] in v


# ================================================================ 8. efekt atma render
def test_throw_send_only_in_range(monkeypatch):
    from app.core import beat_mixbus, beat_studio
    tr = {"id": "v", "volume_db": 0.0, "pan": 0.0, "sends": {}, "throws": [{"id": "x", "t0": 1.0, "t1": 1.5, "bus": "reverb", "db": 0.0}]}
    buses = [{"id": "reverb", "name": "Reverb", "fx": [], "volume_db": 0.0}]
    assert beat_mixbus.active_sends(tr, buses) == {"reverb": 0.0}
    env = beat_mixbus.send_env(tr, "reverb", 0.0, 0, 3 * SR, SR)
    assert env[int(0.5 * SR)] == 0.0 and abs(env[int(1.2 * SR)] - 1.0) < 1e-9 and env[int(2.0 * SR)] == 0.0
    assert 0.3 < env[int((1.0 - 0.01) * SR)] < 0.7                       # 20 ms rampa ortasi
    tr2 = dict(tr, sends={"reverb": -12.0})                               # sabit send ile patlamanin buyugu
    env2 = beat_mixbus.send_env(tr2, "reverb", 10 ** (-12 / 20), 0, 3 * SR, SR)
    assert abs(env2[int(0.5 * SR)] - 10 ** (-12 / 20)) < 1e-9 and abs(env2[int(1.2 * SR)] - 1.0) < 1e-9
    assert beat_mixbus.send_env(dict(tr, throws=[]), "reverb", 0.25, 0, 10, SR) == 0.25   # atmasiz: eski yol
    # mix_stems: bus girdisi yalniz atma araliginda
    seen = {}

    def fake_render(acc, b, sr, bpm, info=None):
        seen.update(acc)
        return None
    monkeypatch.setattr(beat_mixbus, "render_buses", fake_render)
    data = np.full((3 * SR, 2), 0.5, dtype="float32")
    beat_studio.mix_stems({"buses": buses, "bpm": 120}, [(data, {"tr": tr, "offset": 0})], 3 * SR, SR)
    x = seen["reverb"][:, 0]
    assert np.max(np.abs(x[:int(0.97 * SR)])) == 0.0 and np.max(np.abs(x[int(1.53 * SR):])) == 0.0
    assert abs(x[int(1.25 * SR)] - 0.5) < 1e-6


def test_throw_op_creates_bus_and_levels(W):
    from app.core import beat_wordedit as WE
    proj = {"id": "p", "bpm": 90, "buses": [], "tracks": [{"id": "vocal1", "clips": []}], "lyrics": LYRICS}
    info = WE.apply_op(proj, "throw", {"track": "vocal1", "t0": 3.0, "t1": 3.4, "kind": "delay", "level": "güçlü"})
    assert info["bus"] == "delay" and info["db"] == WE.THROW_LEVELS["guclu"]
    assert {b["id"] for b in proj["buses"]} == {"reverb", "delay"}
    th = proj["tracks"][0]["throws"][0]
    WE.apply_op(proj, "throw_level", {"track": "vocal1", "id": th["id"], "level": "hafif"})
    assert proj["tracks"][0]["throws"][0]["db"] == -8.0
    WE.apply_op(proj, "throw_remove", {"track": "vocal1", "ids": [th["id"]]})
    assert "throws" not in proj["tracks"][0] and proj["lyrics"] == LYRICS


def test_preview_sig_includes_throws():
    from app.core import beat_studio
    tr = {"id": "v", "clips": [], "sends": {}, "throws": [{"id": "x", "t0": 1, "t1": 2, "bus": "reverb", "db": 0}]}
    ctx = {"buses": [{"id": "reverb", "fx": []}], "bpm": 120}
    a = beat_studio._preview_ctx_sig(tr, ctx, 0, 5, SR)
    b = beat_studio._preview_ctx_sig(dict(tr, throws=[{"id": "x", "t0": 1, "t1": 2.5, "bus": "reverb", "db": 0}]), ctx, 0, 5, SR)
    assert a != b and beat_studio.preview_needs_render(tr, ctx, 0, 5)


# ================================================================ 9. MCP araclari (uctan uca, surec ici)
def _call(M, _tool, **args):
    r = M.call_tool(_tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{_tool}: {txt}"
    return json.loads(txt)


def _err(M, _tool, **args):
    r = M.call_tool(_tool, args)
    assert r.get("isError"), r
    return r["content"][0]["text"]


def test_mcp_b3_scenario(tmp_path, monkeypatch, W):
    from app.core import beat_mcp_server as M
    from app.core import beat_studio
    spans = [SPANS, SPANS, SPANS]
    pr = _proj_with_takes(tmp_path, spans, noise=[-40.0, -80.0, -70.0], clip_word={1: 2})
    pr["lyrics"] = LYRICS + "yeah\n"
    beat_studio.save_project(pr)
    M.set_current(pr["id"], "ui")
    names = set(M.TOOLS)
    for t in ("kb_transcribe", "kb_words", "kb_delete_words", "kb_move_words", "kb_copy_words", "kb_comp_suggest",
              "kb_comp_set", "kb_comp_clear", "kb_throw", "kb_word_gain"):
        assert t in names, t
    # Whisper yok: transkript enerji obekleriyle + kurulum yonlendirmesi
    r = _call(M, "kb_transcribe", track="vocal1")
    assert r["engine"] == "energy" and r["need_tool"] == "whisper" and "Kami" in r["summary"]
    e = _err(M, "kb_delete_words", track="vocal1", text="gece")
    assert "Whisper" in e
    # Whisper (mock) var: kelime kelime
    table = _table(spans, [[0.4, 0.45, 0.4, 0.42], [0.95, 0.96, 0.9, 0.95], [0.7, 0.7, 0.85, 0.3]])
    _fake_whisper(monkeypatch, table)
    r = _call(M, "kb_transcribe", track="vocal1", force=True)
    assert r["engine"] == "whisper" and r["words"] == 12
    w = _call(M, "kb_words", track="vocal1")
    assert [x["w"] for x in w["words"]] == ["Gece", "yarısı", "sokaklar", "ıssız"] and w["words"][0]["take"] == 3
    # comp onerisi + uygula
    s = _call(M, "kb_comp_suggest", track="vocal1", apply=True)
    assert s["applied"] and s["switches"] == 2
    pr2 = M.load()
    tr = pr2["tracks"][1]
    from app.core import beat_clips as BC
    assert BC.has_comp(tr["clips"], "s_test")
    w2 = _call(M, "kb_words", track="vocal1")
    assert [x["take"] for x in w2["words"]] == [2, 2, 3, 2]
    _call(M, "kb_comp_set", track="vocal1", text="gece", take=1)
    assert _call(M, "kb_words", track="vocal1")["words"][0]["take"] == 1
    # comp'lu destede silme: acik hata
    assert "comp" in _err(M, "kb_delete_words", track="vocal1", text="ıssız").lower()
    _call(M, "kb_comp_clear", track="vocal1")
    assert not BC.has_comp(M.load()["tracks"][1]["clips"], "s_test")
    # atma: metinle secim + listele + kaldir
    th = _call(M, "kb_throw", kind="reverb", text="ıssız", track="vocal1", level="güçlü")
    assert th["added"] == 1 and th["mode"] == "send"
    ls = _call(M, "kb_throw", action="list", track="vocal1")
    assert len(ls["throws"]) == 1 and ls["throws"][0]["bus"] == "reverb"
    _call(M, "kb_throw", action="remove", track="vocal1", text="ıssız")
    assert _call(M, "kb_throw", action="list", track="vocal1")["throws"] == []
    # eski kb_throw (bolge efekti) hala calisir
    old = _call(M, "kb_throw", kind="delay", start=2.3, end=2.6, track="vocal1")
    assert old["region_clip_id"] and old["tail_sec"] > 0
    _call(M, "kb_undo", force=True)
    # kelime ses ayari
    g = _call(M, "kb_word_gain", track="vocal1", text="yarısı", db=-3)
    assert g["changed"] == 1 and M.load()["tracks"][1]["automation"]["volume"]
    # sil (bosluk birakir), tasi, kopyala, double'a kopyala
    d = _call(M, "kb_delete_words", track="vocal1", text="sokaklar")
    assert d["removed"] >= 1 and d["shift"] == 0.0
    after = M.load()
    assert all(os.path.isfile(c["path"]) for c in after["tracks"][1]["clips"])
    mv = _call(M, "kb_move_words", track="vocal1", text="ıssız", bar=5)
    assert abs(mv["dest"] - 8.0) < 1e-6
    cp = _call(M, "kb_copy_words", track="vocal1", line=0, to_time=12.0)
    assert cp["new_clips"] >= 1
    db = _call(M, "kb_copy_words", track="vocal1", text="gece", occurrence=1, to_layer="double")
    assert db["target"] and 5.0 <= db["shift_ms"] <= 15.0
    assert M.load()["lyrics"] == LYRICS + "yeah\n"                 # soz metni hic degismedi
    h = _call(M, "kb_history")
    assert any("Claude" in (x.get("label") or "") for x in h.get("entries", h.get("history", [])))



# ================================================================ 10. kullanicinin elle zamanlari (otorite)
def test_anchor_is_hard_constraint_and_authoritative():
    from app.core import beat_words
    # 'gece yarisi' iki kez okunmus (prova + asil); kullanici 1. satiri 5.0 sn'ye elle oturtmus
    rec = [("gece", 0.5, 0.8), ("yarisi", 0.85, 1.2), ("gece", 5.05, 5.3), ("yarisi", 5.35, 5.7), ("sokaklar", 5.75, 6.2)]
    words = [{"w": w, "s": s, "e": e, "p": 0.9} for w, s, e in rec]
    out = beat_words.align_to_lyrics(words, LYRICS, anchors={0: 5.0})
    # capa 0.5 sn'ye konsaydi ilk okuma secilirdi: kisit gercekten belirleyici
    early = beat_words.align_to_lyrics(words, LYRICS, anchors={0: 0.45})
    assert next(o for o in early if o.get("li") == 0)["s"] == 0.45
    assert [o["s"] for o in early if o["w"] == "gece" and o.get("extra")] == [5.05]
    g = next(o for o in out if o.get("li") == 0)
    assert g["s"] == 5.0 and g["src"] == "manual" and g["manual"]                        # elle zaman aynen
    assert next(o for o in out if o.get("li") == 1)["s"] == 5.35 and next(o for o in out if o.get("li") == 1)["src"] == "whisper"
    assert all(o.get("extra") for o in out if o["s"] < 2.0)                              # prova = ad-lib, satir degil


def test_marks_override_and_survive_retranscribe(tmp_path, monkeypatch, W):
    from app.core import beat_words, beat_wordedit as WE
    pr = _proj_with_takes(tmp_path, [SPANS])
    tr = pr["tracks"][1]
    _fake_whisper(monkeypatch, _table([SPANS], [[0.9] * 4]))
    beat_words.transcribe_track(pr, "vocal1")
    info = WE.apply_op(pr, "mark", {"track": "vocal1", "li": 2, "t0": 3.05, "t1": 3.35})
    assert info["word"] == "sokaklar" and tr["words_manual"][0]["s"] == 1.05          # kaynak zamaninda
    tw = beat_words.timeline_words(pr, tr)["words"]
    sok = next(w for w in tw if w.get("li") == 2)
    assert (sok["t0"], sok["t1"], sok["src"]) == (3.05, 3.35, "manual")
    with pytest.raises(WE.OpError) as e:                                               # elle olan yalniz acik istekle
        WE.apply_op(pr, "mark", {"track": "vocal1", "li": 2, "t0": 3.1})
    assert e.value.code == "manual_locked"
    WE.apply_op(pr, "mark", {"track": "vocal1", "li": 2, "t0": 3.1, "override": True})
    # yeniden transkript (force): Whisper elle zamani ezmez
    beat_words._ALIGN_CACHE.clear()
    beat_words.transcribe_track(pr, "vocal1", force=True)
    sok = next(w for w in beat_words.timeline_words(pr, tr)["words"] if w.get("li") == 2)
    assert sok["t0"] == 3.1 and sok["src"] == "manual"
    # soz metnine basa kelime eklenince isaret ayni kelimeyi bulur (li kaysa da)
    pr["lyrics"] = LYRICS.replace("Gece", "Ah gece")
    sok = next(w for w in beat_words.timeline_words(pr, tr)["words"] if w["w"] == "sokaklar")
    assert sok["t0"] == 3.1 and sok["li"] == 3


def test_tap_sync_without_whisper(tmp_path, W):
    """Whisper hic yok, transkript yok: kullanici her kelimede tusa basti -> sozle duzenleme kelime duzeyinde calisir."""
    from app.core import beat_mcp_server as M
    from app.core import beat_studio, beat_words, beat_wordedit as WE
    pr = _proj_with_takes(tmp_path, [SPANS])
    tr = pr["tracks"][1]
    for li, (s, _) in enumerate(SPANS):
        WE.apply_op(pr, "mark", {"track": "vocal1", "li": li, "t0": 2.0 + s})
    tw = beat_words.timeline_words(pr, tr)
    assert tw["engine"] == "manual" and [w["w"] for w in tw["words"]][:4] == ["Gece", "yarısı", "sokaklar", "ıssız"]
    assert all(w["src"] == "manual" for w in tw["words"][:4])
    assert tw["words"][0]["t1"] == 2.6                                                   # bitis = sonraki kelime
    beat_studio.save_project(pr)
    M.set_current(pr["id"], "ui")
    w = _call(M, "kb_words", track="vocal1")
    assert w["engine"] == "manual" and w["words"][0]["src"] == "manual"
    d = _call(M, "kb_delete_words", track="vocal1", text="sokaklar")
    assert d["removed"] == 1
    assert "allow_manual_override" in _err(M, "kb_word_time", track="vocal1", text="gece", start=2.25)
    ok = _call(M, "kb_word_time", track="vocal1", text="gece", start=2.25, allow_manual_override=True)
    assert ok["word"] == "Gece"
    assert "allow_manual_override" in _err(M, "kb_word_time", track="vocal1", action="clear")
    assert _call(M, "kb_word_time", track="vocal1", action="clear", allow_manual_override=True)["cleared"] == 4


# ================================================================ 11. arayuz baglantilari
def test_ui_wiring_and_js_syntax():
    node = shutil.which("node")
    if node:
        for f in sorted(WEB.glob("beat*.js")):
            p = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=60)
            assert p.returncode == 0, f"{f.name}: {p.stderr}"
    html = (WEB / "beat.html").read_text(encoding="utf-8")
    assert html.index("beat-timeline.js") < html.index("beat-comp.js") < html.index('src="beat.js"')
    assert 'id="pane-words"' in html and 'data-side="words"' in html and 'id="wdBody"' in html
    js = (WEB / "beat-comp.js").read_text(encoding="utf-8")
    from app.ui.api import Api
    import re as _re
    for name in set(_re.findall(r"api\(\)\??\.(\w+)", js)) | set(_re.findall(r"A\??\.(\w+)", js)):
        assert hasattr(Api, name), name
    for job in _re.findall(r'runJob\("(\w+)"', js):
        assert job in Api.JOB_METHODS, job
    assert "P0.lyrics" not in js and ".lyrics =" not in js            # arayuz soz metnine yazmaz
    bj = (WEB / "beat.js").read_text(encoding="utf-8")
    assert "BeatComp.create" in bj and "COMP?.onKey(e)" in bj and "afterRender: () => { COMP?.afterRender();" in bj   # B4: + TUNE


def test_far_extra_words_form_own_block():
    """01.12 gercek kayit: sozde olmayan dize son satirdan 2.2 sn sonra geldi ve o satira katilmisti (satir
    surukleme onu da tasirdi). Satir ici / yakin ad-lib satira katilir; uzaktaki ayri blok (line None, xb)."""
    from app.core import beat_words as W
    lyrics = "bir iki uc\ndort bes alti"
    rec = [("bir", 0.0, 0.3), ("yeah", 0.32, 0.5), ("iki", 0.55, 0.8), ("uc", 0.85, 1.1), ("hey", 1.4, 1.6),
           ("dort", 2.0, 2.3), ("bes", 2.35, 2.6), ("alti", 2.65, 3.0),
           ("baska", 5.2, 5.6), ("dize", 5.7, 6.0), ("burada", 6.1, 6.5), ("sonra", 8.0, 8.4)]
    words = [{"w": w, "s": s, "e": e, "p": 0.9} for w, s, e in rec]
    out = W.align_to_lyrics(words, lyrics)
    by = {o["w"]: o for o in out}
    assert by["yeah"]["extra"] and by["yeah"]["line"] == by["bir"]["line"]          # satir ici
    assert by["hey"]["extra"] and by["hey"]["line"] == by["uc"]["line"]              # satira yakin (0.3 sn)
    assert by["baska"]["line"] is None and by["dize"]["line"] is None and by["burada"]["line"] is None
    assert by["baska"]["xb"] == by["burada"]["xb"] != by["sonra"]["xb"]              # bosluga gore bloklar
    assert all(o["line"] is not None for o in out if not o.get("extra"))

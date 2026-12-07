"""Kami Beat B7: Koc raporu (beat_coach). Sentetik vokalimsi sinyal: harmonik hece patlamalari (5 ms atak),
bilinen ms kaydirmalari, kirpma, kisik satir, eklenmis nefes (genis bantli gurultu), gurultu tabani, plosif.
Whisper GERCEKTEN calistirilmaz: kelime zamanlari verilir ya da beat_words.run_whisper mock'lanir."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
SR = 48000
BPM = 120.0
E8 = 60.0 / BPM / 2.0          # 1/8 = 250 ms
LYRICS = "[Verse 1]\nbir iki üç dört\nbeş altı yedi sekiz\ndokuz on on bir on iki\n"


def _syl(n, f0=200.0, amp=0.3):
    t = np.arange(n) / SR
    env = np.minimum(1.0, t / 0.005) * np.minimum(1.0, (n / SR - t) / 0.02)
    return sum((0.6 / h) * np.sin(2 * np.pi * f0 * h * t) for h in range(1, 6)) * env * amp


def _breath(n, db, rng):
    w = rng.standard_normal(n)
    w = np.diff(np.concatenate([[0.0], w])) * 0.5 + w * 0.3
    env = np.sin(np.pi * np.arange(n) / n) ** 0.5
    return w / np.sqrt(np.mean(w ** 2)) * 10 ** (db / 20.0) * env


def make_take(shifts_ms=(0, 0, 0), const_ms=0.0, seconds=8.0, noise_db=-70.0, line_amp=(0.3, 0.3, 0.3),
              clip_at=None, seed=3):
    """3 satir x 4 hece; satir k hece j: 0.5 + (k*6 + j)*E8 sn (satir arasi 2 sekizlik bosluk).
    Dondurur (x, words): words = zaman cizelgesi kelimeleri (t0/t1/line) - mock Whisper ciktisi gibi."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    x = rng.standard_normal(n) * 10 ** (noise_db / 20.0)
    words = []
    for k in range(3):
        for j in range(4):
            t = 0.5 + (k * 6 + j) * E8 + (shifts_ms[k] + const_ms) / 1000.0
            ln = 0.16
            a = int(round(t * SR))
            x[a:a + int(ln * SR)] += _syl(int(ln * SR), amp=line_amp[k])
            words.append({"w": f"w{k}{j}", "t0": round(t, 4), "t1": round(t + ln, 4), "line": k})
    if clip_at is not None:
        a = int(clip_at * SR)
        x[a:a + int(0.05 * SR)] = np.clip(x[a:a + int(0.05 * SR)] * 8.0, -1.0, 1.0)
    return x, words


def proj_dict(**kw):
    p = {"id": "", "bpm": BPM, "lyrics": LYRICS, "sections": [{"id": "s1", "name": "Verse 1", "start": 0.0, "end": 60.0}],
         "tracks": [{"id": "beat", "role": "beat", "clips": []}]}
    p.update(kw)
    return p


def test_rhythm_line_shift_measured_within_5ms():
    from app.core import beat_coach
    x, words = make_take(shifts_ms=(0, 40, -30))
    rep = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words, "1/16")
    rh = rep["rhythm"]
    assert rh["ok"] and rh["basis"] == "line"
    u = {v["key"]: v for v in rh["units"]}
    assert abs(u["line:0"]["mean_ms"] - 0.0) <= 5
    assert abs(u["line:1"]["mean_ms"] - 40.0) <= 5 and u["line:1"]["dir"] == "geç"
    assert abs(u["line:2"]["mean_ms"] + 30.0) <= 5 and u["line:2"]["dir"] == "erken"
    assert rh["worst"][0] == "line:1"
    assert not rh["style_offset"]
    assert u["line:1"]["label"] == "Verse 1 · 2. satır"
    tip = next(t for t in rep["tips"] if t["id"] == "rhythm")
    assert "Verse 1 · 2. satır" in tip["text"] and "geç" in tip["text"] and tip["t"] == u["line:1"]["t0"]


def test_constant_offset_reported_as_style():
    from app.core import beat_coach
    x, words = make_take(const_ms=30.0)
    rh = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)["rhythm"]
    assert abs(rh["offset_ms"] - 30.0) <= 5
    assert rh["style_offset"] and "tarz" in rh["note"] and "geride" in rh["note"]
    assert rh["spread_ms"] <= 5
    # sabit kaymada satirlar ofsetten arindirilmis puanla siralanir: oneri cikmaz
    assert all(v["score_ms"] <= 5 for v in rh["units"])


def test_no_words_falls_back_to_bars():
    from app.core import beat_coach
    x, _ = make_take(shifts_ms=(0, 40, 0))
    rep = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, None)
    rh = rep["rhythm"]
    assert rh["basis"] == "bar" and rep["basis"] == "bar"
    assert all(v["kind"] == "bar" and "ölçü" in v["label"] for v in rh["units"])
    assert any("Kelime zamanı yok" in n for n in rep["notes"])
    # satir 2 (1.75 sn ..) olcu 1'de (2.0-4.0 sn: 2. olcu) -> o olcunun sapmasi buyuk
    worst = next(v for v in rh["units"] if v["key"] == rh["worst"][0])
    assert worst["label"].startswith("Verse 1 · ") and worst["mean_ms"] > 15
    assert not rep["breath"]["has_words"] and rep["breath"]["line_ends"] == []


def test_clipping_and_quiet_detection():
    from app.core import beat_coach
    x, words = make_take(line_amp=(0.3, 0.3, 0.04), clip_at=0.55)
    rep = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)
    lv = rep["level"]
    assert lv["clip_count"] >= 1 and abs(lv["clips"][0] - 0.55) < 0.06
    assert lv["status"] == "patlıyor" and lv["peak_db"] > -0.2
    assert lv["quiet"] == ["line:2"]
    assert rep["tips"][0]["id"] == "clip" and "Verse 1 · 1. satır" in rep["tips"][0]["where"]
    assert any(t["id"] == "quiet" and "Verse 1 · 3. satır" in t["text"] for t in rep["tips"])
    # temiz take: patlama yok, oneri kazanci
    x2, w2 = make_take(line_amp=(0.03, 0.03, 0.03))
    lv2 = beat_coach.analyze_take(x2, SR, proj_dict(), 0.0, w2)["level"]
    assert lv2["clip_count"] == 0 and lv2["quiet"] == [] and lv2["gain_db"] >= 4 and lv2["status"] == "kısık"


def _with_breath(where):
    rng = np.random.default_rng(11)
    x, words = make_take(seconds=8.0)
    if where == "mid":     # satir 2'nin 2. ve 3. hecesi arasi 0.25 sn acilir, araya 0.24 sn nefes
        w11 = next(w for w in words if w["w"] == "w11")
        w12 = next(w for w in words if w["w"] == "w12")
        a = int(round(w12["t0"] * SR))
        gap = int(0.25 * SR)
        x = np.concatenate([x[:a], rng.standard_normal(gap) * 10 ** (-70 / 20.0), x[a:]])
        for w in words:
            if w["t0"] >= w12["t0"] - 1e-6:
                w["t0"], w["t1"] = round(w["t0"] + 0.25, 4), round(w["t1"] + 0.25, 4)
        b = int(round((w11["t1"] + 0.05) * SR))
    else:                  # satir 2 ile 3 arasi
        b = int(round((0.5 + (6 + 3) * E8 + 0.2) * SR))
    x[b:b + int(0.24 * SR)] += _breath(int(0.24 * SR), -36, rng)
    return x, words


def test_breath_mid_line_vs_between_lines():
    from app.core import beat_coach
    x, words = _with_breath("mid")
    br = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)["breath"]
    assert br["count"] >= 1 and br["mid_line"] == 1
    e = next(e for e in br["events"] if e["pos"] == "satır ortası")
    assert e["key"] == "line:1" and e["label"] == "Verse 1 · 2. satır"
    x2, w2 = _with_breath("end")
    br2 = beat_coach.analyze_take(x2, SR, proj_dict(), 0.0, w2)["breath"]
    assert br2["count"] >= 1 and br2["mid_line"] == 0
    assert br2["events"][0]["pos"] == "satır başı" and br2["events"][0]["key"] == "line:2"


def test_line_end_energy_drop():
    from app.core import beat_coach
    x, words = make_take()
    # satir 1'in son hecesini 12 dB kis
    w = next(w for w in words if w["w"] == "w03")
    a, b = int(w["t0"] * SR), int(w["t1"] * SR)
    x[a:b] *= 10 ** (-12 / 20)
    rep = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)
    br = rep["breath"]
    e = {r["key"]: r for r in br["line_ends"]}
    assert abs(e["line:0"]["drop_db"] - 12.0) <= 1.5 and e["line:0"]["flag"]
    assert not e["line:1"]["flag"] and br["end_drops"] == ["line:0"]


def test_noise_floor_and_plosive():
    from app.core import beat_coach
    for nd in (-75.0, -45.0):
        x, words = make_take(noise_db=nd)
        rm = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)["room"]
        assert abs(rm["noise_db"] - nd) <= 2.0, (nd, rm["noise_db"])
        assert rm["noise_rating"] == ("iyi" if nd < -60 else "kötü")
        assert rm["plosive_count"] == 0
    x, words = make_take()
    for t in (0.47, 2.22):              # hece onunde 25 ms'lik 50 Hz darbe
        a = int(t * SR)
        n = int(0.025 * SR)
        x[a:a + n] += 0.5 * np.sin(np.pi * np.arange(n) / n) * np.sin(2 * np.pi * 50 * np.arange(n) / SR)
    rep = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)
    assert rep["room"]["plosive_count"] == 2
    assert any(t["id"] == "plosive" for t in rep["tips"])


def test_tips_deterministic_and_ordered():
    from app.core import beat_coach
    x, words = make_take(shifts_ms=(0, 45, 0), line_amp=(0.3, 0.3, 0.04), clip_at=0.55, noise_db=-45.0)
    a = beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words)
    b = beat_coach.analyze_take(x.copy(), SR, proj_dict(), 0.0, [dict(w) for w in words])
    assert a["tips"] == b["tips"] and 1 <= len(a["tips"]) <= 3
    assert [t["id"] for t in a["tips"]] == ["clip", "rhythm", "quiet"]
    pr = [t["prio"] for t in a["tips"]]
    assert pr == sorted(pr, reverse=True)
    for t in a["tips"]:
        assert t["text"] and t["why"] and t["where"]
    for k in ("rhythm", "level", "breath", "room"):
        assert "why" in a[k] and "confidence" in a[k]


# ---------------------------------------------------------------- proje uctan uca
@pytest.fixture()
def P(tmp_path, monkeypatch):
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
    yield tmp_path
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def _project_with_takes(tmp_path, takes):
    """takes: [(dosya adi, x)] -> vocal1'de sirayla eklenmis takeler (ayni konumda, 0 sn)."""
    from app.core import beat_studio
    r = beat_studio.create_project("Koç testi")
    pid = r["project"]["id"]
    pr = beat_studio.load_project(pid)["project"]
    pr.update(bpm=BPM, lyrics=LYRICS, sections=[{"id": "s1", "name": "Verse 1", "start": 0.0, "end": 60.0}])
    beat_studio.save_project(pr)
    ids = []
    for name, x in takes:
        p = tmp_path / name
        beat_studio._write_wav_np(str(p), np.stack([x, x], axis=1).astype("float32"), SR)
        a = beat_studio.add_take_to_track(pid, "vocal1", str(p), label=name, start=0.0)
        assert a["ok"], a
        ids.append(a["project"]["tracks"][1]["clips"][-1]["id"])
    return pid, ids


def _fake_whisper(monkeypatch, table):
    from app.core import beat_words

    def fake(path, prompt, lang, model, on_p, cancel):
        return {"words": [{"w": w["w"], "s": w["t0"], "e": w["t1"], "p": 0.9} for w in table[Path(path).name]],
                "lang": lang}
    monkeypatch.setattr(beat_words, "whisper_available", lambda: True)
    monkeypatch.setattr(beat_words, "run_whisper", fake)


def test_report_saved_history_progress_and_lyrics_unchanged(P, monkeypatch):
    from app.core import beat_coach, beat_studio
    x1, w1 = make_take(shifts_ms=(0, 40, 0), seed=1)
    x2, w2 = make_take(shifts_ms=(0, 15, 0), seed=2)
    pid, (c1, c2) = _project_with_takes(P, [("t1.wav", x1), ("t2.wav", x2)])
    before = beat_studio._proj_file(pid).read_text(encoding="utf-8")
    src1 = (P / "t1.wav").read_bytes()
    # sozler kelimelere (mock Whisper) - kelime yazimi sozdeki gibi
    lw = "bir iki üç dört beş altı yedi sekiz dokuz on onbir oniki".split()
    tab = {"t1.wav": [dict(w, w=lw[i]) for i, w in enumerate(w1)], "t2.wav": [dict(w, w=lw[i]) for i, w in enumerate(w2)]}
    _fake_whisper(monkeypatch, tab)
    r1 = beat_coach.coach_report(pid, c1)
    assert r1["ok"], r1
    rep1 = r1["report"]
    assert rep1["basis"] == "line" and rep1["engine"] == "whisper"
    u1 = {v["key"]: v for v in rep1["rhythm"]["units"]}
    assert abs(u1["line:1"]["mean_ms"] - 40) <= 5
    assert Path(rep1["file"]).is_file() and rep1["progress"]["lines"] == []
    # varsayilan: kanalin en son take'i (c2)
    r2 = beat_coach.coach_report(pid, track_id="vocal1")
    rep2 = r2["report"]
    assert rep2["clip_id"] == c2
    pl = {r["key"]: r for r in rep2["progress"]["lines"]}
    assert pl["line:1"]["before_ms"] == u1["line:1"]["score_ms"] and pl["line:1"]["now_ms"] < pl["line:1"]["before_ms"]
    assert any("ritim sapması" in t and "→" in t for t in rep2["progress"]["text"])
    assert beat_coach.load_report(pid, c2)["clip_id"] == c2
    # metin ve kaynak ses degismez, proje dosyasi yazilmaz
    assert beat_studio._proj_file(pid).read_text(encoding="utf-8") == before
    assert beat_studio.load_project(pid)["project"]["lyrics"] == LYRICS
    assert (P / "t1.wav").read_bytes() == src1


def test_report_without_whisper_uses_time_ranges(P):
    from app.core import beat_coach
    x, _ = make_take(seed=5)
    pid, (c1,) = _project_with_takes(P, [("t.wav", x)])
    rep = beat_coach.coach_report(pid, c1)["report"]
    assert rep["basis"] == "bar" and all(u["kind"] == "bar" for u in rep["rhythm"]["units"])
    assert rep["notes"] and "Whisper" in rep["notes"][0]


def test_api_and_mcp(P, monkeypatch):
    from app.core import beat_mcp_server as M
    x, _ = make_take(clip_at=0.55, seed=6)
    pid, (c1,) = _project_with_takes(P, [("t.wav", x)])

    def call(name, **args):
        r = M.call_tool(name, args)
        assert not r.get("isError"), r
        return json.loads(r["content"][0]["text"])
    r = call("kb_coach", clip_id=c1, pid=pid)
    assert r["ok"] and r["tips"] and r["tips"][0]["id"] == "clip" and "summary" in r and r["clip_id"] == c1
    last = call("kb_coach", action="last", pid=pid)
    assert last["ok"] and last["report"]["clip_id"] == c1
    assert M.call_tool("kb_coach", {"action": "last", "clip_id": "c_yok", "pid": pid}).get("isError")
    assert "kb_coach" in M.TOOLS and len(M.TOOLS) >= 98          # B8a: +4 (102)
    from app.ui.api import Api
    assert "beat_coach_report" in Api.JOB_METHODS
    a = Api.__new__(Api)
    rr = a.beat_coach_report(pid, c1)
    assert rr["ok"] and rr["report"]["clip_id"] == c1 and "onsets" not in rr["report"]["rhythm"]
    g = a.beat_coach_get(pid, c1)
    assert g["ok"] and g["report"]["clip_id"] == c1


def test_ui_wiring_and_render_in_node(tmp_path):
    html = (WEB / "beat.html").read_text("utf-8")
    assert '<script src="beat-coach.js"></script>' in html and html.index("beat-coach.js") < html.index('src="beat.js"')
    assert 'id="coachAuto"' in html and 'id="coachBtn"' in html
    bj = (WEB / "beat.js").read_text("utf-8")
    assert "COACH?.afterRecording(PROJ.id, top, plan.tid)" in bj and "COACH?.onProject()" in bj
    cj = (WEB / "beat-coach.js").read_text("utf-8")
    assert "beat_coach_report" in cj and "kb.coach.auto" in cj and "setPlayhead" in cj
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    for f in ("beat-coach.js", "beat.js"):
        r = subprocess.run([node, "--check", str(WEB / f)], capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
    # gercek rapor -> kart + panel HTML'i (sahte DOM; sablon hatasi / tanimsiz alan patlamasin)
    from app.core import beat_coach
    x, words = make_take(shifts_ms=(0, 40, 0), line_amp=(0.3, 0.3, 0.04), clip_at=0.55)
    rep = beat_coach.strip_for_ui(beat_coach.analyze_take(x, SR, proj_dict(), 0.0, words))
    rep.update(take_label="PC Mic Take 1", track_name="Ana Vokal", clip_id="c_1",
               progress={"text": ["Take geneli ritim sapması 38 → 21 ms"], "lines": [], "overall": {}})
    (tmp_path / "rep.json").write_text(json.dumps(rep, ensure_ascii=False), "utf-8")
    js = r"""
const fs=require('fs');
function El(){ this.children=[]; this.style={}; this.dataset={}; this.hidden=false; this._h='';
  this.setAttribute=()=>{}; this.appendChild=(c)=>this.children.push(c);
  this.querySelector=()=>new El(); this.querySelectorAll=()=>[]; this.offsetWidth=560; }
Object.defineProperty(El.prototype,'innerHTML',{get(){return this._h;},set(v){this._h=v;}});
global.document={body:new El(),createElement:()=>new El()};
global.window={innerWidth:1600,innerHeight:900}; global.localStorage={getItem:()=>null,setItem:()=>{}};
require(process.argv[2]);
const rep=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
let status='';
const C=window.BeatCoach.create({api:()=>null,getProj:()=>null,TL:()=>null,runJob:async()=>({ok:true,report:rep}),setStatus:(t)=>{status=t;}});
(async()=>{ await C.afterRecording('p1','c_1','vocal1'); C.openPanel(rep);
  const card=document.body.children[0]._h;
  console.log(JSON.stringify({card, auto: window.BeatCoach.autoOn(), n: document.body.children.length}));})();
"""
    (tmp_path / "t.js").write_text(js, "utf-8")
    r = subprocess.run([node, str(tmp_path / "t.js"), str(WEB / "beat-coach.js"), str(tmp_path / "rep.json")],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["auto"] is True and out["n"] == 2
    for t in rep["tips"]:
        assert t["text"].replace("'", "&#39;").split("(")[0] in out["card"]
    assert "38 → 21 ms" in out["card"] and 'data-t="' in out["card"]


def test_rhythm_random_onsets_not_locked():
    """Izgaraya oturmayan (rastgele) baslangiclar: kilit yok, guven duser, ritim onerisi uretilmez."""
    import numpy as np
    from app.core import beat_coach as C, beat_analysis
    rng = np.random.default_rng(3)
    proj = {"bpm": 90.0, "tracks": [], "sections": [{"id": "s", "name": "Verse", "start": 0.0, "end": 60.0}]}
    sr = beat_analysis.SR
    times = np.sort(rng.uniform(1.0, 29.0, 70))
    m = np.zeros(int(30 * sr), dtype="float32")
    for t in times:
        i = int(t * sr); n = int(0.06 * sr)
        m[i:i + n] += (0.5 * np.sin(2 * np.pi * 220 * np.arange(n) / sr) * np.exp(-np.arange(n) / (0.02 * sr))).astype("float32")
    r = C.analyze_rhythm(m, sr, proj, 0.0, None, "1/16")
    assert r["ok"] and r["locked"] is False and r["confidence"] <= 0.25
    assert "rastgele" in r["note"]

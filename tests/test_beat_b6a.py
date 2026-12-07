"""Kami Beat B6a: parca parca onizleme (birlesim == tek render, onbellek, superseded, NORESET tek parca, arayuz
dongusu), klibi kanallar arasi tasima (move_to_track) ve bolum kenari surukleme (set_section_edge) + API/MCP kaydi."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SR = 48000


# ================================================================ ortak
@pytest.fixture()
def bs(tmp_path, monkeypatch):
    from app.core import beat_fx, beat_studio
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "_PREVIEW_SRC", {})
    monkeypatch.setattr(beat_studio, "_PREVIEW_GEN", {})
    beat_fx.POOL.clear()
    yield beat_studio
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)
    beat_fx.POOL.clear()


def _signal(sec: float, seed: int = 1):
    t = np.arange(int(sec * SR)) / SR
    rng = np.random.default_rng(seed)
    x = 0.3 * np.sin(2 * np.pi * 220 * t) * (t % 0.5 < 0.2) + 0.04 * rng.standard_normal(len(t))
    return np.stack([x, 0.9 * x], 1).astype("float32")


def _write(path: Path, data) -> str:
    import soundfile as sf
    sf.write(str(path), data, SR, subtype="FLOAT")
    return str(path)


def _clip(cid, path, start, src_in, src_out, **kw):
    c = {"id": cid, "take_id": "t_" + cid, "path": path, "start": start, "src_in": src_in, "src_out": src_out,
         "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "muted": False}
    c.update(kw)
    return c


def _read(path):
    import soundfile as sf
    d, sr = sf.read(str(path), dtype="float32", always_2d=True)
    assert sr == SR
    return d


def _chunks(bs, tr, start, dur, ctx, **kw):
    out = []
    for i in range(32):
        r = bs.preview_render("", tr["id"], start, dur, "", tr, {}, SR, ctx, chunk=i, **kw)
        assert r["ok"], r
        out.append(r)
        if r.get("final") or r.get("full"):
            break
    return out


def _db(x) -> float:
    return 20 * np.log10(float(np.max(np.abs(x))) + 1e-30)


# ================================================================ 1) parca parca onizleme
def test_chunk_plan_grows_and_covers_window(bs):
    p = bs.preview_chunks(5.0, 20.0)
    assert p[0] == (5.0, 7.0)                                  # ilk parca kisa (2 sn)
    assert [round(b - a, 6) for a, b in p] == [2.0, 4.0, 9.0]   # 2x buyur, kisa kalan sonuncuya katilir
    for (a0, b0), (a1, _b1) in zip(p, p[1:]):
        assert b0 == a1                                         # bosluk / ortusme yok
    assert p[-1][1] == 20.0
    assert bs.preview_chunks(0.0, 2.5) == [(0.0, 2.5)]          # kisa pencere tek parca
    p2 = bs.preview_chunks(0.0, 120.0)
    assert p2[0] == (0.0, 2.0) and p2[-1][1] == 120.0 and len(p2) <= 7


def _chain_track(path, fx):
    return {"id": "v", "role": "vocal", "fx": fx, "clips": [_clip("a", path, 0.0, 0.0, 24.0)]}


def test_chunks_concat_equal_single_render_pedalboard(bs, tmp_path):
    """Yerlesik pedalboard zinciri (kompresor + chorus LFO + geri beslemeli delay + uzun reverb + limiter):
    parcalarin birlesimi tek seferlik render ile ornek ornek ayni (esik -60 dBFS)."""
    pytest.importorskip("pedalboard")
    from app.core import beat_fx
    assert beat_fx.available()["pedalboard"]
    p = _write(tmp_path / "v.wav", _signal(24.0))
    fx = [{"type": "highpass", "cutoff_hz": 90}, {"type": "compressor", "threshold_db": -20, "ratio": 4},
          {"type": "chorus"}, {"type": "delay", "delay_seconds": 0.375, "feedback": 0.6, "mix": 0.35},
          {"type": "reverb", "room_size": 0.9, "wet_level": 0.35}, {"type": "limiter"}]
    tr = _chain_track(p, fx)
    ctx = {"tracks": [], "buses": [], "bpm": 120}
    data, _ = bs.render_track_preview(tr, ctx, 4.0, 19.0, SR, {})      # dogrudan tek render (onbellek yok)
    rs = _chunks(bs, tr, 4.0, 15.0, ctx)
    assert [r["index"] for r in rs] == [0, 1, 2] and rs[-1]["final"] and rs[0]["count"] == 3
    assert rs[0]["t0"] == 4.0 and rs[0]["t1"] == 6.0 and rs[0]["win_t0"] == 4.0 and rs[0]["win_t1"] == 19.0
    cat = np.concatenate([_read(r["path"]) for r in rs])
    assert len(cat) == len(data) == 15 * SR
    assert _db(cat - data) <= -60.0, _db(cat - data)                   # dosya (24 bit) - kayan nokta
    full = _read(Path(rs[0]["path"]).parent / f"{rs[0]['key']}.wav")    # son parca tam dosyayi da yazdi
    assert _db(cat - full) <= -120.0
    # parca sinirlarinda tik yok: ek yerindeki ornek farki tek render'daki komsu farkla ayni
    for r in rs[:-1]:
        k = int(round((r["t1"] - 4.0) * SR))
        assert abs(float(np.max(np.abs(cat[k] - cat[k - 1]))) - float(np.max(np.abs(data[k] - data[k - 1])))) < 1e-4


def test_chunks_concat_equal_single_render_numpy(bs, tmp_path, monkeypatch):
    """pedalboard'suz yerlesik numpy yolu (gain + geri beslemeli delay + limiter): ayni esik."""
    from app.core import beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    assert not beat_fx.available()["pedalboard"]
    p = _write(tmp_path / "v.wav", _signal(20.0, seed=3))
    fx = [{"type": "gain", "gain_db": 3.0}, {"type": "delay", "delay_seconds": 0.3, "feedback": 0.5, "mix": 0.4},
          {"type": "limiter"}]
    tr = _chain_track(p, fx)
    ctx = {"tracks": [], "buses": [], "bpm": 120}
    data, _ = bs.render_track_preview(tr, ctx, 2.5, 13.5, SR, {})
    rs = _chunks(bs, tr, 2.5, 11.0, ctx)
    assert len(rs) == 3 and rs[-1]["final"] and rs[0]["engine"] == "numpy"
    cat = np.concatenate([_read(r["path"]) for r in rs])
    assert len(cat) == len(data)
    assert _db(cat - data) <= -60.0


def test_chunks_with_bus_send_and_clip_tail(bs, tmp_path, monkeypatch):
    """send'li kanal (bus donusu ayri dosya) + kuyruklu klip efekti: ana ve bus parcalari tek render ile ayni."""
    from app.core import beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    p = _write(tmp_path / "v.wav", _signal(14.0, seed=5))
    buses = [{"id": "delay", "name": "Delay", "volume_db": -1.0, "mute": False,
              "fx": [{"type": "delay", "delay_seconds": 0.25, "feedback": 0.4, "mix": 1.0}]}]
    tr = {"id": "v", "role": "vocal", "fx": [{"type": "gain", "gain_db": -2.0}], "sends": {"delay": -4.0},
          "clips": [_clip("a", p, 0.0, 0.0, 6.0),
                    _clip("b", p, 6.5, 6.0, 12.0, fx=[{"type": "delay", "delay_seconds": 0.2, "feedback": 0.5, "mix": 0.5}],
                          tail_sec=2.0)]}
    ctx = {"tracks": [], "buses": buses, "bpm": 120}
    main, bus = bs.render_track_preview(tr, ctx, 1.0, 13.0, SR, {})
    rs = _chunks(bs, tr, 1.0, 12.0, ctx)
    assert len(rs) == 3 and all(r.get("bus_path") for r in rs)
    cm = np.concatenate([_read(r["path"]) for r in rs])
    cb = np.concatenate([_read(r["bus_path"]) for r in rs])
    assert _db(cm - main) <= -60.0 and _db(cb - bus) <= -60.0


def test_chunk_cache_and_full_reuse(bs, tmp_path, monkeypatch):
    from app.core import beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    p = _write(tmp_path / "v.wav", _signal(20.0))
    tr = _chain_track(p, [{"type": "delay", "delay_seconds": 0.3, "feedback": 0.3, "mix": 0.3}])
    ctx = {"tracks": [], "buses": [], "bpm": 120}
    r0 = bs.preview_render("", "v", 3.0, 15.0, "", tr, {}, SR, ctx, chunk=0)
    assert not r0["cached"] and r0["index"] == 0 and not r0["final"]
    r0b = bs.preview_render("", "v", 3.0, 15.0, "", tr, {}, SR, ctx, chunk=0)
    assert r0b["cached"] and r0b["path"] == r0["path"]                  # ayni parca tekrar: onbellekten
    rs = _chunks(bs, tr, 3.0, 15.0, ctx)
    assert rs[0]["cached"] and not rs[-1]["cached"]
    # tam pencere artik onbellekte: hangi parca istenirse istensin tamami doner; parcasiz istek de onbellekten
    rf = bs.preview_render("", "v", 3.0, 15.0, "", tr, {}, SR, ctx, chunk=0)
    assert rf["full"] and rf["final"] and rf["cached"] and rf["t0"] == 3.0 and rf["t1"] == 18.0
    whole = bs.preview_render("", "v", 3.0, 15.0, "", tr, {}, SR, ctx)
    assert whole["cached"] and whole["path"] == rf["path"] and whole["key"] == r0["key"]
    assert len(_read(whole["path"])) == 15 * SR
    # zincir degisince anahtar degisir (eski parcalar kullanilmaz)
    tr["fx"][0]["mix"] = 0.5
    r2 = bs.preview_render("", "v", 3.0, 15.0, "", tr, {}, SR, ctx, chunk=0)
    assert r2["key"] != r0["key"] and not r2["cached"]
    # efektsiz kanal: parcali istekte de 'dry'
    tr2 = _chain_track(p, [])
    assert bs.preview_render("", "v", 3.0, 15.0, "", tr2, {}, SR, ctx, chunk=0)["dry"]


def test_noreset_chain_uses_single_chunk(bs, tmp_path, monkeypatch):
    """Sifirlanamayan VST'li zincir (her cagrida kuyruk bosaltma) parcalanmaz: tek parca = eski davranis."""
    from app.core import beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    monkeypatch.setattr(beat_fx, "NORESET", {"C:/VST3/MDelay.vst3"})
    p = _write(tmp_path / "v.wav", _signal(20.0))
    tr = _chain_track(p, [{"type": "gain", "gain_db": -1.0},
                          {"type": "vst3", "path": "C:/VST3/MDelay.vst3", "name": "MDelay", "params": {}}])
    assert bs._chain_uses_noreset(tr, {"tracks": [], "buses": []})
    r = bs.preview_render("", "v", 0.0, 15.0, "", tr, {}, SR, {"tracks": [], "buses": [], "bpm": 120}, chunk=0)
    assert r["ok"] and r["count"] == 1 and r["final"] and r["t0"] == 0.0 and r["t1"] == 15.0


def test_chunk_superseded_by_newer_request(bs, tmp_path, monkeypatch):
    """Sirada bekleyen eski parca istegi, ayni kanala daha yeni istek gelince islenmeden 'superseded' doner."""
    from app.core import beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    p = _write(tmp_path / "v.wav", _signal(20.0))
    tr = _chain_track(p, [{"type": "gain", "gain_db": -1.0}])
    ctx = {"tracks": [], "buses": [], "bpm": 120}
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(bs, "_PREVIEW_SEM", sem)
    sem.acquire()                                    # render yuvasi dolu: istekler sirada bekler
    res: dict[str, dict] = {}

    def go(name, start, chunk):
        res[name] = bs.preview_render("P", "v", start, 15.0, "", tr, {}, SR, ctx, chunk=chunk)
    a = threading.Thread(target=go, args=("old", 0.0, 1))
    a.start()
    for _ in range(200):
        if bs._PREVIEW_GEN.get(("P", "v")) == 1:
            break
        time.sleep(0.01)
    b = threading.Thread(target=go, args=("new", 7.0, 0))
    b.start()
    for _ in range(200):
        if bs._PREVIEW_GEN.get(("P", "v")) == 2:
            break
        time.sleep(0.01)
    sem.release()
    a.join(10)
    b.join(10)
    assert res["old"] == {"ok": False, "error": "superseded"}
    assert res["new"]["ok"] and res["new"]["index"] == 0 and res["new"]["t0"] == 7.0


def test_api_preview_render_passes_chunk(bs, tmp_path, monkeypatch):
    from app.ui.api import Api
    seen = {}

    def fake(pid, tid, start, dur, clip_id, track, loop, ctx=None, chunk=-1):
        seen.update(pid=pid, chunk=chunk)
        return {"ok": True}
    monkeypatch.setattr(bs, "preview_render", fake)
    api = Api.__new__(Api)
    assert Api.beat_preview_render(api, "p", "v", 1.0, 15.0, "", {"id": "v"}, {}, {}, 2)["ok"]
    assert seen == {"pid": "p", "chunk": 2}
    Api.beat_preview_render(api, "p", "v", 1.0, 15.0)
    assert seen["chunk"] == -1


_FX_RUNNER = r"""
global.window = global;
class AB {
  constructor(o) { this.length = o.length; this.numberOfChannels = o.numberOfChannels; this.sampleRate = o.sampleRate;
                   this.ch = [...Array(o.numberOfChannels)].map(() => new Float32Array(o.length)); }
  getChannelData(c) { return this.ch[c]; }
  copyToChannel(src, c, off) { this.ch[c].set(src, off); }
}
global.AudioBuffer = AB;
const FILES = {};
global.OfflineAudioContext = class { constructor(c, l, sr) { this.sr = sr; }
  async decodeAudioData(data) { const d = JSON.parse(Buffer.from(data).toString());
    const b = new AB({ length: d.n, numberOfChannels: 2, sampleRate: this.sr }); b.ch[0].fill(d.v); b.ch[1].fill(-d.v); return b; } };
global.fetch = async (url) => ({ arrayBuffer: async () => Buffer.from(JSON.stringify(FILES[url])) });
global.localStorage = { getItem: () => null, setItem() {} };
global.setInterval = () => 0;
require(process.argv[2]);
const F = window.BeatFx;
const SR = 1000;
const plan = [[5, 7], [7, 11], [11, 20]];
plan.forEach(([a, b], i) => { FILES["f" + i] = { n: (b - a) * SR, v: i + 1 }; });
const calls = [], states = [], reqs = [];
let ph = 5.25;
const P = { id: "p", buses: [], tracks: [{ id: "v", fx: [{ type: "reverb" }], clips: [{ id: "a", path: "x", start: 0, src_in: 0, src_out: 30 }] }] };
const T = { getPlayhead: () => ph, wetInfo: () => ({}), hasWet: () => calls.length > 0, getCleanAB: () => "clean",
            isPlaying: () => false, loopRegion: () => null,
            setWet: (id, w) => calls.push({ id, t0: w.t0, t1: w.t1, len: w.buf.length, sr: w.buf.sampleRate,
                                             v: [...new Set(Array.from(w.buf.getChannelData(0)))] }) };
const api = {
  beat_media_url: async (p) => ({ ok: true, url: p }),
  beat_preview_render: async (pid, id, start, dur, clip, tr, loop, ctx, k) => {
    reqs.push([start, dur, k]);
    await new Promise((r) => setTimeout(r, 5));
    const [a, b] = plan[k];
    return { ok: true, path: "f" + k, sr: SR, t0: a, t1: b, win_t0: 5, win_t1: 20, index: k, count: 3, final: k === 2 };
  },
};
const pv = F.createPreview({ api: () => api, tl: () => T, getProj: () => P, selTid: () => "v", onState: (s) => states.push(s.text) });
pv.refresh(true);
setTimeout(() => process.stdout.write(JSON.stringify({ calls, states, reqs })), 300);
"""


def test_ui_chunk_loop_appends_wet_buffer(tmp_path):
    """Arayuz (beat-fx.js createPreview): parcalar sirayla istenir, islak tampon her parcada uzar (ayni t0),
    gosterge kalan parcayi yazar, son parcada mesgul biter."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    run = tmp_path / "run.js"
    run.write_text(_FX_RUNNER, encoding="utf-8")
    p = subprocess.run([node, str(run), str(ROOT / "app/ui/web/beat-fx.js")], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert [r[2] for r in out["reqs"]] == [0, 1, 2] and all(r[0] == 5.0 and r[1] == 15 for r in out["reqs"])
    calls = out["calls"]
    assert [(c["t0"], c["t1"], c["len"]) for c in calls] == [(5, 7, 2000), (5, 11, 6000), (5, 20, 15000)]
    assert calls[-1]["v"] == [1, 2, 3] and all(c["sr"] == 1000 for c in calls)   # dosyanin kendi hizinda, sirali
    assert any("1/3" in s for s in out["states"]) and any("2/3" in s for s in out["states"])
    assert out["states"][-1] == "Önizleme: efektli"


def test_js_syntax_b6a():
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    for name in ("beat-fx.js", "beat-clips.js", "beat-transport.js", "beat-timeline.js", "beat.js"):
        p = subprocess.run([node, "--check", str(ROOT / "app/ui/web" / name)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert p.returncode == 0, f"{name}: {p.stderr}"


# ================================================================ 2) klibi kanallar arasi tasima
def _mv_proj():
    fx = [{"type": "reverb", "room_size": 0.4}]
    vocal = {"id": "vocal1", "name": "Ana Vokal", "role": "vocal",
             "takes": [{"id": "t_a", "label": "Take A"}, {"id": "t_s1", "label": "S1"}, {"id": "t_s2", "label": "S2"}],
             "words_manual": [{"id": "m1", "path": "/r/a.wav", "li": 0, "f": "", "s": 0.4},
                              {"id": "m2", "path": "/r/s.wav", "li": 1, "f": "", "s": 1.0}],
             "clips": [_clip("a", "/r/a.wav", 2.0, 0.0, 3.0, take_id="t_a", fx=fx, fade_in=0.1, fade_out=0.3,
                             gain_db=-2.5, pan=0.3, tail_sec=1.0),
                       _clip("s1", "/r/s.wav", 6.0, 0.0, 2.0, take_id="t_s1", stack_id="s_x", stack_active=False),
                       _clip("s2", "/r/s2.wav", 6.0, 1.0, 3.0, take_id="t_s2", stack_id="s_x", stack_active=True,
                             comp=[{"s0": 6.0, "s1": 6.8, "clip": "s1", "take": "t_s1"},
                                   {"s0": 6.8, "s1": 8.0, "clip": "s2", "take": "t_s2"}]),
                       _clip("b", "/r/a.wav", 9.0, 3.0, 4.0, take_id="t_a")]}
    adlib = {"id": "adlib", "name": "Adlib", "role": "vocal", "takes": [],
             "clips": [_clip("z", "/r/z.wav", 2.5, 0.0, 1.0, take_id="t_z")]}
    beat = {"id": "beat", "name": "Beat", "role": "beat", "clips": []}
    return {"id": "p", "bpm": 120, "tracks": [beat, vocal, adlib]}


def _tr(proj, tid):
    return next(t for t in proj["tracks"] if t["id"] == tid)


def test_move_to_track_single_clip_keeps_fx_fades_gain(bs):
    from app.core import beat_clips as bc
    P = _mv_proj()
    before = json.dumps(P, sort_keys=True)
    r = bc.move_to_track(P, "a", "vocal1", "adlib", 3.1)
    assert json.dumps(P, sort_keys=True) == before                      # girdi degismez
    assert r["ok"] and r["moved"] == ["a"] and r["from"] == "vocal1" and r["track"] == "adlib" and r["start"] == 3.1
    Q = r["project"]
    v, ad = _tr(Q, "vocal1"), _tr(Q, "adlib")
    assert "a" not in [c["id"] for c in v["clips"]]
    m = next(c for c in ad["clips"] if c["id"] == "a")
    src = next(c for c in P["tracks"][1]["clips"] if c["id"] == "a")
    for k in ("fx", "fade_in", "fade_out", "gain_db", "pan", "tail_sec", "src_in", "src_out", "path", "take_id"):
        assert m[k] == src[k], k
    assert m["start"] == 3.1
    # cakisma kurali move ile ayni: hedefteki 'z' (2.5-3.5) ile ust uste biner, ikisi de kalir
    z = next(c for c in ad["clips"] if c["id"] == "z")
    assert bc.overlaps(m, z) and len(ad["clips"]) == 2
    assert {"id": "t_a", "label": "Take A"} in ad["takes"]               # take etiketi hedefe
    # elle kelime zamani: kaynakta ayni dosyayi kullanan 'b' kaldigi icin kaynakta da durur, hedefe kopyalanir
    assert [mk["id"] for mk in ad["words_manual"]] == ["m1"]
    assert [mk["id"] for mk in v["words_manual"]] == ["m1", "m2"]
    # 'b' de tasininca dosya kaynakta kullanilmaz -> isaret kaynaktan cikar, hedefte tek kalir
    r2 = bc.move_to_track(Q, "b", "", "adlib")
    assert r2["start"] == 9.0
    assert [mk["id"] for mk in _tr(r2["project"], "vocal1")["words_manual"]] == ["m2"]
    assert [mk["id"] for mk in _tr(r2["project"], "adlib")["words_manual"]] == ["m1"]
    # diger kanallar ayni nesne (dokunulmaz)
    assert r["project"]["tracks"][0] is P["tracks"][0]


def test_move_to_track_whole_stack_and_single_member(bs):
    from app.core import beat_clips as bc
    P = _mv_proj()
    r = bc.move_to_track(P, "s1", "vocal1", "adlib", 7.0)                # uye tasinirsa tum deste
    assert r["ok"] and sorted(r["moved"]) == ["s1", "s2"]
    ad = _tr(r["project"], "adlib")
    mem = [c for c in ad["clips"] if c.get("stack_id") == "s_x"]
    assert [c["id"] for c in mem] == ["s1", "s2"] and all(c["start"] == 7.0 for c in mem)
    assert bc.stack_active_id(ad["clips"], "s_x") == "s2"                # aktif uye korunur
    assert next(c for c in mem if c["id"] == "s2")["comp"][0]["clip"] == "s1"   # comp bozulmaz
    assert not any(c.get("stack_id") for c in _tr(r["project"], "vocal1")["clips"])
    assert [mk["id"] for mk in ad["words_manual"]] == ["m2"]             # destenin dosyasinin kelime isareti
    # tekli: once desteden ayrilir; kalan tek uye destesiz olur, comp'tan tasinan take'e bakan parca silinir
    r2 = bc.move_to_track(P, "s1", "vocal1", "adlib", None, None, True)
    assert r2["moved"] == ["s1"]
    v = _tr(r2["project"], "vocal1")
    s2 = next(c for c in v["clips"] if c["id"] == "s2")
    assert "stack_id" not in s2 and [g["clip"] for g in s2.get("comp", [])] == ["s2"]
    m = next(c for c in _tr(r2["project"], "adlib")["clips"] if c["id"] == "s1")
    assert "stack_id" not in m and "stack_active" not in m and m["start"] == 6.0
    # 3 uyeli destede tekli tasima: aktif uye tasinirsa kalan son uye aktif olur, deste surer
    P3 = _mv_proj()
    vv = _tr(P3, "vocal1")
    vv["clips"].append(_clip("s3", "/r/s3.wav", 6.0, 0.0, 2.0, take_id="t_s3", stack_id="s_x", stack_active=False))
    r3 = bc.move_to_track(P3, "s2", "vocal1", "beat", None, None, True)
    v3 = _tr(r3["project"], "vocal1")
    assert bc.stack_active_id(v3["clips"], "s_x") == "s3" and len(bc.stack_members(v3["clips"], "s_x")) == 2


def test_move_to_track_snap_bounds_errors_same_track(bs):
    from app.core import beat_clips as bc
    P = _mv_proj()
    r = bc.move_to_track(P, "a", "vocal1", "adlib", 2.9, {"bpm": 120, "division": 4})   # 1/4 = 0.5 sn izgara
    assert r["start"] == 3.0
    r = bc.move_to_track(P, "s1", "vocal1", "adlib", -4.0)                # 0'in altina inmez
    assert r["start"] == 0.0
    assert bc.move_to_track(P, "nope", "", "adlib")["error"] == "clip_not_found"
    assert bc.move_to_track(P, "a", "vocal1", "yok")["error"] == "target_not_found"
    assert bc.move_to_track(P, "a", "yok", "adlib")["error"] == "track_not_found"
    r = bc.move_to_track(P, "a", "vocal1", "vocal1", 4.0)                 # ayni kanal = move
    v = _tr(r["project"], "vocal1")
    assert [c["id"] for c in v["clips"]] == ["a", "s1", "s2", "b"] and v["clips"][0]["start"] == 4.0


def test_move_to_track_render_identical(bs, tmp_path, monkeypatch):
    """Tasinan klip hedef kanalda ayni sesi verir (klip fx + zarf + kazanc klipte gider)."""
    from app.core import beat_clips as bc, beat_fx
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    p = _write(tmp_path / "a.wav", _signal(4.0))
    P = {"id": "p", "bpm": 120, "tracks": [
        {"id": "v", "fx": [], "clips": [_clip("a", p, 1.0, 0.0, 3.0, gain_db=-3, fade_in=0.2, fade_out=0.4,
                                              fx=[{"type": "delay", "delay_seconds": 0.2, "feedback": 0.3, "mix": 0.4}])]},
        {"id": "w", "fx": [], "clips": []}]}
    before = bs.render_track_audio(P["tracks"][0], SR, {})
    Q = bc.move_to_track(P, "a", "v", "w")["project"]
    after = bs.render_track_audio(Q["tracks"][1], SR, {})
    assert len(before) == len(after) and np.max(np.abs(before - after)) < 1e-7
    assert len(bs.render_track_audio(Q["tracks"][0], SR, {})) == 0


_MV_RUNNER = r"""
global.window = {};
require(process.argv[2]);
const B = window.BeatClips;
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((a) => B.moveToTrack(...a));
process.stdout.write(JSON.stringify(out));
"""


def test_move_to_track_js_python_equivalence(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    from app.core import beat_clips as bc
    P = _mv_proj()
    cases = [[P, "a", "vocal1", "adlib", 3.1, None, False], [P, "s1", "vocal1", "adlib", 7.0, None, False],
             [P, "s1", "vocal1", "adlib", None, None, True], [P, "a", "vocal1", "adlib", 2.9, {"bpm": 120, "division": 4}, False],
             [P, "b", "", "beat", -2.0, None, False], [P, "s2", "vocal1", "vocal1", 5.5, None, False],
             [P, "a", "vocal1", "yok", None, None, False], [P, "q", "", "adlib", None, None, False],
             [P, "s2", "vocal1", "beat", 0.123456789, {"bpm": 93.5, "division": 16}, True]]
    run = tmp_path / "mv.js"
    run.write_text(_MV_RUNNER, encoding="utf-8")
    p = subprocess.run([node, str(run), str(ROOT / "app/ui/web/beat-clips.js")], input=json.dumps(cases),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr
    js = json.loads(p.stdout)
    py = json.loads(json.dumps([bc.move_to_track(*c) for c in cases]))
    for c, a, b in zip(cases, py, js):
        assert a == b, f"{c[1:]}: py={a} js={b}"


def test_timeline_has_cross_track_drag_and_menu():
    src = (ROOT / "app/ui/web/beat-timeline.js").read_text(encoding="utf-8")
    assert "dragLaneTarget(D, ev)" in src and "kb-drop-target" in src and "BC.moveToTrack(" in src
    assert 'data-act="totrack"' in src and 'data-act="mvto"' in src
    assert "Kanala taşı: ${trackName(toLane)}" in src and "opts.commitFrom(label, D.before)" in src
    css = (ROOT / "app/ui/web/beat.css").read_text(encoding="utf-8")
    assert ".kb-tl-lane.kb-drop-target" in css


# ================================================================ MCP / API kaydi
@pytest.fixture()
def M(tmp_path, monkeypatch):
    from app.core import beat_fx, beat_mcp_server, beat_studio, beat_style, beat_words
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": []})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    monkeypatch.setattr(beat_words, "words_dir", lambda: (tmp_path / "words").mkdir(exist_ok=True) or tmp_path / "words")
    monkeypatch.setattr(beat_words, "whisper_available", lambda: False)
    from app.core.settings import Settings
    monkeypatch.setattr(beat_mcp_server, "_settings", lambda: Settings(tmp_path / "settings.json"))
    if hasattr(beat_mcp_server._plugins, "_c"):
        monkeypatch.delattr(beat_mcp_server._plugins, "_c")
    yield beat_mcp_server
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def _call(M, tool, **args):
    r = M.call_tool(tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{tool}: {txt}"
    return json.loads(txt)


def _mcp_proj(M, tmp_path):
    a = _write(tmp_path / "a.wav", _signal(3.0, seed=7))
    b = _write(tmp_path / "b.wav", _signal(3.0, seed=8))
    pid = _call(M, "kb_new", name="B6a", bpm=120)["pid"]
    c1 = _call(M, "kb_add_audio", path=a, track="vocal1", start=2.0)["clip_id"]
    c2 = _call(M, "kb_add_audio", path=b, track="vocal1", stack_with=c1)["clip_id"]
    return pid, c1, c2


def test_mcp_clip_move_to_track_stack_single_and_undo(M, tmp_path):
    pid, c1, c2 = _mcp_proj(M, tmp_path)
    r = _call(M, "kb_clip_move", clip_id=c1, track="adlib", start=4.1, snap=4)
    assert r["track"] == "adlib" and r["start"] == 4.0 and sorted(r["moved"]) == sorted([c1, c2])
    P = M.load(pid)
    ad = _tr(P, "adlib")
    assert {c["id"] for c in ad["clips"]} == {c1, c2} and not _tr(P, "vocal1")["clips"]
    assert len({c["stack_id"] for c in ad["clips"]}) == 1
    _call(M, "kb_undo", force=True)
    P = M.load(pid)
    assert {c["id"] for c in _tr(P, "vocal1")["clips"]} == {c1, c2} and not _tr(P, "adlib")["clips"]
    r = _call(M, "kb_clip_move", clip_id=c2, track="adlib", single=True)
    assert r["moved"] == [c2]
    P = M.load(pid)
    assert [c["id"] for c in _tr(P, "vocal1")["clips"]] == [c1] and "stack_id" not in _tr(P, "vocal1")["clips"][0]
    assert "single" in M.TOOLS["kb_clip_move"]["schema"]["inputSchema"]["properties"]


def test_api_move_clip_to_track(M, tmp_path):
    from app.ui.api import Api
    pid, c1, _c2 = _mcp_proj(M, tmp_path)
    api = Api.__new__(Api)
    r = Api.beat_move_clip_to_track(api, pid, c1, "beat", 6.0, 0, True)
    assert r["ok"] and r["track"] == "beat" and r["moved"] == [c1] and r["start"] == 6.0
    assert [c["id"] for c in _tr(r["project"], "beat")["clips"]] == [c1]
    bad = Api.beat_move_clip_to_track(api, pid, c1, "olmayan")
    assert not bad["ok"] and bad["error"]
    assert "beat_move_clip_to_track" in Api.JOB_METHODS


# ================================================================ 3) bolum kenari surukleme
def _secs():
    # 120 BPM -> 1 olcu = 2 sn
    return [{"id": "a", "name": "Intro", "start": 0.0, "end": 8.0}, {"id": "b", "name": "Verse", "start": 8.0, "end": 24.0},
            {"id": "c", "name": "Nakarat", "start": 24.0, "end": 32.0}, {"id": "d", "name": "Outro", "start": 34.0, "end": 40.0}]


def test_section_edge_shared_neighbor_moves_together():
    from app.core import beat_sections as S
    sc = _secs()
    before = json.dumps(sc)
    r = S.set_section_edge(sc, "b", "start", 10.3, 120)
    assert json.dumps(sc) == before                                     # girdi degismez
    assert r["ok"] and r["t"] == 10.0 and r["moved"] == ["b", "a"]
    a, b = r["sections"][0], r["sections"][1]
    assert a["end"] == b["start"] == 10.0                               # bosluk / ortusme yok
    r = S.set_section_edge(sc, "b", "end", 27.1, 120)                   # 'c' ile ortak: birlikte
    assert r["t"] == 28.0 and r["sections"][1]["end"] == r["sections"][2]["start"] == 28.0 and r["moved"] == ["b", "c"]
    r = S.set_section_edge(sc, "a", "end", 3.0, 120)                    # a'nin sonu = b'nin basi
    assert r["sections"][0]["end"] == r["sections"][1]["start"] == 4.0


def test_section_edge_min_one_bar_and_gaps():
    from app.core import beat_sections as S
    sc = _secs()
    r = S.set_section_edge(sc, "b", "start", 50.0, 120)                 # b en az 1 olcu kalir (24-2)
    assert r["t"] == 22.0 and r["sections"][1]["end"] - r["sections"][1]["start"] == 2.0
    r = S.set_section_edge(sc, "b", "start", -5.0, 120)                 # komsu a en az 1 olcu (0+2)
    assert r["t"] == 2.0 and r["sections"][0]["end"] == 2.0
    # 'c' ile 'd' arasinda bosluk (32-34): yalniz c'nin sonu kayar, d'nin basini gecemez
    r = S.set_section_edge(sc, "c", "end", 36.0, 120)
    assert r["t"] == 34.0 and r["moved"] == ["c"] and r["sections"][3]["start"] == 34.0
    r = S.set_section_edge(sc, "d", "start", 31.0, 120)                 # d'nin basi c'nin sonunu gecemez
    assert r["t"] == 32.0 and r["moved"] == ["d"] and r["sections"][2]["end"] == 32.0
    one = [{"id": "x", "name": "X", "start": 0.0, "end": 1.0}]
    assert S.set_section_edge(one, "x", "end", 0.5, 120)["t"] == 2.0      # tek bolum: en az 1 olcuye uzar
    assert S.set_section_edge(one, "x", "end", 0.5, 120, song_end=1.5)["error"] == "no_room"
    assert S.set_section_edge(sc, "zz", "end", 1, 120)["error"] == "section_not_found"
    assert S.set_section_edge(sc, "a", "middle", 1, 120)["error"] == "bad_edge"


def test_section_edge_snap_offset_and_song_ends():
    from app.core import beat_sections as S
    sc = _secs()
    r = S.set_section_edge(sc, "b", "start", 10.3, 120, snap=False)     # snap kapali (Alt): serbest
    assert r["t"] == 10.3
    r = S.set_section_edge(sc, "b", "start", 10.3, 120, offset=0.5)     # izgara ofseti: 0.5 + k*2
    assert r["t"] == 10.5
    r = S.set_section_edge(sc, "b", "start", 9.0, 90)                   # 90 BPM: olcu 2.6667 sn
    assert r["t"] == 8.0                                                # 9.0 / 2.6667 = 3.375 olcu -> 3. olcu basi
    assert S.set_section_edge(sc, "a", "start", -3.0, 120)["t"] == 0.0  # ilk bolumun basi 0'in altina inmez
    assert S.set_section_edge(sc, "a", "start", 3.1, 120)["t"] == 4.0
    r = S.set_section_edge(sc, "d", "end", 99.0, 120, song_end=45.3)     # son bolum sarki sonunu gecmez
    assert r["t"] == 44.0                                               # izgarada sinir icindeki son olcu
    assert S.set_section_edge(sc, "d", "end", 99.0, 120, snap=False, song_end=45.3)["t"] == 45.3
    assert S.set_section_edge(sc, "d", "end", 99.0, 120)["t"] == 100.0  # sarki sonu bilinmiyorsa sinir yok


_SEC_RUNNER = r"""
global.window = {};
require(process.argv[2]);
const B = window.BeatTransport;
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(cases.map((a) => B.setSectionEdge(...a))));
"""


def test_section_edge_js_python_equivalence(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    from app.core import beat_sections as S
    sc = _secs()
    cases = []
    for sid in ("a", "b", "c", "d"):
        for edge in ("start", "end"):
            for t in (-3.0, 3.1, 9.99, 10.3, 23.0, 27.1, 33.0, 36.0, 99.0):
                for bpm, off, snap, end in ((120, 0, True, None), (93.5, 0.25, True, 45.3), (140, 0, False, 41.0)):
                    cases.append([sc, sid, edge, t, bpm, off, snap, end])
    cases += [[sc, "zz", "end", 1, 120, 0, True, None], [sc, "a", "x", 1, 120, 0, True, None],
              [[{"id": "x", "start": 0, "end": 1}], "x", "end", 0.5, 120, 0, True, None],
              [[{"id": "x", "start": 0, "end": 1}], "x", "end", 0.5, 120, 0, True, 1.5]]
    run = tmp_path / "sec.js"
    run.write_text(_SEC_RUNNER, encoding="utf-8")
    p = subprocess.run([node, str(run), str(ROOT / "app/ui/web/beat-transport.js")], input=json.dumps(cases),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr
    js = json.loads(p.stdout)
    py = json.loads(json.dumps([S.set_section_edge(*c) for c in cases]))
    for c, a, b in zip(cases, py, js):
        assert a == b, f"{c[1:]}: py={a} js={b}"


def test_mcp_and_api_section_edge(M, tmp_path):
    from app.ui.api import Api
    pid, _c1, _c2 = _mcp_proj(M, tmp_path)

    def setsec(pr):
        pr["sections"] = _secs()[:3]
    M.mutate(pid, "test bolumleri", setsec)
    r = _call(M, "kb_section_edge", section="Verse", edge="start", t=11.2)
    assert r["t"] == 12.0 and r["moved"] == ["b", "a"]
    P = M.load(pid)
    assert P["sections"][0]["end"] == P["sections"][1]["start"] == 12.0
    # sarki sonu = son klip bitisi (5.0 sn): son bolumun sonu disari tasamaz -> yer yok hatasi (nakarat 24'te basliyor)
    bad = M.call_tool("kb_section_edge", {"section": "c", "edge": "end", "t": 50.0})
    assert bad.get("isError")
    _call(M, "kb_undo", force=True)
    assert M.load(pid)["sections"][1]["start"] == 8.0
    api = Api.__new__(Api)
    r = Api.beat_set_section_edge(api, pid, "b", "end", 20.4, False)
    assert r["ok"] and r["t"] == 20.4 and r["project"]["sections"][2]["start"] == 20.4
    assert not Api.beat_set_section_edge(api, pid, "yok", "end", 1.0)["ok"]
    assert "beat_set_section_edge" in Api.JOB_METHODS
    assert "kb_section_edge" in M.TOOLS and len(M.TOOLS) >= 93          # B6b: +4 (97)


def test_timeline_section_edge_drag_wired():
    src = (ROOT / "app/ui/web/beat-timeline.js").read_text(encoding="utf-8")
    assert "BTR.setSectionEdge(" in src and '"col-resize"' in src and 'opts.edit("Bölüm kenarı"' in src
    assert "!ev.altKey" in src and "drawSections(D.res.sections)" in src

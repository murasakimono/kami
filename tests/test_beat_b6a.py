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
    p = subprocess.run([node, str(run), str(ROOT / "app/ui/web/beat-fx.js")], capture_output=True, text=True, timeout=60)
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
        p = subprocess.run([node, "--check", str(ROOT / "app/ui/web" / name)], capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, f"{name}: {p.stderr}"

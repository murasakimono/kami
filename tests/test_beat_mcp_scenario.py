"""Kami Beat B1 SENARYO testi: kullanicinin Claude'la konusarak yaptigi oturum, YALNIZ MCP araclariyla ve gercek
stdio sunucusu uzerinden (ayri surec, JSON-RPC):

yeni proje -> beat ekle (sentetik) -> bolum analizi -> 3 sentetik take (deste) -> kb_compare_takes ile en iyisini sec ->
soz ekle + baslangic -> Hard tarzi -> double kanali + yerlesim -> adlib'e telefon efekti -> nakarata yanki at ->
temizlik -> vokale yer ac -> kb_analyze_mix -> bounce.

Her adimda proje tutarli (semaya uygun klipler, desteler tek aktif uyeli, rev artiyor, ozet okunuyor), arayuzun
yokladigi senkron ucu degisikligi ve etiketini goruyor; ortada arayuz eski rev'le kaydedince MCP degisikligi
kaybolmuyor (birlestirme). Sonda bounce dosyasi var ve analiz sayilari mantikli."""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beat_mcp_synth as SY  # noqa: E402


class Server:
    def __init__(self, data: Path):
        env = dict(os.environ, KAMI_DATA_DIR=str(data), PYTHONPATH=str(ROOT))
        self.p = subprocess.Popen([sys.executable, "-m", "app.core.beat_mcp_server"], cwd=str(ROOT), env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.n = 0
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18"})
        assert r["result"]["serverInfo"]["name"] == "kami-beat"

    def rpc(self, method, params=None):
        self.n += 1
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}) + "\n").encode())
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        assert line, self.p.stderr.read().decode(errors="replace")[-1500:]
        return json.loads(line)

    def tool(self, _tool, **args):
        r = self.rpc("tools/call", {"name": _tool, "arguments": args})
        assert "result" in r, r
        txt = r["result"]["content"][0]["text"]
        assert not r["result"].get("isError"), f"{_tool}: {txt}"
        body = json.loads(txt)
        assert body.get("state") != "running", f"{_tool} 45 sn'de bitmedi: {body}"
        return body

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=15)
        return self.p.returncode


def _consistent(proj: dict) -> None:
    from app.core import beat_clips
    ids = [t["id"] for t in proj["tracks"]]
    assert len(ids) == len(set(ids)), ids
    cids = [c["id"] for t in proj["tracks"] for c in t.get("clips") or []]
    assert len(cids) == len(set(cids)), "klip kimlikleri tekil olmali"
    for t in proj["tracks"]:
        for c in t.get("clips") or []:
            n = beat_clips.normalize(c)
            assert n["src_out"] - n["src_in"] >= beat_clips.MIN_LEN and n["start"] >= 0
            assert os.path.isfile(c["path"]), c["path"]
        stacks = {c["stack_id"] for c in t.get("clips") or [] if c.get("stack_id")}
        for sid in stacks:
            mem = [c for c in t["clips"] if c.get("stack_id") == sid]
            assert len(mem) >= 2 and sum(1 for c in mem if c.get("stack_active")) == 1, (t["id"], sid)
    for s in proj.get("sections") or []:
        assert s["end"] > s["start"] >= 0


@pytest.fixture()
def world(tmp_path, monkeypatch):
    data = tmp_path / "data"
    from app.core import beat_studio
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (data / "beat_projects").mkdir(parents=True, exist_ok=True) or data / "beat_projects")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (data / "beat_recordings").mkdir(parents=True, exist_ok=True) or data / "beat_recordings")
    a = tmp_path / "audio"
    a.mkdir()
    files = {"beat": SY.beat(a / "beat.wav", seconds=32.0),
             "t1": SY.vocal(a / "take1.wav", jitter_ms=30, noise_db=-50, seed=11),
             "t2": SY.vocal(a / "take2.wav", jitter_ms=3, noise_db=-74, seed=12),
             "t3": SY.vocal(a / "take3.wav", jitter_ms=15, noise_db=-62, seed=13),
             "dbl": SY.vocal(a / "double.wav", jitter_ms=3, noise_db=-74, seed=14, f0=184, delay_ms=16),
             "adlib": SY.vocal(a / "adlib.wav", seconds=6.0, noise_db=-70, seed=15, f0=260, step=1.0)}
    srv = Server(data)
    yield srv, files, beat_studio, tmp_path
    assert srv.close() == 0


def test_scenario_conversation_only_mcp(world):
    from app.ui.api import Api
    srv, f, bs, tmp = world
    ui = types.SimpleNamespace()
    revs = []

    def check(label_part: str = ""):
        pid = srv.tool("kb_summary", detail="short")["id"]
        proj = bs.load_project(pid)["project"]
        _consistent(proj)
        revs.append(proj["rev"])
        assert revs == sorted(revs)
        if label_part:
            poll = Api.beat_sync_poll(ui, pid, revs[-2] if len(revs) > 1 else 0)
            assert poll["changed"] and not poll["busy"], poll
            assert label_part.lower() in poll["label"].lower(), (label_part, poll["label"])
        return pid, proj

    # 1) yeni proje + beat
    srv.tool("kb_new", name="Gece Sürüşü")
    check()
    b = srv.tool("kb_add_audio", path=f["beat"], track="beat", start=0)
    assert abs(b["bpm"] - 120.0) < 2.0 and b["end"] == 32.0
    pid, _ = check("ses eklendi")
    # 2) bolum analizi
    sec = srv.tool("kb_sections_analyze")
    assert sec["applied"] and len(sec["sections"]) >= 2 and abs(sec["bpm"] - 120) < 2
    assert sec["sections"][0]["start"] == 0.0 and sec["sections"][-1]["end"] >= 31.9
    _, proj = check("analiz")
    chorus = next((s for s in proj["sections"] if "akarat" in s["name"]), proj["sections"][-1])
    # 3) uc take, tek deste
    t1 = srv.tool("kb_add_audio", path=f["t1"], track="vocal1", start=8, label="Take 1")
    t2 = srv.tool("kb_add_audio", path=f["t2"], track="vocal1", stack_with=t1["clip_id"], label="Take 2")
    t3 = srv.tool("kb_add_audio", path=f["t3"], track="vocal1", stack_with=t1["clip_id"], label="Take 3")
    assert t2["stack_id"] == t3["stack_id"]
    _, proj = check()
    st = srv.tool("kb_stack_list", track="vocal1")["stacks"]
    assert len(st) == 1 and len(st[0]["members"]) == 3 and st[0]["active"] == t3["clip_id"]
    # 4) en iyi take
    cmp_ = srv.tool("kb_compare_takes", track="vocal1")
    assert cmp_["best_clip_id"] == t2["clip_id"], cmp_["comments"]
    assert all(math.isfinite(t["score"]) for t in cmp_["takes"])
    srv.tool("kb_stack_set_active", clip_id=cmp_["best_clip_id"])
    _, proj = check("aktif take")
    assert next(c for c in proj["tracks"][1]["clips"] if c["id"] == t2["clip_id"])["stack_active"] is True
    # 5) sozler + baslangic (metin harfiyen)
    lyr = "[Verse]\nGece çöker, şehir susar\nBen yine yazarım\n\n[Nakarat]\nKami, Kami — ses ver\n"
    srv.tool("kb_lyrics_set", text=lyr)
    ls = srv.tool("kb_lyrics_start", from_vocal=True)
    assert ls["source"] == "vokalden" and 8.3 <= ls["start"] <= 8.7
    _, proj = check("söz başlangıcı")
    assert proj["lyrics"] == lyr and proj["lyric_times"]["start"] == ls["start"]
    # 6) Hard tarzi — bu arada arayuz eski rev'le kaydediyor (birlestirme)
    ui_proj = bs.load_project(pid)["project"]
    sty = srv.tool("kb_style_apply", preset_id="hard", track="vocal1")
    assert sty["preset"] == "Hard" and sty["modules"] >= 5
    ui_proj["name"] = "Gece Sürüşü (arayüz)"
    sv = bs.save_project(ui_proj)
    assert sv["merged"] is True
    _, proj = check()
    v = next(t for t in proj["tracks"] if t["id"] == "vocal1")
    assert proj["name"] == "Gece Sürüşü (arayüz)" and v["style"]["id"] == "hard", "iki taraf da korunmali"
    # 7) double kanali + yerlesim + hizalama
    dl = srv.tool("kb_layer_place", kind="double", main_track="vocal1", start=8, audio_path=f["dbl"])
    assert dl["created"] and dl["pan"] == 0.3 and dl["volume_db"] == -6.0
    al = srv.tool("kb_layer_align_apply", track=dl["track_id"], clip_id=dl["clip_id"])
    assert 8.0 <= abs(al["offset_ms"]) <= 24.0
    _, proj = check("hizaland")
    names = [t["id"] for t in proj["tracks"]]
    assert names.index(dl["track_id"]) == names.index("vocal1") + 1, "double ana vokalin altinda"
    # 8) adlib + telefon efekti
    srv.tool("kb_add_audio", path=f["adlib"], track="adlib", start=24)
    ad = srv.tool("kb_adlib_fx", kind="phone")
    assert ad["effect"] == "Telefon" and len(ad["clip_ids"]) == 1
    _, proj = check("telefon")
    adc = next(t for t in proj["tracks"] if t["id"] == "adlib")["clips"][0]
    assert [x["type"] for x in adc["fx"]][:2] == ["highpass", "lowpass"]
    # 9) nakarata yanki at (vokal klibinin nakarattaki son hecesi)
    t0 = max(chorus["start"], 14.5)
    th = srv.tool("kb_throw", kind="delay", start=t0, end=t0 + 0.5, track="vocal1")
    assert th["tail_sec"] > 0
    _, proj = check("yankı")
    mid = next(c for c in proj["tracks"][1]["clips"] if c["id"] == th["region_clip_id"])
    assert mid["tail_sec"] > 0 and mid["fx"][0]["type"] == "delay"
    # 10) temizlik
    cl = srv.tool("kb_clean_apply", track="vocal1")
    assert cl["applied"] >= 1
    _, proj = check("temizlik")
    assert any(isinstance(c.get("clean"), dict) and os.path.isfile(c["clean"]["file"]) for c in proj["tracks"][1]["clips"])
    assert os.path.isfile(f["t1"]) and os.path.isfile(f["t2"]), "ham dosyalar yerinde"
    # 11) vokale yer ac
    vs = srv.tool("kb_vocal_space", on=True)
    assert vs["settings"]["on"] and vs["settings"]["mode"] == "band"
    check("vokale yer")
    # 12) dinle (sayisal)
    an = srv.tool("kb_analyze_mix")
    m = an["master"]
    assert -40.0 < m["lufs"] < -6.0 and m["true_peak_db"] < 3.0 and an["duration"] >= 31.9
    assert an["vocal_vs_beat_db"] is not None and -25.0 < an["vocal_vs_beat_db"] < 15.0
    assert len(an["sections"]) == len(proj["sections"]) and 2 <= len(an["comments"]) <= 5
    assert {t["track_id"] for t in an["tracks"]} >= {"beat", "vocal1", "adlib", dl["track_id"]}
    for row in an["sections"]:
        assert row["lufs"] is None or -60 < row["lufs"] < 0
    # 13) bounce
    bo = srv.tool("kb_bounce", target_lufs=-14)
    assert os.path.isfile(bo["path"]) and abs(bo["duration"] - 32.0) < 3.5
    assert bo["lufs"] is not None and -30 < bo["lufs"] < -8 and bo["peak_db"] <= -0.9   # 30.11: gercek tepe -1 dBTP tavani
    _, proj = check("bounce")
    assert proj["last_mixdown"] == bo["path"]
    hist = srv.tool("kb_history", limit=40)["entries"]
    assert len(hist) >= 12 and all(not e["undone"] for e in hist)
    # 14) "son yaptigini geri al" + onizleme
    un = srv.tool("kb_undo")
    assert un["undone"] == ["Claude: bounce alındı"]
    pv = srv.tool("kb_preview", start=chorus["start"], dur=6)
    assert os.path.isfile(pv["path"]) and abs(pv["dur"] - 6.0) < 0.05

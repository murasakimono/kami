"""Kami Beat B1: gercek MCP sunucusu (JSON-RPC uctan uca, tum araclar), acik proje (current.json), gunluklu geri al,
sayisal "dinleme" (bilinen seviyeli sentetik sinyallerle LUFS / vokal-beat orani +-0.5 dB), Claude Desktop yapilandirma
birlestirme (anahtarlar korunur, yedek, idempotent), senkronun saf kisimlari (rev + 3 yollu birlestirme), arayuz baglantilari."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "app" / "ui" / "web"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beat_mcp_synth as SY  # noqa: E402

SR = 48000


@pytest.fixture()
def M(tmp_path, monkeypatch):
    """Yalitilmis veri klasorleri + pedalboard yok (numpy yedegi) + sahte VST taramasi."""
    from app.core import beat_fx, beat_mcp_server, beat_studio, beat_style
    monkeypatch.setattr(beat_studio, "projects_dir", lambda: (tmp_path / "proj").mkdir(exist_ok=True) or tmp_path / "proj")
    monkeypatch.setattr(beat_studio, "recordings_dir", lambda: (tmp_path / "rec").mkdir(exist_ok=True) or tmp_path / "rec")
    monkeypatch.setattr(beat_studio, "_GLOBAL_LATENCY_GETTER", None)
    monkeypatch.setattr(beat_studio, "scan_vst3", lambda: {"ok": True, "plugins": []})
    monkeypatch.setattr(beat_style, "settings_dir", lambda: (tmp_path / "set").mkdir(exist_ok=True) or tmp_path / "set")
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", False)
    from app.core import beat_words                      # B3: kelime onbellegi yalitilmis, Whisper yok (enerji yedegi)
    monkeypatch.setattr(beat_words, "words_dir", lambda: (tmp_path / "words").mkdir(exist_ok=True) or tmp_path / "words")
    monkeypatch.setattr(beat_words, "whisper_available", lambda: False)
    from app.core.settings import Settings
    monkeypatch.setattr(beat_mcp_server, "_settings", lambda: Settings(tmp_path / "settings.json"))
    if hasattr(beat_mcp_server._plugins, "_c"):
        monkeypatch.delattr(beat_mcp_server._plugins, "_c")
    yield beat_mcp_server
    monkeypatch.setattr(beat_fx, "_PB_OVERRIDE", None)


def call(M, _tool, **args):
    r = M.call_tool(_tool, args)
    txt = r["content"][0]["text"]
    assert not r.get("isError"), f"{_tool}: {txt}"
    return json.loads(txt)


def call_err(M, _tool, **args) -> str:
    r = M.call_tool(_tool, args)
    assert r.get("isError"), f"{_tool} hata vermeliydi: {r}"
    return r["content"][0]["text"]


@pytest.fixture()
def audio(tmp_path):
    d = tmp_path / "audio"
    d.mkdir()
    return {
        "beat": SY.beat(d / "beat.wav", seconds=16.0),
        "a": SY.vocal(d / "take_a.wav", seconds=4.0, jitter_ms=3, noise_db=-75, seed=3),
        "b": SY.vocal(d / "take_b.wav", seconds=4.0, jitter_ms=35, noise_db=-48, seed=4),
        "c": SY.vocal(d / "take_c.wav", seconds=4.0, jitter_ms=15, noise_db=-62, seed=5),
        "dbl": SY.vocal(d / "double.wav", seconds=4.0, jitter_ms=3, noise_db=-75, seed=6, f0=184, delay_ms=14),
        "adlib": SY.vocal(d / "adlib.wav", seconds=3.0, noise_db=-70, seed=7, f0=260, step=1.0),
        "ref": SY.sine(d / "ref.wav", amp=0.3, freq=440.0, seconds=6.0),
    }


# ---------------------------------------------------------------- 1. protokol (ayri surec, gercek stdio)
def _rpc(proc, mid, method, params=None):
    proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n").encode())
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, proc.stderr.read().decode(errors="replace")[-800:]
    return json.loads(line)


def _schema_ok(s: dict) -> None:
    """JSON Schema (draft 2020-12 alt kumesi) gecerlilik denetimi: tipler, required, items, enum."""
    TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
    assert s.get("type") in TYPES, s
    if s["type"] == "object":
        props = s.get("properties", {})
        assert isinstance(props, dict)
        for k, v in props.items():
            assert isinstance(k, str) and k
            _schema_ok(v)
        req = s.get("required", [])
        assert isinstance(req, list) and set(req) <= set(props), (req, list(props))
        ap = s.get("additionalProperties", True)
        assert isinstance(ap, bool) or (isinstance(ap, dict) and _schema_ok(ap) is None)
    if s["type"] == "array":
        if "items" in s:
            _schema_ok(s["items"])
    if "enum" in s:
        assert isinstance(s["enum"], list) and s["enum"]
        py = {"string": str, "integer": int, "number": (int, float), "boolean": bool}.get(s["type"])
        if py:
            assert all(isinstance(e, py) for e in s["enum"]), s
    if "description" in s:
        assert isinstance(s["description"], str) and s["description"].strip()


def test_jsonrpc_end_to_end_subprocess(tmp_path):
    env = dict(os.environ, KAMI_DATA_DIR=str(tmp_path / "data"), PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-m", "app.core.beat_mcp_server"], cwd=str(ROOT), env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
        assert init["result"]["serverInfo"]["name"] == "kami-beat"
        assert init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"]
        assert "Türkçe" in init["result"]["instructions"] or "kb_summary" in init["result"]["instructions"]
        # bildirim (id yok) cevapsiz kalmali; sonraki istek yine calismali
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.flush()
        assert _rpc(proc, 2, "ping")["result"] == {}
        tl = _rpc(proc, 3, "tools/list")["result"]["tools"]
        names = [t["name"] for t in tl]
        assert len(names) == len(set(names)) >= 60
        for t in tl:
            assert t["name"].startswith("kb_"), t["name"]
            assert len(t["description"]) >= 20
            _schema_ok(t["inputSchema"])
        for must in ("kb_summary", "kb_add_audio", "kb_style_apply", "kb_analyze_mix", "kb_compare_takes", "kb_bounce",
                     "kb_undo", "kb_history", "kb_preview", "kb_throw", "kb_adlib_fx", "kb_clean_apply", "kb_vocal_space"):
            assert must in names
        r = _rpc(proc, 4, "tools/call", {"name": "kb_summary", "arguments": {}})
        assert r["result"]["isError"] is True and "Açık Kami Beat projesi yok" in r["result"]["content"][0]["text"]
        r = _rpc(proc, 5, "tools/call", {"name": "kb_new", "arguments": {"name": "RPC Test", "bpm": 92}})
        body = json.loads(r["result"]["content"][0]["text"])
        assert body["ok"] and body["pid"]
        cur = json.loads((tmp_path / "data" / "beat_projects" / "current.json").read_text("utf-8"))
        assert cur["pid"] == body["pid"] and cur["by"] == "mcp"
        r = _rpc(proc, 6, "tools/call", {"name": "kb_track_set", "arguments": {"track": "vocal1", "volume_db": -3}})
        assert not r["result"].get("isError")
        disk = json.loads((tmp_path / "data" / "beat_projects" / f"{body['pid']}.kbeat.json").read_text("utf-8"))
        assert next(t for t in disk["tracks"] if t["id"] == "vocal1")["volume_db"] == -3.0 and disk["bpm"] == 92.0
        r = _rpc(proc, 7, "tools/call", {"name": "kb_track_set", "arguments": {"track": "vocal1", "bogus": 1}})
        assert r["result"]["isError"] is True and "Parametre" in r["result"]["content"][0]["text"]
        r = _rpc(proc, 8, "tools/call", {"name": "kb_yok", "arguments": {}})
        assert r["error"]["code"] == -32602
        assert _rpc(proc, 9, "bilinmeyen/metot")["error"]["code"] == -32601
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    assert proc.returncode == 0


def test_main_has_beat_mcp_flag():
    src = (ROOT / "app" / "main.py").read_text("utf-8")
    assert '"--beat-mcp"' in src and "beat_mcp_server.main()" in src


# ---------------------------------------------------------------- 2. her arac (sentetik proje)
def _build(M, audio):
    p = call(M, "kb_new", name="Tum Araclar")
    call(M, "kb_add_audio", path=audio["beat"], track="beat", start=0)
    a = call(M, "kb_add_audio", path=audio["a"], track="vocal1", start=4)
    call(M, "kb_add_audio", path=audio["b"], track="vocal1", stack_with=a["clip_id"])
    call(M, "kb_add_audio", path=audio["adlib"], track="adlib", start=8)
    return p["pid"], a["clip_id"]


def test_every_tool_callable(M, audio, tmp_path, monkeypatch):
    from app import paths
    from app.core import beat_ideas, beat_shelf
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path / "data")        # B5b: vokal referans onbellegi, bulut damgasi
    (tmp_path / "data").mkdir(exist_ok=True)
    pid, c1 = _build(M, audio)
    # ag yok: URL indirme sahte
    monkeypatch.setattr(beat_shelf, "fetch_info", lambda url: {"title": "Free Type Beat 120 BPM Am", "uploader": "prod x",
                                                               "description": "free for profit, credit: prod. by X",
                                                               "duration": 16.0, "url": url, "tags": []})
    monkeypatch.setattr(beat_shelf, "download_audio", lambda url, engine=None, on_progress=None: audio["beat"])
    shelf_item = beat_shelf.add_local_file(audio["beat"], "Raf Beat")["item"]
    idea = beat_ideas.add_idea(audio["adlib"], "fikir 1")["item"]
    stack = call(M, "kb_stack_list", track="vocal1")["stacks"][0]
    sec_args = {}

    def secs():
        s = call(M, "kb_summary")["sections"]
        return s[-1]["id"] if s else ""
    plan = [
        ("kb_projects", {}), ("kb_summary", {"detail": "full"}), ("kb_open", {"pid": pid}),
        ("kb_job_status", None), ("kb_shelf_list", {}), ("kb_ideas_list", {}),
        ("kb_add_beat_from_url", {"url": "https://example.com/beat", "add_to_project": False}),
        ("kb_shelf_to_project", {"item_id": shelf_item["id"], "start": 0}),
        ("kb_idea_to_project", {"idea_id": idea["id"], "track": "adlib", "start": 12}),
        ("kb_sections_analyze", {}),
        ("kb_section_rename", lambda: {"section": secs(), "name": "Nakarat"}),
        ("kb_section_split", lambda: {"section": "Nakarat", "t": 12.0}),
        ("kb_section_merge", lambda: {"section": secs()}),
        ("kb_section_edge", lambda: {"section": call(M, "kb_summary")["sections"][0]["id"], "edge": "end",
                                     "t": call(M, "kb_summary")["sections"][0]["end"] + 0.3}),     # B6a
        ("kb_stack_set_active", {"clip_id": stack["members"][0]["clip_id"]}),
        ("kb_compare_takes", {"clip_id": c1}),
        # B3: kelimeler (Whisper yok -> enerji obekleri), comping, sozle duzenleme, kelime ses ayari
        ("kb_transcribe", {"track": "vocal1"}), ("kb_words", {"track": "vocal1"}),
        ("kb_comp_suggest", {"track": "vocal1", "apply": True}),
        ("kb_comp_set", {"track": "vocal1", "start": 4.6, "end": 5.2, "take": 1}),
        ("kb_comp_clear", {"track": "vocal1"}),
        ("kb_word_gain", {"track": "vocal1", "start": 5.0, "end": 5.3, "db": 3}),
        # B4: ton duzeltme + zamanlama + gam
        ("kb_pitch_analyze", {"track": "vocal1"}),
        ("kb_scale", {"action": "set", "key": "Am"}),
        ("kb_tune", {"track": "vocal1", "preset": "Sıkı"}),
        ("kb_tune_note", lambda: {"track": "vocal1", "note_id": call(M, "kb_pitch_analyze", track="vocal1")["notes"][0]["id"],
                                  "action": "off"}),
        ("kb_formant", {"track": "vocal1", "semi": 2, "preserve": True}),          # B6b
        ("kb_timing_analyze", {"track": "vocal1"}),
        ("kb_timing_fix", {"track": "vocal1", "grid": "1/16"}),
        ("kb_word_time", {"track": "vocal1", "action": "clear", "allow_manual_override": True}),
        ("kb_copy_words", {"track": "vocal1", "start": 5.0, "end": 5.4, "to_time": 7.0}),
        ("kb_move_words", {"track": "vocal1", "start": 7.0, "end": 7.4, "to_time": 7.5}),
        ("kb_delete_words", {"track": "vocal1", "start": 7.5, "end": 7.9}),
        ("kb_clip_split", {"clip_id": c1, "t": 6.0}),
        ("kb_clip_trim", {"clip_id": c1, "start": 4.1}),
        ("kb_clip_move", {"clip_id": c1, "start": 4.0, "snap": 4}),
        ("kb_clip_fade", {"clip_id": c1, "fade_in": 0.02, "fade_out": 0.05}),
        ("kb_clip_gain", {"clip_id": c1, "gain_db": -1.5}),
        ("kb_clip_mute", {"clip_id": c1, "muted": False}),
        ("kb_clip_duplicate", {"clip_id": c1}),
        ("kb_region_split", {"clip_id": c1, "start": 4.5, "end": 5.0}),
        ("kb_track_add", {"name": "FX Kanalı", "role": "fx"}),
        ("kb_track_rename", {"track": "FX Kanalı", "name": "Efektler"}),
        ("kb_track_reorder", {"track": "Efektler", "index": 1}),
        ("kb_track_set", {"track": "vocal1", "volume_db": -1, "pan": 0.1, "sends": {"reverb": -18}}),
        ("kb_track_remove", {"track": "Efektler"}),
        ("kb_layer_place", {"kind": "double", "start": 4, "audio_path": audio["dbl"]}),
        ("kb_layer_align_suggest", lambda: {"track": "double", "clip_id": _first_clip(M, "double")}),
        ("kb_layer_align_apply", lambda: {"track": "double", "clip_id": _first_clip(M, "double")}),
        ("kb_fx_schema", {}), ("kb_vst_list", {}), ("kb_styles", {}),
        ("kb_fx_get", {"track": "vocal1"}),
        ("kb_fx_set_chain", {"track": "vocal1", "chain": [{"type": "highpass", "cutoff_hz": 100}, {"type": "compressor"}]}),
        ("kb_fx_add", {"track": "vocal1", "type": "delay", "params": {"mix": 0.2}}),
        ("kb_fx_set_param", {"track": "vocal1", "fx_type": "compressor", "param": "Oran", "value": 6}),
        ("kb_fx_move", {"track": "vocal1", "index": 2, "to": 0}),
        ("kb_fx_bypass", {"track": "vocal1", "index": 0, "bypass": True}),
        ("kb_fx_remove", {"track": "vocal1", "index": 0}),
        ("kb_style_apply", {"preset_id": "hard", "track": "vocal1", "apply_to_layers": True}),
        ("kb_adlib_fx", {"kind": "phone"}),
        ("kb_throw", {"kind": "delay", "start": 5.0, "end": 5.4, "track": "vocal1"}),
        ("kb_clean_analyze", {"track": "vocal1"}),
        ("kb_clean_apply", {"track": "vocal1"}),
        ("kb_clean_remove", {"track": "vocal1"}),
        ("kb_vocal_space", {"on": True, "depth_db": 4}),
        ("kb_automation_set", {"track": "vocal1", "param": "volume", "points": [[4, 0], [6, -3]]}),
        ("kb_bus_set", {"bus": "reverb", "volume_db": -2}),
        ("kb_reference_set", {"path": audio["ref"]}),
        ("kb_reference_compare", {}),
        ("kb_lyrics_set", {"text": "[Verse]\nSatır bir\nSatır iki"}),
        ("kb_lyrics_analyze", {}),
        ("kb_lyrics_start", {"t": 4.5}),
        ("kb_latency_get", {}), ("kb_latency_set", {"ms": 12}), ("kb_latency_set", {"ms": 3, "scope": "global"}),
        ("kb_analyze_mix", {}), ("kb_analyze_track", {"track": "vocal1"}),
        ("kb_preview", {"start": 4, "dur": 3}), ("kb_preview", {"start": 4, "dur": 2, "track": "vocal1"}),
        ("kb_bounce", {}),
        # B5a: master + ciktilar + bus fx
        ("kb_beat_key_tempo", {"action": "info"}), ("kb_beat_key_tempo", {"semi": 0, "pct": 100}),     # B6b
        ("kb_producer_tag", {"action": "clear"}), ("kb_finish_song", {"action": "check"}),
        ("kb_coach", {"action": "report"}), ("kb_coach", {"action": "last"}),     # B7
        # B8a: mashup katmani (eslesme kapali: Rubber Band gerekmez), sample cevirme, chop pedi, drop araclari
        ("kb_mashup", {"action": "add", "path": audio["beat"], "match": False}), ("kb_mashup", {"action": "list"}),
        ("kb_sample_flip", {"action": "analyze", "path": audio["beat"]}),
        ("kb_chop", {"action": "setup", "path": audio["beat"], "start": 0.0, "end": 2.0, "match": False}),
        ("kb_chop", {"action": "write", "hits": [{"slice": 0, "t": 2.0}, {"slice": 3, "t": 2.26}]}),
        ("kb_drop", {"tool": "break", "start": 4, "end": 5}), ("kb_drop", {"tool": "riser_impact", "at": 8, "bars": 1}),
        ("kb_drop", {"tool": "pump", "track": "vocal1", "depth_db": 4}),
        # B8b: hareketli efekt, komik paket, meme paleti (sentez; ag yok), tarz donusturucu (plan: Rubber Band gerekmez)
        ("kb_motion_fx", {"effect": "stutter", "track": "beat", "start": 9.0, "end": 10.0, "rate": "1/16"}),
        ("kb_motion_fx", {"effect": "list"}),
        ("kb_comedy", {"preset": "chipmunk", "track": "vocal1"}),
        ("kb_meme", {"action": "add_synth", "kind": "air_horn"}), ("kb_meme", {"action": "list"}),
        ("kb_style_convert", {"target": "drill", "action": "plan"}),
        ("kb_platforms", {}),
        ("kb_master", {"preset": "apple", "mode": "style", "tone": "sicak", "glue": 30}),
        ("kb_master_report", {}),
        ("kb_bus_fx", {"action": "add", "preset": "slap"}),
        ("kb_export", lambda: {"kinds": ["instrumental"], "folder": str(tmp_path / "cikti")}),
        # B5b: vokal gibi + surumler + bulut yedegi (UVR yok -> tam miks kaba tahmini)
        ("kb_vocal_compare", {"ref": audio["ref"], "track": "vocal1"}),
        ("kb_vocal_like", {"ref": audio["ref"], "track": "vocal1", "action": "apply"}),
        ("kb_versions", {"action": "save", "name": "Mix v1"}),
        ("kb_versions", {"action": "list"}),
        ("kb_versions", {"action": "compare", "version": "Mix v1"}),
        ("kb_versions", {"action": "listen", "version": "Mix v1", "dur": 3}),
        ("kb_versions", {"action": "restore", "version": "Mix v1"}),
        ("kb_backup", lambda: {"action": "set", "cloud_dir": str((tmp_path / "Drive").mkdir(exist_ok=True) or tmp_path / "Drive")}),
        ("kb_backup", {"action": "now"}),
        ("kb_backup", {"action": "list"}),
        ("kb_history", {}),
        ("kb_undo", {"force": True}),
        ("kb_clip_delete", {"clip_id": c1}),
        ("kb_backup", {"action": "restore", "path": "son"}),
        ("kb_versions", {"action": "copy", "version": "Mix v1"}),
        ("kb_new", {"name": "İkinci"}),
    ]
    called = {"kb_add_audio", "kb_stack_list"}          # _build ve deste listesinde cagrildi
    last_job = ""
    for name, args in plan:
        if name == "kb_job_status":
            j = M.start_job("t", lambda: {"ok": True, "x": 1}, wait=0)
            if j.get("job_id"):
                time.sleep(0.05)
            r = call(M, name, job_id=j.get("job_id") or "")
            assert r["state"] == "done" and r["x"] == 1
            called.add(name)
            continue
        a = args() if callable(args) else args
        r = call(M, name, **a)
        assert r.get("ok", True), (name, r)
        if r.get("job_id"):
            last_job = r["job_id"]
        called.add(name)
    missing = set(M.TOOLS) - called
    assert not missing, f"testte cagrilmayan araclar: {sorted(missing)}"
    assert last_job
    assert sec_args == {}


def _first_clip(M, track):
    s = call(M, "kb_summary")
    tr = next(t for t in s["tracks"] if t["id"] == track)
    return tr["clip_list"][0]["id"]


# ---------------------------------------------------------------- 3. acik proje + guvenlik + hata metinleri
def test_current_project_and_errors(M, audio, tmp_path):
    msg = call_err(M, "kb_summary")
    assert "kb_new" in msg
    a = call(M, "kb_new", name="Bir")["pid"]
    b = call(M, "kb_new", name="İki")["pid"]
    assert call(M, "kb_summary")["id"] == b
    assert call(M, "kb_open", pid="Bir")["id"] == a                 # ada gore
    assert call(M, "kb_summary")["id"] == a
    assert call(M, "kb_summary", pid=b)["id"] == b                  # acikca pid
    # arayuz proje acinca current.json "ui" olur, MCP onu kullanir
    from app.ui.api import Api
    ns = types.SimpleNamespace()
    assert Api.beat_set_current(ns, b)["ok"]
    cur = json.loads((tmp_path / "proj" / "current.json").read_text("utf-8"))
    assert cur == {"pid": b, "by": "ui", "t": cur["t"]}
    assert call(M, "kb_summary")["id"] == b
    assert Api.beat_current(ns)["pid"] == b
    assert "bulunamadı" in call_err(M, "kb_add_audio", path=str(tmp_path / "yok.wav"))
    txt = tmp_path / "x.txt"
    txt.write_text("x")
    assert "Ses dosyası değil" in call_err(M, "kb_add_audio", path=str(txt))
    assert "Kanal bulunamadı" in call_err(M, "kb_track_set", track="olmayan", volume_db=1)
    assert "korunur" in call_err(M, "kb_track_remove", track="vocal1") or "silinemez" in call_err(M, "kb_track_remove", track="vocal1")
    # klip silme ham dosyayi silmez
    r = call(M, "kb_add_audio", path=audio["a"], track="vocal1", start=0)
    call(M, "kb_clip_delete", clip_id=r["clip_id"])
    assert Path(audio["a"]).is_file()
    # sozler harfiyen
    weird = "[Nakarat]\n  Gel  gel, gel!! \n\nçÖK  şehre—\n"
    call(M, "kb_lyrics_set", text=weird)
    from app.core import beat_studio
    assert beat_studio.load_project(b)["project"]["lyrics"] == weird


# ---------------------------------------------------------------- 4. geri al
def test_undo_history_and_force(M, audio):
    from app.core import beat_studio
    pid = call(M, "kb_new", name="Geri Al")["pid"]
    call(M, "kb_track_set", track="vocal1", volume_db=-5)
    call(M, "kb_track_set", track="beat", volume_db=-9)
    call(M, "kb_style_apply", preset_id="soft", track="vocal1")
    h = call(M, "kb_history")["entries"]
    assert [e["label"].startswith("Claude: Soft") for e in h][0] and len(h) == 3
    call(M, "kb_undo")
    p = beat_studio.load_project(pid)["project"]
    v = next(t for t in p["tracks"] if t["id"] == "vocal1")
    assert "style" not in v and v["volume_db"] == -5.0
    call(M, "kb_undo", steps=2)
    p = beat_studio.load_project(pid)["project"]
    assert next(t for t in p["tracks"] if t["id"] == "vocal1")["volume_db"] == 0.0
    assert next(t for t in p["tracks"] if t["id"] == "beat")["volume_db"] == -1.5
    assert "Geri alınacak" in call_err(M, "kb_undo")
    # arayuz sonradan kaydettiyse force ister
    call(M, "kb_track_set", track="vocal1", volume_db=-2)
    p = beat_studio.load_project(pid)["project"]
    p["name"] = "Arayüzde değişti"
    beat_studio.save_project(p)
    assert "force=true" in call_err(M, "kb_undo")
    call(M, "kb_undo", force=True)
    assert next(t for t in beat_studio.load_project(pid)["project"]["tracks"] if t["id"] == "vocal1")["volume_db"] == 0.0
    # hata atan arac hicbir sey yazmaz
    rev = beat_studio.load_project(pid)["project"]["rev"]
    call_err(M, "kb_fx_remove", track="vocal1", index=99)
    assert beat_studio.load_project(pid)["project"]["rev"] == rev


# ---------------------------------------------------------------- 5. sayisal dinleme
def test_loudness_matches_ffmpeg_and_known_levels(tmp_path):
    from app.core import beat_analysis as A, beat_studio
    t = np.arange(SR * 8) / SR
    for amp, f, want in ((0.1, 1000.0, -20.0), (0.05, 1000.0, -26.02), (0.2, 1000.0, -13.98)):
        x = np.stack([amp * np.sin(2 * np.pi * f * t)] * 2, axis=1).astype("float32")
        assert abs(A.loudness(x)["integrated"] - want) < 0.5
    rng = np.random.default_rng(3)
    x = (rng.standard_normal((SR * 10, 2)) * 0.05).astype("float32")
    fp = tmp_path / "n.wav"
    beat_studio._write_wav_np(str(fp), x, SR)
    ff = beat_studio.measure_lufs(str(fp))
    if not ff.get("approx"):
        assert abs(A.loudness(x)["integrated"] - ff["lufs"]) < 0.5
    # gercek tepe >= ornek tepe; ara ornek tepesi (12 kHz, faz 0.3)
    y = np.stack([0.5 * np.sin(2 * np.pi * 12000 * t + 0.3)] * 2, axis=1)
    assert A.true_peak_db(y) >= 20 * np.log10(np.max(np.abs(y))) - 0.01
    # clipping + gurultu tabani + stereo
    z = np.clip(np.stack([1.2 * np.sin(2 * np.pi * 100 * t)] * 2, axis=1), -1, 1)
    assert A.clipping(z)["seconds"] > 0.5
    mono = np.stack([0.1 * np.sin(2 * np.pi * 300 * t)] * 2, axis=1)
    assert A.stereo(mono)["correlation"] > 0.99 and A.stereo(mono)["width_pct"] < 1
    q = np.zeros((SR * 2, 2))
    q += rng.standard_normal(q.shape) * 10 ** (-60 / 20)
    assert -64 < A.noise_floor_db(q) < -56


def test_analyze_mix_vocal_beat_ratio(M, tmp_path):
    from app.core import beat_studio
    d = tmp_path / "lv"
    d.mkdir()
    b = SY.sine(d / "beat.wav", amp=0.1, freq=1000.0, seconds=8.0)
    v = SY.sine(d / "voc.wav", amp=0.05, freq=1000.0, seconds=8.0)
    pid = call(M, "kb_new", name="Seviye")["pid"]
    call(M, "kb_add_audio", path=b, track="beat", start=0)
    call(M, "kb_add_audio", path=v, track="vocal1", start=0)
    for tr in ("beat", "vocal1"):
        call(M, "kb_track_set", track=tr, volume_db=0)
        call(M, "kb_fx_set_chain", track=tr, chain=[])
    call(M, "kb_track_set", track="adlib", mute=True)
    r = call(M, "kb_analyze_mix")
    assert abs(r["vocal_vs_beat_db"] - (-6.02)) < 0.5
    # ayni fazda 0.15 genlik = -16.48 LUFS; kanal pan yasasi (sqrt esit guc) ortada -3.01 dB
    assert abs(r["master"]["lufs"] - (-19.49)) < 0.5
    trs = {t["track_id"]: t for t in r["tracks"]}
    assert abs(trs["beat"]["lufs"] + 23.01) < 0.5 and abs(trs["vocal1"]["lufs"] + 29.03) < 0.5
    assert r["sections"][0]["name"] == "Tümü" and abs(r["sections"][0]["vocal_vs_beat_db"] + 6.0) < 0.6
    assert any("altında" in c for c in r["comments"]) and 2 <= len(r["comments"]) <= 5
    # kanal sesi +6 dB -> oran ~0; olcum tekrar edilebilir
    call(M, "kb_track_set", track="vocal1", volume_db=6.02)
    r2 = call(M, "kb_analyze_mix", tracks=False)
    assert abs(r2["vocal_vs_beat_db"]) < 0.5 and "tracks" not in r2
    t1 = call(M, "kb_analyze_track", track="beat")
    assert abs(t1["lufs"] + 23.01) < 0.5 and t1["clipping"]["seconds"] == 0
    t0 = call(M, "kb_analyze_track", track="beat", post_fader=False)
    assert abs(t0["lufs"] + 20.0) < 0.5
    assert beat_studio.load_project(pid)["ok"]


def test_compare_takes_picks_tight_clean_take(M, audio):
    call(M, "kb_new", name="Take")
    call(M, "kb_add_audio", path=audio["beat"], track="beat", start=0)
    a = call(M, "kb_add_audio", path=audio["b"], track="vocal1", start=4)            # kotu take once
    call(M, "kb_add_audio", path=audio["a"], track="vocal1", stack_with=a["clip_id"])
    good = call(M, "kb_summary")["tracks"][1]["clip_list"][-1]["id"]
    call(M, "kb_add_audio", path=audio["c"], track="vocal1", stack_with=a["clip_id"])
    r = call(M, "kb_compare_takes", track="vocal1")
    assert r["best_clip_id"] == good
    by = {t["clip_id"]: t for t in r["takes"]}
    assert by[good]["timing"]["spread_ms"] < 6 and by[a["clip_id"]]["timing"]["spread_ms"] > 10
    assert by[a["clip_id"]]["noise_floor_db"] > by[good]["noise_floor_db"] + 15
    assert r["comments"][0].startswith("En iyi take")


# ---------------------------------------------------------------- 6. Claude Desktop yapilandirmasi
def test_config_merge_pure():
    from app.core import mcp_connect as C
    ent = C.server_entries(True, r"C:\Kami\Kami.exe", r"C:\Kami")
    assert ent["kami-beat"] == {"command": r"C:\Kami\Kami.exe", "args": ["--beat-mcp"]}
    assert set(ent) == {"kami-beat", "kami-studio", "kami-picture"}
    dev = C.server_entries(False, "/v/python", "/repo", ["kami-beat"])
    assert dev == {"kami-beat": {"command": "/v/python", "args": ["-m", "app.core.beat_mcp_server"], "env": {"PYTHONPATH": "/repo"}}}
    data = {"globalShortcut": "Ctrl+Space", "preferences": {"x": 1}, "mcpServers": {"other": {"command": "node"}}}
    m1 = C.merge_servers(data, ent)
    assert m1["globalShortcut"] == "Ctrl+Space" and m1["preferences"] == {"x": 1}
    assert m1["mcpServers"]["other"] == {"command": "node"} and "kami-beat" in m1["mcpServers"]
    assert data["mcpServers"] == {"other": {"command": "node"}}, "girdi degismemeli"
    assert C.merge_servers(m1, ent) == m1, "idempotent"
    assert C.merge_servers({}, ent)["mcpServers"]["kami-picture"]["args"] == ["--picture-mcp"]
    r = C.remove_servers(m1, ["kami-beat"])
    assert "kami-beat" not in r["mcpServers"] and "other" in r["mcpServers"] and "kami-studio" in r["mcpServers"]
    st = C.server_status(m1, ent)
    assert st["kami-beat"]["registered"] and st["kami-beat"]["current"]


def test_config_file_connect_backup_idempotent(tmp_path, monkeypatch):
    from app.core import mcp_connect as C
    local = tmp_path / "Local"
    msix = local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
    msix.mkdir(parents=True)
    cfg = msix / "claude_desktop_config.json"
    cfg.write_text(json.dumps({"preferences": {"menuBarEnabled": False}, "enableX": True}), "utf-8")
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(local)}
    monkeypatch.setattr(C, "_runtime", lambda: (True, r"C:\Kami\Kami.exe", r"C:\Kami"))
    assert C.pick_config(C.config_candidates(env), env) == cfg
    st = C.status(env=env)
    assert st["config"] == str(cfg) and not st["servers"]["kami-beat"]["registered"]
    r = C.connect(env=env)
    assert r["ok"] and r["backup"] and Path(r["backup"]).is_file()
    assert json.loads(Path(r["backup"]).read_text("utf-8")) == {"preferences": {"menuBarEnabled": False}, "enableX": True}
    d = json.loads(cfg.read_text("utf-8"))
    assert d["preferences"] == {"menuBarEnabled": False} and d["enableX"] is True
    assert d["mcpServers"]["kami-beat"]["args"] == ["--beat-mcp"]
    before = cfg.read_text("utf-8")
    time.sleep(1.05)                                 # yedek adi saniyeli
    assert C.connect(env=env)["ok"] and cfg.read_text("utf-8") == before, "tekrar baglama idempotent"
    assert C.status(env=env)["servers"]["kami-studio"]["current"]
    r = C.disconnect(["kami-picture"], env=env)
    assert r["removed"] == ["kami-picture"]
    d = json.loads(cfg.read_text("utf-8"))
    assert "kami-picture" not in d["mcpServers"] and "kami-beat" in d["mcpServers"]
    # bozuk JSON'a dokunulmaz
    cfg.write_text("{bozuk", "utf-8")
    r = C.connect(env=env)
    assert not r["ok"] and cfg.read_text("utf-8") == "{bozuk"
    # iki aday: en son degisen
    roam = tmp_path / "Roaming" / "Claude"
    roam.mkdir(parents=True)
    old = roam / "claude_desktop_config.json"
    old.write_text("{}", "utf-8")
    os.utime(old, (time.time() - 1000, time.time() - 1000))
    assert C.pick_config(C.config_candidates(env), env) == cfg
    # hicbiri yoksa Claude-Data klasoru secilir
    cfg.unlink()
    old.unlink()
    assert C.pick_config(C.config_candidates(env), env) == cfg


def test_settings_card_wiring():
    html = (WEB / "index.html").read_text("utf-8")
    assert 'id="claudeMcpBox"' in html and 'data-i18n="s_claude"' in html and "claude-connect.js" in html
    js = (WEB / "claude-connect.js").read_text("utf-8")
    for k in ("claude_mcp_status", "claude_mcp_connect", "claude_mcp_disconnect"):
        assert k in js
    assert '"s_claude"' in (WEB / "settings-tabs.js").read_text("utf-8")
    assert "s_claude:" in (WEB / "i18n.js").read_text("utf-8")
    from app.ui.api import Api
    for k in ("claude_mcp_status", "claude_mcp_connect", "claude_mcp_disconnect", "beat_sync_poll", "beat_set_current"):
        assert callable(getattr(Api, k))


# ---------------------------------------------------------------- 7. senkron: rev + 3 yollu birlestirme
def test_merge3_pure():
    from app.core.beat_sync import merge3, merge_projects
    base = {"bpm": 120, "tracks": [{"id": "a", "vol": 0, "clips": [{"id": "c1", "s": 0}]}, {"id": "b", "vol": 0}], "name": "x"}
    ours = {"bpm": 120, "tracks": [{"id": "a", "vol": -3, "clips": [{"id": "c1", "s": 0}, {"id": "c2", "s": 5}]}, {"id": "b", "vol": 0}], "name": "x"}
    theirs = {"bpm": 95, "tracks": [{"id": "a", "vol": 0, "clips": [{"id": "c1", "s": 1}]}, {"id": "b", "vol": 0},
                                    {"id": "dbl", "vol": -6}], "name": "x"}
    m = merge3(base, ours, theirs)
    assert m["bpm"] == 95
    a = m["tracks"][0]
    assert a["vol"] == -3 and [c["id"] for c in a["clips"]] == ["c1", "c2"] and a["clips"][0]["s"] == 1
    assert [t["id"] for t in m["tracks"]] == ["a", "b", "dbl"]
    # silme: onlar b'yi sildi, biz dokunmadik -> silinir; biz sildik onlar degistirdi -> celiski: bizimki (silme)
    t2 = {"tracks": [{"id": "a"}]}
    assert merge3({"tracks": [{"id": "a"}, {"id": "b"}]}, {"tracks": [{"id": "a"}, {"id": "b"}]}, t2) == t2
    assert merge3({"k": 1}, {"k": 2}, {"k": 3}) == {"k": 2}, "celiskide kaydeden kazanir"
    assert merge3({"k": 1}, {}, {"k": 1}) == {}, "bizim silmemiz"
    assert merge3({}, {}, {"n": 1}) == {"n": 1}, "onlarin eklemesi"
    # rev/updated_at karsilastirilmaz; taban yoksa son yazan
    assert merge_projects(None, {"a": 1}, {"a": 2}) == {"a": 1}
    assert merge_projects({"a": 1, "rev": 3}, {"a": 1, "rev": 3, "b": 2}, {"a": 5, "rev": 9})["a"] == 5


def test_stale_ui_save_merges_with_mcp_change(M):
    """Arayuz eski rev'le kaydeder (arada MCP yazmis): iki degisiklik de kalir, merged=True."""
    from app.core import beat_studio
    pid = call(M, "kb_new", name="Senkron")["pid"]
    ui = beat_studio.load_project(pid)["project"]
    rev0 = ui["rev"]
    call(M, "kb_style_apply", preset_id="hard", track="vocal1")          # MCP
    call(M, "kb_track_set", track="beat", volume_db=-7)
    ui["name"] = "Arayüz adı"                                             # arayuz (eski rev)
    next(t for t in ui["tracks"] if t["id"] == "adlib")["pan"] = -0.4
    r = beat_studio.save_project(ui)
    assert r["ok"] and r["merged"] is True and r["rev"] > rev0 + 2
    p = beat_studio.load_project(pid)["project"]
    by = {t["id"]: t for t in p["tracks"]}
    assert p["name"] == "Arayüz adı" and by["adlib"]["pan"] == -0.4
    assert by["vocal1"]["style"]["name"] == "Hard" and by["beat"]["volume_db"] == -7.0
    assert ui is not None and ui["rev"] == p["rev"], "proje yerinde guncellenir"
    # guncel rev ile kayit birlestirme yapmaz
    r2 = beat_studio.save_project(p)
    assert r2["ok"] and "merged" not in r2 and r2["rev"] == p["rev"]
    # rev'siz eski cagiran: dogrudan yazilir
    q = beat_studio.load_project(pid)["project"]
    q.pop("rev")
    q["name"] = "rev yok"
    assert beat_studio.save_project(q)["ok"] and beat_studio.load_project(pid)["project"]["name"] == "rev yok"


def test_sync_poll_reports_changes_busy_and_switch(M):
    from app.core import beat_studio, beat_sync
    from app.ui.api import Api
    ns = types.SimpleNamespace()
    a = call(M, "kb_new", name="A")["pid"]
    rev = beat_studio.load_project(a)["project"]["rev"]
    Api.beat_set_current(ns, a)
    r = Api.beat_sync_poll(ns, a, rev)
    assert r["ok"] and not r["changed"] and not r["busy"] and r["switch_to"] == ""
    call(M, "kb_track_set", track="vocal1", volume_db=-4)
    r = Api.beat_sync_poll(ns, a, rev)
    assert r["changed"] and r["rev"] > rev and r["label"].startswith("vocal1: ses -4.0 dB")
    beat_sync.set_busy(beat_studio.projects_dir(), a, True, "x")
    assert Api.beat_sync_poll(ns, a, rev)["busy"] is True
    beat_sync.set_busy(beat_studio.projects_dir(), a, False)
    b = call(M, "kb_new", name="B")["pid"]                               # MCP yeni proje acti -> arayuz gecer
    assert Api.beat_sync_poll(ns, a, rev)["switch_to"] == b
    Api.beat_set_current(ns, b)
    assert Api.beat_sync_poll(ns, b, 0)["switch_to"] == ""


def test_ui_sync_wiring_static():
    js = (WEB / "beat.js").read_text("utf-8")
    for k in ("beat_sync_poll", "beat_set_current", "beat_current", "fixMcpSigs", "mcpToast", "r.merged", "PROJ.rev = r.rev",
              "setInterval(syncTick, 500)"):
        assert k in js, k
    # MCP yazarken (busy) ve kayit/kilit sirasinda yeniden yukleme yok
    assert "if (r.busy || !r.changed || SAVE_LOCK || RECST) return;" in js
    assert ".kb-mcp-toast" in (WEB / "beat.css").read_text("utf-8")
    r = subprocess.run(["node", "--check", str(WEB / "beat.js")], capture_output=True)
    assert r.returncode == 0, r.stderr


def test_ai_mix_bar_routes_to_mcp_tools(M):
    from app.core import beat_mcp, beat_studio
    pid = call(M, "kb_new", name="AI Bar")["pid"]
    r = beat_mcp.apply_ai_mix_instruction(pid, "hard tarzı yap, vokali öne çıkar, beat kıs", "vocal1")
    assert r["ok"] and len(r["actions"]) >= 3 and r["project"]["id"] == pid
    p = beat_studio.load_project(pid)["project"]
    by = {t["id"]: t for t in p["tracks"]}
    assert by["vocal1"]["style"]["id"] == "hard" and by["vocal1"]["volume_db"] == 2.0 and by["beat"]["volume_db"] == -3.5
    assert any(e["label"].startswith("Claude: Hard") for e in call(M, "kb_history", pid=pid)["entries"])
    r = beat_mcp.apply_ai_mix_instruction(pid, "anlamsız bir şey", "vocal1")
    assert r["ok"] and by["vocal1"]["style"]["id"] == "hard"
    assert beat_studio.load_project(pid)["project"]["tracks"][1]["style"]["id"] == "storytelling"


def test_master_to_target_true_peak_ceiling():
    """30.11: -14 LUFS'te gercek tepe -1 dBTP'yi asmamali (Windows'ta +1.3 dBTP tasma bulundu)."""
    import numpy as np
    from app.core import beat_studio, beat_analysis as ba
    sr = 48000
    t = np.arange(sr * 8) / sr
    # ara ornek tepesi yuksek, yogun bir sinyal (kare dalgaya yakin + yuksek frekans)
    x = np.sign(np.sin(2 * np.pi * 997 * t)) * 0.5 + 0.3 * np.sin(2 * np.pi * 11025.3 * t)
    mix = np.stack([x, x], axis=1).astype("float32")
    out = beat_studio.master_to_target(mix, sr, -14.0)
    assert ba.true_peak_db(out) <= -0.95
    lu = ba.loudness(out)["integrated"]
    assert lu is not None and lu <= -13.5

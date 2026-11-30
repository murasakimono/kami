"""Kami Beat "AI miks" cubugu (arayuz): dogal dil direktifini B1 MCP araclarina yonlendirir.

Eskiden anahtar kelimeyle FX zinciri yazan kucuk bir fonksiyondu; artik ayni ifadeleri gercek cekirdek araclara
(beat_mcp_server: kb_style_apply, kb_track_set, kb_fx_*, kb_vocal_space, kb_clean_apply) cevirir. Boylece arayuz
cubugu da Claude'un MCP uzerinden yaptigiyla AYNI isi yapar (ayni gunluk, kb_undo ile geri alinir).
Gercek MCP sunucusu: app/core/beat_mcp_server.py (`Kami.exe --beat-mcp`).
"""
from __future__ import annotations

from typing import Any

# (anahtar kelimeler, tarz onayari) — ilk eslesen uygulanir
_STYLE_KEYS: list[tuple[tuple[str, ...], str]] = [
    (("drill",), "karanlik_drill"),
    (("hyperpop",), "hyperpop"),
    (("phonk",), "phonk"),
    (("boom bap", "boombap", "90"), "boom_bap"),
    (("lofi", "lo-fi", "duygusal", "sıcak", "sicak"), "lofi"),
    (("sinematik", "dramatik", "nf "), "sinematik"),
    (("telefon", "radyo"), "telefon_radyo"),
    (("diss",), "disstrack"),
    (("hard", "rage", "sert", "agresif"), "hard"),
    (("soft", "yumuşak", "yumusak", "r&b", "rnb"), "soft"),
    (("trap", "melodik", "parlak"), "temiz_trap"),
    (("hikaye", "hikâye", "storytelling", "temiz rap", "kuru", "dry", "punch"), "storytelling"),
]


def _has(inst: str, keys: tuple[str, ...]) -> bool:
    return any(k in inst for k in keys)


def apply_ai_mix_instruction(project_id: str, instruction: str, track_id: str = "vocal1") -> dict[str, Any]:
    """Kullanici (AI miks cubugu) direktifini MCP araclariyla uygular. Donus: {ok, actions, project}."""
    from app.core import beat_mcp_server as M
    try:
        proj = M.load(project_id)
        tr = M._track(proj, track_id, "vocal1")
    except M.ToolError as exc:
        return {"ok": False, "error": str(exc)}
    pid, tid = proj["id"], tr["id"]
    inst = " " + str(instruction or "").lower() + " "
    actions: list[str] = []

    def run(fn, *a, **kw):
        try:
            r = fn(*a, pid=pid, **kw)
            actions.append(str(r.get("summary") or "tamam"))
            return r
        except M.ToolError as exc:
            actions.append(f"Yapılamadı: {exc}")
            return None

    if _has(inst, ("atk", "gürültü", "gurultu", "temizle", "denoise", "iphone", "nefes")):
        run(M.kb_clean_apply, track=tid, wait=55)
    style = next((sid for keys, sid in _STYLE_KEYS if _has(inst, keys)), "")
    if style:
        run(M.kb_style_apply, style, track=tid)
    if _has(inst, ("öne çıkar", "one cikar", "vokal ses", "vokal yükselt", "vokal yukselt", "vokal art", "vokali aç", "vokali ac")):
        run(M.kb_track_set, tid, volume_db=min(6.0, float(tr.get("volume_db") or 0.0) + 2.0))
    if _has(inst, ("beat kıs", "beat kis", "altyapı kıs", "altyapi kis", "beati kıs", "beati kis")):
        b = next((t for t in proj.get("tracks") or [] if t.get("role") == "beat"), None)
        if b:
            run(M.kb_track_set, b["id"], volume_db=max(-24.0, float(b.get("volume_db") or 0.0) - 2.0))
    if _has(inst, ("yer aç", "yer ac", "maskel")):
        run(M.kb_vocal_space, on=True)
    cur = M.load(pid)
    trc = M._track(cur, tid)
    sends = dict(trc.get("sends") or {})
    has_bus = bool(cur.get("buses"))
    if "reverb" in inst and _has(inst, ("azalt", "kıs", "kis", "kuru")):
        if has_bus and "reverb" in sends:
            run(M.kb_track_set, tid, sends={"reverb": max(-60.0, float(sends["reverb"]) - 6.0)})
        else:
            idx = next((i for i, f in enumerate(trc.get("fx") or []) if f.get("type") == "reverb"), None)
            if idx is not None:
                w = float((trc["fx"][idx]).get("wet_level", 0.15))
                run(M.kb_fx_set_param, "wet_level", max(0.03, round(w * 0.5, 2)), index=idx, track=tid)
    elif "reverb" in inst and _has(inst, ("art", "ekle", "büyüt", "buyut", "aç", " ac")):
        if has_bus:
            run(M.kb_track_set, tid, sends={"reverb": min(0.0, float(sends.get("reverb", -24.0)) + 6.0)})
        else:
            run(M.kb_fx_add, type="reverb", params={"room_size": 0.45, "wet_level": 0.2, "dry_level": 0.88}, track=tid)
    if "delay" in inst and _has(inst, ("ekle", "art", "aç", " ac")):
        if has_bus:
            run(M.kb_track_set, tid, sends={"delay": min(0.0, float(sends.get("delay", -24.0)) + 6.0)})
        else:
            run(M.kb_fx_add, type="delay", params={"delay_seconds": 0.25, "feedback": 0.2, "mix": 0.15}, track=tid)
    if _has(inst, ("saturasyon", "kirli", "distortion")) and not style:
        idx = next((i for i, f in enumerate(trc.get("fx") or []) if f.get("type") == "distortion"), None)
        if idx is not None:
            run(M.kb_fx_set_param, "drive_db", min(10.0, float(trc["fx"][idx].get("drive_db", 3.0)) + 2.5), index=idx, track=tid)
        else:
            run(M.kb_fx_add, type="distortion", params={"drive_db": 4.5}, track=tid)
    if not actions:
        run(M.kb_style_apply, "storytelling", track=tid)     # varsayilan: net, kuru, anlasilir vokal zinciri
    out = M.load(pid)
    return {"ok": True, "actions": actions, "project": out}

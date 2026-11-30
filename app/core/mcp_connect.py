"""Kami B1: "Claude masaüstüne bağla" — Kami'nin MCP sunucularini (Beat, Studio, Picture) Claude Desktop
yapilandirmasina ekler / kaldirir. YALNIZ kullanici Ayarlar'daki dugmeye bastiginda calisir.

Yapilandirma dosyasi adaylari (Windows):
  1) %APPDATA%\\Claude\\claude_desktop_config.json                              (klasik kurulum)
  2) %LOCALAPPDATA%\\Claude-Data\\claude_*\\claude_desktop_config.json          (yeni / MSIX kurulum)
  3) %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude\\claude_desktop_config.json  (Store sanallastirmasi)
Birden cok mevcut aday varsa EN SON DEGISEN. Hicbiri yoksa: Claude-Data klasoru varsa orasi, yoksa 1).
Kurallar: once yedek (<dosya>.kami-yedek-<zaman>), diger anahtarlara DOKUNULMAZ, yalniz mcpServers altinda
kami-beat / kami-studio / kami-picture eklenir/guncellenir/silinir; atomik yazim. Tekrar baglama idempotent.
Saf fonksiyonlar (merge_servers, remove_servers, server_entries, pick_config) testlidir.
"""
from __future__ import annotations

import copy
import glob
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

SERVERS: dict[str, dict[str, str]] = {
    "kami-beat": {"flag": "--beat-mcp", "module": "app.core.beat_mcp_server", "label": "Kami Beat",
                  "desc": "Vokal/beat projesini Claude'la konuşarak miksle"},
    "kami-studio": {"flag": "--studio-mcp", "module": "app.core.studio_mcp", "label": "Kami Studio",
                    "desc": "Video düzenleme (zaman çizelgesi, altyazı, dışa aktarma)"},
    "kami-picture": {"flag": "--picture-mcp", "module": "app.core.picture_mcp", "label": "Kami Picture",
                     "desc": "Görsel düzenleme (Photoshop/Lightroom benzeri araçlar)"},
}
CONFIG_NAME = "claude_desktop_config.json"


def server_entries(frozen: bool, executable: str, root: str, names: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """mcpServers girdileri. frozen: Kami.exe --xxx-mcp; gelistirme: venv python -m modul (+ PYTHONPATH = repo;
    Claude Desktop 'cwd' alanini belgelemedigi icin modul yolu PYTHONPATH ile bulunur)."""
    out: dict[str, dict[str, Any]] = {}
    for name, s in SERVERS.items():
        if names and name not in names:
            continue
        if frozen:
            out[name] = {"command": str(executable), "args": [s["flag"]]}
        else:
            out[name] = {"command": str(executable), "args": ["-m", s["module"]], "env": {"PYTHONPATH": str(root)}}
    return out


def merge_servers(data: Any, entries: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Yeni sozluk: mcpServers altina entries yazilir; diger tum anahtarlar ve diger sunucular aynen kalir."""
    out = copy.deepcopy(data) if isinstance(data, dict) else {}
    ms = out.get("mcpServers")
    if not isinstance(ms, dict):
        ms = {}
    ms = dict(ms)
    for k, v in entries.items():
        ms[k] = copy.deepcopy(v)
    out["mcpServers"] = ms
    return out


def remove_servers(data: Any, names: list[str]) -> dict[str, Any]:
    out = copy.deepcopy(data) if isinstance(data, dict) else {}
    ms = out.get("mcpServers")
    if isinstance(ms, dict):
        ms = {k: v for k, v in ms.items() if k not in names}
        out["mcpServers"] = ms
    return out


def server_status(data: Any, entries: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    ms = (data or {}).get("mcpServers") if isinstance(data, dict) else None
    ms = ms if isinstance(ms, dict) else {}
    out = {}
    for name, want in entries.items():
        have = ms.get(name)
        out[name] = {"registered": isinstance(have, dict), "current": have == want if isinstance(have, dict) else False,
                     "label": SERVERS[name]["label"], "desc": SERVERS[name]["desc"]}
    return out


def config_candidates(env: dict[str, str] | None = None) -> list[Path]:
    env = dict(os.environ if env is None else env)
    out: list[Path] = []
    appdata = env.get("APPDATA") or ""
    local = env.get("LOCALAPPDATA") or ""
    if appdata:
        out.append(Path(appdata) / "Claude" / CONFIG_NAME)
    if local:
        out += [Path(p) for p in sorted(glob.glob(os.path.join(local, "Claude-Data", "claude_*", CONFIG_NAME)))]
        out += [Path(p) for p in sorted(glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming",
                                                               "Claude", CONFIG_NAME)))]
    if not out:                                           # Windows disi (gelistirme): bilinen yerler
        home = Path.home()
        out += [home / "Library" / "Application Support" / "Claude" / CONFIG_NAME, home / ".config" / "Claude" / CONFIG_NAME]
    return out


def pick_config(cands: list[Path], env: dict[str, str] | None = None) -> Path:
    """Mevcutlardan en son degisen; yoksa Claude-Data klasoru (varsa) ya da ilk aday."""
    exist = [p for p in cands if p.is_file()]
    if exist:
        return max(exist, key=lambda p: p.stat().st_mtime)
    env = dict(os.environ if env is None else env)
    local = env.get("LOCALAPPDATA") or ""
    if local:
        dirs = sorted(glob.glob(os.path.join(local, "Claude-Data", "claude_*")), key=os.path.getmtime, reverse=True)
        if dirs:
            return Path(dirs[0]) / CONFIG_NAME
    return cands[0] if cands else Path.home() / ".config" / "Claude" / CONFIG_NAME


def read_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    txt = path.read_text("utf-8-sig")
    if not txt.strip():
        return {}
    d = json.loads(txt)
    if not isinstance(d, dict):
        raise ValueError("config_not_object")
    return d


def backup(path: Path) -> str:
    if not path.is_file():
        return ""
    b = path.with_name(f"{path.name}.kami-yedek-{time.strftime('%Y%m%d-%H%M%S')}")
    b.write_bytes(path.read_bytes())
    return str(b)


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".kami.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)


def _runtime() -> tuple[bool, str, str]:
    from app import paths
    return bool(paths.FROZEN), str(sys.executable), str(paths.ROOT)


def status(config: str = "", env: dict[str, str] | None = None) -> dict[str, Any]:
    frozen, exe, root = _runtime()
    entries = server_entries(frozen, exe, root)
    cands = config_candidates(env)
    path = Path(config) if config else pick_config(cands, env)
    err = ""
    try:
        data = read_config(path)
    except (OSError, ValueError) as exc:
        data, err = {}, f"Yapılandırma okunamadı: {exc}"
    return {"ok": True, "config": str(path), "exists": path.is_file(), "candidates": [str(p) for p in cands],
            "servers": server_status(data, entries), "error": err, "frozen": frozen}


def connect(names: list[str] | None = None, config: str = "", env: dict[str, str] | None = None) -> dict[str, Any]:
    frozen, exe, root = _runtime()
    entries = server_entries(frozen, exe, root, names)
    path = Path(config) if config else pick_config(config_candidates(env), env)
    try:
        data = read_config(path)
    except ValueError:
        return {"ok": False, "error": "Claude yapılandırma dosyası bozuk (geçerli JSON değil); elle düzeltmeden yazmıyorum.",
                "config": str(path)}
    bk = backup(path)
    new = merge_servers(data, entries)
    write_json_atomic(path, new)
    return {"ok": True, "config": str(path), "backup": bk, "added": sorted(entries),
            "note": "Claude masaüstü uygulamasını tamamen kapatıp (tepsiden de) yeniden başlat; araçlar sonra görünür."}


def disconnect(names: list[str] | None = None, config: str = "", env: dict[str, str] | None = None) -> dict[str, Any]:
    names = names or list(SERVERS)
    path = Path(config) if config else pick_config(config_candidates(env), env)
    if not path.is_file():
        return {"ok": True, "config": str(path), "removed": [], "note": "Yapılandırma dosyası yok."}
    try:
        data = read_config(path)
    except ValueError:
        return {"ok": False, "error": "Claude yapılandırma dosyası bozuk; dokunmadım.", "config": str(path)}
    bk = backup(path)
    had = [n for n in names if n in ((data.get("mcpServers") or {}) if isinstance(data.get("mcpServers"), dict) else {})]
    write_json_atomic(path, remove_servers(data, names))
    return {"ok": True, "config": str(path), "backup": bk, "removed": had,
            "note": "Claude'u yeniden başlatınca Kami araçları kaybolur."}

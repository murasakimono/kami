"""Kami Beat B5b: bulut (Drive) yedegi — esitleme klasorune yedek (OAuth / API YOK).

Klasor: "Google Drive for desktop" otomatik bulunur (Windows: tum surucu harflerinde 'My Drive' / "Drive'ım" ...;
%USERPROFILE%\\Google Drive; DriveFS kayit defteri HKCU\\Software\\Google\\DriveFS okunabiliyorsa oradaki surucu;
macOS ~/Library/CloudStorage/GoogleDrive-*/My Drive). Bulunamazsa kullanici herhangi bir klasor secer (OneDrive /
Dropbox da olur). Ayar: beat_cloud_dir.

Yerlesim:
  <bulut>/Kami Beat Yedek/<proje adi>/<proje adi> <tarih>.kbeatpack   (zip: manifest.json + project.json +
                                                                       versions/index.json + surum JSON'lari)
  <bulut>/Kami Beat Yedek/<proje adi>/assets/<sha1>.<ext>             (icerik adresli ses: ayni ses bir kez;
                                                                       degismeyen beat tekrar kopyalanmaz)
Manifest: bicim surumu, proje, her ses icin {key, sha1, size, orig (ozgun yol), name}. Paket ve ses once yerel
gecici dosyaya / '.~...tmp' adina yazilip atomik tasinir (Drive yarim dosya esitlemesin). Saklama: proje basina son N
paket; hicbir paketin kullanmadigi asset silinir. Gizli bilgi YOK: pakete yalniz proje/surum JSON'u ve ses dosyalari
girer (settings.json, DPAPI .bin, token girmez; ses uzantisi olmayan yol atlanir).

Geri yukleme: paket -> DATA_DIR/beat_recordings/restored/<proje>/ altina sesler acilir, proje (ve surumleri) yeni
yollara baglanir (ozgun yol Windows ya da posix olabilir); yeni kimlikle ya da mevcutun ustune (once surum kaydi)."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import ntpath
import os
import re
import shutil
import string
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from app import paths

log = logging.getLogger("kami.beat_cloud")

FORMAT = "kbeatpack"
FORMAT_VER = 1
ROOT_NAME = "Kami Beat Yedek"
AUDIO_EXT = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".aif", ".aiff", ".opus", ".wma")
DRIVE_NAMES = ("My Drive", "Drive'ım", "Drive’ım", "Drive'im", "Mi unidad", "Mon Drive", "Meine Ablage", "Il mio Drive")
DEFAULT_KEEP = 10
_LOCK = threading.Lock()


def _settings(settings=None):
    if settings is not None:
        return settings
    from app.core.settings import Settings
    return Settings()


def _bs():
    from app.core import beat_studio
    return beat_studio


# ---------------------------------------------------------------- klasor bulma
def _registry_mounts() -> list[str]:
    """DriveFS kayit defteri: surucu harfi / baglama yolu iceren dize degerleri (okunamazsa bos)."""
    if os.name != "nt":
        return []
    out = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Google\DriveFS") as k:
            i = 0
            while True:
                try:
                    name, val, _t = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if isinstance(val, str):
                    for m in re.findall(r"([A-Za-z]:\\[^\"]*|[A-Za-z]:)", val):
                        if "mount" in str(name).lower() or len(m) <= 3:
                            out.append(m if len(m) > 2 else m + "\\")
    except Exception:
        log.debug("DriveFS kayit defteri okunamadi", exc_info=True)
    return out


def drive_candidates(roots: list[str] | None = None, home: str | None = None,
                     registry: list[str] | None = None) -> list[dict[str, Any]]:
    """Google Drive for desktop klasoru adaylari (var olanlar). roots: surucu kokleri (testte sahte)."""
    if roots is None:
        roots = [f"{L}:\\" for L in string.ascii_uppercase] if os.name == "nt" else []
    home = home if home is not None else os.path.expanduser("~")
    regs = _registry_mounts() if registry is None else registry
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(p: str, how: str, kind: str = "gdrive") -> None:
        try:
            if p and os.path.isdir(p):
                key = os.path.normcase(os.path.abspath(p))
                if key not in seen:
                    seen.add(key)
                    found.append({"path": p, "how": how, "kind": kind})
        except OSError:
            pass
    for r in regs:
        for nm in DRIVE_NAMES:
            add(os.path.join(r, nm), "kayıt defteri (DriveFS)")
    for r in roots:
        for nm in DRIVE_NAMES:
            add(os.path.join(r, nm), f"sürücü {r.rstrip(chr(92)).rstrip('/')}")
    for base in (os.path.join(home, "Google Drive"),):
        for nm in DRIVE_NAMES:
            add(os.path.join(base, nm), "kullanıcı klasörü")
        add(base, "kullanıcı klasörü (eski Yedekle ve Eşitle)")
    cs = os.path.join(home, "Library", "CloudStorage")
    if os.path.isdir(cs):
        for d in sorted(os.listdir(cs)):
            if d.startswith("GoogleDrive"):
                for nm in DRIVE_NAMES:
                    add(os.path.join(cs, d, nm), "macOS CloudStorage")
    return found


def other_sync_dirs(home: str | None = None, env: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """OneDrive / Dropbox (secim onerisi)."""
    home = home if home is not None else os.path.expanduser("~")
    env = os.environ if env is None else env
    out = []
    for p, kind in ((env.get("OneDrive", ""), "onedrive"), (os.path.join(home, "OneDrive"), "onedrive"),
                    (os.path.join(home, "Dropbox"), "dropbox")):
        if p and os.path.isdir(p) and not any(os.path.normcase(p) == os.path.normcase(x["path"]) for x in out):
            out.append({"path": p, "kind": kind, "how": "eşitleme klasörü"})
    return out


def status(settings=None, roots=None, home=None, registry=None) -> dict[str, Any]:
    st = _settings(settings)
    cfg = str(st.get("beat_cloud_dir", "") or "").strip()
    cands = drive_candidates(roots, home, registry)
    others = other_sync_dirs(home)
    if cfg:
        d, src = cfg, "ayar"
    elif cands:
        d, src = cands[0]["path"], "otomatik (Google Drive)"
    else:
        d, src = "", ""
    ok = bool(d) and os.path.isdir(d)
    msg = (f"Yedek klasörü: {d} ({src})" if ok else
           ("Seçili klasör bulunamadı: " + d if d else
            "Google Drive klasörü bulunamadı — 'Google Drive for desktop' kur ya da herhangi bir eşitleme klasörü seç."))
    return {"ok": ok, "dir": d, "source": src, "candidates": cands, "others": others, "message": msg,
            "auto_bounce": bool(st.get("beat_cloud_auto_bounce", False)),
            "auto_daily": bool(st.get("beat_cloud_auto_daily", False)),
            "keep": int(st.get("beat_cloud_keep", DEFAULT_KEEP) or DEFAULT_KEEP)}


# ---------------------------------------------------------------- paket
def _safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s or "")).strip(" .")
    return (s or "Proje")[:60]


def _sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


_SHA_CACHE: dict[tuple, str] = {}


def file_sha1(path: str) -> str:
    st = os.stat(path)
    k = (os.path.normcase(os.path.abspath(path)), st.st_size, int(st.st_mtime))
    if k not in _SHA_CACHE:
        if len(_SHA_CACHE) > 4096:
            _SHA_CACHE.clear()
        _SHA_CACHE[k] = _sha1(path)
    return _SHA_CACHE[k]


def audio_paths(proj: dict[str, Any]) -> list[str]:
    """Projenin kullandigi TUM kaynak sesler (kanal yolu, take'ler, klipler, referans, master referansi).
    Temizlik/tune onbellekleri dahil degil (ayarlardan yeniden uretilir)."""
    out: list[str] = []

    def add(p: Any) -> None:
        p = str(p or "")
        if p and p.lower().endswith(AUDIO_EXT) and p not in out:
            out.append(p)
    for t in proj.get("tracks") or []:
        add(t.get("path"))
        for tk in t.get("takes") or []:
            if isinstance(tk, dict):
                add(tk.get("path"))
        for c in t.get("clips") or []:
            if isinstance(c, dict):
                add(c.get("path"))
    r = proj.get("reference")
    if isinstance(r, dict):
        add(r.get("path"))
    add(proj.get("reference_path"))
    add((proj.get("master") or {}).get("ref_path"))
    return out


def _remap(proj: dict[str, Any], mp: dict[str, str]) -> dict[str, Any]:
    p = copy.deepcopy(proj)

    def m(v: Any) -> Any:
        return mp.get(str(v), v) if v else v
    for t in p.get("tracks") or []:
        if t.get("path"):
            t["path"] = m(t["path"])
        for tk in t.get("takes") or []:
            if isinstance(tk, dict) and tk.get("path"):
                tk["path"] = m(tk["path"])
        for c in t.get("clips") or []:
            if isinstance(c, dict):
                if c.get("path"):
                    c["path"] = m(c["path"])
                if isinstance(c.get("clean"), dict):           # temizlik onbellegi baska PC'de yok: yeniden uretilir
                    c["clean"].pop("file", None)
    if isinstance(p.get("reference"), dict) and p["reference"].get("path"):
        p["reference"]["path"] = m(p["reference"]["path"])
    if p.get("reference_path"):
        p["reference_path"] = m(p["reference_path"])
    if isinstance(p.get("master"), dict) and p["master"].get("ref_path"):
        p["master"]["ref_path"] = m(p["master"]["ref_path"])
    p["last_mixdown"] = ""
    return p


def _copy_atomic(src: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".~{dst.name}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def project_dir(cloud_dir: str, proj_name: str) -> Path:
    return Path(cloud_dir) / ROOT_NAME / _safe_name(proj_name)


def backup_now(pid: str, cloud_dir: str | None = None, keep: int | None = None, settings=None,
               self_contained: bool = False, reason: str = "elle") -> dict[str, Any]:
    """Projeyi bulut klasorune yedekler. Donus: {ok, path, assets_new, assets_reused, bytes_copied, files}."""
    if cloud_dir is None:
        st = status(settings)
        if not st["ok"]:
            return {"ok": False, "error": "no_cloud_dir", "message": st["message"]}
        cloud_dir = st["dir"]
        keep = st["keep"] if keep is None else keep
    if not cloud_dir or not os.path.isdir(cloud_dir):
        return {"ok": False, "error": "no_cloud_dir", "message": f"Klasör yok: {cloud_dir}"}
    keep = DEFAULT_KEEP if keep is None else max(1, int(keep))
    ld = _bs().load_project(pid)
    if not ld.get("ok"):
        return {"ok": False, "error": ld.get("error") or "not_found"}
    proj = ld["project"]
    from app.core import beat_versions
    pdir = project_dir(cloud_dir, proj.get("name") or pid)
    adir = pdir / "assets"
    files, missing = [], []
    new_n = reused = 0
    copied = 0
    with _LOCK:
        for src in audio_paths(proj):
            if not os.path.isfile(src):
                missing.append(src)
                continue
            sha = file_sha1(src)
            ext = os.path.splitext(src)[1].lower()
            key = f"assets/{sha}{ext}"
            size = os.path.getsize(src)
            dst = adir / f"{sha}{ext}"
            if not self_contained:
                if dst.is_file() and dst.stat().st_size == size:
                    reused += 1
                else:
                    _copy_atomic(src, dst)
                    new_n += 1
                    copied += size
            files.append({"key": key, "sha1": sha, "size": size, "orig": src, "name": ntpath.basename(src)})
        stamp = time.strftime("%Y-%m-%d %H.%M.%S")
        name = f"{_safe_name(proj.get('name') or pid)} {stamp}.kbeatpack"
        manifest = {"format": FORMAT, "v": FORMAT_VER, "created": time.time(), "created_str": stamp,
                    "project_id": proj.get("id"), "project_name": proj.get("name"), "reason": reason,
                    "self_contained": bool(self_contained), "files": files, "missing": missing,
                    "versions": len(beat_versions.read_index(pid))}
        tmpd = Path(tempfile.mkdtemp(prefix="kbpack_", dir=str(_tmp_root())))
        try:
            local = tmpd / name
            with zipfile.ZipFile(local, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
                z.writestr("project.json", json.dumps(proj, ensure_ascii=False))
                z.writestr("versions/index.json", json.dumps({"versions": beat_versions.read_index(pid)},
                                                             ensure_ascii=False))
                for e in beat_versions.read_index(pid):
                    vf = beat_versions.versions_dir(pid) / f"{e['id']}.json"
                    if vf.is_file():
                        z.write(vf, f"versions/{e['id']}.json")
                if self_contained:
                    done = set()
                    for f in files:
                        if f["key"] not in done:
                            z.write(f["orig"], f["key"])
                            done.add(f["key"])
                            copied += f["size"]
            dst = pdir / name
            _copy_atomic(str(local), dst)
        finally:
            shutil.rmtree(tmpd, ignore_errors=True)
        pruned = prune(pdir, keep)
    try:
        _mark(pid)
    except OSError:
        pass
    return {"ok": True, "path": str(dst), "dir": str(pdir), "files": len(files), "assets_new": new_n,
            "assets_reused": reused, "bytes_copied": copied, "missing": missing, "pruned": pruned,
            "summary": f"Yedeklendi: {dst.name} ({len(files)} ses; {new_n} yeni, {reused} zaten bulutta)"
                       + (f"; {len(missing)} dosya diskte yok" if missing else "")}


def _tmp_root() -> Path:
    d = paths.DATA_DIR / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_manifest(pack: str) -> dict[str, Any] | None:
    try:
        with zipfile.ZipFile(pack) as z:
            m = json.loads(z.read("manifest.json").decode("utf-8"))
        return m if isinstance(m, dict) and m.get("format") == FORMAT else None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def prune(pdir: Path, keep: int) -> list[str]:
    """Son keep paket kalir; hicbir kalan paketin kullanmadigi asset silinir."""
    packs = sorted(pdir.glob("*.kbeatpack"), key=lambda p: p.name)   # ad = "<proje> YYYY-AA-GG SS.DD.ss" (esitleme mtime'i degistirebilir)
    gone = []
    for p in packs[:-keep] if keep > 0 else []:
        try:
            p.unlink()
            gone.append(p.name)
        except OSError:
            pass
    used = set()
    for p in pdir.glob("*.kbeatpack"):
        m = read_manifest(str(p))
        for f in (m or {}).get("files") or []:
            used.add(os.path.basename(f.get("key", "")))
    adir = pdir / "assets"
    if adir.is_dir():
        for a in adir.iterdir():
            if a.is_file() and a.name not in used and not a.name.startswith(".~"):
                try:
                    a.unlink()
                except OSError:
                    pass
    return gone


def list_backups(cloud_dir: str | None = None, project_name: str = "", settings=None) -> dict[str, Any]:
    if cloud_dir is None:
        st = status(settings)
        cloud_dir = st["dir"] if st["ok"] else ""
    root = Path(cloud_dir or "") / ROOT_NAME
    out = []
    if cloud_dir and root.is_dir():
        dirs = [project_dir(cloud_dir, project_name)] if project_name else [d for d in root.iterdir() if d.is_dir()]
        for d in dirs:
            for p in d.glob("*.kbeatpack"):
                m = read_manifest(str(p)) or {}
                out.append({"path": str(p), "name": p.name, "project": m.get("project_name") or d.name,
                            "project_id": m.get("project_id"), "created": m.get("created") or p.stat().st_mtime,
                            "when": time.strftime("%d.%m.%Y %H:%M", time.localtime(m.get("created") or p.stat().st_mtime)),
                            "files": len(m.get("files") or []), "size": p.stat().st_size, "reason": m.get("reason", "")})
    out.sort(key=lambda e: -float(e["created"] or 0))
    return {"ok": True, "dir": cloud_dir, "backups": out}


# ---------------------------------------------------------------- geri yukleme
def restored_root() -> Path:
    d = _bs().recordings_dir() / "restored"
    d.mkdir(parents=True, exist_ok=True)
    return d


def restore(pack: str, mode: str = "new", target_pid: str = "", restore_versions: bool = True) -> dict[str, Any]:
    """Paketi acar, sesleri restored/<proje>/ altina koyar, yollari baglar. mode: 'new' (yeni kimlik) |
    'overwrite' (target_pid ya da paketteki kimlik; once mevcut durumun surumu)."""
    from app.core import beat_sync, beat_versions
    m = read_manifest(pack)
    if m is None:
        return {"ok": False, "error": "bad_pack"}
    if int(m.get("v") or 0) > FORMAT_VER:
        return {"ok": False, "error": "newer_format"}
    pdir = Path(pack).parent
    with zipfile.ZipFile(pack) as z:
        proj = json.loads(z.read("project.json").decode("utf-8"))
        names = set(z.namelist())
        dest = restored_root() / _safe_name(m.get("project_name") or proj.get("name") or "Proje")
        dest.mkdir(parents=True, exist_ok=True)
        mp: dict[str, str] = {}
        missing = []
        for f in m.get("files") or []:
            nm = _safe_name(os.path.splitext(f.get("name") or "ses")[0]) + os.path.splitext(f.get("name") or ".wav")[1]
            out = dest / nm
            if out.exists() and (out.stat().st_size != f.get("size") or file_sha1(str(out)) != f.get("sha1")):
                out = dest / f"{f['sha1'][:8]}_{nm}"
            if not out.exists():
                if f["key"] in names:
                    tmp = out.with_name(f".~{out.name}.tmp")
                    with z.open(f["key"]) as src, open(tmp, "wb") as fh:
                        shutil.copyfileobj(src, fh)
                    os.replace(tmp, out)
                elif (pdir / f["key"]).is_file():
                    _copy_atomic(str(pdir / f["key"]), out)
                else:
                    missing.append(f.get("name"))
                    continue
            if file_sha1(str(out)) != f.get("sha1"):
                missing.append(f.get("name"))
                continue
            mp[str(f["orig"])] = str(out)
        vers = []
        if restore_versions and "versions/index.json" in names:
            try:
                idx = json.loads(z.read("versions/index.json").decode("utf-8")).get("versions") or []
                for e in idx:
                    k = f"versions/{e.get('id')}.json"
                    if k in names:
                        vers.append((e, json.loads(z.read(k).decode("utf-8"))))
            except (ValueError, KeyError):
                vers = []
    new = _remap(proj, mp)
    if mode == "overwrite":
        pid = str(target_pid or proj.get("id") or "")
        cur = _bs().load_project(pid) if pid else {"ok": False}
        if cur.get("ok"):
            beat_versions.save(pid, "", "pre_restore", cur["project"], dedupe=False, note="buluttan geri yükleme")
            new["rev"] = beat_sync.rev_of(cur["project"])
        else:
            new.pop("rev", None)
        new["id"] = pid
    else:
        new["id"] = uuid.uuid4().hex[:10]
        new.pop("rev", None)
        if _bs()._proj_file(str(proj.get("id") or "")).is_file():
            new["name"] = f"{proj.get('name') or 'Proje'} (yedekten)"[:80]
    res = _bs().save_project(new)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "save_failed"}
    nv = 0
    if vers and mode != "overwrite":
        for e, snap in vers:
            snap = _remap(snap, mp)
            snap["id"] = new["id"]
            r = beat_versions.save(new["id"], e.get("name", ""), e.get("source", "manual"), snap,
                                   now=float(e.get("t") or time.time()), dedupe=False)
            nv += 1 if r.get("ok") else 0
    return {"ok": True, "pid": new["id"], "name": new.get("name"), "dir": str(dest), "files": len(mp),
            "missing": missing, "versions": nv, "project": new,
            "summary": f"Geri yüklendi: {new.get('name')} ({len(mp)} ses → {dest})"
                       + (f"; eksik: {', '.join(missing)}" if missing else "")}


# ---------------------------------------------------------------- otomatik
def _last_auto_file() -> Path:
    return paths.DATA_DIR / "beat_cloud_last.json"


def _last(pid: str) -> float:
    try:
        return float(json.loads(_last_auto_file().read_text("utf-8")).get(pid) or 0)
    except (OSError, ValueError):
        return 0.0


def _mark(pid: str) -> None:
    fp = _last_auto_file()
    try:
        d = json.loads(fp.read_text("utf-8")) if fp.is_file() else {}
    except (OSError, ValueError):
        d = {}
    d[pid] = time.time()
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(d), "utf-8")


def maybe_auto(pid: str, event: str, settings=None, now: float | None = None) -> dict[str, Any] | None:
    """event 'bounce' (ayar acikse bounce sonrasi) | 'daily' (ayar acikse, son yedekten >= 24 saat)."""
    st = status(settings)
    if not st["ok"]:
        return None
    now = time.time() if now is None else now
    if event == "bounce" and st["auto_bounce"]:
        r = backup_now(pid, st["dir"], st["keep"], reason="bounce sonrası")
    elif event == "daily" and st["auto_daily"] and now - _last(pid) >= 86400:
        r = backup_now(pid, st["dir"], st["keep"], reason="günlük")
    else:
        return None
    return r

"""Kami Beat B1: proje dosyasinin surum (rev) / birlestirme / kilit / MCP gunlugu altyapisi.

Ayni .kbeat.json dosyasini iki yazar paylasir: Kami Beat penceresi (800 ms otomatik kayit) ve Claude'un MCP
sunucusu (ayri surec). Kurallar:
  - Her kayit `rev` alanini 1 artirir (beat_studio.save_project). Kayit sirasinda diskteki rev okunur:
      gelen proje rev'i == disk rev'i  -> dogrudan yazilir (rev + 1)
      gelen proje rev'i  < disk rev'i  -> arada baska yazar kaydetmis: REDDETMEDEN 3 yollu birlestirme
                                         (taban = gelen rev'in anlik goruntusu `<id>.history/revs/<rev>.json`,
                                          bizimki = gelen, onlarinki = disk). Taban bulunamazsa son yazan kazanir.
      gelen projede rev yok (eski cagiranlar) -> dogrudan yazilir.
  - Okuma-karsilastirma-yazma surec arasi kilitle (`<id>.lock`, O_EXCL; 10 sn'den eski kilit bayat sayilir).
  - MCP her degisiklikten ONCE projenin anlik goruntusunu `<id>.history/mcp/` altina yazar ve `<id>.mcp.json`
    gunlugune {rev_after, label, pre} satiri ekler: kb_undo / kb_history bunun ustunden calisir. Ayni dosyada
    `busy` bayragi: MCP degisikligi yazilirken arayuz ara durumu yuklemesin.

merge3 saf fonksiyondur (testli): sozluklerde anahtar anahtar, `id` alanli sozluk listelerinde (kanallar, klipler,
bolumler, bus'lar) kimlige gore; iki taraf ayni yaprak degeri farkli degistirdiyse kaydeden taraf (bizimki) kazanir.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

REV_KEEP = 40          # rev anlik goruntuleri (birlestirme tabani)
MCP_KEEP = 30          # MCP oncesi anlik goruntuler (kb_undo)
LOCK_STALE = 10.0      # sn
LOCK_WAIT = 5.0        # sn
BUSY_STALE = 60.0      # sn: bundan eski 'busy' bayragi yok sayilir (cokmus MCP)
_MISSING = object()
_IGNORE_KEYS = ("rev", "updated_at")


# ---------------------------------------------------------------- 3 yollu birlestirme (saf)
def _is_id_list(x: Any) -> bool:
    return isinstance(x, list) and all(isinstance(e, dict) and e.get("id") not in (None, "") for e in x) and \
        len({str(e.get("id")) for e in x}) == len(x)


def _eq(a: Any, b: Any) -> bool:
    return a is b or (a is not _MISSING and b is not _MISSING and a == b)


def merge3(base: Any, ours: Any, theirs: Any) -> Any:
    """3 yollu birlestirme. _MISSING = anahtar yok. Celiskide `ours` (su an kaydeden) kazanir."""
    if _eq(ours, theirs):
        return ours
    if _eq(ours, base):
        return theirs
    if _eq(theirs, base):
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        out: dict[str, Any] = {}
        keys = list(ours.keys()) + [k for k in theirs.keys() if k not in ours]
        for k in keys:
            v = merge3(b.get(k, _MISSING), ours.get(k, _MISSING), theirs.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
        return out
    if _is_id_list(ours) and _is_id_list(theirs):
        b = base if _is_id_list(base) else []
        bmap = {str(e["id"]): e for e in b}
        omap = {str(e["id"]): e for e in ours}
        tmap = {str(e["id"]): e for e in theirs}
        merged: dict[str, Any] = {}
        for k in set(omap) | set(tmap):
            v = merge3(bmap.get(k, _MISSING), omap.get(k, _MISSING), tmap.get(k, _MISSING))
            if v is not _MISSING:
                merged[k] = v
        # sira: bizimkinin sirasi; yalniz onlarda olan yeni ogeler onlardaki selefinin hemen arkasina
        order = [str(e["id"]) for e in ours if str(e["id"]) in merged]
        tid = [str(e["id"]) for e in theirs]
        for i, k in enumerate(tid):
            if k in merged and k not in order:
                prev = next((tid[j] for j in range(i - 1, -1, -1) if tid[j] in order), None)
                order.insert(order.index(prev) + 1 if prev is not None else 0, k)
        return [merged[k] for k in order]
    return ours


def merge_projects(base: dict[str, Any] | None, ours: dict[str, Any], theirs: dict[str, Any]) -> dict[str, Any]:
    """Proje duzeyinde birlestirme: rev/updated_at karsilastirilmaz. Taban yoksa `ours` (son yazan kazanir)."""
    if not isinstance(base, dict):
        return dict(ours)
    strip = lambda d: {k: v for k, v in d.items() if k not in _IGNORE_KEYS}  # noqa: E731
    out = merge3(strip(base), strip(ours), strip(theirs))
    return out if isinstance(out, dict) else dict(ours)


# ---------------------------------------------------------------- yollar
def history_dir(projects_dir: Path, pid: str) -> Path:
    return projects_dir / f"{pid}.history"


def revs_dir(projects_dir: Path, pid: str) -> Path:
    return history_dir(projects_dir, pid) / "revs"


def mcp_dir(projects_dir: Path, pid: str) -> Path:
    return history_dir(projects_dir, pid) / "mcp"


def mcp_log_path(projects_dir: Path, pid: str) -> Path:
    return projects_dir / f"{pid}.mcp.json"


def _atomic(fp: Path, text: str) -> None:
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(fp.name + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, fp)


def rev_of(proj: Any) -> int:
    try:
        return max(0, int((proj or {}).get("rev") or 0))
    except (TypeError, ValueError, AttributeError):
        return 0


def write_rev_snapshot(projects_dir: Path, pid: str, rev: int, text: str) -> None:
    try:
        d = revs_dir(projects_dir, pid)
        _atomic(d / f"{int(rev):08d}.json", text)
        snaps = sorted(d.glob("*.json"))
        for old in snaps[:-REV_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        log.debug("rev anlik goruntusu yazilamadi", exc_info=True)


def read_rev_snapshot(projects_dir: Path, pid: str, rev: int) -> dict[str, Any] | None:
    fp = revs_dir(projects_dir, pid) / f"{int(rev):08d}.json"
    try:
        d = json.loads(fp.read_text("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def read_disk_head(fp: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(fp.read_text("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- kilit (surec ici + surecler arasi)
_TL = threading.local()
_RLOCKS: dict[str, threading.RLock] = {}
_RLOCKS_GUARD = threading.Lock()


def _rlock(key: str) -> threading.RLock:
    with _RLOCKS_GUARD:
        lk = _RLOCKS.get(key)
        if lk is None:
            lk = _RLOCKS[key] = threading.RLock()
        return lk


@contextmanager
def project_lock(projects_dir: Path, pid: str):
    """Yeniden girilebilir kilit. Surecler arasi: <id>.lock (O_EXCL). Zaman asiminda kilitsiz devam eder
    (bayat kilit kullaniciyi kilitlemesin; birlestirme yine de veri kaybini onler)."""
    key = str(projects_dir / pid)
    lk = _rlock(key)
    with lk:
        depth = getattr(_TL, "depth", {})
        _TL.depth = depth
        if depth.get(key):
            depth[key] += 1
            try:
                yield
            finally:
                depth[key] -= 1
            return
        fp = projects_dir / f"{pid}.lock"
        got = False
        t0 = time.monotonic()
        while True:
            try:
                fd = os.open(str(fp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.time()}".encode())
                os.close(fd)
                got = True
                break
            except FileExistsError:
                try:
                    if time.time() - fp.stat().st_mtime > LOCK_STALE:
                        fp.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                if time.monotonic() - t0 > LOCK_WAIT:
                    log.warning("Beat: proje kilidi alinamadi (%s), kilitsiz devam", fp.name)
                    break
                time.sleep(0.02)
            except OSError:
                break
        depth[key] = 1
        try:
            yield
        finally:
            depth[key] = 0
            if got:
                try:
                    fp.unlink(missing_ok=True)
                except OSError:
                    pass


# ---------------------------------------------------------------- MCP gunlugu (kb_undo / kb_history) + busy
def read_mcp_log(projects_dir: Path, pid: str) -> dict[str, Any]:
    try:
        d = json.loads(mcp_log_path(projects_dir, pid).read_text("utf-8"))
        if isinstance(d, dict):
            d.setdefault("entries", [])
            return d
    except (OSError, ValueError):
        pass
    return {"entries": [], "busy": False}


def write_mcp_log(projects_dir: Path, pid: str, log_d: dict[str, Any]) -> None:
    log_d["entries"] = (log_d.get("entries") or [])[-MCP_KEEP:]
    _atomic(mcp_log_path(projects_dir, pid), json.dumps(log_d, ensure_ascii=False, indent=1))


def set_busy(projects_dir: Path, pid: str, busy: bool, label: str = "") -> None:
    d = read_mcp_log(projects_dir, pid)
    d["busy"] = bool(busy)
    d["busy_t"] = time.time()
    if label:
        d["busy_label"] = label
    try:
        write_mcp_log(projects_dir, pid, d)
    except OSError:
        log.debug("mcp busy yazilamadi", exc_info=True)


def is_busy(log_d: dict[str, Any]) -> bool:
    return bool(log_d.get("busy")) and time.time() - float(log_d.get("busy_t") or 0.0) < BUSY_STALE


def write_pre_snapshot(projects_dir: Path, pid: str, proj: dict[str, Any]) -> str:
    """MCP degisikliginden ONCEKI hal. Dosya adi doner."""
    d = mcp_dir(projects_dir, pid)
    name = f"{time.time_ns():020d}.json"
    _atomic(d / name, json.dumps(proj, ensure_ascii=False))
    snaps = sorted(d.glob("*.json"))
    for old in snaps[:-MCP_KEEP]:
        old.unlink(missing_ok=True)
    return name


def read_pre_snapshot(projects_dir: Path, pid: str, name: str) -> dict[str, Any] | None:
    try:
        d = json.loads((mcp_dir(projects_dir, pid) / name).read_text("utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None

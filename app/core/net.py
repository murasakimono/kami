"""Ag yardimcilari.

IPv6 sorunu (04.11 olculdu): bu agda AAAA kaydi donuyor ama IPv6 baglantisi yok. Windows her IPv6 adresine
~21 sn TCP zaman asimi bekliyor -> api.real-debrid.com (2 IPv6 adresi) = 42 sn bekleme, sonra IPv4 0.05 sn.
Cozum: surec icinde getaddrinfo sonucunu IPv4 once siralar (IPv6 yine denenir, sadece sonra). IPv6 hic
calismiyorsa aria2'ye --disable-ipv6 verilir (ipv6_works ile olculur).
"""
from __future__ import annotations

import logging
import socket

log = logging.getLogger(__name__)

_orig_getaddrinfo = socket.getaddrinfo
_patched = False


def _v4_first(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    # kararli siralama: IPv4 adresleri basa, kendi aralarindaki sira korunur
    return sorted(res, key=lambda r: 0 if r[0] == socket.AF_INET else 1)


def prefer_ipv4() -> None:
    global _patched
    if not _patched:
        socket.getaddrinfo = _v4_first
        _patched = True


def ipv6_works(timeout: float = 1.5) -> bool:
    """Genel bir IPv6 adresine (Cloudflare DNS, 443) kisa baglanti denemesi. Ag yoksa ya da IPv6 yoksa False."""
    for addr in ("2606:4700:4700::1111", "2001:4860:4860::8888"):
        s = None
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect((addr, 443))
            return True
        except OSError:
            continue
        finally:
            if s is not None:
                s.close()
    return False


class ExclusiveHTTPServer:
    """Mixin degil fabrika: ThreadingHTTPServer'i Windows'ta PORT PAYLASIMSIZ acar.
    http.server SO_REUSEADDR kullanir; Windows'ta bu, baska bir surecin (ör. ikinci Kami) AYNI portu acmasina ve
    istekleri calmasina izin verir. Burada SO_EXCLUSIVEADDRUSE ile port doluysa OSError alinir."""

    @staticmethod
    def make(addr, handler):
        import socket
        from http.server import ThreadingHTTPServer

        class _S(ThreadingHTTPServer):
            allow_reuse_address = False
            allow_reuse_port = False

            def server_bind(self):
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                super().server_bind()
        return _S(addr, handler)


def content_length(headers) -> int:
    """O1b U3: Content-Length guvenli okuma. Sayi degilse ya da negatifse -1 (cagiran reddeder);
    eskiden ValueError isleyiciyi dusuruyor, -1 ise read(-1) ile baglanti EOF'a kadar asili kaliyordu."""
    try:
        n = int(str(headers.get("Content-Length") or "0").strip())
    except (TypeError, ValueError):
        return -1
    return n if n >= 0 else -1


_WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_upload_name(name: object, default: str = "snap.bin") -> str:
    """O1b S2: telefondan gelen dosya adi -> yalniz harf/rakam/._- (Turkce harfler dahil), Windows ayrilmis adlari yok, en cok 80 karakter."""
    import posixpath   # os.path Windows'ta "a:" onekini surucu sayar; iki platformda ayni sonuc icin
    import re
    base = posixpath.basename(str(name or "").replace("\\", "/")).strip(" .")
    base = re.sub(r"[^\w.\-]+", "_", base, flags=re.UNICODE)[:80].strip("._") or default
    if base.split(".")[0].lower() in _WIN_RESERVED:
        base = "_" + base
    return base

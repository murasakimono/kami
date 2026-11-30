"""B2 testleri: pedalboard ExternalPlugin taklidi — kullanicinin PC'sinden cikarilan GERCEK parametre bicimleriyle
(app/core/data/vst_params_ref.json: string_value, range, choices).

pedalboard davranisi (0.9.x) olabildigince taklit edilir:
- plugin.parameters: {ad: parametre}; parametrede raw_value (0..1), string_value, range (min, max, adim),
  valid_values, is_boolean, get_text_for_raw_value(raw).
- setattr(plugin, ad, deger): sayisal araligi olan parametrede fiziksel deger (aralik disi -> ValueError),
  bool parametrede True/False, secenekli parametrede tam secenek dizgesi; araligi okunamayan (metin) parametrede
  pedalboard metni ayristiramadigi icin ValueError -> set_param ham deger aramasina dusmeli.
- string_value referanstaki bicimle uretilir ('0.0 dB', '50.0 %', '20 kHz', '4.0:1', '1.80 : 1', '100,00',
  '-15.9 dB', 'On'/'Off', 'yes'/'no', '-inf')."""
from __future__ import annotations

import json
import math
import re
from typing import Any

_FMT = re.compile(r"^(\s*)([-+]?)(\d+)(?:([.,])(\d+))?(.*)$")


class _Fmt:
    def __init__(self, sample: str):
        s = str(sample or "")
        m = _FMT.match(s) if s.strip() and s.strip().lower() not in ("-inf", "inf", "off") else None
        self.lead, self.plus, self.sep, self.dec, self.suffix = "", False, ".", 2, ""
        if m:
            self.lead = m.group(1)
            self.plus = m.group(2) == "+"
            self.sep = m.group(4) or "."
            self.dec = len(m.group(5) or "")
            self.suffix = m.group(6)
        else:
            low = s.strip().lower()
            if low.startswith("-inf"):
                self.suffix = s.strip()[4:]
        self.khz = "khz" in self.suffix.lower()

    def __call__(self, v: float) -> str:
        if v == -math.inf:
            return "-inf" + (self.suffix if self.suffix.strip().lower() in ("db", " db") else "")
        if v == math.inf:
            return "inf"
        x = v / 1000.0 if self.khz else v
        txt = f"{x:.{self.dec}f}"
        if self.plus and x > 0:
            txt = "+" + txt
        if self.sep == ",":
            txt = txt.replace(".", ",")
        return self.lead + txt + self.suffix


def _text_domain(sample: str) -> tuple[float, float, bool]:
    """Araligi okunamayan parametre icin taklit alani (lo, hi, raw0_off)."""
    s = str(sample or "").lower()
    if ":" in s:
        return 1.0, 20.0, False
    if "db" in s:
        return -60.0, 0.0, True            # raw 0 -> -inf dB
    if "ms" in s:
        return 0.0, 1000.0, False
    if s.strip() in ("off",):
        return -60.0, 0.0, True
    return 0.0, 100.0, False


class MockParam:
    def __init__(self, name: str, ref: dict[str, Any]):
        from app.core import beat_vstmap
        self.name = name
        self._ref = ref
        self.kind = beat_vstmap.param_kind(None, ref)
        val = str(ref.get("value", ""))
        self._fmt = _Fmt(val)
        rng = ref.get("range") or [None, None, None]
        self.choices = [str(c) for c in ref.get("choices") or []]
        self.is_boolean = self.kind == "bool"
        self.valid_values = list(self.choices) if self.kind in ("choice", "bool") else []
        self.lo = self.hi = self.step = None
        if self.kind == "number":
            self.lo, self.hi = float(rng[0]), float(rng[1])
            self.step = None if rng[2] is None else float(rng[2])
            self.range = (self.lo, self.hi, self.step)
        else:
            self.range = (None, None, None)
        if self.kind == "bool":
            low = val.strip().lower()
            self._on, self._off = ("yes", "no") if low in ("yes", "no") else ("ON", "OFF") if low in ("on", "off") and val.isupper() else ("On", "Off")
        if self.kind == "text":
            self.tlo, self.thi, self.toff = _text_domain(val)
        self.raw_value = self._raw_from_text(val)

    # ---- raw <-> fiziksel ----
    def _num_lo_hi(self):
        lo = self.lo if math.isfinite(self.lo) else -60.0
        hi = self.hi if math.isfinite(self.hi) else max(lo + 1.0, 20.0)
        return lo, hi

    def value_for_raw(self, r: float) -> Any:
        r = max(0.0, min(1.0, float(r)))
        if self.kind == "bool":
            return r >= 0.5
        if self.kind == "choice":
            n = len(self.choices)
            return self.choices[int(round(r * (n - 1)))] if n > 1 else self.choices[0]
        if self.kind == "number":
            if r <= 0.0 and self.lo == -math.inf:
                return -math.inf
            if r >= 1.0 and self.hi == math.inf:
                return math.inf
            lo, hi = self._num_lo_hi()
            v = lo + r * (hi - lo)
            if self.step:
                v = lo + round((v - lo) / self.step) * self.step
            return v
        if r <= 0.0 and self.toff:
            return -math.inf
        return self.tlo + r * (self.thi - self.tlo)

    def raw_for_value(self, v: float) -> float:
        if self.kind == "number":
            if v == -math.inf:
                return 0.0
            if v == math.inf:
                return 1.0
            lo, hi = self._num_lo_hi()
            return max(0.0, min(1.0, (v - lo) / (hi - lo)))
        return max(0.0, min(1.0, (v - self.tlo) / (self.thi - self.tlo)))

    def get_text_for_raw_value(self, r: float) -> str:
        v = self.value_for_raw(r)
        if self.kind == "bool":
            return self._on if v else self._off
        if self.kind == "choice":
            return v
        if self.kind == "text" and v == -math.inf and str(self._ref.get("value", "")).strip().lower() == "off":
            return "Off"
        return self._fmt(v)

    @property
    def string_value(self) -> str:
        return self.get_text_for_raw_value(self.raw_value)

    def _raw_from_text(self, txt: str) -> float:
        from app.core import beat_vstmap
        if self.kind == "bool":
            return 1.0 if beat_vstmap.to_bool(txt) else 0.0
        if self.kind == "choice":
            n = len(self.choices)
            i = self.choices.index(txt) if txt in self.choices else 0
            return i / (n - 1) if n > 1 else 0.0
        v = beat_vstmap.parse_number(txt)
        if v is None:
            return 0.0
        return self.raw_for_value(v)

    # pedalboard setattr kurallari
    def set_physical(self, value: Any) -> None:
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("bool bekleniyor")
            self.raw_value = 1.0 if value else 0.0
            return
        if self.kind == "choice":
            if str(value) not in self.choices:
                raise ValueError(f"gecersiz secenek {value!r}; olanlar {self.choices}")
            self.raw_value = self._raw_from_text(str(value))
            return
        if self.kind == "number":
            v = float(value)
            if not (self.lo <= v <= self.hi):
                raise ValueError(f"{self.name}: {v} aralik disi ({self.lo}..{self.hi})")
            self.raw_value = self.raw_for_value(v)
            return
        raise ValueError(f"{self.name}: metin parametresi ayristirilamadi")


class MockPlugin:
    def __init__(self, ref_name: str):
        from app.core import beat_vstmap
        object.__setattr__(self, "_ref_name", ref_name)
        object.__setattr__(self, "_params", {k: MockParam(k, v) for k, v in beat_vstmap.reference()[ref_name].items()})
        object.__setattr__(self, "setattr_log", [])

    @property
    def parameters(self) -> dict[str, MockParam]:
        return self._params

    def __getattr__(self, name: str) -> Any:
        p = object.__getattribute__(self, "_params").get(name)
        if p is None:
            raise AttributeError(name)
        return p.value_for_raw(p.raw_value)

    def __setattr__(self, name: str, value: Any) -> None:
        p = self._params.get(name)
        if p is None:
            object.__setattr__(self, name, value)
            return
        self.setattr_log.append((name, value))
        p.set_physical(value)

    @property
    def raw_state(self) -> bytes:
        return json.dumps({k: p.raw_value for k, p in self._params.items()}).encode()

    @raw_state.setter
    def raw_state(self, b: bytes) -> None:
        for k, v in json.loads(bytes(b).decode()).items():
            if k in self._params:
                self._params[k].raw_value = float(v)

    def text(self, name: str) -> str:
        return self._params[name].string_value


class MockPedalboard:
    """beat_fx._PB_OVERRIDE icin: load_plugin dosya adindan referans eklentiyi secer."""
    def __init__(self):
        self.loaded: list[str] = []

    def load_plugin(self, path: str) -> MockPlugin:
        from app.core import beat_vstmap
        key = beat_vstmap.key_for(path)
        self.loaded.append(path)
        return MockPlugin(beat_vstmap.ref_name(key))

"""
Domain-agnostic unit extraction, compatibility checking, and deterministic
unit conversion for PrePro-HITL / DAG-MILE.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd


_UNIT_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")

# Unit aliases -> canonical token
_ALIASES: Dict[str, str] = {
    "µg/m3": "ug/m3", "ug/m³": "ug/m3", "mcg/m3": "ug/m3", "ug/m^3": "ug/m3",
    "mg/m³": "mg/m3", "mg/m^3": "mg/m3",
    "g/m³": "g/m3", "g/m^3": "g/m3",
    "kg/m³": "kg/m3", "kg/m^3": "kg/m3",
    "ng/m³": "ng/m3", "ng/m^3": "ng/m3",
    "°c": "c", "degc": "c", "deg c": "c", "celsius": "c", "centigrade": "c",
    "°f": "f", "degf": "f", "deg f": "f", "fahrenheit": "f",
    "kelvin": "k",
    "kilogram": "kg", "kilograms": "kg", "kgs": "kg",
    "gram": "g", "grams": "g", "gm": "g", "gms": "g",
    "milligram": "mg", "milligrams": "mg",
    "microgram": "ug", "micrograms": "ug", "mcg": "ug",
    "lbs": "lb", "pound": "lb", "pounds": "lb",
    "ounce": "oz", "ounces": "oz",
    "kilometer": "km", "kilometers": "km", "kms": "km",
    "meter": "m", "meters": "m", "mtr": "m",
    "centimeter": "cm", "centimeters": "cm",
    "millimeter": "mm", "millimeters": "mm",
    "mile": "mi", "miles": "mi",
    "feet": "ft", "foot": "ft",
    "inch": "in", "inches": "in",
    "hour": "hr", "hours": "hr", "h": "hr",
    "minute": "min", "minutes": "min", "mins": "min",
    "second": "s", "seconds": "s", "sec": "s", "secs": "s",
    "millisecond": "ms", "milliseconds": "ms", "msec": "ms",
    "microsecond": "us", "microseconds": "us",
    "liter": "l", "liters": "l", "litre": "l", "litres": "l",
    "milliliter": "ml", "milliliters": "ml", "millilitre": "ml",
    "microliter": "ul", "microliters": "ul",
    "m/sec": "m/s", "mps": "m/s",
    "km/hr": "km/h", "kmph": "km/h", "kph": "km/h",
    "percent": "%", "pct": "%", "percentage": "%",
}

# Linear families: (family_name, factor_to_base_unit)
_LINEAR_UNITS: Dict[str, Tuple[str, float]] = {
    # Mass (base: g)
    "kg": ("mass", 1000.0),
    "g": ("mass", 1.0),
    "mg": ("mass", 1e-3),
    "ug": ("mass", 1e-6),
    "lb": ("mass", 453.59237),
    "oz": ("mass", 28.349523125),
    # Mass concentration (base: ug/m3)
    "kg/m3": ("mass_conc", 1e9),
    "g/m3": ("mass_conc", 1e6),
    "mg/m3": ("mass_conc", 1e3),
    "ug/m3": ("mass_conc", 1.0),
    "ng/m3": ("mass_conc", 1e-3),
    # Liquid concentration (base: ug/l)
    "g/l": ("liq_conc", 1e6),
    "mg/l": ("liq_conc", 1e3),
    "ug/l": ("liq_conc", 1.0),
    "mg/dl": ("liq_conc", 1e4),
    # Parts-per (base: ppb)
    "ppm": ("parts", 1000.0),
    "ppb": ("parts", 1.0),
    # Length (base: m)
    "km": ("length", 1000.0),
    "m": ("length", 1.0),
    "cm": ("length", 0.01),
    "mm": ("length", 0.001),
    "mi": ("length", 1609.344),
    "ft": ("length", 0.3048),
    "in": ("length", 0.0254),
    # Time (base: s)
    "hr": ("time", 3600.0),
    "min": ("time", 60.0),
    "s": ("time", 1.0),
    "ms": ("time", 1e-3),
    "us": ("time", 1e-6),
    # Volume (base: l)
    "l": ("volume", 1.0),
    "ml": ("volume", 1e-3),
    "ul": ("volume", 1e-6),
    # Pressure (base: pa)
    "pa": ("pressure", 1.0),
    "hpa": ("pressure", 100.0),
    "kpa": ("pressure", 1000.0),
    "mbar": ("pressure", 100.0),
    "bar": ("pressure", 100000.0),
    "atm": ("pressure", 101325.0),
    # Speed (base: m/s)
    "m/s": ("speed", 1.0),
    "km/h": ("speed", 1.0 / 3.6),
    "mph": ("speed", 0.44704),
    # Ratio / percent (base: ratio)
    "%": ("ratio", 0.01),
    "ratio": ("ratio", 1.0),
}

_TEMP_UNITS = {"c", "f", "k"}


def extract_base_and_unit(col_name: str) -> Tuple[str, Optional[str]]:
    """Splits 'PM10 (ug/m3)' -> ('PM10', 'ug/m3'), or ('age', None)."""
    s = str(col_name).replace("\xa0", " ").strip()
    m = _UNIT_RE.match(s)
    if not m:
        return s, None
    base = m.group(1).strip()
    unit = m.group(2).strip()
    return (base, unit) if unit else (s, None)


def normalize_unit_token(unit: Optional[str]) -> str:
    if not unit:
        return ""
    u = re.sub(r"\s+", "", unit.strip().lower())
    return _ALIASES.get(u, u)


def can_convert(unit_a: Optional[str], unit_b: Optional[str]) -> bool:
    """True only when a deterministic mathematical conversion exists."""
    na = normalize_unit_token(unit_a)
    nb = normalize_unit_token(unit_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if na in _TEMP_UNITS and nb in _TEMP_UNITS:
        return True
    if na in _LINEAR_UNITS and nb in _LINEAR_UNITS:
        return _LINEAR_UNITS[na][0] == _LINEAR_UNITS[nb][0]
    return False


def convert_series(series: pd.Series, from_unit: str, to_unit: str) -> pd.Series:
    """Converts a numeric series deterministically from from_unit to to_unit."""
    nf = normalize_unit_token(from_unit)
    nt = normalize_unit_token(to_unit)
    if nf == nt:
        return series

    nums = pd.to_numeric(series, errors="coerce")

    if nf in _TEMP_UNITS and nt in _TEMP_UNITS:
        # Convert from_unit -> Celsius
        if nf == "c":
            c = nums
        elif nf == "f":
            c = (nums - 32.0) * (5.0 / 9.0)
        else:  # kelvin
            c = nums - 273.15
        # Convert Celsius -> to_unit
        if nt == "c":
            return c
        if nt == "f":
            return c * (9.0 / 5.0) + 32.0
        return c + 273.15

    if nf in _LINEAR_UNITS and nt in _LINEAR_UNITS:
        fam_f, fac_f = _LINEAR_UNITS[nf]
        fam_t, fac_t = _LINEAR_UNITS[nt]
        if fam_f == fam_t:
            return nums * (fac_f / fac_t)

    raise ValueError(f"Cannot deterministically convert '{from_unit}' to '{to_unit}'")


def detect_unit_conflicts(df_a: pd.DataFrame, df_b: pd.DataFrame, base_normalizer) -> List[Dict[str, Any]]:
    """
    Finds columns sharing the same base feature name across df_a and df_b
    whose measurement units differ. Offers ONLY performable actions per conflict.
    """
    map_a: Dict[str, Tuple[str, Optional[str]]] = {}
    for col in df_a.columns:
        base, unit = extract_base_and_unit(col)
        key = base_normalizer(base).lower()
        if key not in map_a:
            map_a[key] = (str(col), unit)

    conflicts: List[Dict[str, Any]] = []
    seen_keys = set()

    for col_b in df_b.columns:
        base_b, unit_b = extract_base_and_unit(col_b)
        key = base_normalizer(base_b).lower()
        if key in seen_keys or key not in map_a:
            continue
        col_a, unit_a = map_a[key]
        if unit_a and unit_b and normalize_unit_token(unit_a) != normalize_unit_token(unit_b):
            seen_keys.add(key)
            convertible = can_convert(unit_a, unit_b)
            actions: List[Dict[str, str]] = []
            if convertible:
                actions.append({
                    "action": "convert_to_a",
                    "target_unit": unit_a,
                    "label": f"Convert '{col_b}' ({unit_b} → {unit_a}) and combine",
                })
                actions.append({
                    "action": "convert_to_b",
                    "target_unit": unit_b,
                    "label": f"Convert '{col_a}' ({unit_a} → {unit_b}) and combine",
                })
            actions.append({
                "action": "keep_separate",
                "target_unit": "",
                "label": f"Keep separate ('{col_a}' and '{col_b}')",
            })
            conflicts.append({
                "base_key": key,
                "base_name": base_normalizer(base_b),
                "col_a": col_a,
                "unit_a": unit_a,
                "col_b": str(col_b),
                "unit_b": unit_b,
                "convertible": convertible,
                "available_actions": actions,
            })

    return conflicts

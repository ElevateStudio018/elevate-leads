"""Geografisk prioritering: Stockholm, Göteborg, Malmö först, sedan Uppsala, större städer och resten."""
from __future__ import annotations

import math

# (namn, prio, postnummerintervall som tal [från, till])
REGIONS: list[tuple[str, int, list[tuple[int, int]]]] = [
    ("Stockholm", 1, [(10000, 19999)]),
    ("Göteborg", 1, [(40000, 44999)]),
    ("Malmö", 1, [(20000, 23999)]),
    ("Uppsala", 2, [(74000, 75999)]),
    ("Västerås", 3, [(72000, 72599)]),
    ("Örebro", 3, [(70000, 70999)]),
    ("Linköping", 3, [(58000, 58999)]),
    ("Helsingborg", 3, [(25000, 25699)]),
    ("Jönköping", 3, [(55000, 55699)]),
    ("Norrköping", 3, [(60000, 60599)]),
    ("Umeå", 3, [(90000, 90799)]),
    ("Gävle", 3, [(80000, 80699)]),
    ("Borås", 3, [(50000, 50799)]),
    ("Eskilstuna", 3, [(63000, 63699)]),
    ("Halmstad", 3, [(30000, 30599)]),
    ("Växjö", 3, [(35000, 35399)]),
    ("Karlstad", 3, [(65000, 65699)]),
    ("Sundsvall", 3, [(85000, 85799)]),
    ("Luleå", 3, [(97000, 97799)]),
    ("Östersund", 3, [(83100, 83299)]),
    ("Trollhättan", 3, [(46100, 46299)]),
    ("Kalmar", 3, [(39000, 39399)]),
    ("Kristianstad", 3, [(29100, 29199)]),
    ("Falun", 3, [(79100, 79199)]),
    ("Skövde", 3, [(54100, 54199)]),
    ("Uddevalla", 3, [(45100, 45199)]),
]

# Ungefärliga mittpunkter, för OSM-poster som saknar postnummer
CENTERS = {
    "Stockholm": (59.3293, 18.0686, 45), "Göteborg": (57.7089, 11.9746, 35), "Malmö": (55.6050, 13.0038, 30),
    "Uppsala": (59.8586, 17.6389, 25), "Västerås": (59.6099, 16.5448, 15), "Örebro": (59.2753, 15.2134, 15),
    "Linköping": (58.4108, 15.6214, 15), "Helsingborg": (56.0465, 12.6945, 15), "Jönköping": (57.7826, 14.1618, 15),
    "Norrköping": (58.5877, 16.1924, 15), "Umeå": (63.8258, 20.2630, 15), "Gävle": (60.6749, 17.1413, 15),
    "Borås": (57.7210, 12.9401, 15), "Eskilstuna": (59.3666, 16.5077, 15), "Halmstad": (56.6745, 12.8578, 15),
    "Växjö": (56.8777, 14.8091, 15), "Karlstad": (59.3793, 13.5036, 15), "Sundsvall": (62.3908, 17.3069, 15),
    "Luleå": (65.5848, 22.1547, 15), "Östersund": (63.1792, 14.6357, 15),
}
PRIO_BY_NAME = {name: prio for name, prio, _ in REGIONS}
OTHER = ("Övriga Sverige", 4)


def region_for_postal(postal_code: str | None) -> tuple[str, int]:
    digits = "".join(ch for ch in (postal_code or "") if ch.isdigit())
    if len(digits) != 5:
        return OTHER
    value = int(digits)
    for name, prio, ranges in REGIONS:
        if any(lo <= value <= hi for lo, hi in ranges):
            return name, prio
    return OTHER


def region_for_city(city: str | None) -> tuple[str, int] | None:
    if not city:
        return None
    c = city.strip().lower()
    for name, prio, _ in REGIONS:
        if c == name.lower() or c.startswith(name.lower() + " "):
            return name, prio
    return None


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def region_for_coords(lat: float | None, lon: float | None) -> tuple[str, int] | None:
    if lat is None or lon is None:
        return None
    for name, (clat, clon, radius) in CENTERS.items():
        if _km(lat, lon, clat, clon) <= radius:
            return name, PRIO_BY_NAME.get(name, 3)
    return None


def resolve_region(postal_code: str | None, city: str | None, lat: float | None = None,
                   lon: float | None = None) -> tuple[str, int]:
    region = region_for_postal(postal_code)
    if region != OTHER:
        return region
    return region_for_city(city) or region_for_coords(lat, lon) or OTHER


def format_postal(postal_code: str | None) -> str | None:
    digits = "".join(ch for ch in (postal_code or "") if ch.isdigit())
    if len(digits) != 5:
        return None
    return f"{digits[:3]} {digits[3:]}"

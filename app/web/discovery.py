"""Hitta ett företags hemsida utifrån bolagsnamnet.

1. Namnet blir troliga domännamn ('Haninge Byggteam AB' → haningebyggteam.se, haninge-byggteam.se …).
2. Kandidaterna slås upp i Internetstiftelsens zonfil (.se/.nu) och via DNS (.com).
3. Varje kandidat hämtas och måste bekräftas: org.nr, telefon eller namnet ska stå på sidan.
   Utan bekräftelse räknas sidan inte som företagets – så undviks att fel företag får fel hemsida.
"""
from __future__ import annotations

import asyncio
import re
import socket

from rapidfuzz import fuzz

from ..industries import INDUSTRY_LABELS
from ..normalize import EMAIL_RE, find_orgnrs, find_phones, fold, format_orgnr, normalize_name

DOMAINISH_RE = re.compile(r"\b(?:https?://)?(?:www\.)?[a-z0-9åäö-]+(?:\.[a-z0-9-]+)*\.(?:se|nu|com|net|org|eu)\b", re.I)

# Ord som är för allmänna för att ensamma identifiera ett företag
GENERIC_WORDS = {
    "bygg", "el", "vvs", "stad", "städ", "flytt", "tak", "mark", "maleri", "måleri", "golv", "service",
    "entreprenad", "montage", "snickeri", "trädgård", "tradgard", "plat", "plåt", "ror", "rör", "fasad",
    "sverige", "svenska", "nordic", "group", "invest", "konsult", "teknik", "och", "i", "hus", "hem",
    "renovering", "installation", "allservice", "totalentreprenad", "byggservice", "bygg-och",
} | {fold(w) for label in INDUSTRY_LABELS for w in label.lower().split()}
PLACE_WORDS: set[str] = set()


TRAILING_GENERIC = {"sverige", "svenska", "sweden", "nordics", "international", "holding", "scandinavian", "entreprenad", "entreprenader", "service", "services", "group", "gruppen",
                    "nordic", "scandinavia", "konsult", "teknik", "installation", "installationer", "montage",
                    "ab", "aktiebolag", "co", "partner", "partners", "tjanst", "tjanster"}
SHORT_FORMS = {"platslageri": "plat", "maleri": "maleri", "maleriet": "maleri", "elinstallationer": "el",
               "elektriska": "el", "rorledning": "ror", "rorlednings": "ror", "snickeri": "snickeri",
               "byggnads": "bygg", "stadservice": "stad", "flyttjanst": "flytt", "takplat": "tak",
               "tradgardsservice": "tradgard", "vvsteknik": "vvs"}


def _place_words() -> set[str]:
    from ..regions import CENTERS, REGIONS
    names = {n for n, _p, _r in REGIONS} | set(CENTERS) | {
        "haninge", "nacka", "solna", "huddinge", "sodertalje", "taby", "lidingo", "jarfalla", "botkyrka", "tyreso",
        "sollentuna", "sundbyberg", "varmdo", "ekero", "norrtalje", "molndal", "partille", "kungsbacka", "lerum",
        "kungalv", "lund", "trelleborg", "vellinge", "skane", "vast", "norr", "syd", "ost", "vastra", "ostra",
        "sodra", "norra", "mellersta", "malardalen", "roslagen", "halland", "smaland", "dalarna", "norrland",
        "gotland", "varmland", "bohuslan", "sthlm", "gbg", "storstockholm", "vastkust", "vastkusten"}
    folded = {fold(n) for n in names}
    return folded | {n + "s" for n in folded}


def _clean_word(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(word))


def domain_labels(name: str) -> list[str]:
    """Troliga domänetiketter (utan toppdomän), mest sannolik först."""
    if not PLACE_WORDS:
        PLACE_WORDS.update(_place_words())
    norm = normalize_name(name)
    raw_words = [w for w in norm.split() if w]
    words = [_clean_word(w) for w in raw_words]
    words = [w for w in words if w]
    no_och = [w for w in words if w != "och"]
    labels: list[str] = []

    def add(label: str) -> None:
        label = label.strip("-")
        if 3 <= len(label) <= 63 and label not in labels and ("--" not in label or label.startswith("xn--")):
            labels.append(label)

    if no_och:
        add("".join(no_och))
        add("-".join(no_och))
    if words != no_och:
        add("".join(words))
        add("-".join(words))
        add("".join("o" if w == "och" else w for w in words))
    # Kortare varianter: bort med "i <ort>" och avslutande allmänna ord ("Täta Tak Entreprenad Sverige" → tatatak)
    trimmed = list(no_och)
    if "i" in trimmed[1:]:
        trimmed = trimmed[: trimmed.index("i", 1)]
    while len(trimmed) > 1 and trimmed[-1] in TRAILING_GENERIC:
        trimmed.pop()
    def distinctive(ws: list[str], min_len: int = 5) -> bool:
        joined = "".join(ws)
        return any(w not in GENERIC_WORDS and w not in PLACE_WORDS for w in ws) and len(joined) >= min_len

    if trimmed != no_och and distinctive(trimmed, 3):
        add("".join(trimmed))
        add("-".join(trimmed))
    # Förkortade yrkesord: "Helléns Plåtslageri" → hellensplat
    short = [SHORT_FORMS.get(w, w) for w in trimmed]
    if short != trimmed:
        add("".join(short))
    if len(no_och) > 2 and distinctive(no_och[:2]):
        add("".join(no_och[:2]))
    if no_och:
        add("".join(no_och) + "ab")
    # Första ordet ensamt om det är särpräglat (bekräftas alltid mot sidans innehåll)
    if len(no_och) > 1 and len(no_och[0]) >= 5 and distinctive(no_och[:1]):
        add(no_och[0])
    # IDN-variant om namnet innehåller åäö (t.ex. dödsboakuten.se → xn--…)
    idn_words = [re.sub(r"[^a-z0-9åäöéü]", "", w) for w in raw_words if w != "och"]
    idn = "".join(idn_words)
    if idn and any(ch in idn for ch in "åäöéü"):
        try:
            add(idn.encode("idna").decode("ascii"))
        except UnicodeError:
            pass
    return labels


def candidate_domains(name: str, tlds: tuple[str, ...] = ("se", "nu")) -> list[str]:
    return [f"{label}.{tld}" for label in domain_labels(name) for tld in tlds]


async def com_exists(domain: str) -> bool:
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(loop.getaddrinfo(domain, 443, type=socket.SOCK_STREAM), timeout=6)
        return True
    except (OSError, asyncio.TimeoutError):
        return False


def name_is_generic(name: str) -> bool:
    core = [_clean_word(w) for w in normalize_name(name).split()]
    core = [w for w in core if w and w != "och"]
    distinctive = [w for w in core if w not in GENERIC_WORDS and len(w) >= 2]
    return not distinctive


def verify_site(company: dict, texts: list[str], title: str = "") -> tuple[float, str]:
    """Hur säkert är det att sidan tillhör företaget? Returnerar (0–1, motivering)."""
    blob = " ".join(texts)
    blob_l = blob.lower()
    orgnr = company.get("orgnr")
    if orgnr and (orgnr in re.sub(r"\D", "", blob) or format_orgnr(orgnr) in blob):
        return 1.0, "organisationsnumret står på sidan"
    for found in find_orgnrs(blob):
        if orgnr and found != orgnr:
            # ett annat org.nr på sidan talar emot (om inte namnet matchar mycket starkt)
            company = dict(company, _other_orgnr=found)
    phone = company.get("phone")
    if phone and phone in find_phones(blob):
        return 0.95, "telefonnumret står på sidan"

    core_words = [w for w in normalize_name(company["name"]).split() if w != "och"]
    compact = "".join(_clean_word(w) for w in core_words)
    # E-post- och webbadresser räknas inte: att domänen liknar namnet bevisar inte vem som äger sidan.
    name_text = DOMAINISH_RE.sub(" ", EMAIL_RE.sub(" ", blob_l))
    folded_blob = re.sub(r"[^a-z0-9]", "", fold(name_text))[:400000]
    generic = name_is_generic(company["name"])
    city = (company.get("city") or "").lower()
    city_hit = bool(city) and city in blob_l
    score, why = 0.0, ""
    if len(compact) >= 5 and compact in folded_blob:
        score, why = 0.9, "företagsnamnet står på sidan"
    else:
        core = " ".join(core_words)
        clean_title = DOMAINISH_RE.sub(" ", title.lower()) if title else ""
        ratio = max(fuzz.partial_ratio(core, clean_title) if clean_title.strip() else 0,
                    fuzz.token_set_ratio(core, clean_title) if clean_title.strip() else 0)
        if ratio >= 90:
            score, why = 0.85, "sidtiteln matchar namnet"
        elif ratio >= 80:
            score, why = 0.7, "sidtiteln liknar namnet"
    if company.get("_other_orgnr") and score < 1.0:
        score -= 0.3
        why += " (men ett annat org.nr står på sidan)"
    if generic and score > 0:
        # 'Bygg & Service AB' kan stå på vilken byggsajt som helst – kräv ort också
        if city_hit:
            score = min(score, 0.85)
            why += " och orten nämns"
        else:
            score = min(score, 0.6)
            why += " (allmänt namn, orten nämns inte)"
    elif city_hit and score > 0:
        score = min(1.0, score + 0.05)
        why += " och orten nämns"
    return round(max(score, 0.0), 2), why

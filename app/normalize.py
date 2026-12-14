"""Normalisering av namn, organisationsnummer, telefon, domäner och e-post."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

LEGAL_WORDS = {
    "ab", "aktiebolag", "aktiebolaget", "publ", "hb", "kb", "handelsbolag", "handelsbolaget",
    "kommanditbolag", "kommanditbolaget", "ef", "enskild", "firma", "ek", "för", "ekonomisk",
    "förening", "i", "likvidation",
}
# "i likvidation" och liknande tas bort; "i" tas bara bort som enskilt ord när det står sist,
# se normalize_name.

FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.se", "outlook.com", "outlook.se",
    "live.se", "live.com", "msn.com", "yahoo.com", "yahoo.se", "icloud.com", "me.com", "mac.com",
    "telia.com", "spray.se", "bredband.net", "bredband2.com", "comhem.se", "tele2.se", "glocalnet.net",
    "home.se", "passagen.se", "swipnet.se", "telia.se", "bahnhof.se", "ownit.se", "aol.com",
    "protonmail.com", "proton.me", "gmx.com", "gmx.se", "mail.com", "tutanota.com", "zoho.com",
}

SOCIAL_HOSTS = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com", "tiktok.com",
    "twitter.com", "x.com", "youtube.com", "pinterest.com", "m.facebook.com",
)

# Domäner som är plattformar eller kataloger, inte företagets egen sajt
PLATFORM_HOSTS = SOCIAL_HOSTS + (
    "hitta.se", "eniro.se", "allabolag.se", "merinfo.se", "ratsit.se", "google.com", "goo.gl",
    "maps.google.com", "business.site", "sites.google.com", "blocket.se", "offerta.se",
    "servicefinder.se", "reco.se", "byggahus.se", "mittanbud.se", "wixsite.com",
)

_FOLD = str.maketrans({"å": "a", "ä": "a", "ö": "o", "é": "e", "è": "e", "ü": "u", "æ": "ae",
                       "ø": "o", "á": "a", "à": "a", "í": "i", "ó": "o", "ú": "u", "ç": "c"})


def fold(text: str) -> str:
    return text.lower().translate(_FOLD)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text))
    return re.sub(r"\s+", " ", text).strip()


_UPPER_WORDS = {"ab", "hb", "kb", "vvs", "el-", "ek", "uf"}
_LOWER_WORDS = {"i", "och", "på", "av", "för", "med"}
_VOWELS = set("aeiouyåäöé")


def nice_name(name: str | None) -> str:
    """Snyggar till namn som kommer i VERSALER från register: 'JJ EL & ENTREPRENAD AB' → 'JJ El & Entreprenad AB'."""
    text = clean_text(name)
    if not text or not text.isupper():
        return text
    out = []
    for i, word in enumerate(text.split(" ")):
        low = word.lower()
        if low in _UPPER_WORDS:
            out.append(word.upper())
        elif low in _LOWER_WORDS and i > 0:
            out.append(low)
        elif len(low) <= 3 and low.isalpha() and not (set(low) & _VOWELS):
            out.append(word.upper())
        else:
            out.append("-".join(p[:1].upper() + p[1:].lower() for p in word.split("-")))
    return " ".join(out)


def normalize_name(name: str | None) -> str:
    """Gemener, '&' → 'och', bort med skiljetecken och bolagsformer."""
    text = clean_text(name).lower()
    text = text.replace("&", " och ").replace("+", " och ")
    text = re.sub(r"\(publ\)", " ", text)
    text = re.sub(r"[^\w\såäöéü-]", " ", text)
    text = text.replace("_", " ").replace("-", " ")
    words = text.split()
    # ta bort "i likvidation" och bolagsformer
    out: list[str] = []
    for i, word in enumerate(words):
        if word in {"ab", "aktiebolag", "aktiebolaget", "hb", "kb", "handelsbolag", "handelsbolaget",
                    "kommanditbolag", "kommanditbolaget", "publ", "ef"}:
            continue
        if word == "likvidation" and out and out[-1] == "i":
            out.pop()
            continue
        if word in {"enskild", "firma"} and i >= len(words) - 2 and len(words) > 2:
            continue
        out.append(word)
    return " ".join(out)


def compact_name(name: str | None) -> str:
    """Bokstäver och siffror utan mellanslag, åäö vikta: 'Haninge Bygg Team AB' → 'haningebyggteam'."""
    norm = normalize_name(name)
    norm = re.sub(r"\boch\b", "", norm)
    return re.sub(r"[^a-z0-9]", "", fold(norm))


def name_core(name: str | None) -> str:
    """Normaliserat namn utan 'och' – används vid namnjämförelse mot hemsidor."""
    return re.sub(r"\s+", " ", re.sub(r"\boch\b", " ", normalize_name(name))).strip()


def luhn_ok(digits: str) -> bool:
    if not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def normalize_orgnr(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 12 and digits[:2] in {"16", "19", "20"}:
        digits = digits[2:]
    if len(digits) != 10 or not luhn_ok(digits):
        return None
    return digits


def format_orgnr(digits: str | None) -> str:
    if not digits or len(digits) != 10:
        return digits or ""
    return f"{digits[:6]}-{digits[6:]}"


def is_personnummer_like(orgnr: str | None) -> bool:
    """Organisationsnummer för juridiska personer har tredje siffran ≥ 2. Personnummer har månad 01–12."""
    if not orgnr or len(orgnr) != 10:
        return False
    return int(orgnr[2]) < 2


ORGNR_RE = re.compile(r"(?<!\d)(\d{6})[-\s]?(\d{4})(?!\d)")


def find_orgnrs(text: str) -> list[str]:
    found: list[str] = []
    for m in ORGNR_RE.finditer(text):
        context = text[max(0, m.start() - 30): m.start()].lower()
        digits = m.group(1) + m.group(2)
        if not luhn_ok(digits) or is_personnummer_like(digits):
            continue
        if "org" in context or "nr" in context or m.group(0)[6:7] == "-":
            if digits not in found:
                found.append(digits)
    return found


def normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    raw = str(value).split(";")[0].split(",")[0].replace("(0)", "")
    digits = re.sub(r"[^\d+]", "", raw)
    if digits.startswith("+46"):
        digits = "0" + digits[3:]
    elif digits.startswith("0046"):
        digits = "0" + digits[4:]
    elif digits.startswith("46") and len(digits) >= 11:
        digits = "0" + digits[2:]
    digits = digits.replace("+", "")
    if digits.startswith("00") or not digits.startswith("0"):
        return None
    if not 8 <= len(digits) <= 11:
        return None
    return "+46" + digits[1:]


def format_phone(e164: str | None) -> str:
    if not e164:
        return ""
    if e164.startswith("+46"):
        national = "0" + e164[3:]
        if national.startswith("07") and len(national) == 10:
            return f"{national[:3]}-{national[3:6]} {national[6:8]} {national[8:]}"
        if national.startswith("08"):
            return f"08-{national[2:]}"
        return national
    return e164


PHONE_RE = re.compile(r"(?<![\d+])(?:\+46|0046|0)\s*\(?0?\)?\s*[1-9](?:[\s\-–/]{0,3}\d){6,9}(?!\d)")


def find_phones(text: str) -> list[str]:
    out: list[str] = []
    for m in PHONE_RE.finditer(text):
        normalized = normalize_phone(m.group(0).replace("(0)", ""))
        if normalized and normalized not in out:
            out.append(normalized)
    return out


def host_of(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "http://" + url
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii") if any(ord(c) > 127 for c in host) else host
    except UnicodeError:
        pass
    return host


def registrable_domain(host: str | None) -> str | None:
    """Enkel variant av 'registrerbar domän' (räcker för .se/.nu/.com m.fl.)."""
    if not host:
        return None
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in {"co.uk", "com.au", "co.nz"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not url:
        return None
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url.lstrip("/")
    return url


def is_social_url(url: str | None) -> bool:
    host = host_of(url)
    if not host:
        return False
    return any(host == s or host.endswith("." + s) for s in SOCIAL_HOSTS)


def is_platform_domain(domain: str | None) -> bool:
    if not domain:
        return False
    return any(domain == p or domain.endswith("." + p) for p in PLATFORM_HOSTS)


EMAIL_RE = re.compile(r"(?<![\w.%+-])([a-z0-9](?:[a-z0-9._%+-]{0,62}[a-z0-9])?@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?![\w-])", re.I)


def normalize_email(value: str | None) -> str | None:
    if not value:
        return None
    email = value.strip().strip(".,;:()<>[]\"'").lower()
    if email.startswith("mailto:"):
        email = email[7:]
    email = email.split("?")[0]
    m = EMAIL_RE.fullmatch(email)
    return m.group(1) if m else None


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()

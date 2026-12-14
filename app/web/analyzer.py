"""Bedömning av en hemsidas kvalitet. Ger 0–100 där högre betyder större förbättringspotential.

Allt sker lokalt på hämtad HTML – inga betaltjänster. Valfritt kan Google PageSpeed (gratis nyckel)
ge ett mobilbetyg.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment

from ..normalize import find_phones
from .fetcher import FetchResult

SCORE_PARKED = 90
SCORE_SOCIAL = 95
SCORE_NONE = 100
MAX_SITE_SCORE = 92

CAT_NONE = "Ingen hemsida"
CAT_SOCIAL = "Endast sociala medier"
CAT_PARKED = "Hemsida ur funktion / parkerad"
CAT_VERY_BAD = "Mycket gammal eller dålig hemsida"
CAT_SEVERAL = "Flera tydliga brister"
CAT_MINOR = "Mindre förbättringsmöjligheter"
CAT_MODERN = "Modern och komplett"


def category_for(score: int) -> str:
    if score >= 70:
        return CAT_VERY_BAD
    if score >= 45:
        return CAT_SEVERAL
    if score >= 25:
        return CAT_MINOR
    return CAT_MODERN


@dataclass
class Analysis:
    score: int
    category: str
    issues: list[str] = field(default_factory=list)
    positives: list[str] = field(default_factory=list)
    signals: dict = field(default_factory=dict)


PARKED_ANY = [re.compile(p) for p in (
    r"account suspended", r"\bindex of /", r"this account has been suspended", r"webbhotellet är avstängt",
    r"default web site page", r"apache2? (?:ubuntu |debian )?default page", r"welcome to nginx",
    r"this domain (?:is|may be) for sale", r"buy this domain", r"köp (?:denna|den här) domän",
)]
PARKED_SHORT = [re.compile(p) for p in (
    r"(?:den här|denna) domän(?:en)? (?:är|har) (?:registrerad|parkerad)", r"domänen är parkerad",
    r"domain (?:is )?parked", r"parked (?:free|domain)", r"under (?:construction|uppbyggnad)",
    r"kommer snart", r"coming soon", r"(?:hemsidan|webbplatsen|sidan) är under", r"it works!",
    r"just another wordpress site", r"domain registered at", r"registrerad hos (?:loopia|one\.com|binero|miss hosting)",
    r"webbplatsen är inte publicerad", r"site not found", r"inget innehåll", r"no website",
)]
FREE_BUILDER_RE = re.compile(
    r"(designed with the wix|skapades med wix|skapad med wix|made with weebly|powered by weebly|"
    r"create your own free website|skapa din egen gratis hemsida|gratis hemsida (?:skapad|från)|"
    r"made with strikingly|skapa din egen hemsida med|this website was created with simplesite|"
    r"gratis hemsida hos)", re.I)
SERVICES_RE = re.compile(r"(tjänst|vi erbjuder|erbjudande|vi utför|utför vi|specialiser|services|vad vi gör|"
                         r"våra uppdrag|referens|projekt)", re.I)
OLD_GENERATORS = re.compile(r"(frontpage|netobjects|iweb|homestead|microsoft word|adobe golive|"
                            r"joomla! 1\.|claris|namo|web easy|serif webplus|mobirise 1)", re.I)
MODERN_HINTS = {
    "Next.js": "/_next/", "Nuxt": "__nuxt", "Webflow": "webflow", "Squarespace": "squarespace",
    "Wix": "static.parastorage.com", "Framer": "framerusercontent", "Elementor": "elementor",
    "Gutenberg": "wp-block-", "Shopify": "cdn.shopify.com",
}
GENERIC_TITLES = {"home", "hem", "startsida", "start", "untitled", "ny sida", "index", "välkommen", "welcome",
                  "document", "my site", "min webbplats", "hemsida", "ny hemsida", "new page", "page", "home page"}
YEAR_RE = re.compile(r"(?:©|&copy;|\(c\)|copyright)\s*(?:\d{4}\s*[-–—]\s*)?((?:19|20)\d{2})", re.I)


def visible_text(soup: BeautifulSoup) -> str:
    parts = []
    for node in soup.find_all(string=True):
        if isinstance(node, Comment):
            continue
        parent = node.parent.name if node.parent else ""
        if parent in ("script", "style", "noscript", "template", "head", "title", "meta", "[document]"):
            continue
        s = node.strip()
        if s:
            parts.append(s)
    return re.sub(r"\s+", " ", " ".join(parts))


def internal_links(soup: BeautifulSoup, base_url: str) -> list[tuple[str, str]]:
    host = (urlsplit(base_url).hostname or "").lower().removeprefix("www.")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            continue
        if (parts.hostname or "").lower().removeprefix("www.") != host:
            continue
        if re.search(r"\.(pdf|jpe?g|png|gif|zip|docx?|xlsx?|mp4)$", parts.path, re.I):
            continue
        key = parts.path.rstrip("/") or "/"
        if key not in seen:
            seen.add(key)
            out.append((url, a.get_text(" ", strip=True)[:80]))
    return out


PAGE_PRIORITY = [
    re.compile(r"kontakt|contact", re.I), re.compile(r"om-?oss|about|om_oss|foretaget|företaget", re.I),
    re.compile(r"tj[aä]nst|services|vad-vi-gor|erbjud", re.I),
]


def pick_subpages(soup: BeautifulSoup, base_url: str, limit: int) -> list[str]:
    links = internal_links(soup, base_url)
    chosen: list[str] = []
    for pattern in PAGE_PRIORITY:
        for url, label in links:
            if len(chosen) >= limit:
                return chosen
            if url not in chosen and (pattern.search(url) or pattern.search(label)):
                chosen.append(url)
                break
    return chosen


def detect_parked(text: str, word_count: int) -> str | None:
    low = text.lower()
    for p in PARKED_ANY:
        if p.search(low):
            return p.pattern
    if word_count < 250:
        for p in PARKED_SHORT:
            if p.search(low):
                return p.pattern
    if word_count < 8:
        return "nästan inget innehåll"
    return None


def analyze_site(home: FetchResult, home_soup: BeautifulSoup, extra: list[tuple[FetchResult, BeautifulSoup]],
                 emails_found: int, pagespeed: int | None = None, today: date | None = None) -> Analysis:
    today = today or date.today()
    html = home.text
    html_l = html.lower()
    text = visible_text(home_soup)
    words = len(text.split())
    signals: dict = {"ord_startsida": words, "svarstid_ms": home.elapsed_ms, "url": home.final_url or home.url}

    parked = detect_parked(text, words)
    if parked:
        signals["parkerad"] = parked
        return Analysis(SCORE_PARKED, CAT_PARKED, ["Domänen visar ingen riktig hemsida (parkerad, tom eller "
                                                   "under uppbyggnad)"], [], signals)

    issues: list[tuple[int, str]] = []
    positives: list[str] = []
    all_soups = [home_soup] + [s for _r, s in extra]
    all_text = " ".join([text] + [visible_text(s) for _r, s in extra])

    # JavaScript-renderade sidor: innehållet syns inte i HTML – var försiktig med innehållsbrister
    script_count = len(home_soup.find_all("script"))
    spa = words < 60 and (home_soup.find(id=re.compile(r"^(root|app|__next|__nuxt)$")) is not None
                          or script_count >= 8)
    signals["javascript_renderad"] = spa
    platform = [name for name, hint in MODERN_HINTS.items() if hint in html_l]
    signals["plattform"] = platform

    viewport = home_soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})
    if not viewport or "width" not in (viewport.get("content") or "").lower():
        issues.append((25, "Saknar mobilanpassning (ingen viewport-inställning)"))
    else:
        positives.append("Mobilanpassad (viewport)")

    final = home.final_url or home.url
    if home.ssl_error:
        issues.append((12, "Ogiltigt eller saknat säkerhetscertifikat"))
    elif not final.startswith("https://"):
        issues.append((10, "Saknar HTTPS (osäker anslutning)"))

    head = html_l[:400]
    if "<!doctype html>" not in re.sub(r"\s+", " ", head):
        if "html 4.01" in head or "xhtml 1.0" in head or "transitional" in head:
            issues.append((6, "Föråldrad HTML-standard (HTML 4/XHTML)"))
        elif "<!doctype" not in head:
            issues.append((6, "Saknar doctype (äldre HTML)"))
    if home_soup.find(["frameset", "frame"]):
        issues.append((15, "Byggd med ramar (frames) – mycket gammal teknik"))
    if ".swf" in html_l or home_soup.find("object", attrs={"type": re.compile("flash", re.I)}):
        issues.append((15, "Använder Flash, som inte längre fungerar i webbläsare"))
    tables = home_soup.find_all("table")
    layout_tables = any(t.find("table") for t in tables) or (
        len(tables) >= 2 and any(t.has_attr(a) for t in tables for a in ("bgcolor", "cellpadding", "cellspacing"))
        and not home_soup.find(["main", "section", "header", "nav"]))
    if layout_tables:
        issues.append((10, "Tabellbaserad layout (äldre teknik, fungerar dåligt i mobil)"))
    if home_soup.find(["font", "center", "marquee", "blink"]) or home_soup.find("body", attrs={"bgcolor": True}):
        issues.append((8, "Föråldrad formatering i koden (font/center-taggar)"))

    generator = home_soup.find("meta", attrs={"name": re.compile(r"^generator$", re.I)})
    gen = (generator.get("content") or "") if generator else ""
    signals["generator"] = gen[:80]
    if gen and OLD_GENERATORS.search(gen):
        issues.append((10, f"Byggd med föråldrat verktyg ({gen[:40]})"))
    m = re.search(r"wordpress (\d+)\.(\d+)", gen, re.I)
    if m and int(m.group(1)) < 5:
        issues.append((6, f"Gammal WordPress-version ({m.group(1)}.{m.group(2)})"))
    jq = re.search(r"jquery[.-]?(?:min[.-])?(\d)\.(\d+)", html_l) or re.search(r"jquery(?:\.min)?\.js\?ver=(\d)\.(\d+)", html_l)
    if jq and int(jq.group(1)) == 1 and int(jq.group(2)) < 9:
        issues.append((4, f"Gammal jQuery ({jq.group(1)}.{jq.group(2)})"))

    years = [int(y) for y in YEAR_RE.findall(all_text) if 1995 <= int(y) <= today.year]
    if years:
        latest = max(years)
        signals["copyright_ar"] = latest
        if latest <= today.year - 6:
            issues.append((12, f"Copyright {latest} – sidan verkar inte ha uppdaterats på länge"))
        elif latest <= today.year - 3:
            issues.append((6, f"Copyright {latest} – inte uppdaterad på några år"))

    if not spa:
        if words < 150:
            issues.append((10, f"Mycket lite innehåll på startsidan ({words} ord)"))
        elif words < 300:
            issues.append((4, f"Tunt innehåll på startsidan ({words} ord)"))
        if not home_soup.find("h1"):
            issues.append((3, "Saknar huvudrubrik (h1)"))
    title = (home_soup.title.get_text(strip=True) if home_soup.title else "").strip()
    signals["titel"] = title[:120]
    if not title or title.lower() in GENERIC_TITLES:
        issues.append((5, "Saknar beskrivande sidtitel (dåligt för Google)"))
    desc = home_soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if not desc or len((desc.get("content") or "").strip()) < 30:
        issues.append((4, "Saknar metabeskrivning (dåligt för Google)"))

    has_form = any(
        (f.find("textarea") or f.find("input", attrs={"type": re.compile("email", re.I)}))
        for s in all_soups for f in s.find_all("form")
    ) or bool(re.search(r"(jotform|typeform|forms\.gle|docs\.google\.com/forms|123formbuilder|hsforms|wpcf7|"
                        r"gravityforms|formspree|elementor-form|contact-form)", html_l + " ".join(
                            r.text.lower()[:200000] for r, _s in extra)))
    if not has_form and not spa:
        issues.append((6, "Inget kontakt- eller offertformulär"))
    elif has_form:
        positives.append("Kontaktformulär")
    phones = find_phones(all_text) or [a["href"] for s in all_soups for a in s.select('a[href^="tel:"]')]
    if not phones and not spa:
        issues.append((6, "Inget telefonnummer synligt"))
    if emails_found == 0 and not spa:
        issues.append((4, "Ingen e-postadress synlig"))
    if not SERVICES_RE.search(all_text) and not spa:
        issues.append((8, "Otydlig eller saknad information om tjänsterna"))
    images = sum(len(s.find_all("img")) for s in all_soups)
    signals["bilder"] = images
    if images == 0 and not spa:
        issues.append((4, "Inga bilder på sidan"))
    if FREE_BUILDER_RE.search(text):
        issues.append((10, "Gratisversion av hemsidebyggare (reklam för plattformen syns)"))
    if "lorem ipsum" in all_text.lower():
        issues.append((10, "Innehåller platshållartext (lorem ipsum) – ofärdig sida"))
    if (home.elapsed_ms or 0) > 4000:
        issues.append((5, f"Långsam (svarstid {home.elapsed_ms / 1000:.1f} s)"))
    links = internal_links(home_soup, final)
    signals["interna_lankar"] = len(links)
    if len(links) < 3 and not spa:
        issues.append((4, "Mycket liten sajt (en eller ett par sidor)"))
    has_icon = any("icon" in " ".join(link.get("rel") or []).lower() for link in home_soup.find_all("link"))
    if not has_icon:
        issues.append((2, "Saknar favicon"))
    if home_soup.find("meta", attrs={"property": "og:title"}) or home_soup.find("script", type="application/ld+json"):
        positives.append("Delningsinformation/strukturerad data")
    else:
        issues.append((2, "Saknar delnings- och strukturdata (Open Graph/schema)"))
    if home_soup.find(["picture"]) or home_soup.find("img", srcset=True):
        positives.append("Responsiva bilder")
    if pagespeed is not None:
        signals["pagespeed_mobil"] = pagespeed
        if pagespeed < 50:
            issues.append((8, f"Låg prestanda på mobil (PageSpeed {pagespeed}/100)"))
        elif pagespeed >= 85:
            positives.append(f"Snabb på mobil (PageSpeed {pagespeed}/100)")
    if spa:
        positives.append("Byggd med modern JavaScript-teknik (innehållet bedöms försiktigt)")

    score = min(MAX_SITE_SCORE, sum(w for w, _ in issues))
    if spa:
        score = min(score, 40)
    ordered = [msg for _w, msg in sorted(issues, key=lambda x: -x[0])]
    return Analysis(score, category_for(score), ordered, positives, signals)


def analyze_failure(res: FetchResult) -> Analysis:
    """Domänen finns men sidan går inte att använda."""
    if res.error and ("Name or service" in res.error or "getaddrinfo" in res.error or "nodename" in res.error):
        reason = "Domänen pekar inte på någon fungerande webbplats"
    elif res.ssl_error:
        reason = "Hemsidan går inte att nå säkert (certifikatfel) och svarar inte utan kryptering"
    elif res.status and res.status >= 400:
        reason = f"Hemsidan svarar med fel (HTTP {res.status})"
    else:
        reason = f"Hemsidan svarar inte ({res.error or 'okänt fel'})"
    return Analysis(SCORE_PARKED, CAT_PARKED, [reason], [], {"fel": res.error, "http": res.status})

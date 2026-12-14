"""E-post: extraktion från sidor, filtrering och kontroll. Inga gissade adresser – bara sådana som står på sidan."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from ..config import settings
from ..normalize import EMAIL_RE, FREEMAIL_DOMAINS, email_domain, fold, normalize_email, registrable_domain

FILE_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "ico", "bmp", "tif", "tiff", "pdf", "mp4"}
PLACEHOLDER_DOMAINS = {
    "example.com", "example.se", "exempel.se", "domain.com", "domain.se", "doman.se", "dindoman.se",
    "email.com", "test.com", "test.se", "foretag.se", "företaget.se", "foretaget.se", "mysite.com",
    "yourdomain.com", "dittforetag.se", "namn.se", "sentry.io", "wixpress.com", "sentry-next.wixpress.com",
    "w3.org", "schema.org", "ingest.sentry.io", "example.org", "address.com",
}
PLACEHOLDER_LOCALS = {"namn", "name", "your", "youremail", "din", "dinmail", "user", "email", "e-post", "epost",
                      "fornamn.efternamn", "förnamn.efternamn", "firstname.lastname", "xxx", "abc", "test"}
PLATFORM_EMAIL_DOMAINS = {
    "wix.com", "one.com", "loopia.se", "binero.se", "godaddy.com", "squarespace.com", "wordpress.com",
    "hemsida24.se", "simplesite.com", "webnode.com", "webnode.se", "strato.com", "inleed.se", "oderland.se",
    "miss.hosting", "websupport.se", "zoner.se", "glesys.se", "hostinger.com", "jimdo.com", "weebly.com",
}
NOREPLY_RE = re.compile(r"^(no-?reply|do-?not-?reply|noreply|mailer-daemon|postmaster|abuse|hostmaster|webmaster)\b")
AGENCY_CONTEXT_RE = re.compile(r"(webb|hemsid|design|producera|skapad|utvecklad|powered|byrå|seo|web\b|"
                               r"digital ?byrå|reklambyrå|hosting|webbhotell)", re.I)
ROLE_RE = re.compile(r"^(info|kontakt|contact|post|mail|order|office|kontor|admin|offert|offerter|bokning|"
                     r"booking|service|support|hej|hello|hallo|ekonomi|faktura|invoice|kundtjanst|kundservice|"
                     r"kund|jobb|sales|salj|forsaljning|reception|projekt|firma|foretag|bestallning)(?:$|[^a-z])")
INVOICE_LOCALS = ("faktura", "invoice", "ekonomi", "lev.faktura", "leverantorsfaktura", "inkop", "lon")
PERSON_RE = re.compile(r"^[a-zåäöéü]{2,}[._-][a-zåäöéü]{2,}$")

OBF_RE = re.compile(
    r"([a-z0-9._%+-]{2,64})\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|\[\s*snabel-?a\s*\]|\(\s*snabel-?a\s*\)|"
    r"\s+snabel-?a\s+|\s+\(?at\)?\s+(?=[a-z0-9-]+\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\s+dot\s+|\s+punkt\s+|"
    r"\[\s*punkt\s*\]|\.)))\s*([a-z0-9-]+(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\[\s*punkt\s*\]|\(\s*punkt\s*\)|"
    r"\s+dot\s+|\s+punkt\s+|\.)\s*[a-z0-9-]+)+)", re.I)
OBF_DOT_RE = re.compile(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\[\s*punkt\s*\]|\(\s*punkt\s*\)|\s+dot\s+|\s+punkt\s+|\.)\s*", re.I)
KNOWN_TLDS = {"se", "nu", "com", "net", "org", "eu", "io", "biz", "info", "dk", "no", "fi", "co", "me", "online", "site"}


@dataclass
class FoundEmail:
    email: str
    source_url: str
    snippet: str
    method: str


def decode_cfemail(hexstr: str) -> str | None:
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return None


def _snippet(text: str, start: int, end: int, width: int = 70) -> str:
    s = text[max(0, start - width): min(len(text), end + width)]
    return re.sub(r"\s+", " ", s).strip()


def _usable(email: str) -> bool:
    local, _, domain = email.partition("@")
    tld = domain.rsplit(".", 1)[-1]
    if tld in FILE_TLDS or re.search(r"@\d+x\.", email):
        return False
    if domain in PLACEHOLDER_DOMAINS or local in PLACEHOLDER_LOCALS:
        return False
    if len(local) > 40 and re.fullmatch(r"[0-9a-f]+", local):  # spårnings-id
        return False
    return True


def extract_emails(html: str, page_url: str, soup: BeautifulSoup | None = None) -> list[FoundEmail]:
    soup = soup or BeautifulSoup(html, "lxml")
    found: dict[str, FoundEmail] = {}

    def add(raw: str | None, snippet: str, method: str) -> None:
        email = normalize_email(raw)
        if email and _usable(email) and email not in found:
            found[email] = FoundEmail(email, page_url, snippet[:300], method)

    for a in soup.select('a[href^="mailto:" i]'):
        href = a.get("href", "")
        target = href.split(":", 1)[1].split("?")[0]
        target = re.sub(r"%40", "@", target, flags=re.I)
        for part in target.split(","):
            add(part, a.get_text(" ", strip=True) or part, "mailto-länk")
    for el in soup.select("[data-cfemail]"):
        add(decode_cfemail(el.get("data-cfemail", "")), "Cloudflare-skyddad adress", "cloudflare")
    for a in soup.select('a[href*="/cdn-cgi/l/email-protection#"]'):
        add(decode_cfemail(a.get("href", "").split("#", 1)[1]), "Cloudflare-skyddad adress", "cloudflare")
    for script in soup.select('script[type="application/ld+json"]'):
        for m in EMAIL_RE.finditer(script.get_text() or ""):
            add(m.group(1), "strukturerad data (JSON-LD)", "json-ld")

    from .analyzer import visible_text  # sen import: undviker cirkelberoende

    text = visible_text(soup)
    for m in EMAIL_RE.finditer(text):
        add(m.group(1), _snippet(text, m.start(), m.end()), "text")
    for m in OBF_RE.finditer(text):
        domain = OBF_DOT_RE.sub(".", m.group(2)).lower()
        if domain.rsplit(".", 1)[-1] in KNOWN_TLDS:
            add(f"{m.group(1)}@{domain}", _snippet(text, m.start(), m.end()), "maskerad adress")
    return list(found.values())


def classify_email(email: str, site_domain: str | None, snippet: str = "", company_compact: str = "") -> dict:
    local, _, domain = email.partition("@")
    reg = registrable_domain(domain)
    freemail = domain in FREEMAIL_DOMAINS
    own = bool(site_domain) and reg == registrable_domain(site_domain)
    local_f = fold(local)
    local_c = re.sub(r"[^a-z0-9]", "", local_f)
    if ROLE_RE.match(local_f) or (company_compact and len(local_c) >= 5
                                  and (local_c in company_compact or company_compact in local_c)):
        kind = "roll"
    elif PERSON_RE.match(local_f):
        kind = "personlig"
    else:
        kind = "övrig"
    reject = None
    if NOREPLY_RE.match(local_f):
        reject = "no-reply/teknisk adress"
    elif reg in PLATFORM_EMAIL_DOMAINS:
        reject = "webbhotell/plattform"
    elif not own and not freemail and site_domain and AGENCY_CONTEXT_RE.search(snippet or ""):
        reject = "trolig webbyrå (annan domän i sidfot)"
    return {"freemail": freemail, "own_domain": own, "kind": kind,
            "rejected": reject is not None, "reject_reason": reject}


def email_rank(e) -> tuple:
    """Lägre är bättre. Fungerar på CompanyEmail eller dict."""
    get = (lambda k: e.get(k)) if isinstance(e, dict) else (lambda k: getattr(e, k))
    local = (get("email") or "").split("@")[0]
    return (
        bool(get("rejected")),
        get("mx_ok") is False,
        not get("own_domain"),
        get("kind") != "roll",
        fold(local).startswith(INVOICE_LOCALS),
        bool(get("freemail")) and get("kind") == "personlig",
        len(local),
    )


# --- MX-kontroll ------------------------------------------------------------
_mx_cache: dict[str, bool | None] = {}


async def check_mx(domain: str) -> bool | None:
    """True = domänen tar emot e-post, False = gör det inte, None = kunde inte avgöras."""
    if not settings.check_mx:
        return None
    domain = domain.lower()
    if domain in FREEMAIL_DOMAINS:
        return True
    if domain in _mx_cache:
        return _mx_cache[domain]
    try:
        import dns.asyncresolver
        import dns.exception
        import dns.resolver

        resolver = dns.asyncresolver.Resolver()
        resolver.lifetime = 6.0
        try:
            await resolver.resolve(domain, "MX")
            result: bool | None = True
        except dns.resolver.NoAnswer:
            try:
                await resolver.resolve(domain, "A")
                result = True  # implicit MX enligt RFC 5321
            except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
                result = False
        except dns.resolver.NXDOMAIN:
            result = False
        except (dns.exception.Timeout, dns.resolver.NoNameservers):
            result = None
    except Exception:  # noqa: BLE001
        result = None
    _mx_cache[domain] = result
    return result


async def check_many(emails: list[str]) -> dict[str, bool | None]:
    domains = sorted({email_domain(e) for e in emails})
    results = await asyncio.gather(*(check_mx(d) for d in domains))
    by_domain = dict(zip(domains, results))
    return {e: by_domain[email_domain(e)] for e in emails}

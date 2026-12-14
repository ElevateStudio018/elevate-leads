from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, settings_store  # noqa: E402
from app.config import settings  # noqa: E402

YEAR = 2026

OLD_SITE = """<html><head><title>Gamla Bygg Sthlm AB</title>
<meta name="generator" content="Microsoft FrontPage 4.0"></head>
<body bgcolor="#ffffff"><table width="760" cellpadding="0" cellspacing="0"><tr><td>
<table><tr><td><font face="Arial" size="2"><center><b>Gamla Bygg Sthlm AB</b></center>
Vi bygger hus och altaner i Stockholm sedan 1998. Ring 08-123 456 78.
<a href="kontakt.html">Kontakt</a> <a href="om.html">Om oss</a></font></td></tr></table>
</td></tr></table><p>&copy; 2012 Gamla Bygg Sthlm AB</p></body></html>"""

OLD_SITE_CONTACT = """<html><head><title>Kontakt</title></head><body>
<p>Gamla Bygg Sthlm AB, org.nr 556036-0793</p>
<p>E-post: <a href="mailto:info@gamlabyggsthlm.se">info@gamlabyggsthlm.se</a></p>
<p>Webbdesign av <a href="mailto:hej@webbyran.se">hej@webbyran.se</a> – vi gör hemsidor</p>
</body></html>"""

MODERN_SITE = """<!doctype html><html lang="sv"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Modern Måleri Göteborg – målare för hem och företag</title>
<meta name="description" content="Modern Måleri i Göteborg utför invändig och utvändig målning, tapetsering och fasadmålning med garanti.">
<meta property="og:title" content="Modern Måleri"><link rel="icon" href="/favicon.ico">
<script type="application/ld+json">{"@type":"LocalBusiness","email":"kontakt@modernmalerigoteborg.se"}</script>
</head><body><header><nav><a href="/tjanster">Tjänster</a><a href="/om-oss">Om oss</a><a href="/kontakt">Kontakt</a>
<a href="/referenser">Referenser</a></nav></header>
<main><h1>Målare i Göteborg</h1><picture><img src="a.webp" srcset="a.webp 1x, a2.webp 2x" alt="Målning"></picture>
<section><h2>Våra tjänster</h2><p>""" + ("Vi erbjuder invändig målning, fasadmålning och tapetsering för villor och bostadsrättsföreningar. " * 30) + """</p></section>
<p>Ring 031-123 45 67</p>
<form action="/skicka"><input type="email" name="e"><textarea name="m"></textarea></form></main>
<footer>© 2026 Modern Måleri Göteborg AB</footer></body></html>"""

OTHER_COMPANY_SITE = """<!doctype html><html><head><meta name="viewport" content="width=device-width">
<title>Helt Annat Företag</title></head><body><h1>Vi säljer cyklar</h1>
<p>Cykelbutiken i Lund har funnits sedan 1990 och säljer stadscyklar, elcyklar och reservdelar till hela Skåne.
Välkommen in i butiken eller boka service på verkstaden.</p><p>info@ingensajtel.se</p></body></html>"""

PARKED = "<html><head><title>Domän</title></head><body>Den här domänen är registrerad hos Loopia</body></html>"

CF_SITE = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cloudflare Städ AB</title></head><body><h1>Cloudflare Städ AB</h1>
<p>Städning i Malmö. Vi erbjuder hemstädning och flyttstädning. Kontakta oss på
<a href="/cdn-cgi/l/email-protection#{cf}">[email&#160;protected]</a></p></body></html>"""


def cf_encode(email: str, key: int = 0x42) -> str:
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in email)


SITES: dict[str, dict[str, str]] = {
    "gamlabyggsthlm.se": {"/": OLD_SITE, "/kontakt.html": OLD_SITE_CONTACT, "/om.html": OLD_SITE},
    "modernmalerigoteborg.se": {"/": MODERN_SITE, "/kontakt": MODERN_SITE, "/om-oss": MODERN_SITE,
                                "/tjanster": MODERN_SITE},
    "ingensajtel.se": {"/": OTHER_COMPANY_SITE},
    "parkeradtakab.se": {"/": PARKED},
    "cloudflarestad.se": {"/": CF_SITE.replace("{cf}", cf_encode("bokning@cloudflarestad.se"))},
    "robotsnej.se": {"/": MODERN_SITE, "/robots.txt": "User-agent: *\nDisallow: /"},
}
HTTPS_ONLY = {"modernmalerigoteborg.se", "cloudflarestad.se"}


def site_handler(request: httpx.Request) -> httpx.Response:
    host = (request.url.host or "").removeprefix("www.")
    path = request.url.path or "/"
    pages = SITES.get(host)
    if pages is None:
        raise httpx.ConnectError(f"[Errno -2] Name or service not known: {host}", request=request)
    if host in HTTPS_ONLY and request.url.scheme == "http":
        return httpx.Response(301, headers={"location": f"https://{host}{path}"})
    if host not in HTTPS_ONLY and request.url.scheme == "https":
        raise httpx.ConnectError("SSL: CERTIFICATE_VERIFY_FAILED", request=request)
    if path in pages:
        ctype = "text/plain" if path == "/robots.txt" else "text/html; charset=utf-8"
        return httpx.Response(200, text=pages[path], headers={"content-type": ctype})
    return httpx.Response(404, text="Not found")


@pytest.fixture()
def mock_transport():
    return httpx.MockTransport(site_handler)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    settings.per_host_delay = 0
    settings.check_mx = False
    settings.check_com_domains = False
    settings.data_dir = tmp_path
    settings_store.clear_cache()
    url = os.environ.get("TEST_DATABASE_URL")
    if url:  # t.ex. postgresql+psycopg://leads:leads@localhost/leadstest
        db.configure(url)
        db.Base.metadata.drop_all(db.engine())
    else:
        db.configure(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    db.init_db()
    yield
    settings_store.clear_cache()


@pytest.fixture()
def zone(fresh_db):
    from app.sources.zonefile import ZoneFileSource
    domains = list(SITES) + ["annatbolag.se"]
    ZoneFileSource().load([("test", iter(domains))], log=lambda m: None)
    return domains

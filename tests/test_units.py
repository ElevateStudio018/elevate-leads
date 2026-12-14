from datetime import date

from bs4 import BeautifulSoup

from app.blocklist import BlockMatcher
from app.db import session_scope
from app.industries import classify, is_chain
from app.normalize import (compact_name, find_orgnrs, find_phones, nice_name, normalize_email, normalize_orgnr,
                           normalize_phone)
from app.status import evaluate, parse_ongoing
from app.models import RegistryStatus
from app.web.analyzer import CAT_MODERN, CAT_VERY_BAD, analyze_site
from app.web.discovery import domain_labels, name_is_generic, verify_site
from app.web.emails import classify_email, decode_cfemail, extract_emails
from app.web.fetcher import FetchResult

from .conftest import MODERN_SITE, OLD_SITE, OLD_SITE_CONTACT, cf_encode


def test_orgnr_and_phone():
    assert normalize_orgnr("556036-0793") == "5560360793"
    assert normalize_orgnr("165560360793") == "5560360793"
    assert normalize_orgnr("556036-0794") is None  # fel kontrollsiffra
    assert normalize_phone("08-123 456 78") == "+46812345678"
    assert normalize_phone("+46 (0)70-123 45 67") == "+46701234567"
    assert find_phones("Tel 070-123 45 67, fax 08 - 555 123 45") == ["+46701234567", "+46855512345"]
    assert find_orgnrs("Org.nr 556036-0793. Född 19800101-1234") == ["5560360793"]


def test_names():
    assert compact_name("Haninge Bygg Team") == compact_name("Haninge Byggteam AB") == "haningebyggteam"
    assert compact_name("JJ El & Entreprenad AB") == "jjelentreprenad"
    assert nice_name("JJ EL & ENTREPRENAD AB") == "JJ El & Entreprenad AB"
    assert domain_labels("Västkust Bygg & Montage AB")[0] == "vastkustbyggmontage"
    assert "xn--ddsboakuten-rfb" in domain_labels("Dödsboakuten")
    assert name_is_generic("Bygg & Service AB")
    assert not name_is_generic("Haninge Byggteam AB")


def test_blocklist_variants():
    with session_scope() as s:
        m = BlockMatcher(s)
        assert m.match("Haninge Bygg Team")
        assert m.match("HANINGE BYGGTEAM AB")
        assert m.match("Dödsboakuten i Stockholm AB")
        assert m.match("JJ El och Entreprenad AB")
        assert m.match("Västkust Bygg och Montage AB")
        assert m.match("DG Snickeri & Bygg AB")
        assert m.match("Alvhem Städ AB")
        assert not m.match("Haninge Måleri AB")
        assert not m.match("Alvesta Städ AB")


def test_industries():
    assert classify("JJ El & Entreprenad AB")[0] == "Elektriker"
    assert classify("Andersson Rör & Värme AB")[0] == "VVS och rörmokare"
    assert classify("Stockholms Takläggning AB")[0] == "Takläggare"
    assert classify("Nilssons Badrumsrenovering")[0] == "Badrumsrenovering"
    assert classify("Trädfällning Norr")[0] == "Arborister och trädfällning"
    assert classify("Snabba Flytt AB")[0] == "Flyttfirmor"
    assert classify("Okänt Namn AB", ["43210"])[0] == "Elektriker"
    assert classify("Okänt Namn AB", ["81210"])[0] == "Städning"
    assert classify("Okänt Namn AB", ["62010"])[0] is None
    assert classify("Elin Andersson Konsult AB")[0] is None
    assert is_chain("Bravida Sverige AB") and not is_chain("Braviks Bygg AB")


def test_status_rules():
    assert evaluate(None) is None
    assert evaluate(RegistryStatus(orgnr="1", deregistered_date="2020-01-01", deregistered_reason="KKAV-AVORG"))[:2] == ("Avregistrerad", True)
    assert evaluate(RegistryStatus(orgnr="1", ongoing="|KK-AVOMFO$2024-01-01"))[:2] == ("Konkurs", True)
    assert evaluate(RegistryStatus(orgnr="1", ongoing="|LI-AVOMFO$2024-01-01"))[:2] == ("Likvidation", True)
    # avslutat förfarande och rekonstruktion leder inte till uteslutning
    assert evaluate(RegistryStatus(orgnr="1", ongoing="|LIUHOR-AVSLAVOMFO$2024-01-01"))[1] is False
    assert evaluate(RegistryStatus(orgnr="1", ongoing="|RE-AVOMFO$2024-01-01"))[1] is False
    assert parse_ongoing("|LI-AVOMFO$2020|KK-AVSLAVOMFO$2021") == ["LI"]


def test_email_extraction():
    html = """<html><body>
      <a href="mailto:Info@Firma.se?subject=Hej">Maila oss</a>
      <p>Offert: offert [at] firma [dot] se, eller kontakt(at)firma.se</p>
      <p>Bild: logo@2x.png och exempel: namn@example.com</p>
      <span data-cfemail="%s">x</span>
      <p>noreply@firma.se</p></body></html>""" % cf_encode("bokning@firma.se")
    found = {f.email: f for f in extract_emails(html, "https://firma.se/kontakt")}
    assert {"info@firma.se", "offert@firma.se", "kontakt@firma.se", "bokning@firma.se", "noreply@firma.se"} <= set(found)
    assert "logo@2x.png" not in found and "namn@example.com" not in found
    assert decode_cfemail(cf_encode("a@b.se")) == "a@b.se"
    flags = classify_email("noreply@firma.se", "firma.se")
    assert flags["rejected"]
    agency = classify_email("hej@webbyran.se", "gamlabyggsthlm.se", "Webbdesign av hej@webbyran.se")
    assert agency["rejected"] and "webbyrå" in agency["reject_reason"]
    own = classify_email("info@firma.se", "firma.se")
    assert own["own_domain"] and own["kind"] == "roll" and not own["rejected"]
    assert classify_email("anna.svensson@gmail.com", "firma.se")["kind"] == "personlig"
    assert normalize_email("MAILTO:Info@Firma.SE") == "info@firma.se"


def _analyze(html: str, url: str = "http://site.se/", extra_html: list[str] | None = None, ms: int = 300):
    home = FetchResult(url=url, final_url=url, status=200, text=html, elapsed_ms=ms)
    extra = [(FetchResult(url=url + "x", final_url=url + "x", status=200, text=h), BeautifulSoup(h, "lxml"))
             for h in (extra_html or [])]
    return analyze_site(home, BeautifulSoup(html, "lxml"), extra, emails_found=1, today=date(2026, 12, 13))


def test_analyzer_old_vs_modern():
    old = _analyze(OLD_SITE, extra_html=[OLD_SITE_CONTACT])
    assert old.score >= 70 and old.category == CAT_VERY_BAD
    text = " ".join(old.issues)
    assert "mobilanpassning" in text and "Copyright 2012" in text and "Tabellbaserad" in text and "HTTPS" in text
    modern = _analyze(MODERN_SITE, url="https://modern.se/", extra_html=[MODERN_SITE])
    assert modern.score < 25 and modern.category == CAT_MODERN, modern.issues


def test_verify_site():
    company = {"name": "Gamla Bygg Sthlm AB", "orgnr": None, "phone": None, "city": "Stockholm"}
    conf, why = verify_site(company, ["Välkommen till Gamla Bygg Sthlm AB i Stockholm"], "Gamla Bygg Sthlm AB")
    assert conf >= 0.9
    conf, _ = verify_site(company, ["Vi säljer cyklar"], "Cykelbutiken")
    assert conf < 0.8
    generic = {"name": "Bygg & Service AB", "orgnr": None, "phone": None, "city": "Umeå"}
    conf, _ = verify_site(generic, ["Bygg & Service AB – vi bygger i Stockholm"], "Bygg & Service")
    assert conf < 0.8  # allmänt namn och fel ort räcker inte
    with_orgnr = {"name": "X AB", "orgnr": "5560360793", "phone": None, "city": None}
    assert verify_site(with_orgnr, ["Org.nr 556036-0793"])[0] == 1.0

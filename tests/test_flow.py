import asyncio
import io
import zipfile
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.blocklist import BlockMatcher
from app.db import session_scope, utcnow
from app.dedup import IncomingCompany, upsert_company
from app.models import Company, CompanyEmail, DuplicateCandidate, WS_NONE, WS_OK, WS_PARKED, WS_SOCIAL, WS_BLOCKED
from app.pipeline import claim, run_pipeline
from app.sources.bolagsverket import BolagsverketBulkSource
from app.sources.osm import OsmSource
from app.sources.scb import ScbBulkSource

SCB_HEADER = ["ForAndrTyp", "Foretagsnamn", "FtgStat", "Gatuadress", "JEStat", "JurForm", "Namn", "Ng1", "Ng2",
              "Ng3", "Ng4", "Ng5", "PeOrgNr", "PostNr", "PostOrt", "RegDatKtid", "Reklamsparrtyp", "mCOAdress"]


def _luhn_orgnr(prefix9: str) -> str:
    digits = [int(c) for c in prefix9]
    total = 0
    for i, d in enumerate(digits):
        n = d * (2 if i % 2 == 0 else 1)
        total += n - 9 if n > 9 else n
    return prefix9 + str((10 - total % 10) % 10)


def scb_zip(tmp_path, rows):
    lines = ["\t".join(SCB_HEADER)]
    for r in rows:
        lines.append("\t".join(r.get(h, "") for h in SCB_HEADER))
    path = tmp_path / "scb_bulkfil.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("scb_bulkfil.txt", ("\r\n".join(lines) + "\r\n").encode("iso-8859-1"))
    return path


ORG_A = _luhn_orgnr("556000001")
ORG_B = _luhn_orgnr("556000002")
ORG_C = _luhn_orgnr("556000003")
ORG_D = _luhn_orgnr("556000004")
ORG_E = _luhn_orgnr("556000005")


def test_scb_import_filters(tmp_path):
    rows = [
        {"Foretagsnamn": "GAMLA BYGG STHLM AB", "FtgStat": "1", "JurForm": "49", "Ng1": "41200", "PeOrgNr": "16" + ORG_A,
         "PostNr": "11122", "PostOrt": "STOCKHOLM", "Gatuadress": "STORGATAN 1"},
        {"Foretagsnamn": "MODERN MÅLERI GÖTEBORG AB", "FtgStat": "1", "JurForm": "49", "Ng1": "43341",
         "PeOrgNr": "16" + ORG_B, "PostNr": "41101", "PostOrt": "GÖTEBORG", "Reklamsparrtyp": "1"},
        {"Foretagsnamn": "IT KONSULT AB", "FtgStat": "1", "JurForm": "49", "Ng1": "62010", "PeOrgNr": "16" + ORG_C},
        {"Foretagsnamn": "NEDLAGD BYGG AB", "FtgStat": "9", "JurForm": "49", "Ng1": "41200", "PeOrgNr": "16" + ORG_D},
        {"Foretagsnamn": "JJ EL & ENTREPRENAD AB", "FtgStat": "1", "JurForm": "49", "Ng1": "43210", "PeOrgNr": "16" + ORG_E,
         "PostNr": "13640", "PostOrt": "HANINGE"},
        {"Foretagsnamn": "STORA VÄGBYGGET AB", "FtgStat": "1", "JurForm": "49", "Ng1": "42110",
         "PeOrgNr": "16" + _luhn_orgnr("556000006")},
        {"Foretagsnamn": "BRF SOLGLÄNTAN", "FtgStat": "1", "JurForm": "53", "Ng1": "41200",
         "PeOrgNr": "16" + _luhn_orgnr("769000007")},
    ]
    n = ScbBulkSource().import_file(scb_zip(tmp_path, rows), "2026-12-13", log=lambda m: None)
    assert n == 3
    with session_scope() as s:
        a = s.scalar(select(Company).where(Company.orgnr == ORG_A))
        assert a.name == "Gamla Bygg Sthlm AB" and a.city == "Stockholm" and a.region == "Stockholm"
        assert a.region_prio == 1 and a.industry == "Byggföretag" and a.activity_status == "Aktiv (SCB)"
        b = s.scalar(select(Company).where(Company.orgnr == ORG_B))
        assert b.reklamspaerr and b.industry == "Målare" and b.region == "Göteborg"
        jj = s.scalar(select(Company).where(Company.orgnr == ORG_E))
        assert jj.blocked and jj.excluded and "Spärrad" in jj.exclusion_reason
        assert s.scalar(select(func.count(Company.id)).where(Company.orgnr == ORG_D)) == 0


def test_bolagsverket_status(tmp_path):
    with session_scope() as s:
        blocker = BlockMatcher(s)
        for org, name in [(ORG_A, "Aktiv Bygg AB"), (ORG_B, "Konkurs Bygg AB"), (ORG_C, "Avreg Bygg AB"),
                          (ORG_D, "Okänd Bygg AB")]:
            upsert_company(s, IncomingCompany(name=name, source="test", orgnr=org), blocker)
    header = ("organisationsidentitet;namnskyddslopnummer;registreringsland;organisationsnamn;organisationsform;"
              "avregistreringsdatum;avregistreringsorsak;pagandeAvvecklingsEllerOmstruktureringsforfarande;"
              "registreringsdatum;verksamhetsbeskrivning;postadress")
    lines = [header,
             f'{ORG_A};;SE-LAND;"Aktiv Bygg AB$FORETAGSNAMN-ORGNAM$2010-01-01";AB-ORGFO;;;;2010-01-01;"Bygg";"Gatan 1 STOCKHOLM 11122"',
             f'{ORG_B};;SE-LAND;"Konkurs Bygg AB$FORETAGSNAMN-ORGNAM$2010-01-01";AB-ORGFO;;;"|KK-AVOMFO$2025-05-01";2010-01-01;"Bygg";""',
             f'{ORG_C};;SE-LAND;"Avreg Bygg AB$FORETAGSNAMN-ORGNAM$2010-01-01";AB-ORGFO;2021-03-01;LIAV-AVORG;;2010-01-01;"Bygg";""']
    path = tmp_path / "bv.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("bolagsverket_bulkfil.txt", "\n".join(lines).encode("utf-8"))
    BolagsverketBulkSource().import_file(path, log=lambda m: None)
    with session_scope() as s:
        get = lambda o: s.scalar(select(Company).where(Company.orgnr == o))  # noqa: E731
        assert not get(ORG_A).excluded and get(ORG_A).activity_status == "Registrerad"
        assert get(ORG_B).excluded and get(ORG_B).activity_status == "Konkurs"
        assert get(ORG_C).excluded and "likvidation" in get(ORG_C).status_detail
        okand = get(ORG_D)
        assert not okand.excluded and okand.activity_status == "Ej bekräftad"  # okänd status utesluter aldrig


def _add(name, **kw):
    with session_scope() as s:
        c, _ = upsert_company(s, IncomingCompany(name=name, source=kw.pop("source", "test"), **kw), BlockMatcher(s))
        return c.id


def test_full_pipeline(zone, mock_transport):
    ids = {
        "old": _add("Gamla Bygg Sthlm AB", city="Stockholm", postal_code="11122", legal_form="Aktiebolag"),
        "modern": _add("Modern Måleri Göteborg AB", city="Göteborg", legal_form="Aktiebolag"),
        "none": _add("Ingensajt El AB", city="Uppsala", legal_form="Aktiebolag"),
        "parked": _add("Parkerad Tak AB", city="Malmö", legal_form="Aktiebolag"),
        "cf": _add("Cloudflare Städ AB", city="Malmö", legal_form="Aktiebolag"),
        "robots": _add("Robotsnej Bygg AB", website="robotsnej.se", city="Lund"),
    }
    osm = OsmSource()
    osm.import_elements([
        {"type": "node", "id": 1, "lat": 59.33, "lon": 18.06, "tags": {
            "name": "Facebook Flytt", "craft": "removals", "contact:facebook": "https://facebook.com/fbflytt",
            "email": "fbflytt@gmail.com", "addr:city": "Stockholm"}},
        {"type": "node", "id": 2, "tags": {"name": "Gamla Bygg Sthlm AB", "craft": "builder",
                                           "website": "http://gamlabyggsthlm.se", "addr:city": "Stockholm"}},
    ], log=lambda m: None)

    totals = asyncio.run(run_pipeline(lambda m: None, lambda: False, transport=mock_transport))
    assert totals["klara"] >= 6

    with session_scope() as s:
        get = lambda k: s.get(Company, ids[k])  # noqa: E731
        old = get("old")
        assert old.website_status == WS_OK and old.website_domain == "gamlabyggsthlm.se"
        assert old.email == "info@gamlabyggsthlm.se" and old.qualified and old.priority == "Högsta"
        assert old.orgnr == "5560360793"  # hittat på kontaktsidan
        rejected = s.scalar(select(CompanyEmail).where(CompanyEmail.email == "hej@webbyran.se"))
        assert rejected.rejected  # webbyråns adress i sidfoten
        assert "mobilanpassning" in old.motivation

        modern = get("modern")
        assert modern.website_status == WS_OK and not modern.qualified
        assert modern.not_qualified_reason == "Modern och komplett hemsida" and modern.priority == "Exkluderas"

        none = get("none")  # ingensajtel.se tillhör ett annat företag → får inte räknas som deras
        assert none.website_status == WS_NONE and not none.qualified
        assert none.not_qualified_reason == "Ingen verifierad e-postadress hittad"

        parked = get("parked")
        assert parked.website_status == WS_PARKED and parked.website_score == 90

        cf = get("cf")
        assert cf.email == "bokning@cloudflarestad.se" and cf.qualified

        robots = get("robots")
        assert robots.website_status == WS_BLOCKED and not robots.qualified

        fb = s.scalar(select(Company).where(Company.name == "Facebook Flytt"))
        assert fb.website_status == WS_SOCIAL and fb.qualified and fb.priority == "Högsta"
        assert fb.email == "fbflytt@gmail.com" and fb.industry == "Flyttfirmor"

        # OSM-posten för Gamla Bygg ska ha slagits ihop, inte bli en dubblett i listan
        assert s.scalar(select(func.count(Company.id)).where(Company.name == "Gamla Bygg Sthlm AB",
                                                             Company.duplicate_of_id.is_(None))) == 1


def test_resume_after_crash(zone, mock_transport):
    cid = _add("Gamla Bygg Sthlm AB", city="Stockholm")
    with session_scope() as s:
        rows = claim(s, 10, zone_ready=True)
        assert [c.id for c in rows] == [cid]
    with session_scope() as s:  # "krasch": lånet finns kvar, inget sparades
        assert claim(s, 10, zone_ready=True) == []
        s.get(Company, cid).lease_until = utcnow() - timedelta(minutes=1)
    asyncio.run(run_pipeline(lambda m: None, lambda: False, transport=mock_transport))
    with session_scope() as s:
        assert s.get(Company, cid).qualified


def test_duplicate_review_queue():
    _add("Bergs Måleri AB", city="Örebro", phone="019-123 45 67")
    _add("Bergs Måleri och Tapetsering", city="Örebro", phone="019-123 45 67")  # liknande → slås ihop
    _add("Helt Annat Namn AB", city="Örebro", phone="019-123 45 67")           # samma telefon, annat namn → granska
    with session_scope() as s:
        assert s.scalar(select(func.count(Company.id))) == 2
        assert s.scalar(select(func.count(DuplicateCandidate.id))) == 1


def test_web_ui(zone, mock_transport):
    from app.main import app
    _add("Gamla Bygg Sthlm AB", city="Stockholm", legal_form="Aktiebolag")
    asyncio.run(run_pipeline(lambda m: None, lambda: False, transport=mock_transport))
    with TestClient(app) as client:
        for path in ["/", "/leads", "/leads?visa=alla&bransch=Byggföretag&q=gamla", "/dubbletter", "/sparrlista",
                     "/kallor", "/api/status"]:
            assert client.get(path).status_code == 200, path
        page = client.get("/leads").text
        assert "Gamla Bygg Sthlm AB" in page
        with session_scope() as s:
            uid = s.scalar(select(Company.uid).where(Company.name == "Gamla Bygg Sthlm AB"))
        detail = client.get(f"/foretag/{uid}").text
        assert "info@gamlabyggsthlm.se" in detail and "Tabellbaserad" in detail
        csv_text = client.get("/export.csv").content.decode("utf-8")
        assert csv_text.startswith("﻿ID;Företagsnamn") and "info@gamlabyggsthlm.se" in csv_text
        assert "Nej – juridisk person" in csv_text
        # manuell exkludering och spärr
        client.post(f"/foretag/{uid}/atgard", data={"action": "exkludera"})
        assert "Gamla Bygg Sthlm AB" not in client.get("/leads").text
        client.post(f"/foretag/{uid}/atgard", data={"action": "aterstall"})
        assert "Gamla Bygg Sthlm AB" in client.get("/leads").text
        client.post("/sparrlista", data={"name": "Gamla Bygg Sthlm", "reason": "test"})
        assert "Gamla Bygg Sthlm AB" not in client.get("/leads").text
        # CSV-import med källa
        resp = client.post("/kallor/csv", data={"source_name": "Testregister", "source_url": "https://exempel.se/lista"},
                           files={"file": ("lista.csv", "namn;e-post;ort\nNya Rör AB;info@nyaror.se;Kalmar\n".encode())})
        assert resp.status_code == 200 and "1 nya" in resp.text

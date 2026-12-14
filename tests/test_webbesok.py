"""Import av webbplatsbesök: dubbletter, spärrlista, e-postkällor och köning för full analys."""
import json

from sqlalchemy import select

from app.db import session_scope
from app.models import STAGE_WEB, Company
from app.pipeline import prepare
from app.sources.webbesok import LIGHT_REASON, import_file


def rec(name, domain, emails, **kw):
    base = dict(domain=domain, name=name, city="Stockholm", url=f"https://{domain}/", title=name,
                viewport=True, copyright=2026, emails=emails, email_source=f"https://{domain}/kontakt",
                orgnr=None, postal_code="111 22", html_kb=80, generator=None, snippet="", flags={},
                contact_page_checked=False)
    base.update(kw)
    return base


def write(tmp_path, recs):
    p = tmp_path / "w.json"
    p.write_text(json.dumps({"insamlat": "2026-12-14", "foretag": recs}), encoding="utf-8")
    return p


def test_webbesok_import(tmp_path):
    p = write(tmp_path, [
        rec("Gamla Sidans Bygg AB", "gamlasidansbygg.se", ["info@gamlasidansbygg.se"], viewport=False,
            copyright=2015),
        rec("Moderna Målare AB", "modernamalare.se", ["info@modernamalare.se"]),
        rec("Haninge Byggteam AB", "haningebyggteam.se", ["info@haningebyggteam.se"], viewport=False),
        rec("Gamla Sidans Bygg", "gamlasidansbygg.se", ["info@gamlasidansbygg.se"], viewport=False,
            copyright=2015),
    ])
    s = import_file(p)
    assert s["spärrade"] == 1
    again = import_file(p)
    assert again["nya"] == 0
    with session_scope() as session:
        rows = list(session.scalars(select(Company)))
        canon = [c for c in rows if c.duplicate_of_id is None]
        assert len(canon) == 3
        old = next(c for c in canon if c.name.startswith("Gamla"))
        assert old.qualified and old.priority and old.email == "info@gamlasidansbygg.se"
        assert old.email_source_url == "https://gamlasidansbygg.se/kontakt"
        assert any("mobilanpassning" in i for i in old.issues)
        modern = next(c for c in canon if c.name.startswith("Moderna"))
        assert not modern.qualified and modern.not_qualified_reason == LIGHT_REASON
        blocked = next(c for c in canon if c.name.startswith("Haninge"))
        assert blocked.blocked and not blocked.qualified
        prepare(session)
    with session_scope() as session:
        modern = session.scalar(select(Company).where(Company.name == "Moderna Målare AB"))
        assert modern.stage == STAGE_WEB
        blocked = session.scalar(select(Company).where(Company.name == "Haninge Byggteam AB"))
        assert blocked.stage != STAGE_WEB

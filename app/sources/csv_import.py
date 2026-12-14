"""Import av egna listor (t.ex. branschregister du laddat ner där villkoren tillåter det).

Filen ska ha rubrikrad. Kolumner som känns igen (versaler/gemener spelar ingen roll):
  namn / företagsnamn, orgnr / organisationsnummer, e-post / email, telefon, hemsida / webb,
  adress, postnummer, ort / stad, bransch, källa_url
Varje rad sparas med källans namn, så att e-postadresser alltid kan kopplas till en källa.
"""
from __future__ import annotations

import csv
import io

from ..blocklist import BlockMatcher
from ..db import session_scope
from ..dedup import IncomingCompany, upsert_company
from ..industries import INDUSTRY_LABELS

ALIASES = {
    "name": ("namn", "företagsnamn", "foretagsnamn", "företag", "name", "company"),
    "orgnr": ("orgnr", "organisationsnummer", "org.nr", "org nr", "orgnummer"),
    "email": ("e-post", "epost", "email", "e-mail", "mejl", "mail"),
    "phone": ("telefon", "tel", "telefonnummer", "phone"),
    "website": ("hemsida", "webb", "webbplats", "website", "url"),
    "address": ("adress", "gatuadress", "address"),
    "postal_code": ("postnummer", "postnr", "zip"),
    "city": ("ort", "stad", "postort", "city"),
    "industry": ("bransch", "kategori", "industry"),
    "source_url": ("källa_url", "kalla_url", "källa", "source_url", "source"),
}


def import_csv(content: str, source_name: str, default_source_url: str | None = None) -> tuple[int, int]:
    sample = content[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(content), dialect=dialect)
    mapping: dict[str, str] = {}
    for header in reader.fieldnames or []:
        key = header.strip().lower()
        for field, names in ALIASES.items():
            if key in names and field not in mapping:
                mapping[field] = header
    if "name" not in mapping:
        raise ValueError("Filen saknar kolumn för företagsnamn (t.ex. 'namn').")
    new = updated = 0
    source = f"Egen lista: {source_name}"[:80]
    with session_scope() as session:
        blocker = BlockMatcher(session)
        for i, row in enumerate(reader, start=2):
            get = lambda f: (row.get(mapping[f]) or "").strip() if f in mapping else ""  # noqa: E731
            name = get("name")
            if not name:
                continue
            src_url = get("source_url") or default_source_url
            industry = get("industry")
            inc = IncomingCompany(
                name=name, source=source, source_ref=f"rad {i}", orgnr=get("orgnr") or None,
                phone=get("phone") or None, website=get("website") or None, address=get("address") or None,
                postal_code=get("postal_code") or None, city=get("city") or None,
                emails=[(e, src_url) for e in get("email").replace(",", ";").split(";") if e.strip()],
                industry_hint=industry if industry in INDUSTRY_LABELS else None,
                raw={k: v for k, v in row.items() if v},
            )
            _c, action = upsert_company(session, inc, blocker)
            new += action == "ny"
            updated += action != "ny"
    return new, updated

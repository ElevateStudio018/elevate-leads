"""OpenStreetMap via Overpass API (ODbL).

Hämtar hantverkare och serviceföretag i Sverige som har lagts in på kartan, ofta med hemsida,
e-post och telefon. Här finns även enskilda firmor och företag som bara har Facebook.
Ett fåtal anrop per körning – långt under Overpass användarpolicy.
"""
from __future__ import annotations

import time
from typing import Callable

import httpx

from ..blocklist import BlockMatcher
from ..config import settings
from ..db import session_scope
from ..dedup import IncomingCompany, upsert_company
from ..industries import OSM_CRAFT_MAP, is_chain
from ..normalize import clean_text, normalize_email
from .base import Log, Source, SourceInfo, StopRequested

CRAFTS = sorted(k for k in OSM_CRAFT_MAP if k not in {"construction_company", "contractor", "removals",
                                                       "moving_company", "removal_company", "locksmith"})
QUERY = f"""
[out:json][timeout:600];
area["ISO3166-1"="SE"][admin_level=2]->.se;
(
  nwr["craft"~"^({'|'.join(CRAFTS)})$"]["name"](area.se);
  nwr["office"~"^(construction_company|contractor|moving_company|removals)$"]["name"](area.se);
  nwr["shop"="locksmith"]["name"](area.se);
  nwr["office"="company"]["company"~"^(construction|removals|cleaning|roofing|plumbing|electrician)$"]["name"](area.se);
);
out tags center;
"""


def _split(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.replace(",", ";").split(";") if v.strip()]


def element_to_incoming(el: dict) -> IncomingCompany | None:
    tags = el.get("tags") or {}
    name = clean_text(tags.get("name"))
    if not name or is_chain(name):
        return None
    kind = tags.get("craft") or tags.get("office") or tags.get("shop") or tags.get("company")
    if kind == "company":
        kind = tags.get("company")
    hint = OSM_CRAFT_MAP.get(kind or "")
    osm_url = f"https://www.openstreetmap.org/{el.get('type')}/{el.get('id')}"
    emails = []
    for key in ("email", "contact:email"):
        for e in _split(tags.get(key)):
            if normalize_email(e):
                emails.append((e, osm_url))
    website = tags.get("website") or tags.get("contact:website") or tags.get("url")
    social = tags.get("contact:facebook") or tags.get("facebook") or tags.get("contact:instagram")
    if social and not social.startswith("http"):
        social = "https://www.facebook.com/" + social.lstrip("@/")
    phone = (tags.get("phone") or tags.get("contact:phone") or tags.get("contact:mobile") or "")
    street = " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x)
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    orgnr = tags.get("ref:se:orgnr") or tags.get("ref:orgnr") or tags.get("ref:vatin:se")
    legal_form = None
    lowered = name.lower()
    if lowered.endswith(" ab") or " ab " in lowered or lowered.startswith("ab "):
        legal_form = "Aktiebolag (enligt namnet)"
    elif lowered.endswith(" hb") or lowered.endswith(" kb"):
        legal_form = "Handelsbolag (enligt namnet)"
    return IncomingCompany(
        name=name, source="OpenStreetMap", source_ref=osm_url, orgnr=orgnr, legal_form=legal_form,
        address=street or None, postal_code=tags.get("addr:postcode"),
        city=tags.get("addr:city") or tags.get("addr:place"), lat=lat, lon=lon,
        phone=phone.split(";")[0] if phone else None, website=website, social_url=social, emails=emails,
        industry_hint=hint, raw={"tags": tags},
    )


class OsmSource(Source):
    info = SourceInfo(
        name="osm",
        label="OpenStreetMap (Overpass)",
        description="Hantverkare och serviceföretag på kartan, ofta med hemsida, e-post och telefon. "
                    "Ger även enskilda firmor och företag som bara finns på Facebook.",
        license="ODbL © OpenStreetMap-bidragsgivare",
        url="https://www.openstreetmap.org/copyright",
    )

    def fetch(self, log: Log) -> list[dict]:
        last_error: Exception | None = None
        for url in settings.overpass_urls:
            for attempt in range(3):
                try:
                    log(f"Frågar Overpass ({url}) …")
                    with httpx.Client(headers={"User-Agent": settings.user_agent}, timeout=700) as client:
                        resp = client.post(url, data={"data": QUERY})
                    if resp.status_code in (429, 504):
                        time.sleep(30 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    return resp.json().get("elements", [])
                except (httpx.HTTPError, ValueError) as exc:
                    last_error = exc
                    time.sleep(10 * (attempt + 1))
        raise RuntimeError(f"Overpass svarade inte: {last_error}")

    def run(self, log: Log, should_stop: Callable[[], bool]) -> int:
        elements = self.fetch(log)
        log(f"OpenStreetMap: {len(elements)} objekt hämtade.")
        return self.import_elements(elements, log, should_stop)

    def import_elements(self, elements: list[dict], log: Log,
                        should_stop: Callable[[], bool] = lambda: False) -> int:
        new = updated = 0
        for start in range(0, len(elements), 200):
            if should_stop():
                raise StopRequested()
            with session_scope() as session:
                blocker = BlockMatcher(session)
                for el in elements[start:start + 200]:
                    inc = element_to_incoming(el)
                    if inc is None:
                        continue
                    _c, action = upsert_company(session, inc, blocker)
                    if action == "ny":
                        new += 1
                    else:
                        updated += 1
        message = f"{len(elements)} objekt: {new} nya företag, {updated} kompletterade befintliga."
        self.mark("klar", message, items=new + updated)
        log(message)
        return new + updated

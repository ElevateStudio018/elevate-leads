"""Internetstiftelsens zonfiler för .se och .nu (CC BY 4.0).

Används för att hitta företagens hemsidor: bolagsnamnet omvandlas till troliga domännamn som
slås upp i listan, i stället för att skrapa sökmotorer.

Källa i första hand: daglig GitHub-spegel av zonfilen (snabb, ca 25 MB).
Reserv: zonöverföring (AXFR) direkt från zonedata.iis.se.
"""
from __future__ import annotations

import socket
from typing import Callable, Iterable, Iterator

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import session_scope
from ..models import ZoneDomain
from .base import Log, Source, SourceInfo, StopRequested, download

TLDS = ("se", "nu")


def _iter_file(path) -> Iterator[str]:
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            d = line.strip().lower().rstrip(".")
            if d and d.count(".") == 1 and not d.startswith("#"):
                yield d


def _iter_axfr(tld: str, log: Log) -> Iterator[str]:
    import dns.query
    import dns.rdatatype

    ip = socket.gethostbyname(settings.zone_axfr_server)
    log(f"Zonöverföring av .{tld} från {settings.zone_axfr_server} ({ip}) – kan ta några minuter …")
    seen: set[str] = set()
    for message in dns.query.xfr(ip, tld, lifetime=3600, relativize=False):
        for rrset in message.answer:
            if rrset.rdtype != dns.rdatatype.NS:
                continue
            name = rrset.name.to_text(omit_final_dot=True).lower()
            if name.count(".") == 1 and name not in seen:
                seen.add(name)
                yield name


class ZoneFileSource(Source):
    info = SourceInfo(
        name="zonfil",
        label="Internetstiftelsen .se/.nu-zonfil",
        description="Alla registrerade .se- och .nu-domäner. Används för att hitta företagens "
                    "hemsidor utifrån bolagsnamnet.",
        license="CC BY 4.0 © Internetstiftelsen",
        url="https://zonedata.iis.se",
    )

    def run(self, log: Log, should_stop: Callable[[], bool]) -> int:
        mode = settings.zone_source
        sources: list[tuple[str, Iterable[str]]] = []
        if mode in ("auto", "mirror"):
            try:
                for tld in TLDS:
                    path = settings.data_dir / "downloads" / f"{tld}_domains.txt"
                    download(f"{settings.zone_mirror_base}/{tld}_domains.txt", path, log, should_stop, max_age_days=2)
                    sources.append((f"GitHub-spegel ({tld})", _iter_file(path)))
            except StopRequested:
                raise
            except Exception as exc:  # noqa: BLE001
                if mode == "mirror":
                    raise
                log(f"Spegeln gick inte att hämta ({exc}); försöker med zonöverföring.")
                sources = []
        if not sources:
            sources = [(f"AXFR ({tld})", _iter_axfr(tld, log)) for tld in TLDS]
        total = self.load(sources, log, should_stop)
        message = f"{total:,} domäner inlästa ({', '.join(name for name, _ in sources)}).".replace(",", " ")
        self.mark("klar", message, items=total)
        log(message)
        return total

    def load(self, sources: list[tuple[str, Iterable[str]]], log: Log,
             should_stop: Callable[[], bool] = lambda: False) -> int:
        self.mark("pågår", "Läser in domäner …")
        with session_scope() as s:
            s.execute(delete(ZoneDomain))
        total = 0
        chunk: list[dict] = []
        for _name, domains in sources:
            for domain in domains:
                chunk.append({"domain": domain})
                if len(chunk) >= 20000:
                    with session_scope() as s:
                        s.execute(insert(ZoneDomain), chunk)
                    total += len(chunk)
                    chunk = []
                    if total % 200000 == 0:
                        log(f"Zonfil: {total:,} domäner".replace(",", " "))
                    if should_stop():
                        raise StopRequested()
        if chunk:
            with session_scope() as s:
                s.execute(insert(ZoneDomain), chunk)
            total += len(chunk)
        return total


def existing_domains(session: Session, candidates: list[str]) -> set[str]:
    if not candidates:
        return set()
    return set(session.scalars(select(ZoneDomain.domain).where(ZoneDomain.domain.in_(candidates))))


def zone_loaded(session: Session) -> bool:
    return session.scalar(select(ZoneDomain.domain).limit(1)) is not None

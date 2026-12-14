"""Bolagsverkets bulkfil (värdefulla datamängder, avgiftsfri, uppdateras veckovis).

Används för statuskontroll: avregistrering, konkurs, likvidation och pågående förfaranden.
Hela filen läses in i en kompakt tabell så att alla organisationsnummer kan kontrolleras snabbt.
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from pathlib import Path
from typing import Callable, Iterator

from sqlalchemy import delete, insert, select

from ..config import settings
from ..db import session_scope
from ..models import Company, RegistryStatus
from ..normalize import normalize_orgnr
from ..status import apply_registry_status
from .base import Log, Source, SourceInfo, StopRequested, download

FILE_NAME = "bolagsverket_bulkfil.zip"
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


def _rows(path: Path) -> Iterator[dict[str, str]]:
    with zipfile.ZipFile(path) as zf:
        member = next(n for n in zf.namelist() if not n.endswith("/"))
        with zf.open(member) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
            reader = csv.reader(text, delimiter=";", quotechar='"', escapechar="\\")
            header = [h.strip() for h in next(reader)]
            for row in reader:
                yield {header[i]: (row[i].strip() if i < len(row) else "") for i in range(len(header))}


def _main_name(raw: str) -> str:
    entries = [e.split("$") for e in (raw or "").split("|") if e]
    for parts in entries:
        if len(parts) > 1 and parts[1].startswith("FORETAGSNAMN"):
            return parts[0]
    return entries[0][0] if entries else ""


def row_to_status(row: dict[str, str]) -> dict | None:
    orgnr = normalize_orgnr(row.get("organisationsidentitet"))
    if not orgnr:
        return None
    return {
        "orgnr": orgnr,
        "form_code": (row.get("organisationsform") or "")[:20] or None,
        "registered_date": (row.get("registreringsdatum") or "")[:10] or None,
        "deregistered_date": (row.get("avregistreringsdatum") or "")[:10] or None,
        "deregistered_reason": (row.get("avregistreringsorsak") or "")[:30] or None,
        "ongoing": (row.get("pagandeAvvecklingsEllerOmstruktureringsforfarande") or "")[:120] or None,
    }


class BolagsverketBulkSource(Source):
    info = SourceInfo(
        name="bolagsverket",
        label="Bolagsverket (bulkfil)",
        description="Status för alla registrerade bolag: avregistrering, konkurs, likvidation och "
                    "pågående förfaranden. Används för att bara ta bort företag med tydliga belägg.",
        license="Öppna data (EU:s värdefulla datamängder), avgiftsfri",
        url="https://bolagsverket.se/apierochoppnadata",
    )

    def run(self, log: Log, should_stop: Callable[[], bool]) -> int:
        path = settings.data_dir / "downloads" / FILE_NAME
        download(settings.bolagsverket_bulk_url, path, log, should_stop)
        return self.import_file(path, log, should_stop)

    def import_file(self, path: Path, log: Log, should_stop: Callable[[], bool] = lambda: False) -> int:
        self.mark("pågår", "Läser in Bolagsverkets bulkfil …")
        with session_scope() as s:
            s.execute(delete(RegistryStatus))
        total = 0
        chunk: dict[str, dict] = {}

        def flush() -> None:
            if chunk:
                with session_scope() as s:
                    s.execute(insert(RegistryStatus), list(chunk.values()))
                chunk.clear()

        for row in _rows(path):
            item = row_to_status(row)
            if item is None:
                continue
            # Samma org.nr kan förekomma flera gånger; behåll den senaste raden.
            chunk[item["orgnr"]] = item
            total += 1
            if len(chunk) >= 5000:
                with session_scope() as s:
                    existing = set(s.scalars(select(RegistryStatus.orgnr).where(
                        RegistryStatus.orgnr.in_(list(chunk)))))
                for key in existing:
                    chunk.pop(key, None)
                flush()
                if total % 200000 < 5000:
                    log(f"Bolagsverket: {total:,} poster inlästa".replace(",", " "))
                if should_stop():
                    raise StopRequested()
        if chunk:
            with session_scope() as s:
                existing = set(s.scalars(select(RegistryStatus.orgnr).where(RegistryStatus.orgnr.in_(list(chunk)))))
            for key in existing:
                chunk.pop(key, None)
            flush()
        excluded = self.apply_to_companies(log)
        message = (f"{total:,} poster inlästa. Status uppdaterad för företagen i databasen; "
                   f"{excluded:,} exkluderade med tydliga belägg (avregistrerade, konkurs, likvidation).").replace(",", " ")
        log(message)
        self.mark("klar", message, items=total)
        return total

    @staticmethod
    def apply_to_companies(log: Log) -> int:
        excluded = 0
        last_id = 0
        while True:
            with session_scope() as s:
                companies = list(s.scalars(select(Company).where(
                    Company.orgnr.is_not(None), Company.id > last_id).order_by(Company.id).limit(1000)))
                if not companies:
                    break
                last_id = companies[-1].id
                excluded += apply_registry_status(s, companies)
        return excluded

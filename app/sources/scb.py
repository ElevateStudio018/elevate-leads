"""SCB:s företagsregister – bulkfil (värdefulla datamängder, avgiftsfri).

Ger organisationsnummer, namn, SNI-koder (Ng1–Ng5), juridisk form, status, adress och reklamspärr.
Vi importerar bara verksamma företag i målbranscherna.
"""
from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Callable, Iterator

from ..blocklist import BlockMatcher
from ..config import settings
from ..db import session_scope, utcnow
from ..dedup import IncomingCompany, upsert_company
from ..industries import TARGET_SNI_PREFIXES, WEAK_SNI_PREFIXES, classify, looks_non_service, sni_digits
from ..normalize import nice_name, normalize_orgnr
from ..status import SCB_JURFORM
from .base import Log, Source, SourceInfo, StopRequested, download

FILE_NAME = "scb_bulkfil.zip"


def _open_rows(path: Path) -> Iterator[dict[str, str]]:
    with zipfile.ZipFile(path) as zf:
        member = next(n for n in zf.namelist() if not n.endswith("/"))
        with zf.open(member) as raw:
            text = io.TextIOWrapper(raw, encoding="iso-8859-1", newline="")
            reader = csv.reader(text, delimiter="\t")
            header = [h.strip().lower() for h in next(reader)]
            for row in reader:
                yield {header[i]: (row[i].strip() if i < len(row) else "") for i in range(len(header))}


def _g(row: dict[str, str], *keys: str) -> str:
    for key in keys:
        value = row.get(key.lower())
        if value and value.lower() not in {"nan", "null"}:
            return value
    return ""


def has_reklamspaerr(value: str) -> bool:
    v = (value or "").strip().lower()
    return v not in {"", "0", "nan", "null", "n", "nej", "false"}


def row_to_incoming(row: dict[str, str], file_date: str) -> tuple[IncomingCompany | None, str]:
    """Returnerar (post, orsak). Orsak anger varför raden hoppades över."""
    sni = [c for c in (_g(row, f"Ng{i}") for i in range(1, 6)) if c]
    digits = [sni_digits(c) for c in sni]
    if not any(d.startswith(TARGET_SNI_PREFIXES) for d in digits):
        return None, "annan bransch"
    status = _g(row, "FtgStat")
    if status in {"0", "9"}:
        return None, "ej verksam enligt SCB"
    jur = _g(row, "JurForm")
    form = SCB_JURFORM.get(jur)
    if form is None:
        return None, "bolagsform utanför målgruppen"
    orgnr = normalize_orgnr(_g(row, "PeOrgNr", "OrgNr", "Organisationsnummer"))
    name = _g(row, "Foretagsnamn", "Företagsnamn", "Namn")
    if not orgnr or not name:
        return None, "saknar org.nr eller namn"
    if looks_non_service(name):
        return None, "inte tjänsteföretag (namn)"
    # Avdelning 42 (anläggning) och 02.40 tas bara med om namnet pekar på en målbransch
    if all(d.startswith(WEAK_SNI_PREFIXES) or not d.startswith(TARGET_SNI_PREFIXES) for d in digits):
        label, source, _core, _ = classify(name, [])
        if not label:
            return None, "anläggning/skog utan branschträff i namnet"
    label, legal_form_target, sole = form
    inc = IncomingCompany(
        name=nice_name(name),
        source="SCB företagsregister",
        source_ref=f"bulkfil {file_date}",
        orgnr=orgnr,
        legal_form=label,
        legal_form_code=f"SCB:{jur}",
        sole_trader=sole,
        sni_codes=sni,
        address=_g(row, "Gatuadress").title() or None,
        postal_code=_g(row, "PostNr"),
        city=_g(row, "PostOrt").title() or None,
        reklamspaerr=has_reklamspaerr(_g(row, "Reklamsparrtyp")),
        activity_status="Aktiv (SCB)" if status == "1" else None,
        status_source="SCB företagsregister" if status == "1" else None,
        status_detail="Verksam enligt SCB (registrerad för moms, F-skatt eller som arbetsgivare)"
        if status == "1" else None,
        raw={k: v for k, v in row.items() if v and not k.startswith("m") and k != "unnamed: 34"},
    )
    return inc, "ok"


class ScbBulkSource(Source):
    info = SourceInfo(
        name="scb",
        label="SCB företagsregister (bulkfil)",
        description="Alla svenska bolag med SNI-bransch, adress, bolagsform, status och reklamspärr. "
                    "Grunden för vilka företag som undersöks. Enskilda firmor ingår inte i den öppna filen.",
        license="Öppna data (EU:s värdefulla datamängder), avgiftsfri",
        url="https://www.scb.se/vara-tjanster/oppna-data/vardefulla-datamangder-hvd/",
    )

    def run(self, log: Log, should_stop: Callable[[], bool]) -> int:
        path = settings.data_dir / "downloads" / FILE_NAME
        download(settings.scb_bulk_url, path, log, should_stop)
        file_date = utcnow().strftime("%Y-%m-%d")
        try:
            import datetime as _dt
            file_date = _dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
        except OSError:
            pass
        return self.import_file(path, file_date, log, should_stop)

    def import_file(self, path: Path, file_date: str, log: Log,
                    should_stop: Callable[[], bool] = lambda: False) -> int:
        counts: dict[str, int] = {}
        new = updated = spaerr = 0
        batch: list[IncomingCompany] = []

        def flush() -> None:
            nonlocal new, updated
            if not batch:
                return
            with session_scope() as session:
                blocker = BlockMatcher(session)
                for inc in batch:
                    _c, action = upsert_company(session, inc, blocker, fast_orgnr_only=True)
                    if action == "ny":
                        new += 1
                    else:
                        updated += 1
            batch.clear()

        rows = 0
        for row in _open_rows(path):
            rows += 1
            if rows % 50000 == 0:
                log(f"SCB: {rows:,} rader lästa, {new + updated + len(batch):,} i målgruppen".replace(",", " "))
                if should_stop():
                    flush()
                    raise StopRequested()
            inc, reason = row_to_incoming(row, file_date)
            counts[reason] = counts.get(reason, 0) + 1
            if inc is None:
                continue
            if inc.reklamspaerr:
                spaerr += 1
            batch.append(inc)
            if len(batch) >= 1000:
                flush()
        flush()
        matched = new + updated
        if rows and matched and spaerr / matched > 0.6:
            log("VARNING: mer än 60 % har reklamspärr – kontrollera kolumnen Reklamsparrtyp i filen.")
        skipped = ", ".join(f"{k}: {v:,}".replace(",", " ") for k, v in sorted(counts.items()) if k != "ok")
        message = (f"{rows:,} rader. {matched:,} i målgruppen ({new:,} nya, {updated:,} uppdaterade), "
                   f"{spaerr:,} med reklamspärr. Hoppade över – {skipped}.").replace(",", " ")
        log(message)
        self.mark("klar", message, items=matched, meta={"fil": file_date, "rader": rows})
        return matched

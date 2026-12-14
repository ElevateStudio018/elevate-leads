"""Kontroll av företagens status (aktiv, avregistrerad, konkurs …).

Princip från uppdraget: ett företag exkluderas bara när det finns tydliga belägg för att
verksamheten har upphört. Okänd eller obekräftad status leder aldrig till borttagning.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import utcnow
from .models import STAGE_DONE, Company, RegistryStatus

# SCB juridisk form → (etikett, behåll i målgruppen, enskild näringsidkare)
SCB_JURFORM = {
    "10": ("Enskild firma", True, True),
    "31": ("Handelsbolag/kommanditbolag", True, False),
    "43": ("Europabolag", True, False),
    "49": ("Aktiebolag", True, False),
    "51": ("Ekonomisk förening", True, False),
}

# Bolagsverkets organisationsformer (kod-prefix före "-ORGFO")
BV_FORM = {
    "AB": "Aktiebolag", "HB": "Handelsbolag", "KB": "Kommanditbolag", "EF": "Enskild firma",
    "EK": "Ekonomisk förening", "BAB": "Bankaktiebolag", "FAB": "Försäkringsaktiebolag",
    "SE": "Europabolag", "BRF": "Bostadsrättsförening", "I": "Ideell förening", "FL": "Filial",
}

DEREG_REASONS = {
    "KK": "konkurs", "LI": "likvidation", "FU": "fusion", "DE": "delning", "OM": "ombildning",
    "UT": "utgått", "AV": "avregistrering", "FR": "frivillig avregistrering",
}


def bv_form_label(code: str | None) -> str | None:
    if not code:
        return None
    prefix = code.split("-")[0].upper()
    return BV_FORM.get(prefix, prefix)


def parse_ongoing(raw: str | None) -> list[str]:
    """'|LI-AVOMFO$2020-01-01|KK-AVOMFO$2021-02-03' → ['LI', 'KK'] (endast pågående förfaranden)."""
    out: list[str] = []
    for part in (raw or "").split("|"):
        code = part.split("$")[0].strip().upper()
        if not code or "AVSL" in code:  # avslutat förfarande räknas inte som pågående
            continue
        if code.endswith("-AVOMFO"):
            out.append(code.split("-")[0])
    return out


def evaluate(rs: RegistryStatus | None) -> tuple[str, bool, str] | None:
    """Returnerar (status, exkludera, detalj) utifrån Bolagsverket, eller None om ingen post finns."""
    if rs is None:
        return None
    if rs.deregistered_date:
        code = (rs.deregistered_reason or "").split("-")[0].upper()
        reason = DEREG_REASONS.get(code[:2], code.lower() or "okänd orsak")
        return "Avregistrerad", True, f"Avregistrerad {rs.deregistered_date} ({reason})"
    ongoing = parse_ongoing(rs.ongoing)
    for code in ongoing:
        if code.startswith("KK"):
            return "Konkurs", True, "Pågående konkurs enligt Bolagsverket"
        if code.startswith("LI"):
            return "Likvidation", True, "Pågående likvidation enligt Bolagsverket"
    if ongoing:
        return "Registrerad (pågående förfarande)", False, "Pågående förfarande: " + ", ".join(ongoing)
    return "Registrerad", False, "Registrerad hos Bolagsverket, ej avregistrerad"


def apply_registry_status(session: Session, companies: list[Company]) -> int:
    """Uppdaterar status för de företag som har organisationsnummer. Returnerar antal exkluderade."""
    with_orgnr = {c.orgnr: c for c in companies if c.orgnr}
    if not with_orgnr:
        return 0
    if session.scalar(select(RegistryStatus.orgnr).limit(1)) is None:
        return 0  # Bolagsverkets fil är inte inläst än – ändra ingenting
    rows = {r.orgnr: r for r in session.scalars(
        select(RegistryStatus).where(RegistryStatus.orgnr.in_(list(with_orgnr))))}
    excluded = 0
    now = utcnow()
    for orgnr, c in with_orgnr.items():
        result = evaluate(rows.get(orgnr))
        if result is None:
            if c.status_source is None or "Bolagsverket" in (c.status_source or ""):
                c.activity_status = "Ej bekräftad"
                c.status_source = "Bolagsverket (bulkfil): ingen post"
                c.status_detail = "Finns inte i Bolagsverkets öppna bulkfil – statusen kan inte bekräftas"
            c.status_checked_at = now
            continue
        status, exclude, detail = result
        scb_active = (c.status_source or "").startswith("SCB") and c.activity_status.startswith("Aktiv")
        if exclude:
            c.activity_status = status
            c.status_source = "Bolagsverket (bulkfil)"
            c.status_detail = detail
            if c.manual_override != "include":
                c.excluded = True
                c.qualified = False
                c.exclusion_reason = f"Ej aktivt: {detail}"
                c.stage = STAGE_DONE
            excluded += 1
        elif scb_active:
            c.activity_status = "Aktiv"
            c.status_source = "SCB + Bolagsverket"
            c.status_detail = "Verksam enligt SCB, registrerad och ej avregistrerad hos Bolagsverket"
        else:
            c.activity_status = status
            c.status_source = "Bolagsverket (bulkfil)"
            c.status_detail = detail
        c.status_checked_at = now
    return excluded

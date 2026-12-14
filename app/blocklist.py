"""Spärrade företag – befintliga kunder och andra som aldrig får bli leads."""
from __future__ import annotations

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import BlockedCompany
from .normalize import compact_name, normalize_orgnr, registrable_domain, host_of

DEFAULT_BLOCKED = [
    "Markmontage BEAB AB",
    "JJ El & Entreprenad AB",
    "Haninge Byggteam AB",
    "CW Enterprise AB",
    "Dödsboakuten",
    "Alvhem Städ AB",
    "DG Snickeri & Bygg AB",
    "Västkust Bygg & Montage AB",
]


def seed_default_blocklist(session: Session) -> None:
    existing = {b.name_compact for b in session.scalars(select(BlockedCompany))}
    for name in DEFAULT_BLOCKED:
        compact = compact_name(name)
        if compact not in existing:
            session.add(BlockedCompany(name=name, name_compact=compact, reason="Befintlig kund (från uppdraget)"))


def add_blocked(session: Session, name: str, orgnr: str | None = None, domain: str | None = None,
                reason: str | None = None) -> BlockedCompany:
    entry = BlockedCompany(
        name=name.strip(), name_compact=compact_name(name), orgnr=normalize_orgnr(orgnr),
        domain=registrable_domain(host_of(domain)) if domain else None, reason=reason or "Spärrad manuellt",
    )
    session.add(entry)
    session.flush()
    return entry


class BlockMatcher:
    """Laddar spärrlistan en gång och matchar snabbt."""

    def __init__(self, session: Session):
        self.entries = list(session.scalars(select(BlockedCompany)))

    def match(self, name: str | None, orgnr: str | None = None, domain: str | None = None,
              email: str | None = None) -> BlockedCompany | None:
        compact = compact_name(name)
        dom = registrable_domain(domain) if domain else None
        email_dom = email.rsplit("@", 1)[-1] if email and "@" in email else None
        for entry in self.entries:
            if orgnr and entry.orgnr and orgnr == entry.orgnr:
                return entry
            if entry.domain and (dom == entry.domain or email_dom == entry.domain):
                return entry
            if not compact or not entry.name_compact:
                continue
            if compact == entry.name_compact:
                return entry
            if len(entry.name_compact) >= 8 and (compact.startswith(entry.name_compact)
                                                 or entry.name_compact.startswith(compact) and len(compact) >= 8):
                return entry
            if fuzz.ratio(compact, entry.name_compact) >= 92:
                return entry
        return None

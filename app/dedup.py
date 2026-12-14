"""Dubbletthantering och sammanslagning av företagsposter.

Regler:
- Samma organisationsnummer → samma företag (slås ihop automatiskt).
- Samma egen webbdomän, e-post (ej gratismejl) eller telefon + liknande namn → slås ihop.
- Samma signal men olika namn, eller liknande namn på samma ort → läggs i granskningskön.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .blocklist import BlockMatcher
from .db import utcnow
from .industries import classify, is_chain
from .models import (STAGE_DONE, STAGE_WEB, WS_SOCIAL, Company, CompanyEmail, CompanySource,
                     DuplicateCandidate)
from .normalize import (FREEMAIL_DOMAINS, compact_name, email_domain, host_of, is_platform_domain,
                        is_social_url, name_core, normalize_email, normalize_name, normalize_orgnr,
                        normalize_phone, normalize_url, registrable_domain)
from .regions import format_postal, resolve_region


@dataclass
class IncomingCompany:
    """En företagspost från en källa, innan den sparas."""
    name: str
    source: str
    source_ref: str | None = None
    orgnr: str | None = None
    legal_form: str | None = None
    legal_form_code: str | None = None
    sole_trader: bool = False
    sni_codes: list[str] = field(default_factory=list)
    description: str | None = None
    address: str | None = None
    postal_code: str | None = None
    city: str | None = None
    lat: float | None = None
    lon: float | None = None
    phone: str | None = None
    website: str | None = None
    social_url: str | None = None
    emails: list[tuple[str, str | None]] = field(default_factory=list)  # (e-post, käll-URL)
    industry_hint: str | None = None
    activity_status: str | None = None
    status_source: str | None = None
    status_detail: str | None = None
    reklamspaerr: bool = False
    raw: dict[str, Any] | None = None


def name_similarity(a: str | None, b: str | None) -> float:
    na, nb = name_core(a), name_core(b)
    if not na or not nb:
        return 0.0
    return max(fuzz.token_set_ratio(na, nb), fuzz.ratio(compact_name(a), compact_name(b)))


def _own_domain(website: str | None) -> str | None:
    dom = registrable_domain(host_of(website))
    if not dom or is_platform_domain(dom):
        return None
    return dom


def find_match(session: Session, inc: IncomingCompany, orgnr: str | None, domain: str | None,
               phone: str | None, emails: list[str]) -> tuple[Company | None, list[tuple[Company, str, float]]]:
    """Returnerar (säker träff, osäkra kandidater)."""
    if orgnr:
        hit = session.scalar(select(Company).where(Company.orgnr == orgnr))
        if hit:
            return hit, []
    candidates: list[tuple[Company, str, float]] = []
    checks: list[tuple[str, Any]] = []
    if domain:
        checks.append(("samma webbdomän", Company.website_domain == domain))
    if phone:
        checks.append(("samma telefonnummer", Company.phone == phone))
    own_emails = [e for e in emails if email_domain(e) not in FREEMAIL_DOMAINS]
    if own_emails:
        checks.append(("samma e-post", Company.email.in_(own_emails)))
    for reason, cond in checks:
        for other in session.scalars(select(Company).where(cond, Company.duplicate_of_id.is_(None)).limit(20)):
            sim = name_similarity(inc.name, other.name)
            # Olika organisationsnummer = olika bolag, även om de delar telefon/domän.
            if orgnr and other.orgnr and other.orgnr != orgnr:
                if sim >= 60:
                    candidates.append((other, reason + " men olika org.nr", sim))
                continue
            if sim >= (80 if reason == "samma telefonnummer" else 70):
                return other, []
            candidates.append((other, reason, sim))
    compact = compact_name(inc.name)
    if compact:
        same_name = list(session.scalars(select(Company).where(
            Company.name_compact == compact, Company.duplicate_of_id.is_(None)).limit(20)))
        for other in same_name:
            if orgnr and other.orgnr and other.orgnr != orgnr:
                continue
            same_place = (inc.postal_code and other.postal_code and
                          inc.postal_code.replace(" ", "")[:3] == other.postal_code.replace(" ", "")[:3]) or \
                         (inc.city and other.city and inc.city.lower() == other.city.lower())
            if same_place:
                return other, []
            candidates.append((other, "samma namn, annan ort", 100.0))
        # Liknande namn på samma ort → granskning
        if inc.city:
            near = session.scalars(select(Company).where(
                Company.city == inc.city.strip().title(), Company.duplicate_of_id.is_(None),
                Company.name_compact != compact,
                Company.name_compact.like(compact[:4] + "%")).limit(50))
            for other in near:
                sim = name_similarity(inc.name, other.name)
                if sim >= 90 and not (orgnr and other.orgnr and other.orgnr != orgnr):
                    candidates.append((other, "mycket likt namn på samma ort", sim))
    # unika kandidater
    seen: set[int] = set()
    unique = []
    for c, r, s in candidates:
        if c.id not in seen:
            seen.add(c.id)
            unique.append((c, r, s))
    return None, unique


def add_duplicate_candidate(session: Session, company: Company, other: Company, reason: str, sim: float) -> None:
    if company.id == other.id:
        return
    a, b = sorted((company.id, other.id))
    exists = session.scalar(select(DuplicateCandidate).where(
        DuplicateCandidate.company_id == a, DuplicateCandidate.other_id == b))
    if not exists:
        session.add(DuplicateCandidate(company_id=a, other_id=b, reason=reason, similarity=round(sim, 1)))


def add_email(session: Session, company: Company, email: str, source_type: str, source_url: str | None,
              snippet: str | None = None, method: str | None = None, **flags: Any) -> CompanyEmail | None:
    email_n = normalize_email(email)
    if not email_n:
        return None
    existing = session.scalar(select(CompanyEmail).where(
        CompanyEmail.company_id == company.id, CompanyEmail.email == email_n)) if company.id else None
    if existing:
        for key, value in flags.items():
            if value is not None:
                setattr(existing, key, value)
        return existing
    entry = CompanyEmail(email=email_n, source_type=source_type, source_url=source_url,
                         snippet=(snippet or "")[:300] or None, method=method, found_at=utcnow(), **flags)
    company.emails.append(entry)
    return entry


def add_source(session: Session, company: Company, source: str, ref: str | None, data: dict | None) -> None:
    if company.id:
        exists = session.scalar(select(CompanySource).where(
            CompanySource.company_id == company.id, CompanySource.source == source,
            CompanySource.source_ref == ref))
        if exists:
            exists.collected_at = utcnow()
            if data:
                exists.data = data
            return
    company.sources.append(CompanySource(source=source, source_ref=ref, data=data, collected_at=utcnow()))


def _fill(company: Company, attr: str, value: Any) -> None:
    if value not in (None, "", []) and getattr(company, attr) in (None, "", []):
        setattr(company, attr, value)


def upsert_company(session: Session, inc: IncomingCompany, blocker: BlockMatcher,
                   fast_orgnr_only: bool = False) -> tuple[Company, str]:
    """Sparar eller slår ihop en inkommande post. Returnerar (företag, 'ny'/'uppdaterad')."""
    orgnr = normalize_orgnr(inc.orgnr)
    website = normalize_url(inc.website)
    social = normalize_url(inc.social_url)
    if website and is_social_url(website):
        social, website = social or website, None
    domain = _own_domain(website)
    phone = normalize_phone(inc.phone)
    emails = [e for e in (normalize_email(x[0]) for x in inc.emails) if e]
    postal = format_postal(inc.postal_code)
    city = inc.city.strip().title() if inc.city else None

    if fast_orgnr_only:
        existing = session.scalar(select(Company).where(Company.orgnr == orgnr)) if orgnr else None
        candidates: list[tuple[Company, str, float]] = []
    else:
        existing, candidates = find_match(session, inc, orgnr, domain, phone, emails)

    action = "uppdaterad"
    if existing is None:
        action = "ny"
        existing = Company(
            name=inc.name.strip(), name_norm=normalize_name(inc.name), name_compact=compact_name(inc.name),
            first_source=inc.source, created_at=utcnow(), stage=STAGE_WEB,
        )
        session.add(existing)

    c = existing
    _fill(c, "orgnr", orgnr)
    _fill(c, "legal_form", inc.legal_form)
    _fill(c, "legal_form_code", inc.legal_form_code)
    if inc.sole_trader:
        c.sole_trader = True
    if inc.sni_codes:
        codes = sorted(set((c.sni_codes or "").split(",") + inc.sni_codes) - {""})
        c.sni_codes = ",".join(codes)[:120]
    _fill(c, "address", inc.address)
    _fill(c, "postal_code", postal)
    _fill(c, "city", city)
    _fill(c, "lat", inc.lat)
    _fill(c, "lon", inc.lon)
    _fill(c, "phone", phone)
    if website and not c.website:
        c.website, c.website_domain = website, domain
    if social:
        _fill(c, "social_url", social)
        if not c.website and c.website_status in (None, "okänd"):
            c.website_status = WS_SOCIAL
    if inc.reklamspaerr:
        c.reklamspaerr = True
    if inc.activity_status and (c.status_source is None or inc.status_source and "Bolagsverket" in inc.status_source):
        c.activity_status = inc.activity_status
        c.status_source = inc.status_source
        c.status_detail = inc.status_detail
        c.status_checked_at = utcnow()

    industry, ind_source, core, _conf = classify(c.name, (c.sni_codes or "").split(","), inc.description,
                                                 inc.industry_hint)
    if industry and (not c.industry or c.industry_source in ("SNI", "verksamhetsbeskrivning")
                     and ind_source in ("namn", "OpenStreetMap")):
        c.industry, c.industry_source, c.industry_core = industry, ind_source, core

    region, prio = resolve_region(c.postal_code, c.city, c.lat, c.lon)
    c.region, c.region_prio = region, prio
    c.chain = is_chain(c.name)

    if c.id is None:
        session.flush()
    for email, url in inc.emails:
        add_email(session, c, email, source_type=inc.source, source_url=url, method="källdata")
    add_source(session, c, inc.source, inc.source_ref, inc.raw)

    blocked = blocker.match(c.name, c.orgnr, c.website_domain, emails[0] if emails else None)
    if blocked and not c.blocked:
        c.blocked = True
        c.excluded = True
        c.exclusion_reason = f"Spärrad: {blocked.name}"
        c.not_qualified_reason = c.exclusion_reason
        c.stage = STAGE_DONE
        c.qualified = False

    for other, reason, sim in candidates:
        add_duplicate_candidate(session, c, other, reason, sim)
    # Ny information kan påverka bedömningen → räkna om
    if action == "uppdaterad" and c.stage == STAGE_DONE and not c.blocked and c.duplicate_of_id is None:
        c.stage = "poang"
    return c, action


def merge_into(session: Session, keep: Company, drop: Company, reason: str) -> None:
    """Slår ihop `drop` in i `keep`. Den borttagna posten finns kvar men markeras som dubblett."""
    if keep.id == drop.id:
        return
    had_site = keep.website
    for attr in ("orgnr", "legal_form", "legal_form_code", "address", "postal_code", "city", "phone",
                 "website", "website_domain", "social_url", "sni_codes", "lat", "lon"):
        if attr == "orgnr" and drop.orgnr and not keep.orgnr:
            value = drop.orgnr
            drop.orgnr = None
            session.flush()
            keep.orgnr = value
            continue
        _fill(keep, attr, getattr(drop, attr))
    if drop.reklamspaerr:
        keep.reklamspaerr = True
    for e in list(drop.emails):
        add_email(session, keep, e.email, e.source_type, e.source_url, e.snippet, e.method,
                  mx_ok=e.mx_ok, kind=e.kind, freemail=e.freemail, own_domain=e.own_domain,
                  rejected=e.rejected, reject_reason=e.reject_reason)
    for s in list(drop.sources):
        add_source(session, keep, s.source, s.source_ref, s.data)
    drop.duplicate_of_id = keep.id
    drop.excluded = True
    drop.qualified = False
    drop.exclusion_reason = f"Dubblett av {keep.name} ({reason})"
    drop.stage = STAGE_DONE
    if keep.stage == STAGE_DONE and not keep.blocked:
        keep.stage = "poang"
    if not had_site and keep.website and not keep.blocked:
        keep.website_status = "okänd"
        keep.stage = STAGE_WEB


def find_collisions(session: Session, company: Company) -> list[tuple[Company, str, float]]:
    """Efter webbanalys: andra poster med samma domän/e-post/telefon."""
    conds = []
    if company.website_domain:
        conds.append(Company.website_domain == company.website_domain)
    if company.email and email_domain(company.email) not in FREEMAIL_DOMAINS:
        conds.append(Company.email == company.email)
    if company.phone:
        conds.append(Company.phone == company.phone)
    if not conds:
        return []
    out = []
    for other in session.scalars(select(Company).where(or_(*conds), Company.id != company.id,
                                                       Company.duplicate_of_id.is_(None)).limit(20)):
        out.append((other, "delar domän/e-post/telefon", name_similarity(company.name, other.name)))
    return out

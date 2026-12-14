"""Datamodell för lead-databasen."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow

# Steg i insamlingsflödet. Varje företag bär sitt eget steg, så att en avbruten körning
# fortsätter där den slutade.
STAGE_WEB = "webb"          # hitta och analysera hemsida, hämta e-post
STAGE_SCORE = "poang"       # beräkna lead-score och kvalificering
STAGE_DONE = "klar"

# Hemsidestatus
WS_UNKNOWN = "okänd"
WS_NONE = "ingen_hittad"
WS_SOCIAL = "endast_sociala_medier"
WS_PARKED = "parkerad_eller_ur_funktion"
WS_OK = "finns"
WS_BLOCKED = "robots_nekar"
WS_ERROR = "kunde_inte_kontrolleras"

WEBSITE_STATUS_LABELS = {
    WS_UNKNOWN: "Ej kontrollerad",
    WS_NONE: "Ingen hemsida hittad",
    WS_SOCIAL: "Endast sociala medier",
    WS_PARKED: "Parkerad / ur funktion",
    WS_OK: "Har hemsida",
    WS_BLOCKED: "Hemsida (robots.txt nekar analys)",
    WS_ERROR: "Kunde inte kontrolleras",
}


def _uid() -> str:
    return uuid.uuid4().hex[:12].upper()


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(16), unique=True, default=_uid, index=True)

    name: Mapped[str] = mapped_column(String(300))
    name_norm: Mapped[str] = mapped_column(String(300), index=True)
    name_compact: Mapped[str] = mapped_column(String(300), index=True)

    orgnr: Mapped[Optional[str]] = mapped_column(String(10), unique=True, nullable=True)
    legal_form: Mapped[Optional[str]] = mapped_column(String(60))
    legal_form_code: Mapped[Optional[str]] = mapped_column(String(20))
    sole_trader: Mapped[bool] = mapped_column(Boolean, default=False)

    sni_codes: Mapped[Optional[str]] = mapped_column(String(120))
    industry: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    industry_source: Mapped[Optional[str]] = mapped_column(String(40))
    industry_core: Mapped[bool] = mapped_column(Boolean, default=True)

    address: Mapped[Optional[str]] = mapped_column(String(300))
    postal_code: Mapped[Optional[str]] = mapped_column(String(10), index=True)
    city: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    region: Mapped[Optional[str]] = mapped_column(String(60), index=True)
    region_prio: Mapped[int] = mapped_column(Integer, default=9, index=True)
    lat: Mapped[Optional[float]] = mapped_column(Float)
    lon: Mapped[Optional[float]] = mapped_column(Float)

    phone: Mapped[Optional[str]] = mapped_column(String(30), index=True)
    website: Mapped[Optional[str]] = mapped_column(String(500))
    website_domain: Mapped[Optional[str]] = mapped_column(String(255), index=True)
    website_status: Mapped[str] = mapped_column(String(40), default=WS_UNKNOWN, index=True)
    website_confidence: Mapped[Optional[float]] = mapped_column(Float)
    website_evidence: Mapped[Optional[str]] = mapped_column(String(300))
    website_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    social_url: Mapped[Optional[str]] = mapped_column(String(500))

    # Arbetskö
    stage: Mapped[str] = mapped_column(String(20), default=STAGE_WEB, index=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(String(500))

    # Företagets status (aktivt eller inte)
    activity_status: Mapped[str] = mapped_column(String(60), default="Ej bekräftad", index=True)
    status_source: Mapped[Optional[str]] = mapped_column(String(120))
    status_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status_detail: Mapped[Optional[str]] = mapped_column(String(300))

    reklamspaerr: Mapped[bool] = mapped_column(Boolean, default=False)
    chain: Mapped[bool] = mapped_column(Boolean, default=False)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    exclusion_reason: Mapped[Optional[str]] = mapped_column(String(300))
    manual_override: Mapped[Optional[str]] = mapped_column(String(20))  # "include" / "exclude"
    duplicate_of_id: Mapped[Optional[int]] = mapped_column(ForeignKey("companies.id"), index=True)

    # Bedömning
    website_score: Mapped[Optional[int]] = mapped_column(Integer)
    relevance_score: Mapped[Optional[int]] = mapped_column(Integer)
    lead_score: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    priority: Mapped[Optional[str]] = mapped_column(String(20), index=True)
    website_category: Mapped[Optional[str]] = mapped_column(String(60))
    motivation: Mapped[Optional[str]] = mapped_column(Text)
    issues: Mapped[Optional[list]] = mapped_column(JSON)

    email: Mapped[Optional[str]] = mapped_column(String(254), index=True)
    email_source_url: Mapped[Optional[str]] = mapped_column(String(500))
    email_found_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    qualified: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    qualified_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    not_qualified_reason: Mapped[Optional[str]] = mapped_column(String(300))
    cold_email_requires_consent: Mapped[bool] = mapped_column(Boolean, default=False)

    reviewed: Mapped[bool] = mapped_column(Boolean, default=False)
    review_note: Mapped[Optional[str]] = mapped_column(Text)

    first_source: Mapped[Optional[str]] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    emails: Mapped[list["CompanyEmail"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    sources: Mapped[list["CompanySource"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    checks: Mapped[list["WebsiteCheck"]] = relationship(back_populates="company", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_companies_work", "stage", "region_prio", "id"),
        Index("ix_companies_lead", "qualified", "lead_score"),
    )


class CompanyEmail(Base):
    __tablename__ = "company_emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    source_type: Mapped[str] = mapped_column(String(60))
    source_url: Mapped[Optional[str]] = mapped_column(String(500))
    snippet: Mapped[Optional[str]] = mapped_column(String(300))
    method: Mapped[Optional[str]] = mapped_column(String(40))
    found_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    mx_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    kind: Mapped[Optional[str]] = mapped_column(String(20))  # roll / personlig / övrig
    freemail: Mapped[bool] = mapped_column(Boolean, default=False)
    own_domain: Mapped[bool] = mapped_column(Boolean, default=False)
    rejected: Mapped[bool] = mapped_column(Boolean, default=False)
    reject_reason: Mapped[Optional[str]] = mapped_column(String(200))

    company: Mapped[Company] = relationship(back_populates="emails")

    __table_args__ = (UniqueConstraint("company_id", "email", name="uq_company_email"),)


class CompanySource(Base):
    __tablename__ = "company_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(80))
    source_ref: Mapped[Optional[str]] = mapped_column(String(300))
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    data: Mapped[Optional[dict]] = mapped_column(JSON)

    company: Mapped[Company] = relationship(back_populates="sources")

    __table_args__ = (UniqueConstraint("company_id", "source", "source_ref", name="uq_company_source"),)


class WebsiteCheck(Base):
    __tablename__ = "website_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    url: Mapped[Optional[str]] = mapped_column(String(500))
    final_url: Mapped[Optional[str]] = mapped_column(String(500))
    http_status: Mapped[Optional[int]] = mapped_column(Integer)
    response_ms: Mapped[Optional[int]] = mapped_column(Integer)
    score: Mapped[Optional[int]] = mapped_column(Integer)
    category: Mapped[Optional[str]] = mapped_column(String(60))
    issues: Mapped[Optional[list]] = mapped_column(JSON)
    signals: Mapped[Optional[dict]] = mapped_column(JSON)
    pages: Mapped[Optional[list]] = mapped_column(JSON)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    company: Mapped[Company] = relationship(back_populates="checks")


class DuplicateCandidate(Base):
    __tablename__ = "duplicate_candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    other_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(String(200))
    similarity: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="granska", index=True)  # granska/sammanslagen/olika
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    __table_args__ = (UniqueConstraint("company_id", "other_id", name="uq_dup_pair"),)


class BlockedCompany(Base):
    __tablename__ = "blocked_companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    name_compact: Mapped[str] = mapped_column(String(300), index=True)
    orgnr: Mapped[Optional[str]] = mapped_column(String(10))
    domain: Mapped[Optional[str]] = mapped_column(String(255))
    reason: Mapped[Optional[str]] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RegistryStatus(Base):
    """Kompakt kopia av Bolagsverkets bulkfil, för statuskontroll av alla organisationsnummer."""
    __tablename__ = "registry_status"

    orgnr: Mapped[str] = mapped_column(String(10), primary_key=True)
    form_code: Mapped[Optional[str]] = mapped_column(String(20))
    registered_date: Mapped[Optional[str]] = mapped_column(String(10))
    deregistered_date: Mapped[Optional[str]] = mapped_column(String(10))
    deregistered_reason: Mapped[Optional[str]] = mapped_column(String(30))
    ongoing: Mapped[Optional[str]] = mapped_column(String(120))


class ZoneDomain(Base):
    __tablename__ = "zone_domains"

    domain: Mapped[str] = mapped_column(String(255), primary_key=True)


class SourceState(Base):
    __tablename__ = "source_state"

    name: Mapped[str] = mapped_column(String(60), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_status: Mapped[Optional[str]] = mapped_column(String(30))
    last_message: Mapped[Optional[str]] = mapped_column(Text)
    items: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[Optional[dict]] = mapped_column(JSON)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="pågår")
    phase: Mapped[Optional[str]] = mapped_column(String(120))
    message: Mapped[Optional[str]] = mapped_column(Text)
    stats: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(String(300))

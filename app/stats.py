"""Siffror till dashboarden."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import (STAGE_DONE, STAGE_SCORE, STAGE_WEB, WEBSITE_STATUS_LABELS, Company, CompanyEmail,
                     DuplicateCandidate, Run)
from .scoring import PRIORITIES


def _count(session: Session, *conds) -> int:
    return session.scalar(select(func.count(Company.id)).where(*conds)) or 0


def dashboard_stats(session: Session) -> dict:
    canonical = Company.duplicate_of_id.is_(None)
    total = _count(session, canonical)
    qualified = _count(session, Company.qualified.is_(True))
    stats: dict = {
        "total": total,
        "qualified": qualified,
        "target": settings.lead_target,
        "progress_pct": min(100, round(qualified * 100 / settings.lead_target, 1)) if settings.lead_target else 0,
        "remaining_web": _count(session, Company.stage == STAGE_WEB, Company.excluded.is_(False), canonical,
                                Company.industry.is_not(None)),
        "remaining_score": _count(session, Company.stage == STAGE_SCORE),
        "done": _count(session, Company.stage == STAGE_DONE, canonical),
        "duplicates_pending": session.scalar(select(func.count(DuplicateCandidate.id)).where(
            DuplicateCandidate.status == "granska")) or 0,
        "duplicates_merged": _count(session, Company.duplicate_of_id.is_not(None)),
        "with_email": _count(session, Company.email.is_not(None), canonical),
        "sole_traders_qualified": _count(session, Company.qualified.is_(True),
                                         Company.cold_email_requires_consent.is_(True)),
    }
    stats["by_priority"] = {
        p: _count(session, Company.qualified.is_(True), Company.priority == p) for p in PRIORITIES
    }
    rows = session.execute(select(Company.website_status, func.count(Company.id)).where(canonical)
                           .group_by(Company.website_status)).all()
    stats["by_website"] = {WEBSITE_STATUS_LABELS.get(k, k): v for k, v in rows}
    reason = func.coalesce(Company.not_qualified_reason, Company.exclusion_reason)
    rows = session.execute(select(reason, func.count(Company.id)).where(
        canonical, Company.qualified.is_(False), Company.stage == STAGE_DONE)
        .group_by(reason).order_by(func.count(Company.id).desc())).all()
    stats["not_qualified"] = [(k or "Okänd", v) for k, v in rows][:12]
    rows = session.execute(select(Company.industry, func.count(Company.id)).where(Company.qualified.is_(True))
                           .group_by(Company.industry).order_by(func.count(Company.id).desc())).all()
    stats["by_industry"] = rows[:25]
    rows = session.execute(select(Company.region, func.count(Company.id)).where(Company.qualified.is_(True))
                           .group_by(Company.region).order_by(func.count(Company.id).desc())).all()
    stats["by_region"] = rows[:25]
    stats["funnel"] = [
        ("Företag i målgruppen", total),
        ("Hemsida kontrollerad", _count(session, canonical, Company.website_checked_at.is_not(None))),
        ("Hemsida hittad", _count(session, canonical, Company.website_status == "finns")),
        ("Verifierad e-post", stats["with_email"]),
        ("Kvalificerade leads", qualified),
    ]
    stats["emails_rejected"] = session.scalar(select(func.count(CompanyEmail.id)).where(
        CompanyEmail.rejected.is_(True))) or 0
    stats["last_runs"] = list(session.scalars(select(Run).order_by(Run.id.desc()).limit(5)))
    return stats


def filter_options(session: Session) -> dict:
    industries = [r[0] for r in session.execute(select(Company.industry).where(Company.industry.is_not(None))
                                                .group_by(Company.industry).order_by(Company.industry)).all()]
    regions = [r[0] for r in session.execute(select(Company.region).where(Company.region.is_not(None))
                                             .group_by(Company.region).order_by(Company.region)).all()]
    return {"industries": industries, "regions": regions, "priorities": PRIORITIES}

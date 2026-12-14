"""Insamlingsflödet per företag: hitta hemsida → analysera → e-post → poäng.

Varje företag har ett eget steg (stage) i databasen och lånas ut med en tidsgräns (lease).
Avbryts körningen går lånet ut och företaget plockas upp igen nästa gång – inget börjar om.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable

from bs4 import BeautifulSoup
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .config import settings
from .db import session_scope, utcnow
from .dedup import add_duplicate_candidate, add_email, find_collisions, merge_into
from .models import (STAGE_DONE, STAGE_SCORE, STAGE_WEB, WS_BLOCKED, WS_ERROR, WS_NONE, WS_OK, WS_PARKED,
                     WS_SOCIAL, Company, WebsiteCheck)
from .normalize import (find_orgnrs, find_phones, host_of, is_platform_domain, is_social_url,
                        normalize_orgnr, registrable_domain)
from .scoring import evaluate
from .sources.zonefile import existing_domains, zone_loaded
from .status import apply_registry_status
from .web.analyzer import Analysis, analyze_failure, analyze_site, detect_parked, pick_subpages, visible_text
from .web.discovery import candidate_domains, com_exists, domain_labels, verify_site
from .web.emails import check_many, classify_email, extract_emails
from .web.fetcher import Fetcher, FetchResult
from .web.pagespeed import mobile_performance

Log = Callable[[str], None]
LEASE = timedelta(minutes=15)
ACCEPT_CONFIDENCE = 0.8


@dataclass
class SiteResult:
    target: str
    status: str
    url: str | None = None
    confidence: float | None = None
    evidence: str = ""
    analysis: Analysis | None = None
    emails: list[dict] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    orgnrs: list[str] = field(default_factory=list)
    pages: list[str] = field(default_factory=list)
    transient: bool = False
    error: str | None = None


# --- hämtning och analys av en webbplats ------------------------------------

async def inspect_site(fetcher: Fetcher, snap: dict, target: str, verify: bool) -> SiteResult:
    home = await fetcher.get_site(target)
    if home.robots_blocked:
        return SiteResult(target, WS_BLOCKED, url=home.final_url or home.url, error=home.error)
    if home.ok and is_social_url(home.final_url):
        return SiteResult(target, WS_SOCIAL, url=home.final_url, confidence=1.0 if not verify else None)
    if not home.ok:
        return SiteResult(target, WS_PARKED, url=home.url, analysis=analyze_failure(home),
                          transient=home.transient, error=home.error)
    soup = BeautifulSoup(home.text, "lxml")
    final = home.final_url or home.url
    home_text = visible_text(soup)
    title = soup.title.get_text(strip=True) if soup.title else ""
    parked = detect_parked(home_text, len(home_text.split()))
    if parked:
        return SiteResult(target, WS_PARKED, url=final, analysis=analyze_site(home, soup, [], 0),
                          pages=[final])

    extra: list[tuple[FetchResult, BeautifulSoup]] = []
    for url in pick_subpages(soup, final, max(0, settings.max_pages_per_site - 1)):
        sub = await fetcher.get(url)
        if sub.ok and "html" in (sub.content_type or "html"):
            extra.append((sub, BeautifulSoup(sub.text, "lxml")))
    texts = [home_text] + [visible_text(s) for _r, s in extra]

    confidence, evidence = (1.0, "angiven i källdata") if not verify else verify_site(snap, texts, title)
    result = SiteResult(target, WS_OK, url=final, confidence=confidence, evidence=evidence,
                        pages=[final] + [r.final_url or r.url for r, _s in extra])
    if verify and confidence < ACCEPT_CONFIDENCE:
        return result  # inte bekräftad som företagets sida

    site_domain = registrable_domain(host_of(final))
    found = []
    for res, s in [(home, soup)] + extra:
        found.extend(extract_emails(res.text, res.final_url or res.url, s))
    unique: dict[str, dict] = {}
    for f in found:
        if f.email in unique:
            continue
        flags = classify_email(f.email, site_domain, f.snippet, snap.get("name_compact", ""))
        unique[f.email] = {"email": f.email, "source_url": f.source_url, "snippet": f.snippet,
                           "method": f.method, **flags}
    if unique:
        mx = await check_many([e for e, d in unique.items() if not d["rejected"]])
        for email, ok in mx.items():
            unique[email]["mx_ok"] = ok
            if ok is False:
                unique[email]["rejected"] = True
                unique[email]["reject_reason"] = "domänen tar inte emot e-post (MX saknas)"
    result.emails = list(unique.values())
    all_text = " ".join(texts)
    result.phones = find_phones(all_text)
    result.orgnrs = find_orgnrs(all_text)
    pagespeed = await mobile_performance(fetcher.client, final) if settings.pagespeed_api_key else None
    accepted = sum(1 for e in result.emails if not e["rejected"])
    result.analysis = analyze_site(home, soup, extra, accepted, pagespeed)
    return result


async def process_company(fetcher: Fetcher, snap: dict) -> dict:
    out: dict = {"id": snap["id"], "tried": [], "site": None, "transient": False, "error": None}
    if snap.get("website"):
        site = await inspect_site(fetcher, snap, snap["website"], verify=False)
        out["tried"].append(snap["website"])
        out["site"] = site
        out["transient"] = site.transient
        return out
    candidates: list[str] = list(snap.get("candidates", []))
    if settings.check_com_domains:
        for dom in snap.get("com_candidates", []):
            if await com_exists(dom):
                candidates.append(dom)
    parked_guess: SiteResult | None = None
    best_unverified: SiteResult | None = None
    for dom in candidates[: settings.max_domain_candidates]:
        site = await inspect_site(fetcher, snap, dom, verify=True)
        out["tried"].append(dom)
        if site.transient:
            out["transient"] = True
        if site.status == WS_OK and (site.confidence or 0) >= ACCEPT_CONFIDENCE:
            out["site"] = site
            return out
        if site.status == WS_PARKED and dom in snap.get("exact_domains", []) and parked_guess is None:
            parked_guess = site
        if site.status == WS_OK and (best_unverified is None or (site.confidence or 0) > (best_unverified.confidence or 0)):
            best_unverified = site
    if parked_guess is not None and len(snap.get("name_compact", "")) >= 8:
        parked_guess.confidence = 0.6
        parked_guess.evidence = "domänen motsvarar exakt bolagsnamnet men visar ingen hemsida"
        out["site"] = parked_guess
    out["unverified"] = best_unverified
    return out


async def safe_process(fetcher: Fetcher, snap: dict) -> dict:
    try:
        return await asyncio.wait_for(process_company(fetcher, snap), timeout=300)
    except asyncio.TimeoutError:
        return {"id": snap["id"], "error": "tog för lång tid", "transient": True, "site": None, "tried": []}
    except Exception as exc:  # noqa: BLE001 - ett företag får aldrig stoppa hela körningen
        return {"id": snap["id"], "error": f"{type(exc).__name__}: {exc}"[:300], "transient": True,
                "site": None, "tried": []}


# --- databasdelen -------------------------------------------------------------

def claim(session: Session, n: int, zone_ready: bool, only_ids: list[int] | None = None) -> list[Company]:
    now = utcnow()
    q = select(Company).where(
        Company.stage == STAGE_WEB, Company.excluded.is_(False), Company.duplicate_of_id.is_(None),
        Company.industry.is_not(None),
        or_(Company.lease_until.is_(None), Company.lease_until < now),
        or_(Company.next_attempt_at.is_(None), Company.next_attempt_at <= now),
    )
    if not zone_ready:
        q = q.where(Company.website.is_not(None))
    if only_ids is not None:
        q = q.where(Company.id.in_(only_ids))
    q = q.order_by(Company.region_prio, Company.industry_core.desc(), Company.id).limit(n)
    rows = list(session.scalars(q))
    for c in rows:
        c.lease_until = now + LEASE
    return rows


def snapshot(session: Session, c: Company) -> dict:
    snap = {"id": c.id, "name": c.name, "orgnr": c.orgnr, "phone": c.phone, "city": c.city,
            "website": c.website, "name_compact": c.name_compact, "social_url": c.social_url}
    if not c.website:
        cands = candidate_domains(c.name)
        existing = existing_domains(session, cands)
        snap["candidates"] = [d for d in cands if d in existing]
        labels = domain_labels(c.name)
        snap["exact_domains"] = ([f"{labels[0]}.{t}" for t in ("se", "nu", "com")] + [f"{labels[0]}ab.se"]
                                 if labels else [])
        snap["com_candidates"] = [f"{label}.com" for label in labels[:2] if not label.startswith("xn--")]
    return snap


def _apply_site(session: Session, c: Company, site: SiteResult) -> None:
    now = utcnow()
    c.website_checked_at = now
    c.website_confidence = site.confidence
    c.website_evidence = (site.evidence or "")[:300] or None
    if site.status == WS_SOCIAL:
        c.social_url = c.social_url or site.url
        c.website_status = WS_SOCIAL
        c.website_score, c.issues = None, ["Hemsidan leder till sociala medier"]
    else:
        if site.url and not is_social_url(site.url):
            c.website = c.website or site.url
            dom = registrable_domain(host_of(site.url))
            if dom and not is_platform_domain(dom):
                c.website_domain = dom
        c.website_status = site.status
        if site.analysis:
            c.website_score = site.analysis.score if site.status == WS_OK else None
            c.issues = site.analysis.issues
            c.website_category = site.analysis.category
    session.add(WebsiteCheck(
        company_id=c.id, url=site.target, final_url=site.url,
        http_status=(site.analysis.signals.get("http") if site.analysis else None),
        response_ms=(site.analysis.signals.get("svarstid_ms") if site.analysis else None),
        score=site.analysis.score if site.analysis else None,
        category=site.analysis.category if site.analysis else site.status,
        issues=site.analysis.issues if site.analysis else [],
        signals={**(site.analysis.signals if site.analysis else {}),
                 "positivt": site.analysis.positives if site.analysis else [],
                 "bekräftelse": site.evidence, "säkerhet": site.confidence},
        pages=site.pages, checked_at=now,
    ))
    if site.status != WS_OK:
        return
    for e in site.emails:
        add_email(session, c, e["email"], "hemsida", e["source_url"], e["snippet"], e["method"],
                  mx_ok=e.get("mx_ok"), kind=e["kind"], freemail=e["freemail"], own_domain=e["own_domain"],
                  rejected=e["rejected"], reject_reason=e["reject_reason"])
    if not c.phone and site.phones:
        c.phone = site.phones[0]
    if not c.orgnr and len(site.orgnrs) == 1:
        orgnr = normalize_orgnr(site.orgnrs[0])
        other = session.scalar(select(Company).where(Company.orgnr == orgnr)) if orgnr else None
        if other is not None and other.id != c.id:
            merge_into(session, other, c, "samma org.nr på hemsidan")
        elif orgnr:
            c.orgnr = orgnr
            apply_registry_status(session, [c])


def save_results(session: Session, results: list[dict]) -> dict[str, int]:
    stats = {"klara": 0, "hemsida": 0, "epost": 0, "omförsök": 0}
    now = utcnow()
    for r in results:
        c = session.get(Company, r["id"])
        if c is None:
            continue
        c.lease_until = None
        site: SiteResult | None = r.get("site")
        if r.get("transient") and (site is None or site.status != WS_OK) and c.attempts < 2:
            c.attempts += 1
            c.next_attempt_at = now + timedelta(minutes=20 * c.attempts)
            c.last_error = (r.get("error") or (site.error if site else None) or "tillfälligt fel")[:500]
            stats["omförsök"] += 1
            continue
        if r.get("error") and site is None:
            c.website_status = WS_ERROR
            c.last_error = r["error"][:500]
        elif site is not None:
            _apply_site(session, c, site)
            if site.status == WS_OK:
                stats["hemsida"] += 1
                if any(not e["rejected"] for e in site.emails):
                    stats["epost"] += 1
        else:
            c.website_checked_at = now
            c.website_status = WS_SOCIAL if c.social_url else WS_NONE
            c.issues = []
            unverified: SiteResult | None = r.get("unverified")
            note = f"Provade: {', '.join(r.get('tried') or []) or 'inga troliga domäner fanns'}"
            if unverified:
                note += f". Närmast: {unverified.url} (ej bekräftad: {unverified.evidence or 'namnet saknas'})"
            c.website_evidence = note[:300]
        if c.duplicate_of_id is None and c.stage != STAGE_DONE:
            c.stage = STAGE_SCORE
        stats["klara"] += 1
    return stats


def score_pending(session: Session, limit: int = 300, only_ids: list[int] | None = None) -> int:
    q = select(Company).where(Company.stage == STAGE_SCORE)
    if only_ids is not None:
        q = q.where(Company.id.in_(only_ids))
    companies = list(session.scalars(q.limit(limit)))
    now = utcnow()
    for c in companies:
        if c.duplicate_of_id is None and not c.blocked:
            for other, reason, sim in find_collisions(session, c):
                if c.orgnr and other.orgnr and c.orgnr != other.orgnr:
                    add_duplicate_candidate(session, c, other, reason + " (olika org.nr)", sim)
                elif sim >= 75:
                    keep, drop = (other, c) if (other.orgnr and not c.orgnr) or (other.id < c.id and not (
                        c.orgnr and not other.orgnr)) else (c, other)
                    merge_into(session, keep, drop, reason)
                else:
                    add_duplicate_candidate(session, c, other, reason, sim)
        if c.duplicate_of_id is not None:
            c.stage = STAGE_DONE
            c.qualified = False
            continue
        r = evaluate(c)
        c.relevance_score = r.relevance
        c.lead_score = r.lead_score
        c.priority = r.priority
        c.website_category = r.category or c.website_category
        if c.website_status != WS_OK:
            c.website_score = r.website_score
        c.motivation = r.motivation
        c.cold_email_requires_consent = r.consent_required
        if r.primary_email is not None:
            c.email = r.primary_email.email
            c.email_source_url = r.primary_email.source_url
            c.email_found_at = r.primary_email.found_at
        else:
            c.email = c.email_source_url = c.email_found_at = None
        if r.qualified and not c.qualified:
            c.qualified_at = now
        c.qualified = r.qualified
        c.not_qualified_reason = r.not_qualified_reason
        c.stage = STAGE_DONE
    return len(companies)


LIGHT_PREFIX = "Lätt analys"


def prepare(session: Session) -> None:
    """Företag utan relevant bransch behöver ingen webbanalys – de poängsätts direkt (som ej relevanta).
    Företag som bara fått en lätt analys (webbplatsbesök) köas för fullständig analys."""
    session.execute(update(Company).where(
        Company.website_evidence.like(LIGHT_PREFIX + "%"), Company.stage == STAGE_DONE,
        Company.duplicate_of_id.is_(None), Company.blocked.is_(False), Company.chain.is_(False),
        Company.industry.is_not(None)).values(stage=STAGE_WEB, next_attempt_at=None))
    session.execute(update(Company).where(Company.stage == STAGE_WEB, Company.industry.is_(None))
                    .values(stage=STAGE_SCORE))
    session.execute(update(Company).where(Company.stage == STAGE_WEB, Company.excluded.is_(True))
                    .values(stage=STAGE_SCORE))


async def run_pipeline(log: Log, should_stop: Callable[[], bool], limit: int | None = None,
                       only_ids: list[int] | None = None, transport=None,
                       on_progress: Callable[[dict], None] | None = None) -> dict[str, int]:
    totals = {"klara": 0, "hemsida": 0, "epost": 0, "omförsök": 0}
    with session_scope() as s:
        prepare(s)
        zone_ready = zone_loaded(s)
    if not zone_ready:
        log("Domänlistan (zonfilen) är inte inläst – bara företag med känd hemsida analyseras nu.")
    fetcher = Fetcher(transport=transport)
    pending: set[asyncio.Task] = set()
    task_ids: dict[asyncio.Task, int] = {}
    claimed = 0
    window = max(1, settings.batch_size)
    try:
        while True:
            with session_scope() as s:
                score_pending(s, 500, only_ids)
            if not should_stop() and (limit is None or claimed < limit):
                need = window - len(pending)
                if limit is not None:
                    need = min(need, limit - claimed)
                if need > 0:
                    with session_scope() as s:
                        rows = claim(s, need, zone_ready, only_ids)
                        snaps = [snapshot(s, c) for c in rows]
                    claimed += len(snaps)
                    for snap in snaps:
                        task = asyncio.create_task(safe_process(fetcher, snap))
                        task_ids[task] = snap["id"]
                        pending.add(task)
            if not pending:
                with session_scope() as s:
                    while score_pending(s, 1000, only_ids):
                        s.flush()
                break
            done, pending = await asyncio.wait(pending, timeout=20, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                continue
            results = [t.result() for t in done]
            for t in done:
                task_ids.pop(t, None)
            with session_scope() as s:
                stats = save_results(s, results)
            for k, v in stats.items():
                totals[k] += v
            if on_progress:
                on_progress(dict(totals))
            if totals["klara"] and totals["klara"] % 50 < len(done):
                log(f"Analyserat {totals['klara']} företag: {totals['hemsida']} hemsidor, "
                    f"{totals['epost']} med e-post.")
    finally:
        unfinished = [task_ids[t] for t in pending if t in task_ids]
        for task in pending:
            task.cancel()
        if unfinished:  # lämna tillbaka lånen så att de plockas upp direkt nästa körning
            with session_scope() as s:
                s.execute(update(Company).where(Company.id.in_(unfinished)).values(lease_until=None))
        await fetcher.close()
    return totals

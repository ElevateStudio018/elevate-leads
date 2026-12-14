"""Webbgränssnittet (FastAPI). Starta med:  python -m app.cli serve  → http://localhost:8000"""
from __future__ import annotations

import csv
import io
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import asc, desc, func, or_, select
from sqlalchemy.orm import selectinload

from .blocklist import BlockMatcher, add_blocked
from .config import settings
from .db import init_db, session_scope, utcnow
from .dedup import merge_into
from .models import (STAGE_DONE, STAGE_SCORE, STAGE_WEB, WEBSITE_STATUS_LABELS, WS_UNKNOWN, BlockedCompany,
                     Company, DuplicateCandidate, SourceState)
from .normalize import compact_name, format_orgnr, format_phone, normalize_orgnr
from .pipeline import score_pending
from .runner import mark_interrupted_runs, runner
from .scoring import consent_label
from .settings_store import LABELS as SETTING_LABELS
from .settings_store import get_bool, set_value
from .sources import SOURCES
from .sources.csv_import import import_csv
from .stats import dashboard_stats, filter_options

APP_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if mark_interrupted_runs() and settings.auto_resume:
        runner.log("Föregående körning avbröts – fortsätter där den slutade.")
        runner.start(refresh_sources=True)
    yield
    runner.stop()


app = FastAPI(title="Elevate Leads", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")
PAGE_SIZE = 50


def _fmt_dt(value: datetime | None, with_time: bool = True) -> str:
    if not value:
        return "–"
    return value.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def _num(value) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "–"


templates.env.filters.update(dt=_fmt_dt, phone=format_phone, orgnr=format_orgnr, num=_num,
                             wsl=lambda s: WEBSITE_STATUS_LABELS.get(s, s), consent=consent_label)
templates.env.globals["target"] = settings.lead_target


# --- filtrering (delas av listan och CSV-exporten) -----------------------------

def lead_query(params: dict):
    q = select(Company).where(Company.duplicate_of_id.is_(None))
    view = params.get("visa") or "kvalificerade"
    if view == "kvalificerade":
        q = q.where(Company.qualified.is_(True))
    elif view == "ej_kvalificerade":
        q = q.where(Company.qualified.is_(False))
    elif view == "exkluderade":
        q = q.where(Company.excluded.is_(True))
    if params.get("bransch"):
        q = q.where(Company.industry == params["bransch"])
    if params.get("region"):
        q = q.where(Company.region == params["region"])
    if params.get("stad"):
        q = q.where(Company.city.ilike(f"%{params['stad'].strip()}%"))
    if params.get("prioritet"):
        q = q.where(Company.priority == params["prioritet"])
    for key, op in (("min_score", "ge"), ("max_score", "le")):
        try:
            value = int(params.get(key) or "")
        except ValueError:
            continue
        q = q.where(Company.lead_score >= value if op == "ge" else Company.lead_score <= value)
    if params.get("hemsida"):
        q = q.where(Company.website_status == params["hemsida"])
    if params.get("bolagsform") == "juridisk":
        q = q.where(Company.cold_email_requires_consent.is_(False))
    elif params.get("bolagsform") == "enskild":
        q = q.where(Company.cold_email_requires_consent.is_(True))
    if params.get("granskad") == "ja":
        q = q.where(Company.reviewed.is_(True))
    elif params.get("granskad") == "nej":
        q = q.where(Company.reviewed.is_(False))
    term = (params.get("q") or "").strip()
    if term:
        like = f"%{term}%"
        digits = normalize_orgnr(term)
        conds = [Company.name.ilike(like), Company.email.ilike(like), Company.city.ilike(like),
                 Company.website_domain.ilike(like), Company.uid == term.upper()]
        if digits:
            conds.append(Company.orgnr == digits)
        q = q.where(or_(*conds))
    sort = params.get("sortera") or "score"
    order = {
        "score": [desc(Company.lead_score), asc(Company.id)],
        "namn": [asc(Company.name)],
        "stad": [asc(Company.city), desc(Company.lead_score)],
        "nyast": [desc(Company.created_at)],
    }.get(sort, [desc(Company.lead_score)])
    return q.order_by(*order)


def _params(request: Request) -> dict:
    return {k: v for k, v in request.query_params.items() if v not in (None, "")}


# --- sidor ------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    with session_scope() as s:
        stats = dashboard_stats(s)
        states = {st.name: st for st in s.scalars(select(SourceState))}
    return templates.TemplateResponse(request, "dashboard.html", {
        "stats": stats, "runner": runner, "sources": SOURCES, "states": states, "active": "oversikt"})


@app.get("/api/status")
def api_status():
    with session_scope() as s:
        stats = dashboard_stats(s)
    return JSONResponse({
        "running": runner.running, "phase": runner.phase, "log": list(runner.log_lines)[-40:],
        "progress": runner.progress, "total": stats["total"], "qualified": stats["qualified"],
        "remaining_web": stats["remaining_web"], "progress_pct": stats["progress_pct"],
    })


@app.post("/korning/start")
def run_start(mode: str = Form("full")):
    if mode == "kallor":
        runner.start(refresh_sources=True, force_sources=True, pipeline=False)
    elif mode == "analys":
        runner.start(refresh_sources=False)
    else:
        runner.start(refresh_sources=True)
    return RedirectResponse("/", status_code=303)


@app.post("/korning/stopp")
def run_stop():
    runner.stop()
    return RedirectResponse("/", status_code=303)


@app.get("/leads", response_class=HTMLResponse)
def leads(request: Request, sida: int = 1):
    params = _params(request)
    params.setdefault("visa", "kvalificerade")
    with session_scope() as s:
        q = lead_query(params)
        total = s.scalar(select(func.count()).select_from(q.order_by(None).subquery())) or 0
        rows = list(s.scalars(q.offset((max(sida, 1) - 1) * PAGE_SIZE).limit(PAGE_SIZE)))
        options = filter_options(s)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    base = {k: v for k, v in params.items() if k != "sida"}
    return templates.TemplateResponse(request, "leads.html", {
        "rows": rows, "total": total, "page": sida, "pages": pages, "params": params, "options": options,
        "ws_labels": WEBSITE_STATUS_LABELS, "qs": urlencode(base), "active": "leads"})


@app.get("/export.csv")
def export_csv(request: Request):
    params = _params(request)
    params.setdefault("visa", "kvalificerade")
    columns = ["ID", "Företagsnamn", "Organisationsnummer", "Bolagsform", "Kallmejl kräver samtycke", "Bransch",
               "Stad", "Postnummer", "Adress", "Region", "E-post", "E-postkälla", "E-post hittad", "Telefon",
               "Hemsida", "Hemsidestatus", "Hemsidebedömning", "Hemsidepoäng", "Relevans", "Lead-score",
               "Prioritet", "Motivering", "Brister", "Företagsstatus", "Statuskälla", "Status kontrollerad",
               "Reklamspärr", "Källor", "Insamlad", "Granskad", "Anteckning"]

    def generate():
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        buf.write("﻿")
        writer.writerow(columns)
        yield buf.getvalue()
        last_page = 0
        while True:
            buf.seek(0)
            buf.truncate()
            with session_scope() as s:
                rows = list(s.scalars(lead_query(params).options(selectinload(Company.sources))
                                      .offset(last_page * 1000).limit(1000)))
                for c in rows:
                    writer.writerow([
                        c.uid, c.name, format_orgnr(c.orgnr), c.legal_form or "", consent_label(c),
                        c.industry or "", c.city or "", c.postal_code or "", c.address or "", c.region or "",
                        c.email or "", c.email_source_url or "", _fmt_dt(c.email_found_at, False),
                        format_phone(c.phone), c.website or c.social_url or "",
                        WEBSITE_STATUS_LABELS.get(c.website_status, c.website_status), c.website_category or "",
                        c.website_score if c.website_score is not None else "",
                        c.relevance_score if c.relevance_score is not None else "",
                        c.lead_score if c.lead_score is not None else "", c.priority or "", c.motivation or "",
                        " | ".join(c.issues or []), c.activity_status, c.status_source or "",
                        _fmt_dt(c.status_checked_at, False), "Ja" if c.reklamspaerr else "Nej",
                        " | ".join(sorted({src.source for src in c.sources})), _fmt_dt(c.created_at, False),
                        "Ja" if c.reviewed else "Nej", (c.review_note or "").replace("\n", " "),
                    ])
            if not rows:
                break
            yield buf.getvalue()
            last_page += 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return StreamingResponse(generate(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="elevate-leads-{stamp}.csv"'})


@app.get("/foretag/{uid}", response_class=HTMLResponse)
def company_detail(request: Request, uid: str):
    with session_scope() as s:
        c = s.scalar(select(Company).where(Company.uid == uid).options(
            selectinload(Company.emails), selectinload(Company.sources), selectinload(Company.checks)))
        if c is None:
            raise HTTPException(404, "Företaget finns inte")
        dups = list(s.scalars(select(DuplicateCandidate).where(
            or_(DuplicateCandidate.company_id == c.id, DuplicateCandidate.other_id == c.id))))
        dup_companies = {d.id: s.get(Company, d.other_id if d.company_id == c.id else d.company_id) for d in dups}
        canonical = s.get(Company, c.duplicate_of_id) if c.duplicate_of_id else None
        latest_check = sorted(c.checks, key=lambda x: x.checked_at)[-1] if c.checks else None
        return templates.TemplateResponse(request, "company.html", {
            "c": c, "dups": dups, "dup_companies": dup_companies, "canonical": canonical,
            "check": latest_check, "ws_labels": WEBSITE_STATUS_LABELS, "active": "leads",
            "emails": sorted(c.emails, key=lambda e: (e.rejected, e.email != c.email))})


def _rescore(s, c: Company) -> None:
    c.stage = STAGE_SCORE
    s.flush()
    score_pending(s, 10, only_ids=[c.id])


@app.post("/foretag/{uid}/atgard")
def company_action(uid: str, action: str = Form(...), note: str = Form("")):
    with session_scope() as s:
        c = s.scalar(select(Company).where(Company.uid == uid))
        if c is None:
            raise HTTPException(404)
        if action == "granskad":
            c.reviewed = True
        elif action == "ej_granskad":
            c.reviewed = False
        elif action == "anteckning":
            c.review_note = note.strip() or None
        elif action == "exkludera":
            c.manual_override = "exclude"
            _rescore(s, c)
        elif action == "inkludera":
            c.manual_override = "include"
            _rescore(s, c)
        elif action == "aterstall":
            c.manual_override = None
            _rescore(s, c)
        elif action == "spärra":
            add_blocked(s, c.name, c.orgnr, c.website_domain, reason=note.strip() or "Spärrad från företagssidan")
            c.blocked, c.excluded, c.qualified = True, True, False
            c.exclusion_reason = f"Spärrad: {c.name}"
            c.stage = STAGE_DONE
        elif action == "analysera_igen":
            c.stage = STAGE_WEB
            c.attempts = 0
            c.next_attempt_at = None
            c.lease_until = None
    return RedirectResponse(f"/foretag/{uid}", status_code=303)


@app.get("/dubbletter", response_class=HTMLResponse)
def duplicates(request: Request, visa: str = "granska"):
    with session_scope() as s:
        items = list(s.scalars(select(DuplicateCandidate).where(DuplicateCandidate.status == visa)
                               .order_by(desc(DuplicateCandidate.similarity)).limit(200)))
        pairs = [(d, s.get(Company, d.company_id), s.get(Company, d.other_id)) for d in items]
        return templates.TemplateResponse(request, "duplicates.html", {
            "pairs": pairs, "visa": visa, "active": "dubbletter"})


@app.post("/dubbletter/{dup_id}")
def resolve_duplicate(dup_id: int, action: str = Form(...)):
    with session_scope() as s:
        d = s.get(DuplicateCandidate, dup_id)
        if d is None:
            raise HTTPException(404)
        a, b = s.get(Company, d.company_id), s.get(Company, d.other_id)
        if action == "behall_a":
            merge_into(s, a, b, "manuellt sammanslagen")
            d.status = "sammanslagen"
        elif action == "behall_b":
            merge_into(s, b, a, "manuellt sammanslagen")
            d.status = "sammanslagen"
        else:
            d.status = "olika"
        d.resolved_at = utcnow()
    return RedirectResponse("/dubbletter", status_code=303)


@app.get("/sparrlista", response_class=HTMLResponse)
def blocklist(request: Request):
    with session_scope() as s:
        entries = list(s.scalars(select(BlockedCompany).order_by(BlockedCompany.name)))
        return templates.TemplateResponse(request, "blocklist.html", {"entries": entries, "active": "sparrlista"})


@app.post("/sparrlista")
def blocklist_add(name: str = Form(...), orgnr: str = Form(""), domain: str = Form(""), reason: str = Form("")):
    with session_scope() as s:
        entry = add_blocked(s, name, orgnr or None, domain or None, reason or None)
        matcher = BlockMatcher(s)
        matcher.entries = [entry]
        prefix = entry.name_compact[:5]
        conds = [Company.name_compact.like(prefix + "%")]
        if entry.orgnr:
            conds.append(Company.orgnr == entry.orgnr)
        if entry.domain:
            conds.append(Company.website_domain == entry.domain)
        for c in s.scalars(select(Company).where(or_(*conds))):
            if matcher.match(c.name, c.orgnr, c.website_domain, c.email):
                c.blocked, c.excluded, c.qualified = True, True, False
                c.exclusion_reason = f"Spärrad: {entry.name}"
                c.stage = STAGE_DONE
    return RedirectResponse("/sparrlista", status_code=303)


@app.post("/sparrlista/{entry_id}/ta-bort")
def blocklist_remove(entry_id: int):
    with session_scope() as s:
        entry = s.get(BlockedCompany, entry_id)
        if entry:
            for c in s.scalars(select(Company).where(Company.exclusion_reason == f"Spärrad: {entry.name}")):
                c.blocked = c.excluded = False
                c.exclusion_reason = None
                c.stage = STAGE_WEB if c.website_status == WS_UNKNOWN else STAGE_SCORE
            s.delete(entry)
    return RedirectResponse("/sparrlista", status_code=303)


@app.get("/kallor", response_class=HTMLResponse)
def sources_page(request: Request, meddelande: str = ""):
    with session_scope() as s:
        states = {}
        for name, src in SOURCES.items():
            states[name] = src.state(s)
        return templates.TemplateResponse(request, "sources.html", {
            "sources": SOURCES, "states": states, "runner": runner, "meddelande": meddelande,
            "settings": settings, "setting_labels": SETTING_LABELS,
            "setting_values": {k: get_bool(k, True) for k in SETTING_LABELS}, "active": "kallor"})


@app.post("/kallor/{name}/vaxla")
def source_toggle(name: str):
    with session_scope() as s:
        if name in SOURCES:
            st = SOURCES[name].state(s)
            st.enabled = not st.enabled
    return RedirectResponse("/kallor", status_code=303)


@app.post("/kallor/{name}/kor")
def source_run(name: str):
    if name in SOURCES:
        runner.start(refresh_sources=True, only_sources=[name], force_sources=True, pipeline=False)
    return RedirectResponse("/kallor", status_code=303)


@app.post("/kallor/csv")
async def source_csv(file: UploadFile = File(...), source_name: str = Form(...), source_url: str = Form("")):
    raw = await file.read()
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("cp1252")
    try:
        new, updated = import_csv(content, source_name.strip(), source_url.strip() or None)
        msg = f"Importerade: {new} nya, {updated} kompletterade."
    except ValueError as exc:
        msg = f"Importen misslyckades: {exc}"
    return RedirectResponse("/kallor?" + urlencode({"meddelande": msg}), status_code=303)


@app.post("/installningar")
async def save_settings(request: Request):
    form = await request.form()
    for key in SETTING_LABELS:
        set_value(key, "1" if form.get(key) else "0")
    # Räkna om kvalificeringen för alla färdiga företag
    with session_scope() as s:
        s.execute(Company.__table__.update().where(Company.stage == STAGE_DONE,
                                                   Company.duplicate_of_id.is_(None),
                                                   Company.blocked.is_(False)).values(stage=STAGE_SCORE))
    if not runner.running:
        with session_scope() as s:
            while score_pending(s, 1000):
                s.flush()
    return RedirectResponse("/kallor?" + urlencode({"meddelande": "Inställningarna sparades och leads räknades om."}),
                            status_code=303)

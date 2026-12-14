"""Import av företag som verifierats genom besök på deras egna webbplatser i en vanlig webbläsare.

Används när insamlingen gjorts manuellt/halvautomatiskt i webbläsaren (t.ex. när servern inte når
källorna direkt). Filen innehåller bara uppgifter som faktiskt lästes av på företagets egen sida:
namn, adress, org.nr, e-post (med käll-URL) och de tekniska signaler som kunde mätas.

Webbplatsbedömningen blir en *lätt analys* (färre kontroller än den fullständiga analysen). Företagen
markeras därför för omkontroll, så att nästa vanliga körning gör en fullständig analys.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from ..blocklist import BlockMatcher
from ..db import session_scope
from ..dedup import IncomingCompany, add_email, upsert_company
from ..models import STAGE_DONE, STAGE_SCORE, WS_OK, Company, WebsiteCheck
from ..db import utcnow
from ..normalize import host_of, registrable_domain
from ..pipeline import score_pending
from ..web.analyzer import MAX_SITE_SCORE, category_for
from ..web.emails import FREEMAIL_DOMAINS, classify_email

SOURCE = "webbplatsbesök"
LIGHT_REASON = "Inga tydliga brister i lätt analys – full analys görs vid nästa körning"
CURRENT_YEAR = 2026
GENERIC_TITLES = {"home", "hem", "start", "startsida", "välkommen till - startsida", ""}


def light_issues(rec: dict) -> list[tuple[int, str]]:
    """Samma vikter som den fullständiga analysen, för de signaler som mättes vid besöket."""
    issues: list[tuple[int, str]] = []
    fl = rec.get("flags") or {}
    if fl.get("expired"):
        issues.append((35, "Webbhotellspaketet har löpt ut – besökare ser en varningsbanner"))
    if rec.get("viewport") is False:
        issues.append((25, "Saknar mobilanpassning (ingen viewport-inställning)"))
    cy = rec.get("copyright")
    if cy and cy <= CURRENT_YEAR - 7:
        issues.append((12, f"Copyright {cy} – sidan verkar inte ha uppdaterats på länge"))
    elif cy and cy <= CURRENT_YEAR - 3:
        issues.append((6, f"Copyright {cy} – inte uppdaterad på några år"))
    gen = (rec.get("generator") or "")
    if gen.lower().startswith("wordpress "):
        try:
            major, minor = gen.split()[1].split(".")[:2]
            if int(major) < 6:
                issues.append((6, f"Gammal WordPress-version ({major}.{minor})"))
        except (ValueError, IndexError):
            pass
    if fl.get("encoding"):
        issues.append((8, "Felaktig teckenkodning – å, ä och ö visas som konstiga tecken"))
    if fl.get("spelling"):
        issues.append((6, "Stavfel i rubriker och menyer"))
    if fl.get("brand"):
        issues.append((6, "Text från ett annat företag ligger kvar på sidan (mallen är inte anpassad)"))
    if fl.get("lang"):
        issues.append((4, "Delar av sidan visas på fel språk"))
    title = (rec.get("title") or "").strip()
    if fl.get("titletypo"):
        issues.append((5, "Stavfel i sidtiteln (syns i Google)"))
    elif fl.get("title") or title.lower() in GENERIC_TITLES or title.endswith(("|", "–", "-")):
        issues.append((5, "Saknar beskrivande sidtitel (dåligt för Google)"))
    if (rec.get("html_kb") or 99) <= 5 and rec.get("viewport") is False:
        issues.append((6, "Mycket enkel, äldre sidkonstruktion"))
    emails = rec.get("emails") or []
    if not emails:
        issues.append((4, "Ingen e-postadress synlig"))
    elif all(e.split("@")[1] in FREEMAIL_DOMAINS for e in emails):
        issues.append((4, "Använder gratis e-post (Gmail/Hotmail m.fl.) i stället för egen domän"))
    return issues


def import_file(path: str | Path) -> dict[str, int]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    stats = {"nya": 0, "uppdaterade": 0, "spärrade": 0, "med_epost": 0}
    ids: list[int] = []
    with session_scope() as session:
        blocker = BlockMatcher(session)
        for rec in data["foretag"]:
            c = _import_one(session, blocker, rec, data.get("insamlat"), stats)
            if c is not None:
                ids.append(c.id)
        session.flush()
        score_pending(session, limit=len(ids) + 10, only_ids=ids)
        for c in session.query(Company).filter(Company.id.in_(ids)):
            if c.not_qualified_reason == "Modern och komplett hemsida":
                c.not_qualified_reason = LIGHT_REASON
    return stats


def _import_one(session: Session, blocker: BlockMatcher, rec: dict, when: str | None,
                stats: dict[str, int]) -> Company | None:
    fl = rec.get("flags") or {}
    inc = IncomingCompany(
        name=rec["name"], source=SOURCE, source_ref=rec["url"],
        orgnr=rec.get("orgnr"), postal_code=rec.get("postal_code"), city=rec.get("city"),
        website=rec["url"], description=f"{rec.get('title') or ''} {rec.get('snippet') or ''}",
        sole_trader=bool(fl.get("sole")),
        legal_form="Enskild firma (enligt hemsidan)" if fl.get("sole") else None,
        raw={"besökt": when, "titel": rec.get("title"), "utdrag": rec.get("snippet"),
             "kontaktsida_kontrollerad": rec.get("contact_page_checked")},
    )
    c, action = upsert_company(session, inc, blocker)
    stats["nya" if action == "ny" else "uppdaterade"] += 1
    if c.blocked:
        stats["spärrade"] += 1
        return c
    if fl.get("nontarget"):
        c.industry, c.industry_source, c.industry_core = None, None, False
        c.exclusion_reason = fl["nontarget"]
    if fl.get("chain"):
        c.chain = True
        c.exclusion_reason = fl["chain"]
    now = utcnow()
    dom = registrable_domain(host_of(rec["url"]))
    compact = c.name_compact or ""
    for e in rec.get("emails") or []:
        info = classify_email(e, dom, "", compact)
        add_email(session, c, e, "hemsida", rec.get("email_source") or rec["url"], None, "webbläsare",
                  mx_ok=None, kind=info["kind"], freemail=info["freemail"], own_domain=info["own_domain"],
                  rejected=info["rejected"], reject_reason=info["reject_reason"])
    if rec.get("emails"):
        stats["med_epost"] += 1
    issues = light_issues(rec)
    score = min(MAX_SITE_SCORE, sum(w for w, _ in issues))
    ordered = [m for _w, m in sorted(issues, key=lambda x: -x[0])]
    c.website_status = WS_OK
    c.website_score = score
    c.website_category = category_for(score)
    c.issues = ordered
    c.website_checked_at = now
    c.website_evidence = "Lätt analys vid besök i webbläsare – fullständig analys görs vid nästa körning"
    c.website_confidence = 1.0
    if dom:
        c.website_domain = dom
    session.add(WebsiteCheck(company_id=c.id, url=rec["url"], final_url=rec["url"], score=score,
                             category=c.website_category, issues=ordered,
                             signals={"metod": "webbläsare", "viewport": rec.get("viewport"),
                                      "copyright": rec.get("copyright"), "generator": rec.get("generator"),
                                      "html_kb": rec.get("html_kb"), "titel": rec.get("title")},
                             pages=[rec["url"]], checked_at=now))
    # pipeline.prepare() köar företaget för fullständig analys vid nästa ordinarie körning.
    c.stage = STAGE_SCORE if c.duplicate_of_id is None else STAGE_DONE
    return c

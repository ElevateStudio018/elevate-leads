"""Lead-score, prioritetsnivå, motivering och kvalificering."""
from __future__ import annotations

from dataclasses import dataclass

from .models import (WS_BLOCKED, WS_ERROR, WS_NONE, WS_OK, WS_PARKED, WS_SOCIAL, WS_UNKNOWN, Company,
                     CompanyEmail)
from .normalize import is_personnummer_like
from .settings_store import get_bool
from .web.analyzer import (CAT_MODERN, CAT_NONE, CAT_PARKED, CAT_SOCIAL, SCORE_NONE, SCORE_PARKED,
                           SCORE_SOCIAL, category_for)
from .web.emails import email_rank

WEBSITE_WEIGHT = 0.65
RELEVANCE_WEIGHT = 0.35

PRIO_HIGHEST = "Högsta"
PRIO_HIGH = "Hög"
PRIO_MEDIUM = "Medelhög"
PRIO_EXCLUDED = "Exkluderas"
PRIORITIES = [PRIO_HIGHEST, PRIO_HIGH, PRIO_MEDIUM, PRIO_EXCLUDED]


@dataclass
class ScoreResult:
    website_score: int | None
    relevance: int
    lead_score: int | None
    priority: str | None
    category: str | None
    motivation: str
    qualified: bool
    not_qualified_reason: str | None
    primary_email: CompanyEmail | None
    consent_required: bool


def consent_required(c: Company) -> bool:
    """Enskild näringsidkare = fysisk person → kalla mejl kräver förhandssamtycke (19 § MFL)."""
    return bool(c.sole_trader or (c.orgnr and is_personnummer_like(c.orgnr))
                or (c.legal_form or "").lower().startswith("enskild"))


def consent_label(c: Company) -> str:
    if consent_required(c):
        return "Ja – enskild firma (kräver samtycke)"
    form = (c.legal_form or "").lower()
    if form and "enligt namnet" not in form:
        return "Nej – juridisk person"
    if "enligt namnet" in form:
        return "Troligen nej – bolagsform enligt namnet, kontrollera"
    return "Okänt – kontrollera bolagsform"


def website_part(c: Company) -> tuple[int | None, str | None]:
    if c.website_status == WS_NONE:
        return SCORE_NONE, CAT_NONE
    if c.website_status == WS_SOCIAL:
        return SCORE_SOCIAL, CAT_SOCIAL
    if c.website_status == WS_PARKED:
        return SCORE_PARKED, CAT_PARKED
    if c.website_status == WS_OK and c.website_score is not None:
        return c.website_score, category_for(c.website_score)
    return None, None


def relevance_part(c: Company, email: CompanyEmail | None) -> int:
    score = 0
    if c.industry:
        if c.industry_core and c.industry_source in ("namn", "OpenStreetMap", "SNI"):
            score += 40
        elif c.industry_core:
            score += 30
        else:
            score += 25
    if consent_required(c):
        score += 10
    elif c.legal_form and "enligt namnet" not in c.legal_form:
        score += 20
    else:
        score += 12
    if email is not None:
        if email.own_domain and email.kind == "roll":
            score += 15
        elif email.own_domain:
            score += 13
        elif email.freemail:
            score += 10
        else:
            score += 8
    if c.phone:
        score += 10
    score += {1: 15, 2: 12, 3: 10}.get(c.region_prio or 9, 6)
    return min(score, 100)


def priority_for(website_score: int | None, category: str | None) -> str | None:
    if website_score is None:
        return None
    if category in (CAT_NONE, CAT_SOCIAL, CAT_PARKED) or website_score >= 70:
        return PRIO_HIGHEST
    if website_score >= 45:
        return PRIO_HIGH
    if website_score >= 25:
        return PRIO_MEDIUM
    return PRIO_EXCLUDED


def build_motivation(c: Company, category: str | None, email: CompanyEmail | None) -> str:
    parts: list[str] = []
    issues = list(c.issues or [])
    if category == CAT_NONE:
        parts.append("Ingen hemsida hittades (kontrollerat: .se/.nu-domäner, .com och källdata).")
    elif category == CAT_SOCIAL:
        parts.append("Har bara sociala medier som närvaro, ingen egen hemsida.")
    elif category == CAT_PARKED:
        parts.append("Domänen finns men visar ingen fungerande hemsida" + (f": {issues[0].lower()}." if issues else "."))
    elif category and category != CAT_MODERN:
        top = ", ".join(i[0].lower() + i[1:] for i in issues[:3])
        more = f" (+{len(issues) - 3} till)" if len(issues) > 3 else ""
        parts.append(f"{category}: {top}{more}.")
    elif category == CAT_MODERN:
        parts.append("Hemsidan är modern och komplett – ingen tydlig förbättringspotential.")
    who = c.industry or "Bransch okänd"
    where = f" i {c.city}" if c.city else ""
    form = f" ({c.legal_form})" if c.legal_form else ""
    parts.append(f"{who}{where}{form}.")
    if email is not None:
        src = "hemsidan" if email.source_type == "hemsida" else email.source_type
        parts.append(f"E-post hittad via {src}.")
    return " ".join(parts)


def evaluate(c: Company, respect_reklamspaerr: bool | None = None) -> ScoreResult:
    if respect_reklamspaerr is None:
        respect_reklamspaerr = get_bool("respektera_reklamspaerr", True)
    usable = [e for e in c.emails if not e.rejected and e.mx_ok is not False]
    usable.sort(key=email_rank)
    primary = usable[0] if usable else None
    ws, category = website_part(c)
    relevance = relevance_part(c, primary)
    lead = round(WEBSITE_WEIGHT * ws + RELEVANCE_WEIGHT * relevance) if ws is not None else None
    priority = priority_for(ws, category)

    reason = None
    if c.manual_override == "exclude":
        reason = "Exkluderad manuellt"
    elif c.blocked:
        reason = c.exclusion_reason or "Spärrad"
    elif c.duplicate_of_id:
        reason = "Dubblett"
    elif c.excluded:
        reason = c.exclusion_reason or "Exkluderad"
    elif c.chain:
        reason = "Stor kedja / inte relevant kund"
    elif not c.industry:
        reason = "Branschen är inte relevant"
    elif primary is None:
        reason = "Ingen verifierad e-postadress hittad"
    elif c.website_status in (WS_UNKNOWN, WS_ERROR, WS_BLOCKED) or ws is None:
        reason = "Hemsidan kunde inte bedömas"
    elif priority == PRIO_EXCLUDED and c.manual_override != "include":
        reason = "Modern och komplett hemsida"
    elif c.reklamspaerr and respect_reklamspaerr:
        reason = "Reklamspärr registrerad hos SCB"
    qualified = reason is None or (c.manual_override == "include" and primary is not None
                                   and not c.blocked and not c.duplicate_of_id)
    if qualified:
        reason = None
    return ScoreResult(ws, relevance, lead, priority, category, build_motivation(c, category, primary),
                       qualified, reason, primary, consent_required(c))

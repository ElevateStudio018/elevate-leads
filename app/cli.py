"""Kommandon. Kör  python -m app.cli --help  för en översikt."""
from __future__ import annotations

import asyncio
import csv
import random
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from sqlalchemy import func, select

from .config import settings

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

app = typer.Typer(add_completion=False, help="Elevate Leads – hittar svenska företag som behöver ny hemsida.")


def _log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S}  {msg}", flush=True)


@app.command()
def init() -> None:
    """Skapar databastabellerna och lägger in spärrlistan."""
    from .db import init_db
    init_db()
    _log(f"Databasen är klar: {settings.database_url.split('@')[-1]}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Startar webbgränssnittet på http://localhost:8000"""
    import uvicorn
    _log(f"Öppna http://localhost:{port} i webbläsaren. Stoppa med Ctrl+C.")
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")


@app.command()
def run(hoppa_over_kallor: bool = typer.Option(False, "--hoppa-over-kallor", help="Uppdatera inte källorna först"),
        tvinga_kallor: bool = typer.Option(False, "--tvinga-kallor", help="Hämta om alla källor nu"),
        antal: Optional[int] = typer.Option(None, help="Analysera högst så här många företag")) -> None:
    """Kör insamlingen i terminalen (samma som knappen i gränssnittet). Ctrl+C stoppar snyggt."""
    from .db import init_db
    from .runner import mark_interrupted_runs, runner
    init_db()
    mark_interrupted_runs()
    runner.start(refresh_sources=not hoppa_over_kallor, force_sources=tvinga_kallor, limit=antal)
    try:
        runner.wait()
    except KeyboardInterrupt:
        runner.stop()
        runner.wait()


@app.command()
def kalla(namn: str = typer.Argument(..., help="scb, osm, bolagsverket eller zonfil")) -> None:
    """Hämtar och läser in en enskild källa."""
    from .db import init_db
    from .sources import SOURCES
    init_db()
    if namn not in SOURCES:
        raise typer.BadParameter(f"Okänd källa. Välj bland: {', '.join(SOURCES)}")
    src = SOURCES[namn]
    src.mark("pågår", "Körs från kommandoraden")
    try:
        src.run(_log, lambda: False)
    except Exception as exc:  # noqa: BLE001
        src.mark("fel", str(exc))
        raise


@app.command("importera-webbesok")
def importera_webbesok(fil: Path = typer.Argument(Path("data/webbesok/webbesok_2026-12-14.json"))) -> None:
    """Importerar företag som verifierats genom besök på deras egna webbplatser."""
    from .db import init_db
    from .sources.webbesok import import_file
    init_db()
    s = import_file(fil)
    _log(f"{s['nya']} nya, {s['uppdaterade']} uppdaterade, {s['spärrade']} spärrade, {s['med_epost']} med e-post.")


@app.command("importera-csv")
def importera_csv(fil: Path, kallnamn: str = typer.Option(..., help="Källans namn"),
                  kall_url: str = typer.Option("", help="Källans webbadress")) -> None:
    """Importerar en egen lista (t.ex. ett branschregister)."""
    from .db import init_db
    from .sources.csv_import import import_csv
    init_db()
    raw = fil.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    new, updated = import_csv(text, kallnamn, kall_url or None)
    _log(f"{new} nya, {updated} kompletterade.")


@app.command()
def statistik() -> None:
    """Visar läget i databasen."""
    from .db import init_db, session_scope
    from .stats import dashboard_stats
    init_db()
    with session_scope() as s:
        st = dashboard_stats(s)
    print(f"Kvalificerade leads: {st['qualified']} av målet {st['target']} ({st['progress_pct']} %)")
    for label, value in st["funnel"]:
        print(f"  {label:<26} {value:>8}")
    print("Per prioritet:", ", ".join(f"{k} {v}" for k, v in st["by_priority"].items()))
    print(f"Kvar att analysera: {st['remaining_web']}   Dubbletter att granska: {st['duplicates_pending']}")


@app.command()
def exportera(fil: Path = typer.Argument(Path("data/leads.csv")), alla: bool = False) -> None:
    """Exporterar kvalificerade leads (eller alla med --alla) till CSV."""
    from fastapi.testclient import TestClient
    from .db import init_db
    from .main import app as web
    init_db()
    client = TestClient(web)  # utan "with": startar inte bakgrundskörningar
    resp = client.get("/export.csv", params={"visa": "alla" if alla else "kvalificerade"})
    fil.parent.mkdir(parents=True, exist_ok=True)
    fil.write_bytes(resp.content)
    lines = resp.content.count(b"\n") - 1
    _log(f"Sparade {fil} ({lines} rader).")


@app.command()
def sparra(namn: str, orgnr: str = "", doman: str = "", orsak: str = "Spärrad från kommandoraden") -> None:
    """Lägger till ett företag i spärrlistan."""
    from .blocklist import add_blocked
    from .db import init_db, session_scope
    init_db()
    with session_scope() as s:
        add_blocked(s, namn, orgnr or None, doman or None, orsak)
    _log(f"{namn} är spärrad. Befintliga poster spärras vid nästa analys, eller direkt via gränssnittet.")


@app.command()
def testkorning(antal: int = typer.Option(60, help="Antal företag i testet"),
                fran_csv: Optional[Path] = typer.Option(None, help="Testa just dessa företag (namn;ort[;hemsida])"),
                seed: int = 7) -> None:
    """Test med riktiga företag i en SEPARAT databas (data/testkorning.db). Räknas inte mot leadmålet.

    Skriver en rapport till data/testrapporter/."""
    from . import db
    from .blocklist import BlockMatcher
    from .dedup import IncomingCompany, upsert_company
    from .industries import CORE_LABELS
    from .models import Company
    from .pipeline import run_pipeline
    from .sources import SOURCES

    test_db = settings.data_dir / "testkorning.db"
    db.configure(f"sqlite:///{test_db.as_posix()}")
    db.init_db()
    _log(f"Testdatabas: {test_db} (separat från den riktiga leaddatabasen)")

    with db.session_scope() as s:
        have = s.scalar(select(func.count(Company.id))) or 0
    if fran_csv:
        rows = list(csv.reader(fran_csv.read_text(encoding="utf-8-sig").splitlines(), delimiter=";"))
        ids = []
        with db.session_scope() as s:
            blocker = BlockMatcher(s)
            for r in rows:
                if not r or not r[0].strip() or r[0].lower() == "namn":
                    continue
                inc = IncomingCompany(name=r[0].strip(), source="Testlista", source_ref=str(fran_csv.name),
                                      city=r[1].strip() if len(r) > 1 else None,
                                      website=r[2].strip() if len(r) > 2 and r[2].strip() else None)
                c, _ = upsert_company(s, inc, blocker)
                if not c.industry:
                    c.industry, c.industry_source = "Byggföretag", "testlista"
                ids.append(c.id)
        _ensure_zone()
    else:
        if have == 0:
            _log("Hämtar källorna till testdatabasen (filerna sparas och återanvänds av den riktiga körningen) …")
            for name in ("scb", "osm", "bolagsverket", "zonfil"):
                try:
                    SOURCES[name].run(_log, lambda: False)
                except Exception as exc:  # noqa: BLE001
                    _log(f"Källan {name} misslyckades: {exc}")
        else:
            _ensure_zone()
        rng = random.Random(seed)
        ids = []
        with db.session_scope() as s:
            pool = list(s.execute(select(Company.id, Company.industry, Company.region_prio).where(
                Company.excluded.is_(False), Company.industry.in_(CORE_LABELS), Company.stage == "webb")))
        by_key: dict[tuple, list[int]] = {}
        for cid, ind, prio in pool:
            by_key.setdefault((ind, min(prio, 4)), []).append(cid)
        keys = list(by_key)
        rng.shuffle(keys)
        while len(ids) < antal and keys:
            for key in list(keys):
                bucket = by_key[key]
                if not bucket:
                    keys.remove(key)
                    continue
                ids.append(bucket.pop(rng.randrange(len(bucket))))
                if len(ids) >= antal:
                    break
    _log(f"Analyserar {len(ids)} företag från olika branscher och regioner …")
    totals = asyncio.run(run_pipeline(_log, lambda: False, only_ids=ids))
    _log(f"Klart: {totals}")
    report = write_test_report(ids)
    _log(f"Rapport: {report}")


def _ensure_zone() -> None:
    from . import db
    from .sources import SOURCES
    from .sources.zonefile import zone_loaded
    with db.session_scope() as s:
        loaded = zone_loaded(s)
    if not loaded:
        SOURCES["zonfil"].run(_log, lambda: False)


def write_test_report(ids: list[int]) -> Path:
    from . import db
    from .models import WEBSITE_STATUS_LABELS, Company
    from .normalize import format_orgnr

    out_dir = settings.data_dir / "testrapporter"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    md = out_dir / f"testrapport-{stamp}.md"
    csv_path = out_dir / f"testrapport-{stamp}.csv"
    with db.session_scope() as s:
        companies = [s.get(Company, i) for i in ids]
        companies = [c for c in companies if c]
        n = len(companies) or 1
        site = sum(c.website_status == "finns" for c in companies)
        none = sum(c.website_status in ("ingen_hittad", "endast_sociala_medier", "parkerad_eller_ur_funktion")
                   for c in companies)
        email = sum(bool(c.email) for c in companies)
        qual = sum(c.qualified for c in companies)
        universe = s.scalar(select(func.count(Company.id)).where(Company.duplicate_of_id.is_(None),
                                                                 Company.excluded.is_(False),
                                                                 Company.industry.is_not(None))) or 0
        lines = [
            f"# Testkörning {datetime.now():%Y-%m-%d %H:%M}",
            "",
            "Separat testdatabas – resultaten räknas inte in i leadmålet på 10 000.",
            "",
            f"- Testade företag: {len(companies)}",
            f"- Hemsida hittad och bekräftad: {site} ({site * 100 // n} %)",
            f"- Ingen/ingen fungerande hemsida: {none} ({none * 100 // n} %)",
            f"- Verifierad e-post: {email} ({email * 100 // n} %)",
            f"- Kvalificerade leads: {qual} ({qual * 100 // n} %)",
            f"- Företag i målgruppen i testdatabasen: {universe}",
            f"- Grov prognos om andelen håller: ca {round(universe * qual / n):,} kvalificerade leads".replace(",", " "),
            "",
            "| Företag | Bransch | Ort | Hemsida | Bekräftelse | E-post (källa) | Score | Prioritet | Kvalificerad / orsak |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        rows = []
        for c in companies:
            src = c.email_source_url or ""
            lines.append("| " + " | ".join(str(x).replace("|", "/") for x in [
                c.name, c.industry or "", c.city or "",
                f"{WEBSITE_STATUS_LABELS.get(c.website_status, c.website_status)} {c.website_domain or ''}",
                (c.website_evidence or "")[:80], f"{c.email or '–'} ({src[:60]})" if c.email else "–",
                c.lead_score if c.lead_score is not None else "–", c.priority or "–",
                "Ja" if c.qualified else (c.not_qualified_reason or "–"),
            ]) + " |")
            rows.append([c.name, format_orgnr(c.orgnr), c.industry, c.city, c.website or "", c.website_status,
                         c.website_evidence or "", c.website_score, c.email or "", src, c.lead_score, c.priority,
                         c.qualified, c.not_qualified_reason or "", " | ".join(c.issues or []), c.motivation or "",
                         c.activity_status, c.status_source or ""])
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Företag", "Org.nr", "Bransch", "Ort", "Hemsida", "Hemsidestatus", "Bekräftelse",
                    "Hemsidepoäng", "E-post", "E-postkälla", "Lead-score", "Prioritet", "Kvalificerad",
                    "Orsak", "Brister", "Motivering", "Företagsstatus", "Statuskälla"])
        w.writerows(rows)
    return md


if __name__ == "__main__":
    app()

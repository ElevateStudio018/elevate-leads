"""Inställningar. Läses från miljövariabler eller filen .env i projektroten."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "ja", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(BASE_DIR / "data"))))
    database_url: str = ""

    # Målet för fas 1. Systemet har ingen maxgräns – detta är bara vad dashboarden mäter mot.
    lead_target: int = field(default_factory=lambda: _int("LEAD_TARGET", 10000))

    # Hämtning av webbsidor
    user_agent: str = field(default_factory=lambda: _env(
        "USER_AGENT",
        "ElevateLeadsBot/1.0 (+https://elevatestudio.nu; elevate.studio018@gmail.com)",
    ))
    robots_agent: str = field(default_factory=lambda: _env("ROBOTS_AGENT", "ElevateLeadsBot"))
    concurrency: int = field(default_factory=lambda: _int("CONCURRENCY", 8))
    per_host_delay: float = field(default_factory=lambda: _float("PER_HOST_DELAY", 2.0))
    http_timeout: float = field(default_factory=lambda: _float("HTTP_TIMEOUT", 15.0))
    max_pages_per_site: int = field(default_factory=lambda: _int("MAX_PAGES_PER_SITE", 4))
    max_bytes: int = field(default_factory=lambda: _int("MAX_BYTES", 2_000_000))
    max_domain_candidates: int = field(default_factory=lambda: _int("MAX_DOMAIN_CANDIDATES", 5))
    check_com_domains: bool = field(default_factory=lambda: _bool("CHECK_COM_DOMAINS", True))
    check_mx: bool = field(default_factory=lambda: _bool("CHECK_MX", True))
    batch_size: int = field(default_factory=lambda: _int("BATCH_SIZE", 24))

    # Valfria gratis-API:er (tomma = avstängda)
    pagespeed_api_key: str = field(default_factory=lambda: _env("PAGESPEED_API_KEY", ""))

    # Källor
    scb_bulk_url: str = field(default_factory=lambda: _env(
        "SCB_BULK_URL", "https://vardefulla-datamangder.bolagsverket.se/scb/scb_bulkfil.zip"))
    bolagsverket_bulk_url: str = field(default_factory=lambda: _env(
        "BOLAGSVERKET_BULK_URL",
        "https://vardefulla-datamangder.bolagsverket.se/bolagsverket/bolagsverket_bulkfil.zip"))
    zone_source: str = field(default_factory=lambda: _env("ZONE_SOURCE", "auto"))  # auto | mirror | axfr
    zone_mirror_base: str = field(default_factory=lambda: _env(
        "ZONE_MIRROR_BASE",
        "https://raw.githubusercontent.com/elliotwutingfeng/internetstiftelsendomains/main"))
    zone_axfr_server: str = field(default_factory=lambda: _env("ZONE_AXFR_SERVER", "zonedata.iis.se"))
    overpass_urls: tuple[str, ...] = field(default_factory=lambda: tuple(
        u.strip() for u in _env(
            "OVERPASS_URLS",
            "https://overpass-api.de/api/interpreter,https://overpass.private.coffee/api/interpreter",
        ).split(",") if u.strip()))
    refresh_days: int = field(default_factory=lambda: _int("REFRESH_DAYS", 7))
    # Fortsätt automatiskt om programmet stängdes mitt i en körning (t.ex. datorn startades om)
    auto_resume: bool = field(default_factory=lambda: _bool("AUTO_RESUME", True))

    def __post_init__(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.database_url:
            self.database_url = _env(
                "DATABASE_URL", f"sqlite:///{(self.data_dir / 'leads.db').as_posix()}")


settings = Settings()

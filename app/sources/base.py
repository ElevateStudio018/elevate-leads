"""Gemensamt för källorna: nedladdning, källstatus och loggning."""
from __future__ import annotations

import email.utils
import os
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Callable

import httpx
from sqlalchemy.orm import Session

from ..config import settings
from ..db import session_scope, utcnow
from ..models import SourceState

Log = Callable[[str], None]


class StopRequested(Exception):
    pass


@dataclass
class SourceInfo:
    name: str
    label: str
    description: str
    license: str
    url: str
    optional: bool = False


class Source:
    info: SourceInfo

    def run(self, log: Log, should_stop: Callable[[], bool]) -> int:  # pragma: no cover - abstrakt
        raise NotImplementedError

    # --- källstatus ---
    def state(self, session: Session) -> SourceState:
        st = session.get(SourceState, self.info.name)
        if st is None:
            st = SourceState(name=self.info.name, enabled=not self.info.optional, items=0, meta={})
            session.add(st)
            session.flush()
        return st

    def is_stale(self) -> bool:
        with session_scope() as s:
            st = self.state(s)
            if not st.enabled:
                return False
            if st.last_status != "klar" or st.last_run_at is None:
                return True
            return utcnow() - st.last_run_at > timedelta(days=settings.refresh_days)

    def mark(self, status: str, message: str, items: int | None = None, meta: dict | None = None) -> None:
        with session_scope() as s:
            st = self.state(s)
            st.last_status = status
            st.last_message = message[:2000]
            st.last_run_at = utcnow()
            if items is not None:
                st.items = items
            if meta:
                merged = dict(st.meta or {})
                merged.update(meta)
                st.meta = merged


def http_client(timeout: float = 120.0) -> httpx.Client:
    return httpx.Client(headers={"User-Agent": settings.user_agent}, timeout=timeout, follow_redirects=True)


def download(url: str, dest: Path, log: Log, should_stop: Callable[[], bool] = lambda: False,
             max_age_days: float | None = None) -> bool:
    """Laddar ner en fil. Hoppar över om lokal kopia är färsk eller servern säger 304.
    Returnerar True om en ny fil hämtades."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    max_age = settings.refresh_days if max_age_days is None else max_age_days
    headers = {}
    if dest.exists():
        age_days = (time.time() - dest.stat().st_mtime) / 86400
        if age_days < max_age:
            log(f"Använder lokal fil {dest.name} ({age_days:.1f} dagar gammal).")
            return False
        headers["If-Modified-Since"] = email.utils.formatdate(dest.stat().st_mtime, usegmt=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    log(f"Laddar ner {url} …")
    with http_client(timeout=300) as client, client.stream("GET", url, headers=headers) as resp:
        if resp.status_code == 304:
            os.utime(dest, None)
            log("Filen är oförändrad hos källan.")
            return False
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0)
        done = 0
        last_report = time.time()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_bytes(1 << 20):
                if should_stop():
                    raise StopRequested()
                fh.write(chunk)
                done += len(chunk)
                if time.time() - last_report > 5:
                    pct = f" ({done * 100 // total} %)" if total else ""
                    log(f"Hämtat {done / 1e6:.0f} MB{pct}")
                    last_report = time.time()
    tmp.replace(dest)
    log(f"Klar: {dest.name} ({done / 1e6:.1f} MB).")
    return True

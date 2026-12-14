"""Startar och stoppar insamlingen i bakgrunden (används av webbgränssnittet och CLI)."""
from __future__ import annotations

import asyncio
import logging
import threading
import traceback
from collections import deque
from datetime import datetime

from sqlalchemy import update

from .db import session_scope, utcnow
from .models import Run
from .pipeline import run_pipeline
from .sources import SOURCES, StopRequested

logger = logging.getLogger("elevate_leads")


class Runner:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.phase = "Vilar"
        self.log_lines: deque[str] = deque(maxlen=300)
        self.started_at: datetime | None = None
        self.progress: dict = {}
        self.run_id: int | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def log(self, message: str) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')}  {message}"
        self.log_lines.append(line)
        logger.info(message)
        print(line, flush=True)

    def start(self, refresh_sources: bool = True, only_sources: list[str] | None = None,
              force_sources: bool = False, limit: int | None = None, pipeline: bool = True) -> bool:
        if self.running:
            return False
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, args=(refresh_sources, only_sources, force_sources, limit, pipeline), daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self.running:
            self._stop.set()
            self.log("Stopp begärt – avslutar pågående företag och sparar …")

    def wait(self) -> None:
        if self._thread:
            self._thread.join()

    def _run(self, refresh_sources: bool, only_sources: list[str] | None, force_sources: bool,
             limit: int | None, pipeline: bool) -> None:
        self.started_at = utcnow()
        with session_scope() as s:
            run = Run(started_at=self.started_at, status="pågår", phase="Startar")
            s.add(run)
            s.flush()
            self.run_id = run.id
        status, message = "klar", ""
        try:
            if refresh_sources:
                for name, source in SOURCES.items():
                    if self._stop.is_set():
                        break
                    if only_sources and name not in only_sources:
                        continue
                    if not force_sources and not source.is_stale():
                        continue
                    self._set_phase(f"Källa: {source.info.label}")
                    try:
                        source.mark("pågår", "Körs …")
                        source.run(self.log, self._stop.is_set)
                    except StopRequested:
                        source.mark("avbruten", "Avbruten av användaren – fortsätter nästa gång.")
                        break
                    except Exception as exc:  # noqa: BLE001 - en trasig källa ska inte stoppa resten
                        source.mark("fel", f"{type(exc).__name__}: {exc}")
                        self.log(f"Källan {source.info.label} misslyckades: {exc}")
            if pipeline and not self._stop.is_set():
                self._set_phase("Analyserar företag (hemsida, e-post, poäng)")
                totals = asyncio.run(run_pipeline(self.log, self._stop.is_set, limit=limit,
                                                  on_progress=self._on_progress))
                message = (f"{totals['klara']} företag analyserade, {totals['hemsida']} hemsidor, "
                           f"{totals['epost']} med e-post.")
            if self._stop.is_set():
                status = "stoppad"
        except Exception as exc:  # noqa: BLE001
            status, message = "fel", f"{type(exc).__name__}: {exc}"
            self.log("Fel: " + message)
            logger.error(traceback.format_exc())
        finally:
            self._set_phase("Vilar")
            with session_scope() as s:
                run = s.get(Run, self.run_id)
                if run:
                    run.finished_at = utcnow()
                    run.status = status
                    run.message = message or ("Stoppad" if status == "stoppad" else "Klar")
                    run.stats = dict(self.progress)
            self.log(f"Körningen avslutades: {status}. {message}")

    def _set_phase(self, phase: str) -> None:
        self.phase = phase
        self.log(phase)
        if self.run_id:
            with session_scope() as s:
                s.execute(update(Run).where(Run.id == self.run_id).values(phase=phase))

    def _on_progress(self, totals: dict) -> None:
        self.progress = totals


def mark_interrupted_runs() -> int:
    """Körningar som stod som 'pågår' när programmet startar avbröts (t.ex. datorn stängdes av)."""
    with session_scope() as s:
        result = s.execute(update(Run).where(Run.status == "pågår").values(
            status="avbruten", finished_at=utcnow(), message="Avbröts – fortsätter där den slutade vid nästa start"))
        return result.rowcount or 0


runner = Runner()

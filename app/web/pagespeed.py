"""Valfritt: Google PageSpeed Insights (gratis API-nyckel). Avstängt om PAGESPEED_API_KEY saknas."""
from __future__ import annotations

import httpx

from ..config import settings

API = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


async def mobile_performance(client: httpx.AsyncClient, url: str) -> int | None:
    if not settings.pagespeed_api_key:
        return None
    try:
        resp = await client.get(API, params={"url": url, "strategy": "mobile", "category": "performance",
                                             "key": settings.pagespeed_api_key}, timeout=90)
        if resp.status_code != 200:
            return None
        score = resp.json()["lighthouseResult"]["categories"]["performance"]["score"]
        return round(score * 100) if score is not None else None
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return None

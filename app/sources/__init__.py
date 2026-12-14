from .base import Source, SourceInfo, StopRequested
from .bolagsverket import BolagsverketBulkSource
from .osm import OsmSource
from .scb import ScbBulkSource
from .zonefile import ZoneFileSource

# Körordning: först företagsuniversum (SCB, OSM), sedan status (Bolagsverket) och domänlistan.
SOURCES: dict[str, Source] = {
    "scb": ScbBulkSource(),
    "osm": OsmSource(),
    "bolagsverket": BolagsverketBulkSource(),
    "zonfil": ZoneFileSource(),
}

__all__ = ["SOURCES", "Source", "SourceInfo", "StopRequested"]

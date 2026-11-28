"""Photo sources: where photos come from."""

from dataclasses import replace
from pathlib import Path

from ..config import Config
from .base import Album, Listing, MediaItem, Source
from .local import LocalSource

KINDS = {
    "share_link": "Google Photos shared albums (share links)",
    "google_ambient": "Google Photos (Ambient API, needs partner approval)",
}


class CombinedSource:
    """Every album service in use; each album is listed and fetched by its own."""

    kind = "combined"

    def __init__(self, services: dict[str, Source]):
        self.services = services

    def albums(self) -> list[Album]:
        return [replace(a, service=k) for k, s in self.services.items() for a in s.albums()]

    def list_album(self, album: Album) -> Listing:
        listing = self.services[album.service].list_album(album)
        return replace(listing, items=[replace(i, extra={**i.extra, "service": album.service}) for i in listing.items])

    def fetch(self, item: MediaItem, dest: Path, max_px: int) -> None:
        self.services[item.extra["service"]].fetch(item, dest, max_px)


def get_source(cfg: Config) -> Source:
    from .share_link import ShareLinkSource

    services: dict[str, Source] = {"share_link": ShareLinkSource(cfg), "local": LocalSource(cfg)}
    if cfg.source == "google_ambient":
        from .google_ambient import AmbientSource

        services["google_ambient"] = AmbientSource(cfg)
    elif cfg.source not in KINDS:
        raise ValueError(f"unknown source {cfg.source!r}; choose one of {', '.join(KINDS)}")
    return CombinedSource(services)


__all__ = ["Album", "CombinedSource", "KINDS", "Listing", "MediaItem", "Source", "get_source"]

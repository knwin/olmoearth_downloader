"""QGIS plugin entrypoint for OlmoEarth Embeddings Downloader."""

from __future__ import annotations

from typing import Any


def classFactory(iface: Any) -> Any:
    """Instantiate the OlmoEarthPlugin class for QGIS."""
    # Import lazily so QGIS discovers the plugin without eager side effects.
    from .plugin import OlmoEarthPlugin

    # Return the initialized plugin wrapper bound to the QGIS interface.
    return OlmoEarthPlugin(iface)

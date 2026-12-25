"""QGIS Processing provider registering OlmoEarth algorithms."""

from __future__ import annotations

from pathlib import Path

from qgis.core import QgsProcessingProvider
from qgis.PyQt.QtGui import QIcon

from .download_embeddings import DownloadOlmoEarthEmbeddingsAlgorithm

# Path to the bundled OlmoEarth SVG plugin icon.
ICON_PATH = Path(__file__).resolve().parent.parent / "icon.svg"


class OlmoEarthProvider(QgsProcessingProvider):
    """Processing provider exposing OlmoEarth v1.3 download algorithms."""

    def icon(self) -> QIcon:
        """Return the OlmoEarth icon displayed in the QGIS Processing Toolbox."""
        # Load the bundled SVG icon via QIcon (supported in Qt5 and Qt6).
        return QIcon(str(ICON_PATH))

    def loadAlgorithms(self) -> None:
        """Register all OlmoEarth Processing algorithms."""
        # Add the primary OlmoEarth v1.3 embeddings download algorithm.
        self.addAlgorithm(DownloadOlmoEarthEmbeddingsAlgorithm())

    def id(self) -> str:
        """Return the unique provider identifier used in algorithm IDs."""
        # Matches the contract provider ID in docs/interface_brief.md.
        return "olmoearth"

    def name(self) -> str:
        """Return the human-readable provider name shown in the Processing Toolbox."""
        # Matches the contract provider display name in docs/interface_brief.md.
        return "OlmoEarth"

    def longName(self) -> str:
        """Return an extended descriptive name for the provider."""
        # Provide a clear version-neutral label in QGIS Processing tooltips and menus.
        return "OlmoEarth Embeddings (Source Cooperative)"

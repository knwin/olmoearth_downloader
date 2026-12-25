"""QGIS Processing provider and algorithms for OlmoEarth v1.3 embeddings."""

from __future__ import annotations

# Re-export the Processing provider and primary download algorithm.
from .download_embeddings import DownloadOlmoEarthEmbeddingsAlgorithm
from .provider import OlmoEarthProvider

# Declare the public exports of the processing subpackage.
__all__ = [
    "DownloadOlmoEarthEmbeddingsAlgorithm",
    "OlmoEarthProvider",
]

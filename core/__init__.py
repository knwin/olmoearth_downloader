"""Core data access package for OlmoEarth v1.3 embeddings.

This package intentionally contains zero PyQGIS imports so it can be tested
independently outside QGIS and keeps optional cloud dependencies lazily loaded.
"""

from __future__ import annotations

# Re-export the public data-access contract defined in docs/interface_brief.md.
from .client import (
    DownloadConfig,
    DownloadError,
    check_dependencies,
    download_zone_to_geotiff,
    validate_config,
)
from .geo import (
    UtmZoneRequest,
    compute_utm_zones_for_lon_range,
    resolve_utm_zones,
)
from .installer import (
    build_pip_install_command,
    find_python_executable,
    install_missing_packages,
    normalize_package_specs,
)
from .quantization import NODATA_INT8, dequantize_embeddings

# Explicitly declare the public API exported by olmoearth_downloader.core.
__all__ = [
    "DownloadConfig",
    "DownloadError",
    "NODATA_INT8",
    "UtmZoneRequest",
    "build_pip_install_command",
    "check_dependencies",
    "compute_utm_zones_for_lon_range",
    "dequantize_embeddings",
    "download_zone_to_geotiff",
    "find_python_executable",
    "install_missing_packages",
    "normalize_package_specs",
    "resolve_utm_zones",
    "validate_config",
]

"""Geospatial and UTM zone helpers for OlmoEarth v1.3 embeddings."""

from __future__ import annotations

from dataclasses import dataclass
import math

# OlmoEarth v1.3 global land coverage latitude bounds (excludes Antarctica).
MIN_LATITUDE = -59.5
MAX_LATITUDE = 83.6
# Standard WGS84 longitude bounds.
MIN_LONGITUDE = -180.0
MAX_LONGITUDE = 180.0


@dataclass(frozen=True)
class UtmZoneRequest:
    """Spatial request targeting a single UTM zone group in embeddings.zarr."""

    zone: int
    group_name: str
    epsg_code: int
    xmin: float
    ymin: float
    xmax: float
    ymax: float


def compute_utm_zones_for_lon_range(lon_min: float, lon_max: float) -> list[int]:
    """Return sorted UTM zone numbers (1..60) intersecting [lon_min, lon_max]."""
    # Validate that the longitude bounds are ordered and within WGS84 limits.
    if lon_min >= lon_max:
        raise ValueError(f"lon_min ({lon_min}) must be strictly less than lon_max ({lon_max}).")
    if lon_min < MIN_LONGITUDE or lon_max > MAX_LONGITUDE:
        raise ValueError(
            f"Longitude range [{lon_min}, {lon_max}] is outside [-180, 180]."
        )

    # Compute the starting UTM zone index, clamping to [1, 60].
    start_zone = max(1, min(60, int(math.floor((lon_min + 180.0) / 6.0)) + 1))

    # Treat exact 6-degree eastern zone boundaries as belonging to the left zone.
    adjusted_max = lon_max - 1e-12 if lon_max > lon_min else lon_max
    end_zone = max(1, min(60, int(math.floor((adjusted_max + 180.0) / 6.0)) + 1))

    # Return the contiguous list of intersecting UTM zone numbers.
    return list(range(start_zone, end_zone + 1))


def _utm_epsg_for_zone(zone: int, lat_center: float) -> int:
    """Return WGS84 UTM EPSG code (326xx North, 327xx South) for a zone."""
    # Select northern (32600+) or southern (32700+) hemisphere EPSG base.
    return (32600 + zone) if lat_center >= 0.0 else (32700 + zone)


def _zone_lon_bounds(zone: int) -> tuple[float, float]:
    """Return the nominal WGS84 (lon_min, lon_max) bounds for a UTM zone."""
    # Each UTM zone spans 6 degrees of longitude starting at -180 for zone 1.
    z_min = -180.0 + (zone - 1) * 6.0
    z_max = z_min + 6.0
    return z_min, z_max


def resolve_utm_zones(
    bbox_wgs84: tuple[float, float, float, float],
) -> list[UtmZoneRequest]:
    """Resolve a WGS84 bounding box into per-UTM-zone projected requests.

    Parameters
    ----------
    bbox_wgs84:
        (lon_min, lat_min, lon_max, lat_max) in EPSG:4326.
    """
    # Unpack and validate the input WGS84 bounding box.
    lon_min, lat_min, lon_max, lat_max = bbox_wgs84
    if lon_min >= lon_max or lat_min >= lat_max:
        raise ValueError(
            f"Invalid WGS84 bounding box {bbox_wgs84}: min values must be < max values."
        )

    # Import pyproj lazily so missing optional dependencies can be reported cleanly.
    from pyproj import Transformer

    # Determine all UTM zones crossed by the longitude span.
    zones = compute_utm_zones_for_lon_range(lon_min, lon_max)
    lat_center = 0.5 * (lat_min + lat_max)
    requests: list[UtmZoneRequest] = []

    # Build a projected bounding box request for each intersecting UTM zone.
    for zone in zones:
        # Clip the request longitude to the current UTM zone's longitudinal slice.
        z_lon_min, z_lon_max = _zone_lon_bounds(zone)
        slice_lon_min = max(lon_min, z_lon_min)
        slice_lon_max = min(lon_max, z_lon_max)

        # Skip degenerate slices caused by floating-point boundary precision.
        if slice_lon_max <= slice_lon_min:
            continue

        # Transform the 4 corners plus edge midpoints to capture projection curvature.
        epsg_code = _utm_epsg_for_zone(zone, lat_center)
        transformer = Transformer.from_crs(
            "EPSG:4326", f"EPSG:{epsg_code}", always_xy=True
        )
        mid_lon = 0.5 * (slice_lon_min + slice_lon_max)
        mid_lat = 0.5 * (lat_min + lat_max)
        sample_lons = [
            slice_lon_min, mid_lon, slice_lon_max,
            slice_lon_min, slice_lon_max,
            slice_lon_min, mid_lon, slice_lon_max,
        ]
        sample_lats = [
            lat_min, lat_min, lat_min,
            mid_lat, mid_lat,
            lat_max, lat_max, lat_max,
        ]
        xs, ys = transformer.transform(sample_lons, sample_lats)

        # Record the projected UTM request using the official utmXX group naming.
        requests.append(
            UtmZoneRequest(
                zone=zone,
                group_name=f"utm{zone:02d}",
                epsg_code=epsg_code,
                xmin=float(min(xs)),
                ymin=float(min(ys)),
                xmax=float(max(xs)),
                ymax=float(max(ys)),
            )
        )

    # Return all non-empty UTM zone requests in ascending zone order.
    return requests

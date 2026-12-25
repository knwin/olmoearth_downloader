"""Source Cooperative Zarr v3 client for OlmoEarth v1.3 embeddings."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import time
from typing import Any, Callable
from urllib.parse import urlparse

from .geo import MAX_LATITUDE, MIN_LATITUDE, MIN_LONGITUDE, MAX_LONGITUDE, UtmZoneRequest
from .quantization import NODATA_INT8, dequantize_embeddings
from .writer import write_geotiff

# Supported annual composite years in OlmoEarth v1.3.
MIN_YEAR = 2017
MAX_YEAR = 2025
# Valid Matryoshka / full embedding band counts.
VALID_BAND_COUNTS = (64, 128)
# Required optional packages for the Source Cooperative Zarr v3 backend.
REQUIRED_PACKAGES = ("zarr", "obstore", "numpy", "pyproj")
# Tile size (pixels) and retry settings for resilient chunked Zarr v3 reads.
DOWNLOAD_TILE_SIZE = 1024
MAX_TILE_RETRIES = 3
RETRY_BACKOFF_SECONDS = 1.5


@dataclass(frozen=True)
class DownloadConfig:
    """Configuration for downloading an OlmoEarth v1.3 embedding subset."""

    bbox_wgs84: tuple[float, float, float, float]
    year: int
    num_bands: int = 128
    dequantize: bool = False
    store_url: str = "s3://olmoearth/olmoearth-v1-3-embeddings/embeddings.zarr"
    endpoint_url: str = "https://data.source.coop"


class DownloadError(Exception):
    """Raised on missing dependencies, invalid parameters, or cloud I/O failures."""


def check_dependencies() -> tuple[bool, list[str]]:
    """Return (all_available, missing_packages) for the Zarr v3 data access stack."""
    # Check each required package without importing heavy C/Rust extensions eagerly.
    missing: list[str] = []
    for pkg in REQUIRED_PACKAGES:
        if importlib.util.find_spec(pkg) is None:
            missing.append(pkg)

    # Verify that zarr is version 3 or higher when present.
    if "zarr" not in missing:
        try:
            import zarr

            major = int(str(getattr(zarr, "__version__", "0")).split(".")[0])
            if major < 3:
                missing.append("zarr>=3")
        except Exception:
            missing.append("zarr>=3")

    # Return availability flag and list of missing/incompatible packages.
    return (len(missing) == 0), missing


def validate_config(config: DownloadConfig) -> None:
    """Validate DownloadConfig against OlmoEarth v1.3 dataset bounds and schema."""
    # Validate the requested composite year.
    if not (MIN_YEAR <= int(config.year) <= MAX_YEAR):
        raise ValueError(
            f"Year {config.year} is out of range. Supported years: {MIN_YEAR}–{MAX_YEAR}."
        )

    # Validate the requested number of embedding dimensions (64 Matryoshka or 128 full).
    if int(config.num_bands) not in VALID_BAND_COUNTS:
        raise ValueError(
            f"num_bands must be one of {VALID_BAND_COUNTS}, got {config.num_bands}."
        )

    # Validate WGS84 bounding box ordering and OlmoEarth v1.3 global coverage bounds.
    lon_min, lat_min, lon_max, lat_max = config.bbox_wgs84
    if lon_min >= lon_max or lat_min >= lat_max:
        raise ValueError(
            f"Invalid bbox_wgs84 {config.bbox_wgs84}: min values must be < max values."
        )
    if lon_min < MIN_LONGITUDE or lon_max > MAX_LONGITUDE:
        raise ValueError(
            f"Longitude bounds [{lon_min}, {lon_max}] are outside [-180, 180]."
        )
    if lat_max < MIN_LATITUDE or lat_min > MAX_LATITUDE:
        raise ValueError(
            f"Latitude bounds [{lat_min}, {lat_max}] fall outside OlmoEarth v1.3 coverage "
            f"[{MIN_LATITUDE}, {MAX_LATITUDE}]."
        )


def _check_canceled(cancel_check: Callable[[], bool] | None) -> None:
    """Raise DownloadError immediately if the caller requested cancellation."""
    # Poll the optional cancellation callback before/during expensive operations.
    if cancel_check is not None and cancel_check():
        raise DownloadError("Download canceled by user.")


def _report_progress(
    progress_callback: Callable[[float, str], None] | None,
    percent: float,
    message: str,
) -> None:
    """Forward progress updates to the optional callback safely."""
    # Clamp percent into [0, 100] and invoke callback when provided.
    if progress_callback is not None:
        clamped = max(0.0, min(100.0, float(percent)))
        progress_callback(clamped, message)


def _format_exception(exc: BaseException) -> str:
    """Format an exception iteratively, unwrapping ExceptionGroup sub-exceptions safely."""
    # Walk nested ExceptionGroup trees using an explicit stack to prevent recursion errors.
    stack: list[BaseException] = [exc]
    seen: set[int] = set()
    details: list[str] = []

    while stack:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)

        sub_excs = getattr(current, "exceptions", None)
        if isinstance(sub_excs, (tuple, list)) and sub_excs:
            # Push in reverse so sub-exceptions are formatted in their original order.
            for sub in reversed(sub_excs):
                if isinstance(sub, BaseException):
                    stack.append(sub)
        else:
            msg = f"{type(current).__name__}: {current}"
            if msg not in details:
                details.append(msg)

    return "; ".join(details) if details else f"{type(exc).__name__}: {exc}"


def _open_zarr_root(store_url: str, endpoint_url: str) -> Any:
    """Open the anonymous Source Cooperative OlmoEarth Zarr v3 root group."""
    # Import zarr and obstore lazily so QGIS can load the plugin even if uninstalled.
    import zarr
    from obstore.store import S3Store
    from zarr.storage import ObjectStore

    # Disable sharding read coalescing gap and cap async concurrency for stable S3 reads.
    for key, val in (
        ("array.sharding_coalesce_max_gap_bytes", 0),
        ("async.concurrency", 16),
    ):
        try:
            zarr.config.set({key: val})
        except KeyError:
            # Older Zarr 3 builds may not expose every config key; safe to ignore.
            pass

    # Parse bucket and prefix from the s3:// store URL for explicit anonymous S3Store init.
    parsed = urlparse(store_url)
    bucket = parsed.netloc
    prefix = parsed.path.lstrip("/")

    # Create an unsigned S3Store with generous timeout and retry settings when supported.
    try:
        s3_store = S3Store(
            bucket=bucket,
            prefix=prefix,
            config={"endpoint": endpoint_url, "skip_signature": True},
            client_options={"timeout": "120s"},
            retry_config={"max_retries": 5},
        )
    except TypeError:
        # Fall back to minimal S3Store signature on older obstore versions.
        s3_store = S3Store(
            bucket=bucket,
            prefix=prefix,
            config={"endpoint": endpoint_url, "skip_signature": True},
        )

    # Wrap the obstore S3Store in Zarr v3's read-only ObjectStore adapter and open root.
    zarr_store = ObjectStore(s3_store, read_only=True)
    return zarr.open_group(zarr_store, mode="r")


def _find_embeddings_array(utm_group: Any) -> Any:
    """Locate the main 4D embeddings array inside a UTM zone Zarr v3 group."""
    # Prefer the canonical 'embeddings' array name if present.
    if "embeddings" in utm_group:
        return utm_group["embeddings"]

    # Otherwise scan arrays in the group for the first 4-dimensional array.
    for _, arr in utm_group.arrays():
        if len(arr.shape) == 4:
            return arr

    # Raise a clear error if no 4D embeddings array could be located.
    raise DownloadError("Could not locate 4D embeddings array inside UTM Zarr group.")


def _resolve_time_index(utm_group: Any, year: int) -> int:
    """Find the array index along the time axis corresponding to the requested year."""
    # Import numpy lazily for coordinate array inspection.
    import numpy as np

    # Use the 'time' coordinate array when present in the Zarr group.
    if "time" in utm_group:
        raw_times = np.asarray(utm_group["time"][:])
        for idx, val in enumerate(raw_times):
            # Support integer years, string years, or numpy datetime64 timestamps.
            if np.issubdtype(raw_times.dtype, np.datetime64):
                parsed_year = int(str(val)[:4])
            else:
                parsed_year = int(str(val)[:4])
            if parsed_year == int(year):
                return idx
        raise DownloadError(f"Year {year} not found in Zarr 'time' coordinate array.")

    # Fall back to offset from MIN_YEAR (2017) if no explicit time array exists.
    return int(year) - MIN_YEAR


def _compute_axis_slice(
    coords: Any,
    min_val: float,
    max_val: float,
) -> tuple[int, int, float, float, float]:
    """Compute [start, stop) indices and grid metrics for a 1D coordinate array.

    Returns (start_idx, stop_idx, first_coord, pixel_size, is_descending_sign).
    """
    # Import numpy lazily for coordinate bounds lookup.
    import numpy as np

    # Materialize 1D coordinate values and determine ordering (ascending or descending).
    arr = np.asarray(coords, dtype=np.float64)
    if arr.size < 2:
        raise DownloadError("Coordinate array must contain at least 2 elements.")
    step = float(arr[1] - arr[0])
    pixel_size = abs(step)

    # Locate all coordinate indices overlapping [min_val, max_val].
    mask = (arr >= min_val) & (arr <= max_val)
    indices = np.flatnonzero(mask)
    if indices.size == 0:
        raise DownloadError(
            f"Requested extent [{min_val}, {max_val}] does not overlap Zarr grid "
            f"[{float(arr.min())}, {float(arr.max())}]."
        )

    # Build the inclusive-to-exclusive Python slice bounds.
    start_idx = int(indices[0])
    stop_idx = int(indices[-1]) + 1
    first_coord = float(arr[start_idx])
    return start_idx, stop_idx, first_coord, pixel_size, step


def _slice_embeddings_array(
    emb_array: Any,
    time_idx: int,
    y_slice: slice,
    x_slice: slice,
    num_bands: int,
) -> Any:
    """Slice a 4D Zarr embeddings array and return a (bands, rows, cols) NumPy array."""
    # Import numpy lazily for axis transposition.
    import numpy as np

    # Inspect dimension names from Zarr v3 metadata to support both (t, y, x, b) and (t, b, y, x).
    dim_names = tuple(
        str(d).lower() for d in (getattr(emb_array, "dimension_names", None) or ())
    )

    # Determine whether bands/channels are on axis 1 or axis 3.
    band_axis_is_last = False
    if len(dim_names) == 4:
        band_axis_is_last = dim_names[3] in ("band", "bands", "channel", "channels", "embedding", "embeddings", "dim")
    elif emb_array.shape[3] in VALID_BAND_COUNTS and emb_array.shape[1] not in VALID_BAND_COUNTS:
        band_axis_is_last = True

    # Read only the requested spatial, temporal, and band subset from the Zarr array.
    if band_axis_is_last:
        # Source layout: (time, y, x, band) -> transpose to (band, y, x).
        raw = np.asarray(emb_array[time_idx, y_slice, x_slice, :num_bands])
        return np.transpose(raw, (2, 0, 1))

    # Source layout: (time, band, y, x) -> already (band, y, x) after indexing time.
    return np.asarray(emb_array[time_idx, :num_bands, y_slice, x_slice])


def _read_tiled_embeddings(
    emb_array: Any,
    time_idx: int,
    y_start: int,
    y_stop: int,
    x_start: int,
    x_stop: int,
    num_bands: int,
    group_name: str,
    year: int,
    progress_callback: Callable[[float, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    tile_size: int = DOWNLOAD_TILE_SIZE,
) -> Any:
    """Stream a large spatial slice in bounded tiles with retries and incremental progress."""
    # Import numpy lazily to pre-allocate the output int8 buffer.
    import numpy as np

    # Build the list of (y0, y1, x0, x1) tile windows covering the requested slice.
    total_h = y_stop - y_start
    total_w = x_stop - x_start
    tiles: list[tuple[int, int, int, int]] = []
    for ty0 in range(y_start, y_stop, tile_size):
        ty1 = min(ty0 + tile_size, y_stop)
        for tx0 in range(x_start, x_stop, tile_size):
            tx1 = min(tx0 + tile_size, x_stop)
            tiles.append((ty0, ty1, tx0, tx1))

    # Resolve a native NumPy dtype (Zarr v3 emb_array.dtype may be a ZDType, not np.dtype).
    raw_dtype = getattr(emb_array, "dtype", None)
    if raw_dtype is not None and hasattr(raw_dtype, "to_native_dtype"):
        out_dtype = np.dtype(raw_dtype.to_native_dtype())
    elif isinstance(raw_dtype, np.dtype):
        out_dtype = raw_dtype
    else:
        out_dtype = np.dtype(np.int8)
    result = np.empty((num_bands, total_h, total_w), dtype=out_dtype)
    total_tiles = len(tiles)

    # Download each tile with retry/backoff on transient network or TaskGroup failures.
    for tile_idx, (ty0, ty1, tx0, tx1) in enumerate(tiles, start=1):
        _check_canceled(cancel_check)
        pct = 20.0 + ((tile_idx - 1) / total_tiles) * 55.0
        _report_progress(
            progress_callback,
            pct,
            f"Downloading {group_name} tile {tile_idx}/{total_tiles} "
            f"({total_h}x{total_w} px, {num_bands} bands, year {year})...",
        )

        # Retry transient tile read errors up to MAX_TILE_RETRIES times.
        last_exc: BaseException | None = None
        for attempt in range(1, MAX_TILE_RETRIES + 1):
            _check_canceled(cancel_check)
            try:
                tile_data = _slice_embeddings_array(
                    emb_array,
                    time_idx=time_idx,
                    y_slice=slice(ty0, ty1),
                    x_slice=slice(tx0, tx1),
                    num_bands=num_bands,
                )
                result[:, (ty0 - y_start):(ty1 - y_start), (tx0 - x_start):(tx1 - x_start)] = tile_data
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt < MAX_TILE_RETRIES:
                    _report_progress(
                        progress_callback,
                        pct,
                        f"Tile {tile_idx}/{total_tiles} failed (attempt {attempt}/{MAX_TILE_RETRIES}: "
                        f"{_format_exception(exc)}); retrying...",
                    )
                    time.sleep(RETRY_BACKOFF_SECONDS * attempt)

        # Raise a clear DownloadError with unwrapped sub-exceptions if all retries failed.
        if last_exc is not None:
            raise DownloadError(
                f"Failed to download embedding chunks for {group_name} "
                f"(tile {tile_idx}/{total_tiles}): {_format_exception(last_exc)}"
            ) from last_exc

    # Return the assembled (bands, height, width) array.
    return result


def download_zone_to_geotiff(
    zone_req: UtmZoneRequest,
    config: DownloadConfig,
    output_path: str,
    progress_callback: Callable[[float, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    root_group: Any | None = None,
) -> str:
    """Download a single UTM zone slice from Source Cooperative Zarr v3 to GeoTIFF.

    Parameters
    ----------
    zone_req:
        Target UTM zone and projected bounding box.
    config:
        Download configuration (year, band count, dequantization, store URLs).
    output_path:
        Destination GeoTIFF file path.
    progress_callback:
        Optional callable receiving (percent: float, message: str).
    cancel_check:
        Optional callable returning True if the operation should abort.
    root_group:
        Optional pre-opened Zarr root group (primarily for dependency injection in tests).
    """
    # Validate user configuration before touching network or disk.
    validate_config(config)
    _check_canceled(cancel_check)

    # Ensure required cloud/Zarr packages are installed when no mock root_group is provided.
    if root_group is None:
        ok, missing = check_dependencies()
        if not ok:
            raise DownloadError(
                f"Missing required Python packages: {', '.join(missing)}. "
                'Install them in your QGIS Python environment with: '
                'pip install "zarr>=3" obstore pyproj numpy'
            )

    # Open the Source Cooperative Zarr v3 store (or use the injected group in tests).
    _report_progress(progress_callback, 5.0, f"Opening {zone_req.group_name} on Source Cooperative...")
    try:
        root = root_group if root_group is not None else _open_zarr_root(
            config.store_url, config.endpoint_url
        )
    except Exception as exc:
        raise DownloadError(f"Failed to open Source Cooperative Zarr store: {exc}") from exc
    _check_canceled(cancel_check)

    # Access the requested UTM zone group and its embeddings/coordinate arrays.
    if zone_req.group_name not in root:
        raise DownloadError(
            f"UTM group '{zone_req.group_name}' was not found in {config.store_url}."
        )
    utm_group = root[zone_req.group_name]
    emb_array = _find_embeddings_array(utm_group)
    time_idx = _resolve_time_index(utm_group, config.year)

    # Compute x and y pixel slice bounds from the UTM coordinate arrays.
    _report_progress(progress_callback, 15.0, f"Computing spatial slice for {zone_req.group_name}...")
    x_start, x_stop, x_first, px_x, x_step = _compute_axis_slice(
        utm_group["x"][:], zone_req.xmin, zone_req.xmax
    )
    y_start, y_stop, y_first, px_y, y_step = _compute_axis_slice(
        utm_group["y"][:], zone_req.ymin, zone_req.ymax
    )
    _check_canceled(cancel_check)

    # Stream the requested spatial/temporal/band slice from Zarr v3 in resilient tiles.
    data = _read_tiled_embeddings(
        emb_array=emb_array,
        time_idx=time_idx,
        y_start=y_start,
        y_stop=y_stop,
        x_start=x_start,
        x_stop=x_stop,
        num_bands=config.num_bands,
        group_name=zone_req.group_name,
        year=config.year,
        progress_callback=progress_callback,
        cancel_check=cancel_check,
    )
    _check_canceled(cancel_check)

    # Ensure raster rows are oriented north-up (descending Y) for standard GeoTIFF output.
    import numpy as np

    # Detect completely empty (all-nodata) slices so callers can report unavailable years cleanly.
    if data.size == 0 or bool(np.all(data == NODATA_INT8)):
        raise DownloadError(
            f"No valid OlmoEarth embedding data available for {zone_req.group_name} in year {config.year}."
        )

    if y_step > 0:
        data = np.flip(data, axis=1)
        ymax_center = float(utm_group["y"][y_stop - 1])
    else:
        ymax_center = y_first

    # Ensure raster columns are oriented west-to-east (ascending X).
    if x_step < 0:
        data = np.flip(data, axis=2)
        xmin_center = float(utm_group["x"][x_stop - 1])
    else:
        xmin_center = x_first

    # Convert pixel-center coordinates to upper-left outer pixel edges for GDAL geotransform.
    xmin_edge = xmin_center - 0.5 * px_x
    ymax_edge = ymax_center + 0.5 * px_y

    # Optionally dequantize int8 embeddings into float32 values.
    if config.dequantize:
        _report_progress(progress_callback, 75.0, "Dequantizing int8 embeddings to float32...")
        data = dequantize_embeddings(data)
    _check_canceled(cancel_check)

    # Write the resulting native-UTM raster array to a compressed GeoTIFF.
    _report_progress(progress_callback, 85.0, f"Writing GeoTIFF for {zone_req.group_name}...")
    write_geotiff(
        data=data,
        output_path=output_path,
        epsg_code=zone_req.epsg_code,
        xmin=xmin_edge,
        ymax=ymax_edge,
        pixel_size_x=px_x,
        pixel_size_y=px_y,
        dequantize=config.dequantize,
    )

    # Report completion and return the written file path.
    _report_progress(progress_callback, 100.0, f"Finished {zone_req.group_name}.")
    return output_path

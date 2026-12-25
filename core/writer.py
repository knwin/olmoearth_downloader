"""GeoTIFF writer for OlmoEarth v1.3 embedding arrays using GDAL."""

from __future__ import annotations

import os
from typing import Any

from .quantization import NODATA_INT8


def write_geotiff(
    data: Any,
    output_path: str,
    epsg_code: int,
    xmin: float,
    ymax: float,
    pixel_size_x: float,
    pixel_size_y: float,
    dequantize: bool = False,
) -> str:
    """Write a (bands, height, width) embedding array to a compressed GeoTIFF.

    Parameters
    ----------
    data:
        3D NumPy array with shape (bands, rows, cols).
    output_path:
        Destination GeoTIFF file path.
    epsg_code:
        EPSG code for the raster spatial reference (native UTM CRS).
    xmin:
        Left edge X coordinate of the upper-left pixel in CRS units.
    ymax:
        Top edge Y coordinate of the upper-left pixel in CRS units.
    pixel_size_x:
        Positive pixel width in CRS units (typically 10.0 m).
    pixel_size_y:
        Positive pixel height in CRS units (typically 10.0 m; written negative in geotransform).
    dequantize:
        True for float32 output with NaN nodata; False for int8 output with -128 nodata.
    """
    # Import numpy and GDAL lazily so pure-Python callers/tests can import safely.
    import numpy as np
    from osgeo import gdal, osr

    # Validate array dimensionality and extract band/spatial dimensions.
    array = np.asarray(data)
    if array.ndim != 3:
        raise ValueError(f"Expected 3D array (bands, rows, cols), got shape {array.shape}.")
    num_bands, height, width = array.shape

    # Ensure the parent directory exists before creating the output GeoTIFF.
    parent_dir = os.path.dirname(os.path.abspath(output_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    # Select GDAL pixel type, nodata value, and compression options.
    if dequantize:
        gdal_dtype = gdal.GDT_Float32
        nodata_value: float = float("nan")
        creation_options = ["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES", "BIGTIFF=IF_SAFER"]
    else:
        # GDAL 3.7+ provides GDT_Int8 for signed 8-bit rasters; fall back to Int16 if absent.
        gdal_dtype = getattr(gdal, "GDT_Int8", gdal.GDT_Int16)
        nodata_value = float(NODATA_INT8)
        creation_options = ["COMPRESS=DEFLATE", "PREDICTOR=2", "TILED=YES", "BIGTIFF=IF_SAFER"]

    # Create the GeoTIFF dataset with the selected driver and creation options.
    driver = gdal.GetDriverByName("GTiff")
    if driver is None:
        raise RuntimeError("GDAL GTiff driver is not available.")
    dataset = driver.Create(
        output_path,
        int(width),
        int(height),
        int(num_bands),
        gdal_dtype,
        options=creation_options,
    )
    if dataset is None:
        raise RuntimeError(f"GDAL failed to create GeoTIFF at {output_path}.")

    try:
        # Assign the north-up affine geotransform matching the sliced UTM grid.
        dataset.SetGeoTransform(
            (float(xmin), float(pixel_size_x), 0.0, float(ymax), 0.0, -abs(float(pixel_size_y)))
        )

        # Assign the native UTM spatial reference from the EPSG code.
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(int(epsg_code))
        dataset.SetProjection(srs.ExportToWkt())

        # Write each embedding dimension into its corresponding GeoTIFF band.
        use_raw_int8 = (not dequantize) and hasattr(gdal, "GDT_Int8")
        for band_idx in range(num_bands):
            band = dataset.GetRasterBand(band_idx + 1)
            band.SetDescription(f"embedding_{band_idx:03d}")
            band.SetNoDataValue(nodata_value)
            if dequantize:
                # Write float32 bands as contiguous float32 arrays.
                band.WriteArray(np.ascontiguousarray(array[band_idx], dtype=np.float32))
            elif use_raw_int8:
                # Use WriteRaster for int8 to bypass gdal_array's missing np.int8 type mapping.
                raw_bytes = np.ascontiguousarray(array[band_idx], dtype=np.int8).tobytes()
                band.WriteRaster(
                    0,
                    0,
                    int(width),
                    int(height),
                    raw_bytes,
                    int(width),
                    int(height),
                    gdal_dtype,
                )
            else:
                # Fallback for older GDAL without GDT_Int8: widen to int16.
                band.WriteArray(np.ascontiguousarray(array[band_idx], dtype=np.int16))

        # Flush cached raster blocks to disk before closing.
        dataset.FlushCache()
    finally:
        # Release the GDAL dataset handle cleanly.
        dataset = None

    # Return the written GeoTIFF path.
    return output_path

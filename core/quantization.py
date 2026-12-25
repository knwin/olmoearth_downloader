"""Quantization and dequantization helpers for OlmoEarth v1.3 embeddings."""

from __future__ import annotations

from typing import Any

# Sentinel value representing nodata in int8-quantized OlmoEarth embeddings.
NODATA_INT8 = -128
# Quantization scale divisor specified by the OlmoEarth v1.3 signed-power schema.
QUANTIZATION_SCALE = 127.5
# Quantization exponent specified by the OlmoEarth v1.3 signed-power schema.
QUANTIZATION_POWER = 2.0


def dequantize_embeddings(arr: Any) -> Any:
    """Dequantize int8 OlmoEarth embeddings into float32 values.

    Applies the official OlmoEarth v1.3 formula:
        (abs(q) / 127.5) ** 2.0 * sign(q)
    and maps the int8 nodata sentinel (-128) to float32 NaN.
    """
    # Import numpy lazily so the plugin module tree can still load without it.
    import numpy as np

    # Convert input into a NumPy array without unnecessary copying when possible.
    quantized = np.asarray(arr)

    # Identify all pixels holding the int8 nodata sentinel (-128).
    nodata_mask = quantized == NODATA_INT8

    # Compute signed-power dequantization in float32 precision.
    float_arr = (
        (np.abs(quantized.astype(np.float32)) / np.float32(QUANTIZATION_SCALE))
        ** np.float32(QUANTIZATION_POWER)
    ) * np.sign(quantized).astype(np.float32)

    # Replace masked nodata positions with NaN for float32 GeoTIFF output.
    if np.any(nodata_mask):
        float_arr = float_arr.copy()
        float_arr[nodata_mask] = np.nan

    # Return the dequantized float32 array.
    return float_arr

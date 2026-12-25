![icon](./icon.svg) 
# OlmoEarth Embeddings (QGIS Plugin)

A QGIS Processing plugin (`olmoearth_downloader`) that streams **OlmoEarth v1.3** annual 10 m satellite embeddings from [Source Cooperative](https://source.coop/olmoearth/olmoearth-v1-3-embeddings) directly into GeoTIFF rasters within QGIS.

## Compatibility
- **QGIS:** `3.40` LTR through `4.4x` (`qgisMinimumVersion=3.40`, `qgisMaximumVersion=4.99`, dual Qt5/Qt6 compatible).
  - *Note:* QGIS 3.28 is not supported because `zarr>=3` requires Python ≥ 3.11, whereas QGIS 3.28 ships Python 3.9/3.10.
- **Python Dependencies:** `zarr>=3`, `obstore`, `pyproj`, `numpy` (the plugin prompts with a one-click confirmation dialog on activation to install missing packages in the background via `QgsTask`).

## Features
- **Anonymous cloud-native Zarr v3 streaming** from `s3://olmoearth/olmoearth-v1-3-embeddings/embeddings.zarr` via `https://data.source.coop` (no API keys or credentials required).
- **Multi-year downloads (`2017`–`2025`):** Select one or multiple years in a single run; unavailable or all-nodata years log a warning and skip cleanly while continuing with remaining years.
- **Matryoshka band selection:** Full `128` bands or compact standalone `64` bands.
- **Quantized or float32 output:** Compact `int8` (`-128` nodata) by default, or optional signed-power dequantization to `float32` (`NaN` nodata).
- **Native UTM projection by default:** Keeps downloaded rasters in their original UTM CRS (`EPSG:326xx`/`327xx`), with an opt-in checkbox to reproject to the current QGIS map/project CRS via `gdal:warpreproject`.
- **Optional polygon mask clipping** via QGIS native `gdal:cliprasterbymasklayer`.
- **Resilient tiled downloads (`1024×1024` px):** Live per-tile progress, responsive cancellation, and automatic retries with backoff.
- **Year-stamped outputs:** Temporary outputs save as `olmoearth_<year>.tif`; multi-year saved files append `_<year>` automatically.

## Installation in QGIS
1. Copy (or symlink) the `olmoearth_downloader/` folder into your QGIS plugins directory:
   - Windows: `%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\olmoearth_downloader`
   - Linux: `~/.local/share/QGIS/QGIS3/profiles/default/python/plugins/olmoearth_downloader`
   - macOS: `~/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/olmoearth_downloader`
2. Enable **OlmoEarth Embeddings** in **Plugins → Manage and Install Plugins**.
3. If `zarr>=3` or `obstore` are not yet installed in QGIS's Python environment, confirm the automatic installation prompt (or run `pip install --user "zarr>=3" obstore pyproj numpy` in OSGeo4W Shell / QGIS Python).
4. Launch via the toolbar icon, **Plugins → OlmoEarth → Download OlmoEarth Embeddings...**, or **Processing Toolbox → OlmoEarth → Download OlmoEarth Embeddings**.

## Running Tests
```bash
python -m unittest discover -s tests -v
```
Tests run without a live QGIS GUI or network access, including simulated **QGIS 3.40 (Qt5)** and **QGIS 4.4x (Qt6)** compatibility checks.

## Authors
Kyaw Naing Win, Gemini AI (Neon)

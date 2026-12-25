"""QGIS Processing algorithm to download OlmoEarth v1.3 embeddings as GeoTIFF."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import traceback
from typing import Any

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingFeedback,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterRasterDestination,
    QgsProcessingUtils,
)
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon

from ..core import (
    DownloadConfig,
    DownloadError,
    NODATA_INT8,
    UtmZoneRequest,
    check_dependencies,
    download_zone_to_geotiff,
    resolve_utm_zones,
)

# Path to the bundled OlmoEarth SVG plugin icon.
ICON_PATH = Path(__file__).resolve().parent.parent / "icon.svg"

# Supported composite years (2017..2025) exposed in the Processing multi-select list.
SUPPORTED_YEARS = [str(year) for year in range(2017, 2026)]
# Default year index points to 2025 (last item in SUPPORTED_YEARS).
DEFAULT_YEAR_INDEX = len(SUPPORTED_YEARS) - 1
# Band count choices corresponding to full (128) and Matryoshka compact (64) embeddings.
BAND_COUNT_LABELS = [
    "128 bands (full)",
    "64 bands (compact Matryoshka)",
]
BAND_COUNT_VALUES = [128, 64]


def _polygon_source_type() -> Any:
    """Return the polygon Processing source type compatible with QGIS 3.40 and 4.x."""
    # Prefer QGIS 3.36+/4.x scoped enum when available; fall back to QgsProcessing constant.
    source_enum = getattr(Qgis, "ProcessingSourceType", None)
    if source_enum is not None and hasattr(source_enum, "VectorPolygon"):
        return source_enum.VectorPolygon
    return QgsProcessing.TypeVectorPolygon


def _is_temp_output_path(output_path: str) -> bool:
    """Return True when QGIS generated a generic temporary OUTPUT filename."""
    # QGIS Processing resolves TEMPORARY_OUTPUT to '<temp_dir>/OUTPUT.<ext>'.
    return Path(output_path).stem.upper() == "OUTPUT"


def _build_year_output_path(base_output_path: str, year: int, multi_year: bool) -> str:
    """Return the output GeoTIFF path for a given year.

    - Temporary outputs ('.../OUTPUT.tif') always become '.../olmoearth_<year>.tif'.
    - Explicit user paths stay unchanged for single-year runs, and append '_<year>'
      before the extension for multi-year runs.
    """
    # Parse base path and normalize the file extension.
    path = Path(base_output_path)
    suffix = path.suffix or ".tif"

    # Give QGIS temporary outputs a meaningful year-stamped filename.
    if _is_temp_output_path(base_output_path):
        return str(path.with_name(f"olmoearth_{year}{suffix}"))

    # Keep the exact user-specified output path when only one year is requested.
    if not multi_year:
        return base_output_path

    # Derive a distinct per-year filename in the same folder for multi-year downloads.
    return str(path.with_name(f"{path.stem}_{year}{suffix}"))


def _push_warning(feedback: QgsProcessingFeedback, message: str) -> None:
    """Report a non-fatal warning message to QGIS Processing feedback safely."""
    # Use pushWarning when available (QGIS 3.40+/4.x), otherwise fall back to pushInfo.
    if hasattr(feedback, "pushWarning"):
        feedback.pushWarning(message)
    else:
        feedback.pushInfo(f"WARNING: {message}")


class DownloadOlmoEarthEmbeddingsAlgorithm(QgsProcessingAlgorithm):
    """Download OlmoEarth v1.3 annual 10 m embeddings from Source Cooperative."""

    # Parameter keys matching docs/interface_brief.md.
    EXTENT = "EXTENT"
    CLIP_LAYER = "CLIP_LAYER"
    YEARS = "YEARS"
    BAND_COUNT = "BAND_COUNT"
    DEQUANTIZE = "DEQUANTIZE"
    REPROJECT_TO_PROJECT_CRS = "REPROJECT_TO_PROJECT_CRS"
    OUTPUT = "OUTPUT"

    def tr(self, text: str) -> str:
        """Translate algorithm strings via QCoreApplication."""
        # Delegate translation to Qt's Processing context.
        return QCoreApplication.translate("DownloadOlmoEarthEmbeddingsAlgorithm", text)

    def createInstance(self) -> DownloadOlmoEarthEmbeddingsAlgorithm:
        """Return a fresh algorithm instance as required by QGIS Processing."""
        # Instantiate a new algorithm object for each execution.
        return DownloadOlmoEarthEmbeddingsAlgorithm()

    def name(self) -> str:
        """Return the internal algorithm identifier."""
        # Combined with provider id 'olmoearth' -> 'olmoearth:download_embeddings'.
        return "download_embeddings"

    def displayName(self) -> str:
        """Return the user-facing algorithm title in the Processing Toolbox."""
        # Keep the display name general (data version is described in shortHelpString/metadata).
        return self.tr("Download OlmoEarth Embeddings")

    def icon(self) -> QIcon:
        """Return the OlmoEarth icon shown next to the algorithm in Processing."""
        # Load the bundled SVG icon via QIcon (supported in Qt5 and Qt6).
        return QIcon(str(ICON_PATH))

    def group(self) -> str:
        """Return the subgroup label inside the OlmoEarth provider."""
        # Group download tools cleanly in the Processing Toolbox.
        return self.tr("Embeddings")

    def groupId(self) -> str:
        """Return the internal subgroup identifier."""
        # Keep group ID lowercase and stable across translations.
        return "embeddings"

    def shortHelpString(self) -> str:
        """Return concise help documentation displayed in the Processing dialog."""
        # Explain multi-year support, skip-on-missing behavior, and default native-UTM CRS.
        return self.tr(
            "Downloads annual 10 m OlmoEarth v1.3 satellite embeddings from Source Cooperative "
            "(https://source.coop/olmoearth/olmoearth-v1-3-embeddings) as GeoTIFF rasters.\n\n"
            "You can select one or multiple composite years (2017–2025). If data is unavailable "
            "for a particular year, a message is logged and downloading continues for the next "
            "selected year. For multi-year runs, each year is saved as <output>_<year>.tif.\n\n"
            "By default, downloaded data is kept in its original native UTM projection without "
            "reprojection. Enable 'Reproject to current map projection' to warp the output to "
            "the active QGIS project CRS.\n\n"
            "Authors: Kyaw Naing Wink, Gemini AI (Neon)\n\n"
            "version: 1.0.0\n\n"
            "Date: 2026-12-25\n\n"
            "change log \n\n"
            " - version 1.0.0: first relase\n\n"
            "email: kyawnaingwinknw@gmail.com\n\n"
        )

    def initAlgorithm(self, config: dict[str, Any] | None = None) -> None:
        """Define all Processing input and output parameters."""
        # Area of interest extent parameter (accepts map canvas, layer, or manual extent).
        self.addParameter(
            QgsProcessingParameterExtent(
                self.EXTENT,
                self.tr("Area of Interest (Extent)"),
            )
        )

        # Optional polygon mask layer for clipping the downloaded GeoTIFF.
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.CLIP_LAYER,
                self.tr("Optional polygon clip mask"),
                [_polygon_source_type()],
                optional=True,
            )
        )

        # Multi-select annual composite year selector (2017–2025, defaulting to [2025]).
        self.addParameter(
            QgsProcessingParameterEnum(
                self.YEARS,
                self.tr("Composite years"),
                options=SUPPORTED_YEARS,
                allowMultiple=True,
                defaultValue=[DEFAULT_YEAR_INDEX],
            )
        )

        # Embedding dimensionality selector (128 full vs 64 standalone Matryoshka).
        self.addParameter(
            QgsProcessingParameterEnum(
                self.BAND_COUNT,
                self.tr("Embedding bands"),
                options=BAND_COUNT_LABELS,
                defaultValue=0,
            )
        )

        # Toggle between compact int8 (-128 nodata) and dequantized float32 (NaN nodata).
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.DEQUANTIZE,
                self.tr("Dequantize to float32 (uncheck to keep compact int8)"),
                defaultValue=False,
            )
        )

        # Opt-in reprojection toggle: False keeps original UTM projection; True warps to project CRS.
        self.addParameter(
            QgsProcessingParameterBoolean(
                self.REPROJECT_TO_PROJECT_CRS,
                self.tr("Reproject to current map (project) projection"),
                defaultValue=False,
            )
        )

        # Final output GeoTIFF destination (used as stem when multiple years are selected).
        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT,
                self.tr("Output OlmoEarth embeddings GeoTIFF"),
            )
        )

    def _extent_to_wgs84(
        self,
        parameters: dict[str, Any],
        context: QgsProcessingContext,
    ) -> tuple[float, float, float, float]:
        """Convert the user-supplied EXTENT parameter into an EPSG:4326 bounding box."""
        # Read the extent rectangle and its associated CRS (falling back to project CRS).
        extent = self.parameterAsExtent(parameters, self.EXTENT, context)
        extent_crs = self.parameterAsExtentCrs(parameters, self.EXTENT, context)
        if not extent_crs.isValid():
            extent_crs = context.project().crs()

        # Transform the extent into WGS84 (EPSG:4326) when it is in another CRS.
        wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        if extent_crs.isValid() and extent_crs != wgs84:
            transform = QgsCoordinateTransform(extent_crs, wgs84, context.transformContext())
            extent = transform.transformBoundingBox(extent)

        # Return (lon_min, lat_min, lon_max, lat_max).
        return (
            float(extent.xMinimum()),
            float(extent.yMinimum()),
            float(extent.xMaximum()),
            float(extent.yMaximum()),
        )

    def _run_warp(
        self,
        input_path: str,
        target_crs: QgsCoordinateReferenceSystem,
        output_path: str,
        dequantize: bool,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> str:
        """Reproject a raster via QGIS native gdal:warpreproject."""
        # Import processing lazily inside processAlgorithm execution.
        import processing

        # Preserve nodata metadata (-128 for int8, NaN for float32) during warping.
        nodata_val = None if dequantize else NODATA_INT8
        result = processing.run(
            "gdal:warpreproject",
            {
                "INPUT": input_path,
                "SOURCE_CRS": None,
                "TARGET_CRS": target_crs,
                "RESAMPLING": 0,  # Nearest neighbor to avoid distorting embedding vectors.
                "NODATA": nodata_val,
                "TARGET_RESOLUTION": None,
                "OPTIONS": "COMPRESS=DEFLATE|TILED=YES",
                "DATA_TYPE": 0,  # Keep input data type.
                "TARGET_EXTENT": None,
                "TARGET_EXTENT_CRS": None,
                "MULTITHREADING": True,
                "EXTRA": "",
                "OUTPUT": output_path,
            },
            context=context,
            feedback=feedback,
            is_child_algorithm=True,
        )
        return str(result["OUTPUT"])

    def _run_merge(
        self,
        input_paths: list[str],
        output_path: str,
        dequantize: bool,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> str:
        """Mosaic multiple same-CRS GeoTIFFs via QGIS native gdal:merge."""
        # Import processing lazily inside processAlgorithm execution.
        import processing

        # Run gdal:merge while preserving nodata and DEFLATE compression.
        nodata_val = None if dequantize else NODATA_INT8
        result = processing.run(
            "gdal:merge",
            {
                "INPUT": input_paths,
                "PCT": False,
                "SEPARATE": False,
                "NODATA_INPUT": nodata_val,
                "NODATA_OUTPUT": nodata_val,
                "OPTIONS": "COMPRESS=DEFLATE|TILED=YES",
                "EXTRA": "",
                "DATA_TYPE": 6 if dequantize else 0,
                "OUTPUT": output_path,
            },
            context=context,
            feedback=feedback,
            is_child_algorithm=True,
        )
        return str(result["OUTPUT"])

    def _run_clip(
        self,
        input_path: str,
        clip_param: Any,
        output_path: str,
        dequantize: bool,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> str:
        """Clip a raster to a polygon mask layer via QGIS native gdal:cliprasterbymasklayer."""
        # Import processing lazily inside processAlgorithm execution.
        import processing

        # Run gdal:cliprasterbymasklayer without reprojecting the raster's CRS.
        nodata_val = None if dequantize else NODATA_INT8
        result = processing.run(
            "gdal:cliprasterbymasklayer",
            {
                "INPUT": input_path,
                "MASK": clip_param,
                "SOURCE_CRS": None,
                "TARGET_CRS": None,
                "TARGET_EXTENT": None,
                "NODATA": nodata_val,
                "ALPHA_BAND": False,
                "CROP_TO_CUTLINE": True,
                "KEEP_RESOLUTION": True,
                "SET_RESOLUTION": False,
                "X_RESOLUTION": None,
                "Y_RESOLUTION": None,
                "MULTITHREADING": True,
                "OPTIONS": "COMPRESS=DEFLATE|TILED=YES",
                "DATA_TYPE": 0,
                "EXTRA": "",
                "OUTPUT": output_path,
            },
            context=context,
            feedback=feedback,
            is_child_algorithm=True,
        )
        return str(result["OUTPUT"])

    def _download_single_year(
        self,
        year: int,
        year_output_path: str,
        bbox_wgs84: tuple[float, float, float, float],
        zone_requests: list[UtmZoneRequest],
        num_bands: int,
        dequantize: bool,
        reproject_to_project: bool,
        clip_source: Any,
        clip_param: Any,
        progress_base: float,
        progress_span: float,
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> str:
        """Download and post-process a single composite year into year_output_path."""
        # Build the year-specific download configuration.
        config = DownloadConfig(
            bbox_wgs84=bbox_wgs84,
            year=year,
            num_bands=num_bands,
            dequantize=dequantize,
        )

        # Download each intersecting UTM zone for this year.
        zone_tiffs: list[str] = []
        total_zones = len(zone_requests)
        needs_postprocessing = (
            total_zones > 1 or reproject_to_project or clip_source is not None
        )
        download_span = progress_span * 0.75

        for idx, zone_req in enumerate(zone_requests):
            # Abort immediately if the user canceled the Processing run.
            if feedback.isCanceled():
                raise QgsProcessingException(self.tr("Download canceled by user."))

            # Write directly to year_output_path when no post-processing is needed (keeps native UTM).
            zone_out = (
                year_output_path
                if (total_zones == 1 and not needs_postprocessing)
                else QgsProcessingUtils.generateTempFilename(
                    f"olmoearth_{year}_{zone_req.group_name}.tif"
                )
            )

            # Map per-zone progress [0..100] into this year's download slice.
            zone_base = progress_base + (idx / total_zones) * download_span
            zone_span = download_span / total_zones

            def _on_progress(
                pct: float,
                msg: str,
                base: float = zone_base,
                span: float = zone_span,
            ) -> None:
                feedback.setProgress(base + (pct / 100.0) * span)
                feedback.pushInfo(f"[{year}] {msg}")

            download_zone_to_geotiff(
                zone_req=zone_req,
                config=config,
                output_path=zone_out,
                progress_callback=_on_progress,
                cancel_check=feedback.isCanceled,
            )
            zone_tiffs.append(zone_out)

        # If a single zone was downloaded and no reprojection or clip was requested, we are done.
        if total_zones == 1 and not needs_postprocessing:
            return year_output_path

        # Determine the active working raster (mosaic if multiple UTM zones were crossed).
        current_raster = zone_tiffs[0]
        if total_zones > 1:
            # Select target CRS for mosaic: project CRS if reprojecting, else primary UTM zone CRS.
            if reproject_to_project:
                mosaic_crs = context.project().crs()
            else:
                mosaic_crs = QgsCoordinateReferenceSystem(f"EPSG:{zone_requests[0].epsg_code}")
                feedback.pushInfo(
                    self.tr(
                        f"[{year}] AOI spans {total_zones} UTM zones; keeping primary native CRS "
                        f"EPSG:{zone_requests[0].epsg_code} for mosaic."
                    )
                )

            # Align every zone raster whose CRS differs from mosaic_crs before merging.
            aligned_tiffs: list[str] = []
            for z_idx, (zone_req, tiff_path) in enumerate(zip(zone_requests, zone_tiffs)):
                if feedback.isCanceled():
                    raise QgsProcessingException(self.tr("Processing canceled by user."))
                zone_crs = QgsCoordinateReferenceSystem(f"EPSG:{zone_req.epsg_code}")
                if zone_crs == mosaic_crs:
                    aligned_tiffs.append(tiff_path)
                else:
                    warped_tmp = QgsProcessingUtils.generateTempFilename(
                        f"olmoearth_{year}_aligned_{z_idx}.tif"
                    )
                    aligned_tiffs.append(
                        self._run_warp(
                            tiff_path, mosaic_crs, warped_tmp, dequantize, context, feedback
                        )
                    )

            # Merge all aligned zone GeoTIFFs into one raster (final output if no clip follows).
            merge_target = (
                year_output_path
                if clip_source is None
                else QgsProcessingUtils.generateTempFilename(f"olmoearth_{year}_merged.tif")
            )
            current_raster = self._run_merge(
                aligned_tiffs, merge_target, dequantize, context, feedback
            )
        elif reproject_to_project:
            # Single-zone AOI with opt-in reprojection to the current QGIS map/project CRS.
            project_crs = context.project().crs()
            native_crs = QgsCoordinateReferenceSystem(f"EPSG:{zone_requests[0].epsg_code}")
            warp_target = (
                year_output_path
                if clip_source is None
                else QgsProcessingUtils.generateTempFilename(f"olmoearth_{year}_reprojected.tif")
            )
            if project_crs.isValid() and project_crs != native_crs:
                feedback.pushInfo(
                    self.tr(
                        f"[{year}] Reprojecting raster to current project CRS ({project_crs.authid()})..."
                    )
                )
                current_raster = self._run_warp(
                    current_raster, project_crs, warp_target, dequantize, context, feedback
                )
            elif clip_source is None:
                # Project CRS already matches native UTM CRS; copy without reprojecting.
                shutil.copyfile(current_raster, year_output_path)
                current_raster = year_output_path

        # Apply optional polygon mask clipping while preserving the current raster's CRS.
        if clip_source is not None:
            if feedback.isCanceled():
                raise QgsProcessingException(self.tr("Processing canceled by user."))
            feedback.pushInfo(self.tr(f"[{year}] Clipping raster to polygon mask layer..."))
            current_raster = self._run_clip(
                current_raster,
                clip_param,
                year_output_path,
                dequantize,
                context,
                feedback,
            )

        # Return the completed GeoTIFF path for this year.
        return current_raster

    def _register_output_layers(
        self,
        base_output_path: str,
        downloaded_entries: list[tuple[int, str]],
        context: QgsProcessingContext,
    ) -> None:
        """Replace pre-registered OUTPUT.tif with actual year-stamped GeoTIFF paths."""
        # Guard against headless/mock contexts that do not support layer post-loading.
        if not hasattr(context, "willLoadLayerOnCompletion"):
            return

        # Normalize paths for reliable comparison across Windows '/' and '\' separators.
        base_norm = os.path.normcase(os.path.normpath(base_output_path))
        actual_norms = {
            os.path.normcase(os.path.normpath(path)) for _, path in downloaded_entries
        }

        # Check whether QGIS scheduled base_output_path for loading on completion.
        should_load = context.willLoadLayerOnCompletion(base_output_path)
        if not should_load and hasattr(context, "layersToLoadOnCompletion"):
            for queued_path in context.layersToLoadOnCompletion().keys():
                if os.path.normcase(os.path.normpath(queued_path)) == base_norm:
                    should_load = True
                    break

        if not should_load:
            return

        # Remove the unused base_output_path (e.g. OUTPUT.tif) when files were year-stamped.
        if base_norm not in actual_norms and hasattr(
            context, "layersToLoadOnCompletion"
        ) and hasattr(context, "setLayersToLoadOnCompletion"):
            cleaned = {
                k: v
                for k, v in context.layersToLoadOnCompletion().items()
                if os.path.normcase(os.path.normpath(k)) != base_norm
            }
            context.setLayersToLoadOnCompletion(cleaned)

        # Register every actual downloaded year GeoTIFF with its year-stamped layer name.
        details_cls = getattr(QgsProcessingContext, "LayerDetails", None)
        if details_cls is None or not hasattr(context, "addLayerToLoadOnCompletion"):
            return

        for year, layer_path in downloaded_entries:
            layer_name = Path(layer_path).stem or f"olmoearth_{year}"
            if context.willLoadLayerOnCompletion(layer_path):
                details = context.layerToLoadOnCompletionDetails(layer_path)
                if details is not None:
                    details.name = layer_name
            else:
                context.addLayerToLoadOnCompletion(
                    layer_path,
                    details_cls(layer_name, context.project(), ""),
                )

    def processAlgorithm(
        self,
        parameters: dict[str, Any],
        context: QgsProcessingContext,
        feedback: QgsProcessingFeedback,
    ) -> dict[str, Any]:
        """Execute the OlmoEarth v1.3 embedding download workflow for one or more years."""
        # Verify optional cloud-access packages before doing any work.
        deps_ok, missing = check_dependencies()
        if not deps_ok:
            raise QgsProcessingException(
                self.tr(
                    f"Missing required Python packages: {', '.join(missing)}.\n"
                    'Install them in your QGIS Python environment (OSGeo4W Shell / QGIS Python) with:\n'
                    'pip install "zarr>=3" obstore pyproj numpy'
                )
            )

        # Read and validate selected composite years.
        year_indices = self.parameterAsEnums(parameters, self.YEARS, context)
        if not year_indices:
            raise QgsProcessingException(
                self.tr("Please select at least one composite year to download.")
            )
        selected_years = sorted({int(SUPPORTED_YEARS[i]) for i in year_indices})

        # Read remaining Processing algorithm parameters.
        bbox_wgs84 = self._extent_to_wgs84(parameters, context)
        band_idx = self.parameterAsEnum(parameters, self.BAND_COUNT, context)
        num_bands = BAND_COUNT_VALUES[band_idx]
        dequantize = self.parameterAsBoolean(parameters, self.DEQUANTIZE, context)
        reproject_to_project = self.parameterAsBoolean(
            parameters, self.REPROJECT_TO_PROJECT_CRS, context
        )
        clip_source = self.parameterAsSource(parameters, self.CLIP_LAYER, context)
        base_output_path = self.parameterAsOutputLayer(parameters, self.OUTPUT, context)

        # Resolve intersecting UTM zones once for all selected years.
        try:
            zone_requests = resolve_utm_zones(bbox_wgs84)
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc

        if not zone_requests:
            raise QgsProcessingException(
                self.tr("No intersecting UTM zones were found for the specified extent.")
            )

        # Download each selected year in order, skipping unavailable years with a clear message.
        multi_year = len(selected_years) > 1
        downloaded_paths: list[str] = []
        downloaded_years: list[int] = []
        skipped_years: dict[int, str] = {}
        total_years = len(selected_years)

        for y_idx, year in enumerate(selected_years):
            # Stop immediately if the user canceled the Processing task.
            if feedback.isCanceled():
                raise QgsProcessingException(self.tr("Download canceled by user."))

            year_base = (y_idx / total_years) * 100.0
            year_span = 100.0 / total_years
            year_output_path = _build_year_output_path(base_output_path, year, multi_year)
            feedback.pushInfo(self.tr(f"Starting download for year {year} ({y_idx + 1}/{total_years})..."))

            try:
                written_path = self._download_single_year(
                    year=year,
                    year_output_path=year_output_path,
                    bbox_wgs84=bbox_wgs84,
                    zone_requests=zone_requests,
                    num_bands=num_bands,
                    dequantize=dequantize,
                    reproject_to_project=reproject_to_project,
                    clip_source=clip_source,
                    clip_param=parameters.get(self.CLIP_LAYER),
                    progress_base=year_base,
                    progress_span=year_span,
                    context=context,
                    feedback=feedback,
                )
            except DownloadError as exc:
                # Never treat user cancellation as a skippable year.
                if feedback.isCanceled():
                    raise QgsProcessingException(self.tr("Download canceled by user.")) from exc
                reason = str(exc)
                skipped_years[year] = reason
                _push_warning(
                    feedback,
                    self.tr(
                        f"Data not available for year {year}: {reason} "
                        "Continuing with the next selected year."
                    ),
                )
                continue
            except (ValueError, RuntimeError) as exc:
                # Log full traceback (including RecursionError, which subclasses RuntimeError) for diagnosis.
                if hasattr(feedback, "reportError"):
                    feedback.reportError(traceback.format_exc())
                raise QgsProcessingException(str(exc)) from exc
            except Exception as exc:
                # Log full traceback for any unexpected error so diagnostics show the exact line.
                if hasattr(feedback, "reportError"):
                    feedback.reportError(traceback.format_exc())
                raise QgsProcessingException(f"Unexpected error for year {year}: {exc}") from exc

            # Record successful year output path.
            downloaded_paths.append(written_path)
            downloaded_years.append(year)

        # Fail with a clear summary only if zero selected years succeeded.
        if not downloaded_paths:
            summary = "; ".join(f"{yr}: {msg}" for yr, msg in skipped_years.items())
            raise QgsProcessingException(
                self.tr(f"No data was available for any selected year. Details: {summary}")
            )

        # Sync QGIS's post-run layer loading list with the actual year-stamped GeoTIFF paths.
        self._register_output_layers(
            base_output_path=base_output_path,
            downloaded_entries=list(zip(downloaded_years, downloaded_paths)),
            context=context,
        )

        # Report a concise final summary of downloaded and skipped years.
        if skipped_years:
            feedback.pushInfo(
                self.tr(
                    f"Completed downloads for year(s): {', '.join(str(y) for y in downloaded_years)}. "
                    f"Skipped unavailable year(s): {', '.join(str(y) for y in skipped_years)}."
                )
            )
        else:
            feedback.pushInfo(
                self.tr(
                    f"Completed downloads for year(s): {', '.join(str(y) for y in downloaded_years)}."
                )
            )

        # Report 100% completion and return the primary output plus full multi-year metadata.
        feedback.setProgress(100)
        return {
            self.OUTPUT: downloaded_paths[0],
            "OUTPUT_FILES": downloaded_paths,
            "SKIPPED_YEARS": skipped_years,
        }

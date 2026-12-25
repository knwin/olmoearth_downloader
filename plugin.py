"""QGIS plugin lifecycle, Processing provider registration, and dependency installer UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from qgis.core import Qgis, QgsApplication, QgsTask
from qgis.PyQt.QtCore import QCoreApplication, QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QMessageBox

# Import QAction in a way compatible with both QGIS 3.40 (Qt5) and QGIS 4.x (Qt6).
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

from .core import (
    check_dependencies,
    install_missing_packages,
    normalize_package_specs,
)
from .processing.provider import OlmoEarthProvider

# Menu title displayed under the QGIS Plugins menu.
PLUGIN_MENU_NAME = "&OlmoEarth"
# Full Processing algorithm identifier launched by the toolbar/menu shortcut.
DOWNLOAD_ALGORITHM_ID = "olmoearth:download_embeddings"
# Path to the bundled OlmoEarth SVG plugin icon.
ICON_PATH = Path(__file__).resolve().parent / "icon.svg"


def _msgbox_yes_no_buttons() -> tuple[Any, Any]:
    """Return (Yes, No) QMessageBox button flags compatible with both Qt5 and Qt6."""
    # Prefer Qt6-compliant QMessageBox.StandardButton scoped enum when available.
    std_btn = getattr(QMessageBox, "StandardButton", None)
    if std_btn is not None and hasattr(std_btn, "Yes") and hasattr(std_btn, "No"):
        return std_btn.Yes, std_btn.No
    return QMessageBox.Yes, QMessageBox.No


class _DependencyInstallTask(QgsTask):
    """Background QgsTask that installs missing Python packages without blocking QGIS."""

    def __init__(
        self,
        missing_packages: list[str],
        on_done: Callable[[bool, str], None],
    ) -> None:
        """Initialize the background task with packages to install and a completion callback."""
        # Register a descriptive task title in QGIS's Task Manager status bar.
        specs = normalize_package_specs(missing_packages)
        super().__init__(
            f"Installing OlmoEarth dependencies ({', '.join(specs)})",
            QgsTask.CanCancel if hasattr(QgsTask, "CanCancel") else QgsTask.Flag.CanCancel,
        )
        self._missing_packages = list(missing_packages)
        self._on_done = on_done
        self._success = False
        self._output_log = ""

    def run(self) -> bool:
        """Execute pip install on a QGIS background worker thread."""
        # Run the pure-Python pip installer helper and store its result for finished().
        self._success, self._output_log = install_missing_packages(
            self._missing_packages, use_user_site=True
        )
        return self._success

    def finished(self, result: bool) -> None:
        """Deliver the installation outcome back on the QGIS GUI thread."""
        # Invoke the UI callback with the final status and captured pip log.
        self._on_done(bool(result and self._success), self._output_log)


class OlmoEarthPlugin:
    """Main QGIS plugin class managing the Processing provider, GUI actions, and installer."""

    def __init__(self, iface: Any) -> None:
        """Store the QGIS interface reference and initialize plugin state."""
        # Keep references to QGIS iface, Processing provider, menu actions, dialog, and active task.
        self.iface = iface
        self.provider: OlmoEarthProvider | None = None
        self.action: QAction | None = None
        self.install_deps_action: QAction | None = None
        self._install_task: _DependencyInstallTask | None = None
        self._algorithm_dialog: Any = None

    def tr(self, message: str) -> str:
        """Translate a UI string using Qt's QCoreApplication translation context."""
        # Delegate translation lookup to Qt's standard plugin context.
        return QCoreApplication.translate("OlmoEarthPlugin", message)

    def initProcessing(self) -> None:
        """Register the OlmoEarth Processing provider with QGIS."""
        # Create and register the provider once in QGIS's global processing registry.
        self.provider = OlmoEarthProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self) -> None:
        """Initialize the Processing provider, menu/toolbar actions, and dependency check."""
        # Register the Processing provider so the algorithm appears in the Toolbox.
        self.initProcessing()

        # Create the primary QAction with the OlmoEarth icon to open the Processing dialog.
        parent = self.iface.mainWindow() if self.iface is not None else None
        self.action = QAction(
            QIcon(str(ICON_PATH)),
            self.tr("Download OlmoEarth Embeddings..."),
            parent,
        )
        self.action.triggered.connect(self.open_download_dialog)

        # Create a secondary menu QAction so users can install dependencies anytime.
        self.install_deps_action = QAction(
            self.tr("Install Missing Python Dependencies..."),
            parent,
        )
        self.install_deps_action.triggered.connect(
            lambda: self.prompt_install_dependencies(interactive=True)
        )

        # Register actions in the QGIS Plugins menu and toolbar when GUI is available.
        if self.iface is not None:
            self.iface.addPluginToMenu(PLUGIN_MENU_NAME, self.action)
            self.iface.addPluginToMenu(PLUGIN_MENU_NAME, self.install_deps_action)
            self.iface.addToolBarIcon(self.action)

        # Defer the activation dependency check to the next Qt event loop tick so Plugin Manager finishes cleanly.
        deps_ok, _ = check_dependencies()
        if not deps_ok:
            QTimer.singleShot(0, lambda: self.prompt_install_dependencies(interactive=False))

    def unload(self) -> None:
        """Cleanly remove the Processing provider and GUI menu/toolbar actions."""
        # Close any open algorithm dialog before removing the provider.
        if self._algorithm_dialog is not None:
            try:
                self._algorithm_dialog.close()
            except RuntimeError:
                pass
            self._algorithm_dialog = None

        # Remove the Processing provider from QGIS's processing registry.
        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

        # Remove both menu items and the toolbar icon from the QGIS interface.
        if self.iface is not None:
            if self.action is not None:
                self.iface.removePluginMenu(PLUGIN_MENU_NAME, self.action)
                self.iface.removeToolBarIcon(self.action)
                self.action = None
            if self.install_deps_action is not None:
                self.iface.removePluginMenu(PLUGIN_MENU_NAME, self.install_deps_action)
                self.install_deps_action = None

    def prompt_install_dependencies(self, interactive: bool = False) -> bool:
        """Prompt the user with a confirmation dialog to install missing Python packages.

        Returns True if an installation task was started, False otherwise.
        """
        # Re-check installed dependencies before prompting.
        deps_ok, missing = check_dependencies()
        parent = self.iface.mainWindow() if self.iface is not None else None
        if deps_ok:
            if interactive:
                QMessageBox.information(
                    parent,
                    self.tr("Download OlmoEarth Embeddings"),
                    self.tr("All required Python dependencies are already installed."),
                )
            return False

        # Avoid launching duplicate background pip installs if one is already running.
        if self._install_task is not None:
            return False

        # Build a clear confirmation dialog listing the missing packages to install.
        specs = normalize_package_specs(missing)
        yes_btn, no_btn = _msgbox_yes_no_buttons()
        reply = QMessageBox.question(
            parent,
            self.tr("Download OlmoEarth Embeddings — Install Dependencies"),
            self.tr(
                "The Download OlmoEarth Embeddings plugin requires additional Python libraries "
                f"that are not yet installed in your QGIS environment:\n\n"
                f"  {', '.join(specs)}\n\n"
                "Would you like to install them now in the background using pip?"
            ),
            yes_btn | no_btn,
            yes_btn,
        )

        # Do nothing if the user declines installation.
        if reply != yes_btn:
            return False

        # Start the non-blocking QgsTask to install the missing packages via pip.
        self._install_task = _DependencyInstallTask(
            missing_packages=missing,
            on_done=self._on_install_finished,
        )
        QgsApplication.taskManager().addTask(self._install_task)
        self._push_message(
            self.tr("OlmoEarth"),
            self.tr(f"Installing {', '.join(specs)} in the background..."),
            level="info",
        )
        return True

    def _on_install_finished(self, success: bool, output_log: str) -> None:
        """Handle completion of the background dependency installation task."""
        # Release the stored task reference now that execution has completed.
        self._install_task = None
        parent = self.iface.mainWindow() if self.iface is not None else None

        # Verify dependencies are now importable and report the outcome to the user.
        if success:
            deps_ok, still_missing = check_dependencies()
            if deps_ok:
                self._push_message(
                    self.tr("OlmoEarth"),
                    self.tr("Required Python dependencies installed successfully. Ready to use!"),
                    level="success",
                )
            else:
                QMessageBox.information(
                    parent,
                    self.tr("Download OlmoEarth Embeddings"),
                    self.tr(
                        "pip finished installing packages, but QGIS may need a restart to load: "
                        f"{', '.join(still_missing)}."
                    ),
                )
            return

        # Show a helpful warning with the pip error log and manual fallback command on failure.
        tail = output_log[-1000:] if len(output_log) > 1000 else output_log
        QMessageBox.warning(
            parent,
            self.tr("OlmoEarth Dependency Installation Failed"),
            self.tr(
                "Automatic installation failed. You can install manually in OSGeo4W Shell / QGIS Python:\n"
                'pip install --user "zarr>=3" obstore pyproj numpy\n\n'
                f"Details:\n{tail}"
            ),
        )

    def _push_message(self, title: str, message: str, level: str = "info") -> None:
        """Display a non-blocking message in the QGIS message bar when available."""
        # Guard against headless or mocked iface instances without a messageBar().
        if self.iface is None or not hasattr(self.iface, "messageBar"):
            return
        bar = self.iface.messageBar()
        if bar is None:
            return

        # Resolve the Qgis.MessageLevel value safely across QGIS 3.40 and 4.x.
        msg_level_enum = getattr(Qgis, "MessageLevel", Qgis)
        if level == "success" and hasattr(msg_level_enum, "Success"):
            bar.pushMessage(title, message, level=msg_level_enum.Success, duration=8)
        elif hasattr(msg_level_enum, "Info"):
            bar.pushMessage(title, message, level=msg_level_enum.Info, duration=6)
        else:
            bar.pushMessage(title, message, duration=6)

    def _clear_algorithm_dialog(self, *_args: Any) -> None:
        """Clear the cached dialog reference once the Processing dialog closes."""
        # Reset the reference so a fresh dialog can be created on the next click.
        self._algorithm_dialog = None

    def open_download_dialog(self) -> None:
        """Launch the QGIS Processing dialog, or focus it if already open."""
        # Offer dependency installation first if required libraries are still missing.
        deps_ok, _ = check_dependencies()
        if not deps_ok:
            self.prompt_install_dependencies(interactive=False)
            return

        # If a dialog is already open, raise and focus it instead of opening a duplicate.
        if self._algorithm_dialog is not None:
            try:
                if self._algorithm_dialog.isVisible():
                    self._algorithm_dialog.raise_()
                    self._algorithm_dialog.activateWindow()
                    return
            except RuntimeError:
                # Underlying C++ Qt dialog was already deleted; clear stale reference.
                self._algorithm_dialog = None

        # Import processing lazily to avoid circular imports during QGIS startup.
        import processing

        # Prefer createAlgorithmDialog so we can track the window and prevent duplicates.
        if hasattr(processing, "createAlgorithmDialog"):
            dlg = processing.createAlgorithmDialog(DOWNLOAD_ALGORITHM_ID, {})
            if dlg is not None:
                self._algorithm_dialog = dlg
                destroyed_sig = getattr(dlg, "destroyed", None)
                if destroyed_sig is not None and hasattr(destroyed_sig, "connect"):
                    destroyed_sig.connect(self._clear_algorithm_dialog)
                dlg.show()
                dlg.raise_()
                dlg.activateWindow()
                return

        # Fallback if createAlgorithmDialog is unavailable.
        processing.execAlgorithmDialog(DOWNLOAD_ALGORITHM_ID, {})

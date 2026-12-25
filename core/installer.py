"""Pure-Python dependency installer helpers for QGIS Python environments."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import shutil
import site
import subprocess
import sys

# Map dependency check identifiers to pip requirement specifiers.
PACKAGE_SPECS: dict[str, str] = {
    "zarr": "zarr>=3",
    "zarr>=3": "zarr>=3",
    "obstore": "obstore",
    "numpy": "numpy",
    "pyproj": "pyproj",
}


def find_python_executable() -> str:
    """Resolve the real Python interpreter even when QGIS sets sys.executable to qgis-bin.exe."""
    # Use sys.executable directly when it already points to a Python interpreter.
    exe_path = Path(sys.executable)
    if exe_path.name.lower().startswith("python") and exe_path.is_file():
        return str(exe_path)

    # Probe standard QGIS / OSGeo4W Python locations under sys.exec_prefix and sys.prefix.
    candidates: list[Path] = []
    for base in (Path(sys.exec_prefix), Path(sys.prefix), exe_path.parent):
        candidates.extend(
            [
                base / "python.exe",
                base / "python3.exe",
                base / "bin" / "python3",
                base / "bin" / "python",
            ]
        )

    # Return the first candidate interpreter that exists on disk.
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    # Fall back to PATH lookup if no prefix-local interpreter was found.
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found

    # Last resort: return sys.executable so the caller receives a clear error if it fails.
    return sys.executable


def normalize_package_specs(missing_packages: list[str]) -> list[str]:
    """Convert missing package names into deduplicated pip requirement specifiers."""
    # Preserve order while mapping each missing name to its pip specifier.
    specs: list[str] = []
    for pkg in missing_packages:
        spec = PACKAGE_SPECS.get(pkg, pkg)
        if spec not in specs:
            specs.append(spec)
    return specs


def build_pip_install_command(
    missing_packages: list[str],
    use_user_site: bool = True,
) -> list[str]:
    """Build the pip install argument list for the given missing packages."""
    # Resolve the Python executable and normalize requirement specifiers.
    python_exe = find_python_executable()
    specs = normalize_package_specs(missing_packages)
    if not specs:
        raise ValueError("missing_packages must contain at least one package name.")

    # Assemble the pip install command, using --user by default for non-admin QGIS installs.
    cmd = [python_exe, "-m", "pip", "install"]
    if use_user_site:
        cmd.append("--user")
    cmd.extend(specs)
    return cmd


def _ensure_user_site_on_sys_path() -> None:
    """Ensure the user site-packages directory is importable in the running QGIS session."""
    # Query site.getusersitepackages() and append it to sys.path when present on disk.
    try:
        user_site = site.getusersitepackages()
    except Exception:
        return
    if user_site and os.path.isdir(user_site) and user_site not in sys.path:
        sys.path.append(user_site)


def install_missing_packages(
    missing_packages: list[str],
    use_user_site: bool = True,
) -> tuple[bool, str]:
    """Run pip install for missing packages and refresh Python's import caches.

    Returns
    -------
    tuple[bool, str]
        (success, combined_stdout_stderr_log)
    """
    # Build the subprocess command for pip installation.
    cmd = build_pip_install_command(missing_packages, use_user_site=use_user_site)

    # Hide console windows on Windows so pip runs cleanly in the background.
    popen_kwargs: dict[str, object] = {}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        popen_kwargs["creationflags"] = create_no_window

    # Execute pip install and capture combined output for diagnostics.
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            **popen_kwargs,
        )
    except OSError as exc:
        return False, f"Failed to launch pip ({cmd[0]}): {exc}"

    # Combine stdout and stderr into a concise log message.
    log_parts = [part.strip() for part in (completed.stdout, completed.stderr) if part and part.strip()]
    output_log = "\n".join(log_parts)

    # Refresh sys.path and importlib caches on success so packages work without restarting QGIS.
    if completed.returncode == 0:
        if use_user_site:
            _ensure_user_site_on_sys_path()
        importlib.invalidate_caches()
        return True, output_log or "Packages installed successfully."

    # Return failure with pip's diagnostic output.
    return False, output_log or f"pip exited with status {completed.returncode}."

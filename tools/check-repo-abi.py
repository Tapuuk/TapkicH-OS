#!/usr/bin/env python3
"""Verify installed [tapkich] repo packages against current Arch libraries, Qt, and Python."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLER_DIR = os.path.join(REPO_ROOT, "installer")
if INSTALLER_DIR not in sys.path:
    sys.path.insert(0, INSTALLER_DIR)

from tapkich_os import apps, update  # noqa: E402

_QT_PRIVATE_RE = re.compile(r"\bQt_(\d+\.\d+)_PRIVATE_API\b")
_QT_VER_LINE_RE = re.compile(r"^Qt:\s*(\S+)\s+\(built against (\S+)\)", re.M)
_PY_SITE_RE = re.compile(r"^/usr/lib/python(\d+\.\d+)/site-packages/")
_SMOKE_COMMANDS = (
    ("paru", ["paru", "--version"]),
    ("caelestia-cli", ["caelestia", "--version"]),
    ("tapkich-os", ["tapkich", "--help"]),
)


def run_capture(cmd: list[str], env: dict[str, str] | None = None, timeout: int = 30) -> tuple[int, str, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return res.returncode, res.stdout, res.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", str(exc)


def list_repo_packages(repo_name: str = update.REPO_NAME, run_fn=run_capture) -> list[str]:
    rc, out, _ = run_fn(["pacman", "-Slq", repo_name])
    if rc != 0:
        return []
    return [p for p in out.splitlines() if p and p != update.PACKAGE]


def list_package_files(pkg: str, run_fn=run_capture) -> list[str]:
    rc, out, _ = run_fn(["pacman", "-Qlq", pkg])
    return out.splitlines() if rc == 0 else []


def qt_major_minor(pkg_version: str) -> str:
    """Extract 'major.minor' from a pacman version string such as '6.12.1-1'."""
    m = re.match(r"^(?:\d+:)?(\d+\.\d+)", pkg_version.strip())
    return m.group(1) if m else ""


def parse_qt_private_tags(readelf_v_output: str) -> set[str]:
    """Return minor-versioned Qt private ABI tags (e.g. '6.12') from `readelf -V` output."""
    return set(_QT_PRIVATE_RE.findall(readelf_v_output))


def find_python_abi_mismatches(packages: list[str], list_files, current_py: str) -> dict[str, set[str]]:
    """Return {package: {built_py_versions}} when site-packages do not match current_py."""
    mismatches: dict[str, set[str]] = {}
    for pkg in packages:
        found = set()
        for path in list_files(pkg):
            m = _PY_SITE_RE.match(path)
            if m and m.group(1) != current_py:
                found.add(m.group(1))
        if found:
            mismatches[pkg] = found
    return mismatches


def find_qt_private_mismatches(
    packages: list[str],
    list_files,
    run_cmd,
    current_qt_mm: str,
    is_elf=None,
) -> dict[str, set[str]]:
    """Return {package: {tags}} when ELF files require a different Qt_X.Y_PRIVATE_API."""
    if not current_qt_mm:
        return {}
    check_elf = is_elf or apps.is_elf_file
    mismatches: dict[str, set[str]] = {}
    for pkg in packages:
        bad: set[str] = set()
        for path in list_files(pkg):
            if not (path.startswith("/usr/bin/") or path.startswith("/usr/lib/")):
                continue
            if not check_elf(path):
                continue
            out = run_cmd(["readelf", "-V", path]) or ""
            for tag in parse_qt_private_tags(out):
                if tag != current_qt_mm:
                    bad.add(f"Qt_{tag}_PRIVATE_API")
        if bad:
            mismatches[pkg] = bad
    return mismatches


def check_quickshell(run_fn=run_capture) -> list[str]:
    """Verify quickshell starts and matches the installed Qt version."""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    rc, out, err = run_fn(["quickshell", "--version", "--verbose"], env=env, timeout=60)
    combined = "\n".join(part for part in (out.strip(), err.strip()) if part)
    if rc != 0:
        return [f"quickshell exited with code {rc}: {combined or 'no output'}"]
    m = _QT_VER_LINE_RE.search(out)
    if not m:
        return [f"quickshell version output missing Qt line: {combined or 'no output'}"]
    if apps.qt_mismatch(out):
        return [f"quickshell Qt mismatch: running {m.group(1)}, built against {m.group(2)}"]
    return []


def check_smoke_commands(run_fn=run_capture) -> list[str]:
    failures: list[str] = []
    for pkg, cmd in _SMOKE_COMMANDS:
        rc, out, err = run_fn(cmd)
        if rc != 0:
            detail = (err or out).strip().splitlines()[:3]
            failures.append(f"{pkg} (`{' '.join(cmd)}`) exited {rc}: {' | '.join(detail) or 'no output'}")
    return failures


def format_report(
    checked_pkgs: list[str],
    missing_pkgs: list[str],
    broken_libs: dict[str, set[str]],
    qt_private: dict[str, set[str]],
    py_abi: dict[str, set[str]],
    quickshell_errors: list[str],
    smoke_errors: list[str],
    qt_version: str,
    py_version: str,
) -> tuple[bool, str]:
    failures: list[str] = []
    if not checked_pkgs:
        failures.append("No packages found in [tapkich] repository.")
    if missing_pkgs:
        failures.append(f"Packages not installed: {', '.join(missing_pkgs)}.")
    for pkg in apps.order_rebuilds(broken_libs.keys()):
        libs = ", ".join(sorted(broken_libs[pkg]))
        failures.append(f"{pkg} is missing shared libraries ({libs}).")
    for pkg in apps.order_rebuilds(qt_private.keys()):
        tags = ", ".join(sorted(qt_private[pkg]))
        failures.append(f"{pkg} has a Qt private ABI mismatch ({tags}; installed qt6-base is {qt_version}).")
    for pkg in apps.order_rebuilds(py_abi.keys()):
        vers = ", ".join(sorted(py_abi[pkg]))
        failures.append(f"{pkg} has Python site-packages for {vers}, while system Python is {py_version}.")
    for msg in quickshell_errors:
        failures.append(f"quickshell-git: {msg}.")
    for msg in smoke_errors:
        failures.append(f"{msg}.")

    rebuild_pkgs = set(broken_libs) | set(qt_private) | set(py_abi)
    if quickshell_errors:
        rebuild_pkgs.update(apps.QT_PACKAGES)
    ordered = apps.order_rebuilds(rebuild_pkgs)

    summary = (
        f"Checked {len(checked_pkgs)} packages from [tapkich] against "
        f"qt6-base {qt_version or 'unknown'} and Python {py_version}."
    )
    if failures:
        parts = [summary, " ".join(failures)]
        if ordered:
            parts.append(f"Rebuild command: `PKGS_ONLY=\"{' '.join(ordered)}\" FORCE=1 bash iso/build-aur.sh`.")
        return False, "\n\n".join(parts) + "\n"

    return True, f"{summary}\n\nAll checked [tapkich] packages match current Arch shared libraries, Qt, and Python.\n"


def configure_pacman(
    pacman_conf: str = update.PACMAN_CONF,
    repo_include: str = update.REPO_INCLUDE,
    url: str = update.DEFAULT_URL,
) -> None:
    """Enable [multilib] and [tapkich] in pacman.conf for container verification."""
    os.makedirs(os.path.dirname(repo_include), exist_ok=True)
    with open(repo_include, "w") as f:
        f.write(update.render_include(url))
    with open(pacman_conf) as f:
        conf = f.read()
    conf = update.with_repo(apps.enable_multilib(conf), include=repo_include)
    with open(pacman_conf, "w") as f:
        f.write(conf)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check [tapkich] packages against current Arch libraries.")
    parser.add_argument("--configure-pacman", action="store_true", help="Enable [multilib] and [tapkich] in pacman.conf.")
    parser.add_argument("--report", default="", help="Optional path to write the report.")
    args = parser.parse_args(argv)
    if args.configure_pacman:
        configure_pacman()
        return 0

    pkgs = apps.order_rebuilds(list_repo_packages())
    missing_pkgs = [p for p in pkgs if run_capture(["pacman", "-Q", p])[0] != 0]
    rc, qt_out, _ = run_capture(["pacman", "-Q", "qt6-base"])
    qt_version = qt_out.split()[1] if rc == 0 and len(qt_out.split()) >= 2 else ""
    py_version = f"{sys.version_info.major}.{sys.version_info.minor}"

    def _run_stdout(cmd: list[str]) -> str | None:
        code, out, _ = run_capture(cmd)
        return out if code == 0 else None

    installed_pkgs = [p for p in pkgs if p not in set(missing_pkgs)]
    broken_libs = update.broken_lib_packages(
        candidates=installed_pkgs,
        list_files=list_package_files,
        run_cmd=_run_stdout,
    )
    qt_private = find_qt_private_mismatches(installed_pkgs, list_package_files, _run_stdout, qt_major_minor(qt_version))
    py_abi = find_python_abi_mismatches(installed_pkgs, list_package_files, py_version)
    quickshell_errors = check_quickshell()
    smoke_errors = check_smoke_commands()

    ok, report = format_report(
        pkgs, missing_pkgs, broken_libs, qt_private, py_abi, quickshell_errors, smoke_errors, qt_version, py_version
    )
    print(report, end="")
    if args.report:
        with open(args.report, "w") as f:
            f.write(report)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

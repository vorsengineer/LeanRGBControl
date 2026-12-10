"""Prepares a fresh GitHub-hosted Windows runner for build.py: Inno Setup and Python's documentation.

    python windows-build\\prepare_runner.py --tag v1.0.0 [--work-dir <folder>]

Run by the release workflow before `build.py build`, with the interpreter that will make the build.
Everything it downloads, installs or unpacks goes into the work folder (by default the runner's
temporary folder, RUNNER_TEMP), which must lie outside the checkout, so the tree stays clean.

- The tag must be "v" + __version__ of leanrgbcontrol/__init__.py.
- The interpreter must be buildinfo.RELEASE_PYTHON and hold its LICENSE.txt.
- Inno Setup: the installer from buildinfo.INNO_SETUP_URL, refused unless its SHA-256 is
  buildinfo.INNO_SETUP_SHA256, installed silently for the current account into
  <work folder>\\InnoSetup (the runner's own copy is left alone); LEANRGBCONTROL_ISCC names its
  ISCC.exe.
- Python's documentation page: when the interpreter has Doc\\html\\license.html nothing is
  fetched. Otherwise the documentation from buildinfo.PYTHON_DOCS_URL, refused unless its SHA-256
  is buildinfo.PYTHON_DOCS_SHA256, is unpacked into <work folder>\\PythonDocs, and
  LEANRGBCONTROL_PYTHON_DOCS names the folder that holds license.html (build.py checks the page's
  version and section again).

The variables are appended as NAME=value lines to the file GITHUB_ENV names, only when every step
passed. Standard library only. Nothing is fetched from any other address.
"""
import argparse
import hashlib
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

ISCC_VARIABLE = "LEANRGBCONTROL_ISCC"
DOCS_VARIABLE = "LEANRGBCONTROL_PYTHON_DOCS"
INSTALLER_LIMIT = 900            # seconds for the Inno Setup installer
DOWNLOAD_LIMIT = 300             # seconds without data before a download is given up


def _load_buildinfo():
    spec = importlib.util.spec_from_file_location("lrc_buildinfo", HERE / "buildinfo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


buildinfo = _load_buildinfo()


class PrepareError(Exception):
    """A refusal or a failed step; main prints it and exits 1."""


# --- the tag ------------------------------------------------------------------------------------

def check_tag(tag, init_text):
    """Nothing when the tag is "v" + __version__ of the given __init__.py text, else PrepareError."""
    match = re.search(r'^__version__ = "([^"]*)"$', init_text, re.MULTILINE)
    if not match:
        raise PrepareError("no __version__ line in leanrgbcontrol/__init__.py")
    try:
        version = buildinfo.check_version(match.group(1))
    except ValueError as error:
        raise PrepareError(str(error)) from None
    if tag != f"v{version}":
        raise PrepareError(f"the tag {tag!r} is not v{version}, the version in leanrgbcontrol/__init__.py")


# --- the preparation ----------------------------------------------------------------------------

def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fetch_checked(url, expected, work_dir, fetch, what):
    """Downloads url into work_dir; a file with another SHA-256 is deleted and refused."""
    dest = work_dir / PurePosixPath(url).name
    fetch(url, dest)
    if not dest.is_file():
        raise PrepareError(f"{what}: the download wrote no {dest.name}")
    found = _sha256(dest)
    if found != expected.lower():
        dest.unlink()
        raise PrepareError(f"{what}: {dest.name} has SHA-256 {found}, not the {expected} written in buildinfo.py;"
                           " the file was deleted")
    print(f"{what}: fetched {url}, SHA-256 matches")
    return dest


def _inside(path, folder):
    return path == folder or folder in path.parents


def _unpack(zip_path, target):
    """Every entry of the zip under target; refused before anything is written if one would land outside."""
    target = target.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        members = archive.infolist()
        for info in members:
            if not _inside((target / info.filename).resolve(), target):
                raise PrepareError(f"the documentation zip has an entry that would land outside {target}:"
                                   f" {info.filename!r}")
        for info in members:
            archive.extract(info, target)


def _inno_setup(work_dir, fetch, run):
    installer = _fetch_checked(buildinfo.INNO_SETUP_URL, buildinfo.INNO_SETUP_SHA256, work_dir, fetch,
                               "Inno Setup")
    folder = work_dir / "InnoSetup"
    code = run([str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
                f"/DIR={folder}"])
    if code != 0:
        raise PrepareError(f"Inno Setup: the installer ended with exit code {code}")
    iscc = folder / "ISCC.exe"
    if not iscc.is_file():
        raise PrepareError(f"Inno Setup: no ISCC.exe in {folder} after the install")
    print(f"Inno Setup: installed into {folder}")
    return iscc


def _python_docs(base_prefix, work_dir, fetch):
    """None when the interpreter has its own page, else the folder of the unpacked page."""
    if (Path(base_prefix) / "Doc" / "html" / "license.html").is_file():
        print("Python documentation: the interpreter's own Doc\\html\\license.html is there; nothing fetched")
        return None
    print("Python documentation: the interpreter has no Doc\\html\\license.html; fetching it")
    zip_path = _fetch_checked(buildinfo.PYTHON_DOCS_URL, buildinfo.PYTHON_DOCS_SHA256, work_dir, fetch,
                              "Python documentation")
    target = work_dir / "PythonDocs"
    if target.exists():
        raise PrepareError(f"Python documentation: {target} exists already")
    _unpack(zip_path, target)
    page = target / PurePosixPath(buildinfo.PYTHON_DOCS_PAGE)
    if not page.is_file():
        raise PrepareError(f"Python documentation: the zip holds no {buildinfo.PYTHON_DOCS_PAGE}")
    print(f"Python documentation: unpacked; license.html is in {page.parent}")
    return page.parent


def prepare(environ, work_dir, repo, base_prefix, python_version, fetch, run):
    """The variables build.py needs on this runner, as {name: value}; PrepareError on any refusal.

    environ        the environment; RUNNER_TEMP is the work folder when work_dir is None
    work_dir       where everything is downloaded, installed and unpacked; outside repo
    repo           the checkout, in which nothing is written
    base_prefix    the interpreter's base folder (sys.base_prefix)
    python_version the interpreter's version, three numbers
    fetch          fetch(url, dest_path): writes the file at url to dest_path
    run            run(command_list) -> exit code
    """
    if python_version != buildinfo.RELEASE_PYTHON:
        raise PrepareError(f"this is Python {python_version}; a release is built with {buildinfo.RELEASE_PYTHON}")
    if work_dir is None:
        if not environ.get("RUNNER_TEMP"):
            raise PrepareError("no --work-dir given and RUNNER_TEMP is not set")
        work_dir = environ["RUNNER_TEMP"]
    work_dir, repo = Path(work_dir).resolve(), Path(repo).resolve()
    if _inside(work_dir, repo):
        raise PrepareError(f"the work folder {work_dir} must lie outside the checkout {repo}")
    if not (Path(base_prefix) / "LICENSE.txt").is_file():
        raise PrepareError(f"the interpreter at {base_prefix} has no LICENSE.txt")
    print(f"Python {python_version} at {base_prefix}: LICENSE.txt is there")
    work_dir.mkdir(parents=True, exist_ok=True)
    result = {ISCC_VARIABLE: str(_inno_setup(work_dir, fetch, run))}
    docs = _python_docs(base_prefix, work_dir, fetch)
    if docs is not None:
        result[DOCS_VARIABLE] = str(docs)
    return result


# --- the real world (replaced in the tests) -----------------------------------------------------

def fetch_url(url, dest_path):
    if not url.startswith("https://"):
        raise PrepareError(f"refusing to fetch {url}: not https")
    with urllib.request.urlopen(url, timeout=DOWNLOAD_LIMIT) as response, open(dest_path, "wb") as out:
        shutil.copyfileobj(response, out)


def run_program(command):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, timeout=INSTALLER_LIMIT, check=False).returncode
    except subprocess.TimeoutExpired:
        raise PrepareError(f"{Path(command[0]).name} did not end within {INSTALLER_LIMIT} s") from None


def interpreter():
    """(base folder, version) of the interpreter running this script."""
    return sys.base_prefix, platform.python_version()


# --- the command line ---------------------------------------------------------------------------

def _append_env(path, variables):
    lines = []
    for name, value in variables.items():
        if "\n" in value or "\r" in value:
            raise PrepareError(f"{name} would hold a line break")
        lines.append(f"{name}={value}\n")
    with open(path, "a", encoding="utf-8", newline="") as file:
        file.write("".join(lines))
    for name in variables:
        print(f"GITHUB_ENV: {name} set")


def main(argv=None, environ=None):
    parser = argparse.ArgumentParser(prog="prepare_runner.py",
                                     description="Prepares a Windows runner for build.py.")
    parser.add_argument("--tag", help="the tag being released; must be v + __version__")
    parser.add_argument("--work-dir", help="where to download and install (default: RUNNER_TEMP)")
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        if args.tag is not None:
            check_tag(args.tag, (REPO / "leanrgbcontrol" / "__init__.py").read_text(encoding="utf-8"))
            print(f"tag {args.tag}: matches the version")
        env_file = environ.get("GITHUB_ENV")
        if not env_file:
            raise PrepareError("GITHUB_ENV is not set: nowhere to write the variables")
        base_prefix, python_version = interpreter()
        variables = prepare(environ, args.work_dir, REPO, base_prefix, python_version, fetch_url, run_program)
        _append_env(env_file, variables)
    except (PrepareError, OSError, zipfile.BadZipFile) as error:
        print(f"prepare_runner.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

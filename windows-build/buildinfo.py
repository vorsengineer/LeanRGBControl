"""Plain data for the Windows release, read by the spec file, build.py and the tests.

Standard library only, and never imports the app: the spec and the build script load this file by
its path. The two executable names and PROJECT_URL repeat names.WINDOW_EXE, names.CONSOLE_EXE and
names.PROJECT_URL; tests pin them equal.
"""
import re
from collections import namedtuple

APP_NAME = "LeanRGBControl"
WINDOW_EXE = "LeanRGBControl.exe"            # windowed: tray, window, Start menu, Start with Windows
CONSOLE_EXE = "LeanRGBControl-cli.exe"       # console: list, set, release, hold, apply
PROJECT_URL = "https://github.com/vorsengineer/LeanRGBControl"   # the setup's links

# Never collected into the release: the developer tools and the tests. build.py checks the built
# folder and archives instead of trusting this list.
EXCLUDES = ("leanrgbcontrol.onboard", "leanrgbcontrol.storetrial", "tests", "pytest", "_pytest")

# Shipped as plain .py files in _internal, so that a user can put a modified copy in their place
# (pystray is under the LGPLv3).
PLAIN_FILE_PACKAGES = ("pystray",)

# The installer refuses a folder longer than MAX_INSTALL_DIR; build.py refuses a file whose path in
# the folder is longer than MAX_RELATIVE_PATH. Together every file stays under 260 characters.
MAX_INSTALL_DIR = 150
MAX_RELATIVE_PATH = 100

ISCC_VERSION = "6.7.4"                       # the Inno Setup compiler build.py accepts

# What prepare_runner.py fetches for a release build on a fresh runner, each refused unless its
# SHA-256 is the one written here. Inno Setup's is the one on its maker's release page; python.org
# publishes none for the documentation, so its value is that of a download whose license.html names
# this version and holds the section on incorporated software (build.py checks both again).
RELEASE_PYTHON = "3.13.17"                   # the interpreter of a release build
INNO_SETUP_URL = f"https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-{ISCC_VERSION}.exe"
INNO_SETUP_SHA256 = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
PYTHON_DOCS_URL = (f"https://www.python.org/ftp/python/doc/{RELEASE_PYTHON}/"
                   f"python-{RELEASE_PYTHON}-docs-html.zip")
PYTHON_DOCS_SHA256 = "b8ec5076ce53b54683c8f63d1fe184e235c8d627d4dbb4eb3ba2147809bc8f00"
PYTHON_DOCS_PAGE = f"python-{RELEASE_PYTHON}-docs-html/license.html"   # inside that zip

# One entry per component whose licence the release must carry.
#   name     distribution name (or python, tcl-tk, pyinstaller, hidapi-c-library)
#   version  the pinned version, equal to requirements-build.txt; None where the build's own
#            interpreter decides
#   modules  top-level module names in the built folder and archives that belong to it
#            (shell-style patterns allowed)
#   files    licence files copied into THIRD-PARTY-NOTICES.txt: relative to the distribution's
#            .dist-info folder; for python relative to the interpreter's base folder; a path that
#            starts with windows-build/ relative to the repository
#   licence  the licence it is used under (SPDX form where one exists)
Notice = namedtuple("Notice", "name version modules files licence")

PYTHON_LICENSE_PAGE = "Doc/html/license.html"
PYTHON_DOC_SECTION = "Licenses and Acknowledgements for Incorporated Software"

NOTICES = (
    Notice("pystray", "0.19.5", ("pystray",), ("COPYING.LGPL", "COPYING"), "LGPL-3.0-only"),
    Notice("six", "1.17.0", ("six",), ("LICENSE",), "MIT"),
    Notice("pillow", "13.0.0", ("PIL",), ("licenses/LICENSE",), "MIT-CMU"),
    Notice("hidapi", "0.15.0", ("hid",), ("licenses/LICENSE.txt", "licenses/LICENSE-bsd.txt"), "BSD"),
    # The C library compiled into the hid extension; the wheel does not carry its notice.
    Notice("hidapi-c-library", "0.15.0", (), ("windows-build/licenses/hidapi-c-library.txt",), "BSD"),
    # The interpreter's own licence file, and the section of its documentation on the code built
    # into python313.dll.
    Notice("python", None, (), ("LICENSE.txt", PYTHON_LICENSE_PAGE), "PSF-2.0"),
    # Tcl and Tk: their licence texts are inside Python's LICENSE.txt.
    Notice("tcl-tk", None, (), (), "TCL"),
    # The bootloader and its loader modules are under the bootloader exception. The start-up
    # scripts in both programs (run-time hooks, pyi_rth*) are under the Apache License 2.0, which
    # asks that a copy of the licence goes with them: PyInstaller's licence file holds both.
    Notice("pyinstaller", "6.22.3", ("pyimod*", "pyi_rth*", "pyiboot*", "_pyi_rth*"), ("licenses/COPYING.txt",),
           "GPL-2.0-or-later WITH Bootloader-exception AND Apache-2.0"),
)

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

_VERSION_INFO = """\
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={numbers},
    prodvers={numbers},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', {company}),
        StringStruct('FileDescription', {description}),
        StringStruct('FileVersion', {file_version}),
        StringStruct('LegalCopyright', {copyright}),
        StringStruct('OriginalFilename', {exe}),
        StringStruct('ProductName', {product}),
        StringStruct('ProductVersion', {version}),
      ]),
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])]),
  ],
)
"""


def check_version(version):
    """The version as three numbers, or ValueError."""
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError(f"the version must be three numbers, like 1.0.0, not {version!r}")
    return version


def version_info_text(version, exe_name, description):
    """The text of a PyInstaller version resource (VSVersionInfo) for one executable.

    Names the project only: no person, no company of a person.
    """
    check_version(version)
    numbers = tuple(int(part) for part in version.split(".")) + (0,)
    return _VERSION_INFO.format(
        numbers=repr(numbers),
        company=repr(APP_NAME),
        description=repr(description),
        file_version=repr(".".join(str(n) for n in numbers)),
        copyright=repr(f"Copyright (c) 2026 The {APP_NAME} contributors"),
        exe=repr(exe_name),
        product=repr(APP_NAME),
        version=repr(version),
    )

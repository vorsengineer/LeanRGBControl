# PyInstaller spec of the Windows release: two programs in one folder, LeanRGBControl\.
#
# Run only by build.py, which sets LEANRGBCONTROL_VERSION_DIR to the folder holding the two
# version-resource files it wrote. PyInstaller provides SPECPATH (this folder), Analysis, PYZ, EXE
# and COLLECT.
import importlib.util
import os

_spec = importlib.util.spec_from_file_location("lrc_buildinfo", os.path.join(SPECPATH, "buildinfo.py"))
buildinfo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(buildinfo)

ROOT = os.path.dirname(SPECPATH)
VERSION_DIR = os.environ["LEANRGBCONTROL_VERSION_DIR"]

window = Analysis(
    [os.path.join(SPECPATH, "entry_window.py")],
    pathex=[ROOT],
    hiddenimports=[],
    excludes=list(buildinfo.EXCLUDES),
    module_collection_mode={name: "py" for name in buildinfo.PLAIN_FILE_PACKAGES},
    noarchive=False,
)
console = Analysis(
    [os.path.join(SPECPATH, "entry_console.py")],
    pathex=[ROOT],
    hiddenimports=[],
    excludes=list(buildinfo.EXCLUDES),
    module_collection_mode={name: "py" for name in buildinfo.PLAIN_FILE_PACKAGES},
    noarchive=False,
)

window_pyz = PYZ(window.pure)
console_pyz = PYZ(console.pure)

window_exe = EXE(
    window_pyz,
    window.scripts,
    [],
    exclude_binaries=True,
    name=os.path.splitext(buildinfo.WINDOW_EXE)[0],
    console=False,
    upx=False,
    strip=False,
    icon=os.path.join(ROOT, "assets", "LeanRGBControl.ico"),
    version=os.path.join(VERSION_DIR, "version-window.txt"),
)
console_exe = EXE(
    console_pyz,
    console.scripts,
    [],
    exclude_binaries=True,
    name=os.path.splitext(buildinfo.CONSOLE_EXE)[0],
    console=True,
    upx=False,
    strip=False,
    icon=os.path.join(ROOT, "assets", "LeanRGBControl.ico"),
    version=os.path.join(VERSION_DIR, "version-console.txt"),
)

COLLECT(
    window_exe,
    window.binaries,
    window.datas,
    console_exe,
    console.binaries,
    console.datas,
    strip=False,
    upx=False,
    name="LeanRGBControl",
)

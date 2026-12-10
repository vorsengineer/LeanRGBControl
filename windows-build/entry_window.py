"""Entry of LeanRGBControl.exe, the windowed program. PyInstaller builds it; nothing else runs it.

Bytecode writing is turned off before the package is imported, so that no __pycache__ folder
appears beside the program.
"""
import sys
sys.dont_write_bytecode = True

from leanrgbcontrol.__main__ import main_window  # noqa: E402  (after the line above, on purpose)

sys.exit(main_window(sys.argv[1:]))

"""Start the LeanRGBControl tray app from source, without a console window (pythonw run-tray.pyw)."""
import sys
from leanrgbcontrol.__main__ import main
sys.exit(main(["tray", *sys.argv[1:]]))

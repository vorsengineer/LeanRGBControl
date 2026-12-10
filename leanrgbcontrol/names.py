"""Names shared by the app and its tools. Text only; imports nothing.

The instance and event names are read from here each time they are used, so tests can put
names of their own in.
"""
APP_NAME = "LeanRGBControl"
# The project's home on GitHub: releases, issues, the source.
PROJECT_URL = "https://github.com/vorsengineer/LeanRGBControl"
INSTANCE_MUTEX = r"Local\LeanRGBControl-instance"
SHOW_EVENT = r"Local\LeanRGBControl-show"
# Held for the life of the process by every start of either program of the Windows release, and
# from source by every command that reaches a device or the settings. It refuses nothing; the
# installer reads it.
COMMAND_MUTEX = r"Local\LeanRGBControl-command"
# The two executables of the Windows release, in one folder.
WINDOW_EXE = "LeanRGBControl.exe"
CONSOLE_EXE = "LeanRGBControl-cli.exe"

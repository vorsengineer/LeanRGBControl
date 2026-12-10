LeanRGBControl
==============

Static colours for Corsair RGB devices, from a tray app.

Starting
- Installed: click LeanRGBControl in the Start menu.
- From the zip: extract the whole zip into a folder that stays (Extract All),
  then double-click LeanRGBControl.exe in the extracted folder. Do not start it
  from inside the zip window.
- The tray icon appears near the clock. Click it to open the settings window.
  Close other RGB software first: two programs cannot drive the same devices.

Start with Windows
- Tick "Start with Windows" in the settings window or the tray menu. It stores
  one Run value, LeanRGBControl, for your account, naming LeanRGBControl.exe in
  this folder. Untick it before you move or delete the folder.
- Task Manager, Startup apps, can switch it off as well; switch it on there if
  the box is ticked but the app does not start when you sign in.

Settings and log
- Settings, the log and saved copies of keyboard effects are in
  %LOCALAPPDATA%\LeanRGBControl (config.json, LeanRGBControl.log).

The command-line program
- LeanRGBControl-cli.exe, in this folder, from a terminal:
    LeanRGBControl-cli.exe list            show the devices it finds
    LeanRGBControl-cli.exe set 004DFF      one colour for all devices
    LeanRGBControl-cli.exe release         hand the devices back to their own effects
    LeanRGBControl-cli.exe apply           apply the saved settings once
    LeanRGBControl-cli.exe hold            keep the colours, without the tray
    LeanRGBControl-cli.exe autostart on    start with Windows (off: no longer)
  Without a command it prints its help. While the tray app runs, use its
  window rather than set: the running app keeps sending its own colours. hold
  does not start while the tray app runs.

Uninstalling
- Installed: Settings, Apps, Installed apps, LeanRGBControl, Uninstall. It asks
  whether to delete your settings too; the answer No keeps them.
- From the zip: untick Start with Windows, Quit from the tray icon, then delete
  the folder.
- To give the devices their own effects back first: Quit from the tray icon
  (the running app would set its colours again), then run
  LeanRGBControl-cli.exe release.

Replacing pystray
- pystray (the tray icon library) is used under the GNU LGPL version 3. Its
  files are in _internal\pystray as plain .py files; you may put a modified
  pystray in their place. Keep a copy: an update of LeanRGBControl replaces the
  _internal folder. A replacement may need standard-library modules this build
  does not contain. See THIRD-PARTY-NOTICES.txt.

Licence
- LeanRGBControl is under the MIT licence (LICENSE.txt). The licences of the
  components it ships with are in THIRD-PARTY-NOTICES.txt.

Project page: https://github.com/vorsengineer/LeanRGBControl

# Changelog

All notable changes to this project are documented here.
The format follows Keep a Changelog 1.1.0, and the project uses Semantic Versioning.

## [1.0.0] - 2026-12-10

First public version. Earlier versions were private.

### Added
- A tray app with a settings window: one colour for all devices or a colour per device, overall and per-device brightness, presets, and Off and Onboard effects modes.
- Supported devices: the K100 RGB AIR keyboard and the Ironclaw RGB Wireless mouse by cable, devices connected through the Slipstream wireless receiver, the MM800 RGB Polaris mousepad, the Lighting Node PRO and the iCUE LT100 Smart Lighting Tower.
- A keep-alive, and the colours applied again after the PC sleeps, a device reconnects or a wireless device wakes.
- **Store**: keeps a colour in the device's own memory, shown when the app is not running. On the Lighting Node PRO and the LT100; on the K100 RGB AIR by cable and with firmware 5.13.81 only.
- **Start with Windows**, as one per-user Run entry.
- A headless `hold` mode and one-shot commands (`set`, `list`, `release`, `apply`).
- Windows installer and zip: a per-user setup (no administrator rights, a Start menu entry, an uninstaller that asks before deleting the settings folder) and the same program folder as a zip, with `SHA256SUMS.txt`. Not signed.
- Two programs in the release folder: `LeanRGBControl.exe` for the tray app and `LeanRGBControl-cli.exe` for the commands, which prints its help when started without one.
- The commands `apply` (apply the settings once) and `autostart on|off` (Start with Windows from the command line), and `--self-check`, which checks that everything the tray app needs loads and touches no device.
- `THIRD-PARTY-NOTICES.txt` in the release folder with the licences of the components it ships with; pystray as plain files that can be replaced.
- Settings, log and copies of replaced keyboard effects in `%LOCALAPPDATA%\LeanRGBControl`, and `config.example.json` as a starting point.
- For developers: a read-only survey tool (`python -m leanrgbcontrol.onboard`), a store trial tool for the K100 RGB AIR (`python -m leanrgbcontrol.storetrial`), and tests, including golden recordings that pin the bytes sent to every supported device.

[1.0.0]: https://github.com/vorsengineer/LeanRGBControl/releases/tag/v1.0.0

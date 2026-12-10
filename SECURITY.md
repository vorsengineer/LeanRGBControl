# Security

## Reporting a problem

Report a security problem privately, through GitHub's private vulnerability reporting:
<https://github.com/vorsengineer/LeanRGBControl/security/advisories/new>. Do not open a public issue for it.

Say which version you use (the setup, the zip or the source), what you did, and what happened.

## Which versions get fixes

Only the newest release. A fix comes as a new release; update to it.

## What the app does and does not do

- It needs no administrator rights. The setup installs it for your own account only.
- It installs no service and no driver. It talks to the devices over plain HID.
- It writes a device's own memory only when you click **Store**, **Restore rainbow effect** or **Restore factory effect** (or **Yes** to replace an effect from other software), at most once per click. It never writes key assignments, macros, firmware or pairing settings. A separate developer command, not part of the app and not in the setup or the zip, can write the stored lighting effect of a K100 RGB AIR connected by cable.
- It keeps its settings, its log and saved copies of keyboard effects in `%LOCALAPPDATA%\LeanRGBControl`. With **Start with Windows** ticked, it adds one Run value for your account.

The README's [Safety](README.md#safety) section has the details.

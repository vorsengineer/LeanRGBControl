# LeanRGBControl

A small Windows tray app that sets **static colours** on Corsair RGB devices, with no vendor software running. You can use one colour for everything or a colour per device, with brightness, presets, and Off and Onboard effects modes. Control it from a tray icon and a small settings window. It talks to the devices directly over HID.

What it uses on your PC:
- Memory: about 37 MB as a tray app, about 18 MB headless (`hold`).
- No background service and no driver.
- One per-user Run entry in the registry, only while **Start with Windows** is on.
- Installed with the setup: the folder `%LOCALAPPDATA%\Programs\LeanRGBControl`, one Start menu entry and its entry in **Installed apps**, all for your own account only. The setup needs no administrator rights.

Current version: **1.0.0**. See [CHANGELOG.md](CHANGELOG.md).

---

## Supported devices

| Device | USB ID | Protocol | Status | Can store |
|---|---|---|---|---|
| K100 RGB AIR keyboard, cabled | `1B1C:1BAB` | Bragi | tested | yes, by cable, firmware 5.13.81 (see [K100 RGB AIR keyboard](#k100-rgb-air-keyboard)) |
| Ironclaw RGB Wireless mouse, cabled | `1B1C:1B4C` | Bragi | tested | not yet |
| Devices connected through the Slipstream wireless receiver | `1B1C:1BA6` | Bragi via receiver | tested with the K100 RGB AIR (Ironclaw untested); used only when a device is unplugged from its cable | K100 RGB AIR: connect the cable; Ironclaw: not yet |
| MM800 RGB Polaris mousepad | `1B1C:1B3B` | legacy peripheral | tested (write-only device, so no confirmation) | no (it has no memory for lighting) |
| Lighting Node PRO | `1B1C:0C0B` | legacy lighting hub | tested | yes |
| iCUE LT100 Smart Lighting Tower | `1B1C:0C23` | legacy lighting hub | tested | yes |

*Can store* means the app can save a colour in the device itself, so the device shows it when the app is not running. See [Storing lighting on a device](#storing-lighting-on-a-device).

Other Corsair devices aren't detected. Adding one is usually a small change; see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#adding-a-device).

---

## Installation

> **Close other RGB software first** (SignalRGB, iCUE, OpenRGB, Armoury Crate lighting). Two programs driving the same device fight over it, and the colours flicker or reset.

There are three ways to get the app: the setup, the zip, or the source. All three keep the settings and the log in the same folder, `%LOCALAPPDATA%\LeanRGBControl` (see [Configuration](#configuration-configjson)). Use one of them at a time: only one copy of the app runs at once.

### Download

Requirements: Windows 10 or 11, 64-bit. Python is not needed; it is inside the program's folder.

[The project's release page](https://github.com/vorsengineer/LeanRGBControl/releases) has four files:

| File | What it is |
|---|---|
| `LeanRGBControl-1.0.0-setup.exe` | The setup. It installs the app for your own account. |
| `LeanRGBControl-1.0.0-win64.zip` | The same program folder as a zip, for any folder you choose. Nothing is installed. |
| `SHA256SUMS.txt` | The SHA-256 of the setup and the zip. |
| `build-info.txt` | What the release was built from, and the SHA-256 of every file in the program's folder. |

**Check the download first.** Open PowerShell in your Downloads folder and run, for the file you downloaded:

```powershell
Get-FileHash .\LeanRGBControl-1.0.0-setup.exe
```

Compare the long `Hash` it prints with the line for that file in `SHA256SUMS.txt` (upper or lower case does not matter). If they differ, the file is not the one that was published: delete it and download it again. Both files come from the same page, so a match shows the download is complete and unchanged, not who made it.

**This version is not signed.** Windows treats a program without a signature more carefully:

- **SmartScreen.** When you start the setup, or `LeanRGBControl.exe` from the zip, Windows may show **Windows protected your PC**. Click **More info**, then **Run anyway**. Do this only for a file whose SHA-256 you have checked.
- **Smart App Control.** Where Smart App Control is **On**, Windows blocks this unsigned version of LeanRGBControl, and there is no way to allow a single app. You can see the setting in **Windows Security**, **App & browser control**, **Smart App Control settings**. Turning Smart App Control off lowers the protection for every program on the PC, and on some versions of Windows it cannot be turned on again without reinstalling Windows. Whether to do that is your own choice; this project does not advise it. In **Evaluation** mode and when it is **Off**, Smart App Control does not block the app.

An antivirus program may also warn about a new program it has not seen before. The project does not add exclusions for you and does not ask you to.

#### With the setup

1. Double-click `LeanRGBControl-1.0.0-setup.exe` (a plain double-click, not **Run as administrator**: the setup refuses to run as administrator, because it installs for your own account).
2. The setup offers **Start LeanRGBControl when I sign in to Windows**, ticked. Untick it if you do not want that. Click **Next**, then **Install**.
3. On the last page, **Start LeanRGBControl now** is ticked. Click **Finish**. The tray icon appears near the clock, and the settings window opens.

The program goes into `%LOCALAPPDATA%\Programs\LeanRGBControl`; the folder is fixed. The Start menu gets one entry, **LeanRGBControl**, which starts the tray app and opens its window. If the app already runs, the setup asks you to quit it first: `A copy of LeanRGBControl is running. Right-click its tray icon and click Quit (or wait for the command-line program to finish), then click OK.`

**Updating:** run the setup of the newer version the same way. It replaces the program's files in the same folder and keeps your settings. It does not ask about Start with Windows again and leaves that setting as it was.

#### With the zip

1. Right-click the zip and click **Extract All…**. Choose a folder where the app can stay, for example in your Documents, and click **Extract**. Do not start the app from inside the zip window. Started from there, it may not start at all; if it does, it runs from a temporary folder that Windows deletes later, and **Start with Windows** refuses with `Extract the zip first, then start LeanRGBControl from the extracted folder.`
2. In the extracted folder `LeanRGBControl`, double-click `LeanRGBControl.exe`. The tray icon appears and the settings window opens.
3. To start it each time you sign in, tick **Start with Windows** (see [Start with Windows](#start-with-windows)).

The folder also holds `LeanRGBControl-cli.exe` (see [Command line](#command-line)), `README.txt`, `LICENSE.txt`, `THIRD-PARTY-NOTICES.txt` and the folder `_internal` with everything the programs need. Keep them together.

### From source

Requirements: Windows 10/11 and Python 3.11+ (developed on 3.13). The app runs from its source folder.

1. Clone or download this repository, and put its folder where it can stay (the app runs from there). To clone it: `git clone https://github.com/vorsengineer/LeanRGBControl.git`
2. Open PowerShell in that folder and run:

```powershell
pip install -r requirements.txt          # hidapi, pystray, pillow
python -m leanrgbcontrol list            # check your devices are detected
pythonw run-tray.pyw                     # start the tray app, without a console window
```

3. To start it each time you log on, tick **Start with Windows** in the settings window or the tray menu (see [Start with Windows](#start-with-windows)).

---

## Using the app

### Tray icon
The tray icon is a keycap in your current colour, greyed out in Off or Onboard mode. **Double-click** it to open the settings window. **Right-click** it for:
- **Presets:** switch to a saved preset. Each shows its shared colour, `(per-device)` if it has its own colour per device, or `(unusable)` (greyed out) if its entry in `config.json` is broken. The active one is ticked.
- **Quick colours:** blue, red, green, white, purple, orange, cyan.
- **Open…**, **Off**, **Onboard effects**, **Start with Windows**, **Quit**.

### Settings window
| Area | What it does |
|---|---|
| **Preset** | Pick a saved preset. A preset stores the whole lighting setup: the shared colour, whether **Same colour** is on, the overall brightness, and each device's colour and brightness. A dot after the name (`Night red •`) means the preset has unsaved changes. **Save** writes the current setup into the selected preset, **Save as…** stores it under a new name (it asks before replacing an existing one), and **Delete** removes the selected preset. Picking the selected preset again undoes unsaved changes. |
| **All devices** | **Same colour for all devices** applies one colour everywhere. The swatch opens a colour picker, the hex field accepts `RRGGBB` (press Enter), and the **brightness** slider dims every device. The **0**, **50** and **100** buttons set the brightness in one click. |
| **Devices** | One row per detected device, with a colour swatch, hex value, device type and its own brightness slider with **0**, **50** and **100** buttons. With **Same colour** on, only the hex field is locked; each device's brightness stays adjustable. Picking a colour for a single device turns **Same colour** off, and every device starts from the shared colour. A device that can store has a **Store** button at the end of its row (the K100 RGB AIR on the wireless receiver has one too; it asks you to connect the cable); see [Storing lighting on a device](#storing-lighting-on-a-device). |
| **Colour / Off / Onboard effects** | *Colour* uses your colours, *Off* turns the LEDs off (black), and *Onboard effects* hands control back to each device's built-in lighting (e.g. the keyboard's rainbow). On a lighting hub or a K100 RGB AIR you have stored a colour on, that is the stored colour. |
| **Start with Windows** | Turns the app's Run entry on or off, so Windows starts the tray app when you log on. See [Start with Windows](#start-with-windows). |
| **Close** | Hides the window. The app keeps running in the tray. |

Every change is **sent to the devices instantly** and saved to `config.json`, so there's no Apply button. The status bar shows the device count, the current state and whether the keep-alive is running.

Starting the app a second time just opens the window of the copy that's already running. If that copy has no window to open (a `hold` in a console, one of the developer tools, or a copy that is still starting), a box says `LeanRGBControl, or one of its tools, is already running. Stop it first.` and nothing else starts. If the app cannot check whether another copy runs, it says so and does not start.

### Start with Windows
Ticking **Start with Windows** (in the settings window or the tray menu) writes one value, `LeanRGBControl`, under `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`. Windows runs the command in it when you log on. Unticking it deletes the value. The app writes nothing else to the registry. (The setup's own uninstall entry is written by the setup, not by the app.)

The command starts this copy of the app, without opening its window:

- **Installed or from the zip:** `"<program folder>\LeanRGBControl.exe" tray`. For the installed program that is `"%LOCALAPPDATA%\Programs\LeanRGBControl\LeanRGBControl.exe" tray`, with the folder written out in full. The setup's **Start LeanRGBControl when I sign in to Windows** writes the same command, by running `LeanRGBControl.exe autostart on`. If `LeanRGBControl.exe` is not in the folder, the app says so and writes nothing. Started from inside a zip window, it refuses (see [With the zip](#with-the-zip)).
- **From source:** `pythonw.exe` from the folder of the Python that runs the app, with the full path of `run-tray.pyw` in the app's folder, in the form `"<Python folder>\pythonw.exe" "<app folder>\run-tray.pyw"`. If `pythonw.exe` or `run-tray.pyw` cannot be found, the app says so and writes nothing.

The box shows ticked only when the value holds this copy's command (upper and lower case aside). If you move the app's folder, or use another Python or another copy of the app, the box shows unticked: tick it again to write the new command. From the command line, `autostart on` and `autostart off` do the same as ticking and unticking (see [Command line](#command-line)).

If you turned LeanRGBControl off in Task Manager's **Startup apps** tab, turn it on there again (right-click it, **Enable**). Unticking and ticking the app's box does not undo that, and neither does the setup.

### Storing lighting on a device
When the app is not running (after you close it, on the login screen, while Windows starts), each device goes back to its own built-in effect, usually a rainbow. The two lighting hubs, the Lighting Node PRO and the LT100, can keep a colour in their own memory and show it instead while they have power. After the PC has been switched off, the LT100 still shows it; whether the Lighting Node PRO does is not yet known. The **Store** button puts the colour there.

The K100 RGB AIR keyboard has a Store button too, with its own menu and rules: see [K100 RGB AIR keyboard](#k100-rgb-air-keyboard) below. The rest of this section, up to that part, is about the two hubs.

- **Left-click Store** to store the colour the device is showing right now, with brightness applied.
- **Right-click Store** for a small menu: **Store current colour on device** (the same as a left click), **Restore rainbow effect**, and **About storing…**, which shows the explanation again.
- Store works in *Colour* and *Off* mode. It is greyed out in *Onboard effects* mode, because the app is not showing a colour of its own then.
- If the colour to store is black (*Off* mode, or a brightness of 0), the app asks first: the device would then stay dark whenever the app is not running, which can look like a fault.
- After a click the button is greyed out until the store has finished, so you never need to click twice. If the device is slow to answer, the status bar says it is still storing. The status bar then shows the result for a few seconds, for example `Stored #FF2000 on Lighting Node PRO`.
- After storing, the app puts the device back to the colour it is showing. If that does not work, the result in the status bar says so, and the app tries again by itself.

The first time you use Store, a short explanation appears. Click **OK** to go on, or **Cancel** to store nothing. In short:

- Store writes to the device's own memory.
- It replaces whatever is stored there now.
- The app cannot read back what a hub has stored. The only way to undo a store is to store something else. You can put a rainbow back with **Restore rainbow effect** in the right-click menu.
- A device's memory can only be written a limited number of times. Store once you are happy with a colour, not every time you change it.

After a store, the hub's row shows a note under its name, such as `stored: #FF2000` or `stored: rainbow`. This is what the app last stored on that hub, not a reading from the hub. A device you have never stored on shows no note. If a store fails partway, the note says `stored: unknown`, because the device may hold neither the old nor the new effect.

While the app runs, it keeps showing your colours as usual; storing does not change that. The stored colour shows when the app stops, and in *Onboard effects* mode.

What has been checked on real hardware so far:
- Both hubs show the stored colour with no software running.
- The LT100 keeps it when it loses power. Whether the Lighting Node PRO does is not yet known.
- Using the app normally leaves the stored colour alone.
- **Restore rainbow effect** brought the LT100 back to a rainbow that looked like the one it had before. It has not been tried on the Lighting Node PRO yet.
- On the LT100 the stored colour looked dimmer than the same colour while the app was running. Why is not yet known.

On the LT100, `lt100_brightness` applies to the stored colour too, as it does to every colour sent to it. The note on the row shows the colour before this scale, so with a scale of 0.5 the tower holds a dimmer version of the colour the note shows. The mouse and mousepad have no Store button.

#### K100 RGB AIR keyboard

The keyboard can keep one colour in its own memory and show it whenever the app is not running, also after being switched off. Click **Store** on its row: the app writes the colour the row shows, with brightness applied, into the keyboard's memory as a single static colour. It replaces the lighting effect stored there. Nothing else in the keyboard's memory is written: no key assignments, macros or other settings.

**What it was tried on.** Storing a colour this way has been tried by the developer on one K100 RGB AIR with firmware 5.13.81, connected by cable: first with a separate trial tool, then with this Store button (a store, the factory effect written back, and a second store; the app read each one back as stored). The keyboard showed the stored colour by itself after being switched off and on, on the wireless receiver and on the cable, and went back to its factory effect when that was written back. The app takes over the keyboard's lighting again straight after a store; the stores still read back as written. It has not been tried on another keyboard or with another firmware.

**Before you store:**
- Close other RGB software first (the programs named under [Installation](#installation)). The app refuses to store while it finds one of them running, and says which. It cannot know every such program, so close anything else that controls the keyboard's lighting too. If the keyboard sends something the app did not ask for (usually because another program is using it), the app stops before writing; if it has already written, it says it could not check the result.
- Store works only while the keyboard is connected with its USB cable. On the wireless receiver its row still has a Store button, but a click only shows `Connect the K100 RGB AIR by its USB cable to store on it. Nothing was written.`
- It works only with firmware 5.13.81. On any other firmware the app says so and writes nothing, for example `Could not store on K100 RGB AIR: firmware 5.13.81 needed, this keyboard has 5.13.82. Nothing was written`.
- Store writes the keyboard's memory, and memory can be written a limited number of times: store when you are happy with a colour. If the keyboard already holds exactly that colour, the app writes nothing and says `K100 RGB AIR already holds #RRGGBB; nothing written`.

**After a store, wait 30 seconds before unplugging the keyboard or switching it off.** The status bar says so (`Stored #FFFF00 on K100 RGB AIR · wait 30 seconds before unplugging it or switching it off`), the row adds `keep connected for 30 s`, and Store stays greyed out for those 30 seconds. A store should take about a second. While the app runs it shows your colours on the keyboard as usual, straight after a store too; the stored colour shows when the app is not running. After **Quit** the keyboard first keeps the last colour the app sent, and goes back to what it has stored by itself a little later (within a few minutes when this was tried, on the wireless receiver); switching it off and on shows the stored colour at once.

**The menu.** Right-click **Store** on the keyboard's row for:
- **Store current colour on keyboard**: the same as a left click.
- **Restore factory effect**: writes the keyboard's factory effect back. This is how you undo a store.
- **Read what is stored**: reads what the keyboard holds and shows it, for example `K100 RGB AIR holds #FFFF00`. It never writes.
- **About storing on the keyboard…**: shows the explanation again.

The first time you use Store or Restore factory effect, the keyboard's own explanation appears. Click **OK** to go on, or **Cancel** to write nothing. It says:

> Store writes the colour into the keyboard's own memory, so it shows it whenever this app is not running.
>
> • Close other RGB software first.
> • It works only while the keyboard is connected by its USB cable.
> • It replaces the lighting effect stored on the keyboard.
> • Keep the keyboard connected and switched on for 30 seconds after a store.
> • The memory can be written a limited number of times. Store when the colour is settled.
> • To undo, right-click Store and choose "Restore factory effect".

As for the hubs, Store is greyed out in *Onboard effects* mode, and the app asks first before storing black.

**The note under the name** is what the app last read from the keyboard: `stored: #004DFF` (a single static colour), `stored: factory effect`, `stored: other effect` (an effect stored by other software), `stored: unrecognised effect`, or `stored: unknown` when the app could not check what the keyboard holds after writing to it, or got no answer. Before every store the app reads what the keyboard holds, twice, and after a write it reads it back. **Read what is stored** reads it again without writing.

**What the app can replace.** The keyboard's factory effect, a single static colour, and an effect stored by other software that has the same size and lists the same LEDs as the factory effect. For an effect from other software the app writes nothing at first and asks:

> The keyboard holds an effect this app did not store (fingerprint 1a2b3c4d). Replace it with the colour the row shows? The app cannot put it back. A copy is saved in <folder> first.

(for **Restore factory effect**: `Replace it with the factory effect?`). **Yes** saves a copy of the old effect as `keyboard-effect-YYYYMMDD-HHMMSS.bin` in `%LOCALAPPDATA%\LeanRGBControl` and then stores; the app has no command to write that copy back. **No** writes nothing. If the keyboard's effect has changed by the time you click Yes, the app writes nothing; if it is still an effect from other software, it asks again, starting with `The keyboard's effect changed since you confirmed.` For the contents the app can replace, the way back is **Store** again or **Restore factory effect**.

**What the app refuses, and why.** Each of these writes nothing and shows `Could not store on K100 RGB AIR: <reason>. Nothing was written`. **Read what is stored** is refused for the same reasons and then says `Could not read what is stored on K100 RGB AIR: <reason>`.
- `firmware 5.13.81 needed, this keyboard has X.Y.Z`: storing was only tried on that firmware.
- `close other RGB software first (found: …)`, or `could not check for other RGB software`: another program talking to the keyboard during a store could change what the app checked before writing.
- `another program is talking to the keyboard`: during the store the keyboard sent something the app had not asked for, usually because another program is using it.
- `more than one K100 RGB AIR is connected`: the app stores on one keyboard only.
- `wait 30 seconds after a store before storing again`: two stores within 30 seconds were never tried. The window greys **Store** for that time; this refusal holds if a request reaches the app anyway. **Read what is stored** is not held back by it.
- `it holds an effect of a kind this app cannot replace`, `its stored effect has an unexpected size` or `its profile is set up differently`: the keyboard holds something other than what was tried; writing over it is not proven safe.
- `the keyboard did not answer`, or another reason saying the keyboard did not do what was expected: try again; if it keeps happening, switch the keyboard off and on.
- `could not save a copy of the keyboard's effect`: check that the folder `%LOCALAPPDATA%\LeanRGBControl` exists and the disk is not full, then try again.
- `internal error`: something went wrong inside the app; check the log `%LOCALAPPDATA%\LeanRGBControl\LeanRGBControl.log`, and use **Read what is stored** before you try again.
- `this keyboard's USB connection is not the one this app knows`: storing was only tried with the keyboard's own cable connection; nothing was written.

**Anything else stored on the keyboard is refused, and the app cannot change or undo it.** The keyboard's own factory reset (hold ESC while switching it on; see the maker's instructions for your keyboard) brings the factory effect back, but it erases every profile stored on the keyboard, may clear its pairing with the wireless receiver, and has not been tried by this project.

**If a store goes wrong.** If the status bar says `Could not check what K100 RGB AIR holds now. See the README, section K100 RGB AIR keyboard` or `K100 RGB AIR now holds something other than what was sent. See the README, section K100 RGB AIR keyboard`: keep the cable in, use **Read what is stored**, then **Store** or **Restore factory effect**. If it says `K100 RGB AIR now holds #RRGGBB, but did not report the store as done. Use Read what is stored to check`, `K100 RGB AIR refused the store; nothing changed` or `K100 RGB AIR did not take the store; nothing changed`: use **Read what is stored** to see what the keyboard holds, then decide whether to store again. In each of these cases a packet was sent, so the status bar also asks you to wait 30 seconds. If the keyboard does not answer, switch it off and on, then try again. If you quit the app during a store, it stops quickly when nothing has been written yet; once the colour has been sent, the app may take up to about 70 seconds to close, because it finishes checking the keyboard and hands it back first, and the window does not respond meanwhile.

### Command line

**Installed or from the zip,** the commands run in `LeanRGBControl-cli.exe`, the command-line program in the same folder as `LeanRGBControl.exe`. Open PowerShell in that folder; for the installed program:

```powershell
cd "$env:LOCALAPPDATA\Programs\LeanRGBControl"
```

```
.\LeanRGBControl-cli.exe list            # detected devices and their config keys
.\LeanRGBControl-cli.exe apply           # apply config.json once and exit
.\LeanRGBControl-cli.exe set 004DFF      # one colour for all devices, saved to config.json
.\LeanRGBControl-cli.exe release         # hand all devices back to their onboard effects
.\LeanRGBControl-cli.exe hold            # headless: apply config.json, keep devices alive, no UI
.\LeanRGBControl-cli.exe autostart on    # Start with Windows on (off: delete the Run entry)
.\LeanRGBControl-cli.exe --version
.\LeanRGBControl-cli.exe -v <command>    # verbose, as below
```

Started without a command (also by a double-click), `LeanRGBControl-cli.exe` prints its help and exits; it drives no device. It does not run the tray app: it says `Use LeanRGBControl.exe for the tray app.` `LeanRGBControl.exe` has no console. Started without a command it runs the tray app and opens the window; given one of the commands above but `autostart` and `--version`, it shows `This command runs in LeanRGBControl-cli.exe, in the same folder.` and does nothing else.

**From source:**

```
pythonw run-tray.pyw [--show]           # tray app without a console window (Start with Windows runs this)
python -m leanrgbcontrol tray [--show]  # the same, from a console
python -m leanrgbcontrol hold           # headless: apply config.json, keep devices alive, no UI
python -m leanrgbcontrol                # apply config.json once and exit
python -m leanrgbcontrol apply          # the same
python -m leanrgbcontrol set 004DFF     # one colour for all devices, saved to config.json
python -m leanrgbcontrol list           # detected devices and their config keys
python -m leanrgbcontrol release        # hand all devices back to their onboard effects
python -m leanrgbcontrol autostart on   # Start with Windows on (off: delete the Run entry)
python -m leanrgbcontrol --version
python -m leanrgbcontrol -v <command>   # verbose: print the packets sent and received (apply once, set,
                                        # list, release); tray and hold log at INFO to the log file instead
```

While the tray app is running, use its window rather than `set`. The running app keeps sending its own colours. `hold` does not start while the tray app, another `hold` or one of the developer tools runs; it prints why and exits.

---

## Configuration (`config.json`)

The settings file is `%LOCALAPPDATA%\LeanRGBControl\config.json`. The log and the copies of replaced keyboard effects are in the same folder. The app makes the folder and the file the first time you change something; until then it uses the defaults. Editing the file by hand is optional. Anything missing falls back to the defaults.

To start from the example instead, copy `config.example.json` from the repository to `%LOCALAPPDATA%\LeanRGBControl\config.json` while the app is not running. If the app finds a settings file it cannot read, it uses the defaults and, on the first save, moves that file aside as `config.unreadable.json` instead of writing over it.

```json
{
  "color": "004DFF",
  "sync": true,
  "brightness": 100,
  "mode": "colour",
  "devices": {
    "k100air": { "color": "004DFF", "brightness": 100 },
    "lt100":   { "color": "FF2000", "brightness": 60 }
  },
  "presets": {
    "Work blue": "004DFF",
    "Night red": {
      "color": "FF2000", "sync": true, "brightness": 80,
      "devices": { "k100air": { "color": "FF2000", "brightness": 60 } }
    }
  },
  "active_preset": "Work blue",
  "lighting_node_pro_leds": [120, 120],
  "lt100_leds": 108,
  "lt100_brightness": 0.5
}
```

| Key | Default | Meaning |
|---|---|---|
| `color` | `004DFF` | Shared colour, used for every device while `sync` is true |
| `sync` | `true` | `true` gives all devices `color`; `false` uses the per-device colours |
| `brightness` | `100` | Global brightness, percent. Multiplied with each device's brightness. |
| `mode` | `colour` | `colour`, `off` or `onboard` |
| `devices` | `{}` | Per-device settings, keyed by the names shown by `list` (`k100air`, `ironclaw`, `mm800`, `lnp`, `lt100`). `list` shows a device on the wireless receiver with a `-wl` suffix, but it uses the same settings as on its cable (`k100air-wl` uses `k100air`). |
| `presets`, `active_preset` | 4 built-ins | Preset name → either a colour (`"004DFF"`: loading it sets the shared colour, turns **Same colour** on and leaves brightness alone) or a whole setup as in the example above, which **Save** and **Save as…** write. `active_preset` is the selected preset's name. |
| `lighting_node_pro_leds` | `[120, 120]` | LEDs on channels 1 and 2 (max 204). A count above the LEDs actually attached has caused no trouble; a lower count leaves the remaining LEDs dark. |
| `lt100_leds` | `108` | LEDs across the LT100 towers |
| `lt100_brightness` | `0.5` | Output scale for the LT100: every colour value sent to it is multiplied by this, a conservative default. Set it to `1.0` for full brightness. |
| `stored` | absent | The row notes, keyed like `devices`. For a hub: what the app last stored there, `"RRGGBB"`, `"rainbow"` or `"unknown"`, not read from the device. For the keyboard (`k100air`): what the app last read from it, `"RRGGBB"`, `"factory"`, `"other"`, `"unrecognised"` or `"unknown"`. The app writes it after each store or read and shows it as the row's note. |
| `store_explained` | absent | `true` once you clicked **OK** in the explanation shown the first time you use Store on a hub. |
| `keyboard_store_explained` | absent | `true` once you clicked **OK** in the keyboard's own explanation, shown the first time you use Store or Restore factory effect on the keyboard. |

Brightness is applied by scaling the colour values, so 50% of `FF2000` is sent as `7F1000`.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| A device shows a rainbow or its own effect again | Another RGB program is running, or the app isn't running (check the tray). The app re-applies the colour within 5 s of a device reverting. A wireless keyboard or mouse that wakes from sleep shows its own effect for up to about 10 s before the app's colour returns. |
| `list` shows nothing, or a device is missing | Check it's plugged in and that no other RGB software holds it. Wireless devices are only found through the receiver when their cable is unplugged. |
| Colours are wrong after sleep or after re-plugging | They should come back within ~10 s. If not, use **Quit** in the tray, then start the app again (**LeanRGBControl** in the Start menu, `LeanRGBControl.exe` in the zip's folder, or `pythonw run-tray.pyw` in the source folder). |
| **Windows protected your PC** when you start the setup or the program | The release is not signed. Check the file's SHA-256, then click **More info** and **Run anyway**. See [Download](#download). |
| Windows blocks the program and offers no way to run it | Smart App Control may be **On**. See [Download](#download). |
| The setup says `Run the setup without 'Run as administrator'. LeanRGBControl installs for your own account.` | Start the setup with a plain double-click. |
| The setup or the uninstaller says `A copy of LeanRGBControl is running.` | Right-click the tray icon and click **Quit**, or wait for a command of `LeanRGBControl-cli.exe` (or a `hold`) to end, then click **OK**. |
| Ticking **Start with Windows** says `Extract the zip first, then start LeanRGBControl from the extracted folder.` | The app was started from inside the zip window. Extract the zip (see [With the zip](#with-the-zip)) and start `LeanRGBControl.exe` from the extracted folder. |
| A box says `LeanRGBControl, or one of its tools, is already running. Stop it first.` | Another copy runs without a window: a `hold` in a console, a developer tool, or a copy that is still starting. Stop it (Ctrl+C in its console), or wait a few seconds, then start the app again. |
| A box says `LeanRGBControl stopped because of an error.` | The box names the error and, below it, the log file. One cause is a settings file that another program has open or locked: close that program and start the app again. Otherwise look at the last lines of the log. |
| Ticking **Start with Windows** says the folder path is too long | Windows runs a start command of at most 260 characters. Move the app's folder to a shorter path, start the app from there, and tick the box again. |
| A wireless device won't take the colour | Re-plug the Slipstream receiver or wake the device (move the mouse or press a key). |
| The LT100 looks dimmer than the rest | `lt100_brightness` defaults to `0.5`. Set it to `1.0`. |
| Fans or strips only partly lit | Raise `lighting_node_pro_leds` for that channel. |
| A preset shows `(unusable)` in the tray menu | Its entry under `presets` in `config.json` is neither a valid colour nor a setup object with a valid `color`. Fix or remove it by hand. |
| **Store** on the K100 RGB AIR is greyed out | It stays greyed for 30 seconds after a store that wrote, while a request still waits for its answer, and in *Onboard effects* mode. |
| Store on the K100 RGB AIR says `close other RGB software first (found: …)` but nothing seems open | The named program still runs, perhaps only in the tray. Quit it there, or end it in Task Manager, then try again. |
| A keyboard store says `See the README, section K100 RGB AIR keyboard` | See [K100 RGB AIR keyboard](#k100-rgb-air-keyboard), "If a store goes wrong". |
| Anything else odd | Check the log: `%LOCALAPPDATA%\LeanRGBControl\LeanRGBControl.log` (detections, applies, keep-alive failures, re-applies). |
| Need to see the raw traffic | `.\LeanRGBControl-cli.exe -v apply`, or from source `python -m leanrgbcontrol -v` (stop the tray app first). |

If none of this helps, report the problem at https://github.com/vorsengineer/LeanRGBControl/issues. Report a security problem privately, as [SECURITY.md](SECURITY.md) says, not in a public issue.

---

## Uninstall

The folder `%LOCALAPPDATA%\LeanRGBControl` holds your settings, the log and the copies of keyboard effects the **Store** button saved. Such a copy may be the only one of an effect, so think before you delete the folder.

### Installed with the setup

1. Right-click the tray icon and click **Quit**.
2. Optional: hand the devices back to their onboard effects. In PowerShell:

```powershell
& "$env:LOCALAPPDATA\Programs\LeanRGBControl\LeanRGBControl-cli.exe" release
```

3. Open **Settings**, **Apps**, **Installed apps** (on Windows 10: **Apps & features**). Find **LeanRGBControl**, click **⋯** next to it (on Windows 10: click it), then **Uninstall**, and confirm.
4. The uninstaller asks `Also delete your settings, log and saved keyboard effects in %LOCALAPPDATA%\LeanRGBControl?`. **No** (the default) keeps that folder; **Yes** deletes it.

The uninstaller deletes the program's files and its Start menu entry. It also deletes the Run entry of **Start with Windows**, and Task Manager's on/off mark for it, but only when the entry starts the installed program; an entry that starts another copy, such as one from the zip, is left alone.

### From the zip or from source

1. Untick **Start with Windows** (in the settings window or the tray menu). This deletes the app's Run entry.
2. Right-click the tray icon and click **Quit**.
3. Optional: hand the devices back to their onboard effects. In PowerShell, in the app's folder:

```powershell
.\LeanRGBControl-cli.exe release        # from the zip
python -m leanrgbcontrol release        # from source
```

4. Delete the app's folder, and, if you want, the folder `%LOCALAPPDATA%\LeanRGBControl`.

Nothing else is installed: no service and no driver. If you deleted the app's folder before unticking **Start with Windows**, the Run entry is still there: open Registry Editor (press the Windows key, type `regedit`, press Enter), go to `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`, right-click the value `LeanRGBControl` and click **Delete**.

---

## Safety

Only lighting-related commands are sent: mode switch, colour data, brightness, ping and property reads, and, for the keyboard's Store and Read, opening and reading its stored lighting files. A lighting hub's stored effect is written only when you ask for it with **Store** or **Restore rainbow effect**, never on its own. Of the stored profile of a K100 RGB AIR, the app writes one file, the lighting effect the keyboard shows by itself, and only when you click **Store** or **Restore factory effect** (or **Yes** to replace an effect from other software), by cable, at most once per click; **Read what is stored** only reads. The app never writes key assignments, macros, firmware, DPI, polling rate, fan or pairing settings, and never writes the stored profile of a mouse. (A separate developer command, not part of the app and not in the setup or the zip, can write the stored lighting effect of a K100 RGB AIR connected by cable; see `docs/ARCHITECTURE.md`.) It uses plain HID only, with no SMBus or kernel drivers.

## Disclaimer

LeanRGBControl is an independent project. It is not made by, linked to or endorsed by the maker of the devices it supports; the device names are that maker's trademarks. The app writes a device's own memory only when you ask for it (see [Safety](#safety)). It comes with no warranty, under the MIT licence: see [LICENSE](LICENSE).

## Licence

LeanRGBControl is under the MIT licence: see [LICENSE](LICENSE) (in the program's folder: `LICENSE.txt`).

The setup and the zip also hold the components the app runs on: Python with Tcl/Tk, pystray, six, Pillow, hidapi, and the start-up code of PyInstaller. Each is under its own licence. `THIRD-PARTY-NOTICES.txt` in the program's folder lists them with their versions and holds their licence texts. From source, you install the libraries yourself with pip, each under its own licence.

**Replacing pystray.** pystray, the library that draws the tray icon, is used under the GNU Lesser General Public License, version 3. In the program's folder its files are in `_internal\pystray` as plain `.py` files, not built into the programs, and you may put a modified pystray in their place; the app then uses yours. Quit the app first. Keep a copy of your version: an update with the setup replaces the whole `_internal` folder, your pystray too. A replacement may need parts of Python's standard library that the release does not contain.

## Further reading

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how the code is organised, threading, adding a device, and building the Windows release
- [docs/PROTOCOLS.md](docs/PROTOCOLS.md): the USB protocols and their quirks
- [CHANGELOG.md](CHANGELOG.md): version history
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests, and what a change or a device report needs
- [SECURITY.md](SECURITY.md): how to report a security problem

## Credits

Protocol details were learned from publicly available community sources and confirmed on the devices marked tested above. The code is an independent implementation. See [docs/PROTOCOLS.md](docs/PROTOCOLS.md).

# Architecture

## Overview

```
 tray icon (pystray thread)          settings window (Tk main thread)
          │  menu clicks                        │  edits
          └─────────── root.after() ────────────┤
                                                 ▼
                                   App.changed(): save config.json (debounced 400 ms)
                                                 │  engine.apply(cfg)
                                                 ▼
                         Engine worker thread  (the only code that touches USB)
                           • applies the newest settings (older ones are dropped)
                           • runs store requests in queue order; outcomes go to their own queue
                           • every 5 s: keepalive() on every light that needs it
                           • re-detects + re-applies after sleep, a failed keepalive,
                             a change in the connected Corsair interfaces
                             or a change in a receiver's children
                                                 │
                     ┌───────────────────────────┴───────────────────────────┐
                     ▼ scan(cfg), receiver_children()                        ▼ set_color, keepalive, release
               discovery.py ───────────────── creates ─────────────────▶ lights.py
             (products from catalog.py)                      (BragiLight, HubLight, PadLight)
                                                                             │
                                                 ┌───────────────────────────┴─────────────┐
                                                 ▼                                         ▼
                                           wire_bragi.py, wire_hub.py,                  link.py ────▶ hidutil.py
                                           wire_pad.py: build packets,                  (pad, send,   (hidapi, report
                                           parse replies, no I/O                        read)         lengths)
```

## Modules (`leanrgbcontrol/`)

| Module | Responsibility |
|---|---|
| `__main__.py` | Command line: `tray`, `hold`, `set`, `list`, `release`, `apply` (and apply once with no command), `autostart on\|off`, `--version`, `--self-check`; `main(argv)` for source, and the two entries of the Windows release, `main_window(argv)` and `main_console(argv)` (see [Building the Windows release](#building-the-windows-release)) |
| `selfcheck.py` | `run(write)`: the self-check behind `--self-check`, one line per check (`ok   <name>` or `FAIL <name>: …`), exit code 0 when all pass. Takes no instance or command name, opens no device, sets up no log, writes nothing, opens no window. |
| `ui.py` | `App`: tkinter window, pystray tray icon, theme, all UI event handlers, including saving and loading presets through `presets.py` |
| `presets.py` | Preset values in both stored forms (a colour string, or an object with the whole setup): snapshot of the current setup, applying a preset to the config, whether the config matches a preset, the tray-menu label. Pure functions, no tkinter; an invalid value or field is skipped, never raised. |
| `engine.py` | `Engine` worker thread, `StoreRequest` (hub and keyboard stores, the keyboard's read), config load/save, `describe()` (key, label, subtitle of a light), `settings_key()` (a receiver child's `-wl` key shares the cable key's settings), `effective_colours()`, the log file |
| `discovery.py` | `scan(settings)`: matches the attached HID interfaces against the catalogue, asks the Slipstream receiver for its children, and returns a `Scan`: the lights in window-row order and, per receiver, a `ReceiverChildren` report of what it did with the children (see [Detecting again](#detecting-again)). `find_lights(settings)` returns `scan(settings).lights`. `receiver_children()` reads only each receiver's list of children, for the engine's change check. Reads the hub LED counts and the LT100 output scale from the settings. |
| `catalog.py` | Data only: one frozen `Product` record per supported product (config key, label, kind, protocol family, cable and receiver-child product IDs, HID interface match, LED count, device brightness, hub settings and defaults, `stored_effect`: true for the K100 RGB AIR only) |
| `lights.py` | One light class per protocol family: `BragiLight` (K100 AIR, Ironclaw, receiver children), `HubLight` (Lighting Node PRO, LT100), `PadLight` (MM800). They implement the driver interface below. `BragiLight.store_effect` hands a keyboard store to `k100_store.run_effect`. |
| `k100_effect.py` | The K100 RGB AIR's stored lighting effect (file `6D62`, 136 bytes): its constants, the four classes of content (factory, static, other effect, unrecognised), the row note for each, and the two images that may ever be written. Pure, no I/O. |
| `k100_store.py` | The keyboard's store, read and restore: `EffectSession`, the only code in the app that holds the raw HID device for a store and the only code path that can send command `06` to handle 1, and `run_effect()`, the whole sequence of one click. See [Storing on the K100 RGB AIR](#storing-on-the-k100-rgb-air). |
| `wire_bragi.py` | Packet builders and reply parsers for the modern peripheral protocol. Bytes in, bytes out; no I/O. |
| `wire_hub.py` | Packet builders for the lighting hub protocol, including the per-channel sequence that stores an effect in the hub's memory (`store_packets()`). No I/O. |
| `wire_pad.py` | Packet builders for the MM800 pad. No I/O. |
| `link.py` | `open_link(path, *, strict_writes)` and `HidLink`: one open HID interface. Pads every packet to the output report size, sends it, and reads one reply with a timeout. A fixed rule keeps it off stored files (see [Storing on the K100 RGB AIR](#storing-on-the-k100-rgb-air)). At DEBUG level it logs every packet sent and every reply read, first 16 bytes in hex; `-v` turns this on for the one-shot commands (apply once, `set`, `list`, `release`), while `tray` and `hold` log at INFO. |
| `hidutil.py` | HID enumeration and opening, report lengths via `HidP_GetCaps`, hex colour parsing |
| `icon.py` | App icon (tray, title bar, taskbar), and the `.ico` writer |
| `winutil.py` | Start with Windows (the Run entry, from source and from an executable), `single_instance()` and its refusal texts, the Windows message box, Windows theme, dark title bar, and `other_rgb_programs()`: which of a fixed list of other RGB programs are running, from the Windows process list (checked before a keyboard store). See [Start with Windows and single instance](#start-with-windows-and-single-instance). |
| `names.py` | The names a user or Windows sees and the instance names: `APP_NAME`, `PROJECT_URL` (the project's address), `INSTANCE_MUTEX`, `SHOW_EVENT`, `COMMAND_MUTEX`, and the two executables' names `WINDOW_EXE` and `CONSOLE_EXE`. Text only; imports nothing. The callers read the names each time they use them, so tests can put names of their own in. |
| `instance.py` | `create_mutex(name)`: creates a named mutex with a narrow security descriptor and answers `MADE` (with the handle), `EXISTS` or `FAILED`; `hold_mutex(name)`: the same descriptor, but keeps the handle whether the name was made or already existed, and gives `None` on failure; `close(handle)`. Imports nothing of the app (the callers pass the names), so the survey and the trial tool can use it without loading the tray app. |

The settings (`config.json`), the log (`LeanRGBControl.log`) and the copies a keyboard store saves all live in one folder, `%LOCALAPPDATA%\LeanRGBControl` (`engine._data_folder()`; the home folder when `LOCALAPPDATA` is not set), which the app makes when it first writes there; the survey and the trial tool save their reports under its `onboard\` folder by default. `engine.CONFIG` is `default_config_path()`, the settings file in that folder, computed once at import. No settings file gives the defaults; the first change in the window writes it. A file saved with a byte-order mark loads. A file that is there but cannot be read as settings (not UTF-8, not JSON, or not a JSON object) gives the defaults and is moved aside as `config.unreadable.json` on the first save, never written over. When the folder or the log file cannot be made, `setup_file_logging()` adds no handler and the app runs without a log file. `config.example.json` at the top of the repository is the defaults written out, with the hub settings; the app never reads it.

`scan()`, `find_lights()` and `receiver_children()` take the HID enumerator and the link opener as optional arguments (`enumerate_hid`, `open_link`; by default `hid.enumerate` and `link.open_link`). `scan()` and `find_lights()` hand the opener to every light they create. Tests pass fakes in their place.

## Threads

| Thread | Owns | Notes |
|---|---|---|
| Main (Tk) | window, `App.cfg` | All config changes happen here. Tray callbacks are moved onto it with `root.after(0, …)`. |
| `engine` | every HID handle | Receives full config snapshots and store requests through one queue. A run of snapshots is collapsed to the newest, so dragging a slider never queues up stale writes; store requests are never collapsed or dropped, except those queued after a stop (see [Store requests](#store-requests)). |
| pystray | tray icon message loop | Started with `run_detached()`. |
| `show-listener` | named Windows event | A second launch sets the event, and the running instance shows its window. The thread ends when its wait fails. |

The engine reports status through a callback that just stores a dict. The UI polls it once a second, so the engine never calls Tk directly.

### Detecting again

When the queue has been empty for 5 seconds and settings have been applied, the engine runs a timeout pass in `_run_batch()`. It first runs the change check below. In Colour and Off mode it then runs the keep-alives, except after a failed restore or a change in a receiver's children. Then it re-detects and applies the current settings (`_reapply_after_settling()`: a 2-second wait for USB to settle, then detection and apply) when the engine noticed a PC sleep (see below), a keep-alive failed, a store's restore failed, the USB interfaces changed or a receiver's children changed. The pass logs why it re-applies:

`re-applying (slept=…, keepalive failed=…, devices changed=…, wireless changed=…, restore failed=…)`

**Noticing a PC sleep** (`slept`). The engine notes the time (`_note_time()`) at fixed points of its thread: just before and just after the queue wait, before and after each 2-second pause (`_pause()`), after each detection, after each light's `set_color`, `release` and `keepalive` whether it returned or raised, and after each store request, once its outcome is on the outcome queue. Each note reads two clocks: the monotonic clock (`time.monotonic()`) and the wall clock (`time.time()`). Between two notes in a row there is a gap when the monotonic clock moved more than `SLEEP_GAP` (20 s), or when the wall clock moved more than 20 s further than the monotonic clock; the second test catches a sleep the monotonic clock did not count. A gap is logged once at INFO, N being the larger of the two differences in whole seconds:

`no engine activity for N s (PC sleep or a stalled call); treating it as a wake`

and the batch that follows the gap runs with `slept` true, once. A sleep is seen whether it began during the wait or in the middle of a batch, and a batch may take as long as it needs: a gap measures one step, never a whole batch. The fingerprint and the read of the receivers' children have no note of their own; a sleep during either falls into the gap that ends at the next note. The rule cannot tell a sleep from other causes. A wall clock set forward by more than 20 s (by hand or by a time sync) gives one needless re-apply; a wall clock set back gives nothing. A single step that stalls for more than 20 s while the PC is awake gives one needless re-apply per stall. A sleep shorter than 20 s is not noticed. Every new step in the engine thread that can block must be followed by a note, or a gap would again span more than one step.

The change check has two parts.

**USB fingerprint** (`devices changed`). `_fingerprint()` takes the set of Corsair HID interfaces present (product ID, interface number, usage page, path). It differs from the one taken at the last detection when a device appears, disappears or reconnects. A failed enumeration gives `None`, which never counts as a change.

**Receiver children** (`wireless changed`). A device that sleeps and wakes behind the Slipstream receiver changes no USB interface: the receiver stays plugged in. So the engine also compares each receiver's list of connected children with the children the last detection accounted for.

What detection reports. The engine detects with `discovery.scan(cfg)`, which returns `Scan(lights, receivers)`. `receivers` maps each receiver's HID path to a `ReceiverChildren(listed, accounted, pending)`:

- `listed`: the child numbers the receiver listed; `frozenset()` for an empty list, `None` when the list could not be read.
- `accounted`: the children turned into lights, the children skipped because the same product is connected by cable, and the children whose product ID could be read but is not supported.
- `pending`: the listed children whose product ID could not be read, for example a child that does not answer yet.

When the list could not be read, both sets are empty. If reading the children fails with an error after the list was read (a child's read raises, or closing the interface raises), every listed child is pending and none is accounted for. What detection sends to the devices is the same as before `scan` existed.

`_detect()` replaces `self._receivers` with this report. It logs one INFO line per receiver: `receiver children: 1, 2`, `receiver children: none` or `receiver children: unreadable`, with ` (pending: 4)` appended when children are pending.

The read on each pass. `_children_changed(fp)` decides `wireless changed`:

1. When `fp` is `None` or holds no receiver product ID (`catalog.RECEIVER_IDS`), it reads nothing and the answer is no.
2. Otherwise it calls `discovery.receiver_children()` once. That returns, per receiver interface (same match as detection), its HID path mapped to the set of child numbers, or `None` when the list could not be read. It sends one request per receiver, the children property read that detection also sends, with the same 500 ms timeout (`BRAGI_TIMEOUT_MS`), and nothing to a child. It opens and closes the interface within the call. It never raises: a failure is logged at DEBUG and gives `None` for that receiver, or an empty dict when enumeration fails. Should the call raise all the same, the exception is logged at DEBUG, the answer is no and nothing is modified.
3. It keeps the paths whose list could be read (not `None`). When there is none, the answer is no and nothing is modified.
4. The lists differ when, for one of those paths, the list is not equal to the remembered `accounted` set of that path; a path with no record has an empty `accounted` set. A pending child is not accounted for, so it is a difference: the next pass detects again and the child gets another chance to answer.
5. When no list differs, the answer is no, the count `self._wireless_runs` returns to 0 and `self._settled` to `None`.
6. When the lists differ and the check has given up before (`self._settled` is not `None`): if every readable list equals the list given up on for its path, the answer is no. Otherwise the lists have changed since; `_settled` returns to `None`, the count to 0, and the check goes on with step 7.
7. The count goes up by one. While it is at most `WIRELESS_RETRIES` (3), the answer is yes. When it goes past 3, the check gives up: it remembers the readable lists in `_settled`, logs once at INFO `receiver children still differ after 3 detections; waiting for the list to change`, and answers no.

The count is of timeout passes in a row in which the check asked for a detection, whatever the cause of the difference: a pending child, or a receiver that detection recorded as unreadable, or did not record at all, while the pass reads its list. A pass whose apply detects several times counts once. The count comes back in two ways: a pass in which every readable list equals its `accounted` set, and a readable list that differs from the one given up on, which gets 3 fresh tries. A pass in which no list could be read changes neither the count nor `_settled`. The check modifies only `_wireless_runs` and `_settled`, never `_receivers`; `pending` is what detection reports and logs.

The keep-alives are skipped in a pass where a receiver's children changed, because the re-apply that follows covers every device, and a keep-alive on a device that has just left would only wait for its timeouts. In Onboard effects mode the apply releases the devices, as for any re-apply.

The read happens once per timeout pass, in every mode, and not in passes that handle settings or store requests. With no receiver plugged in it costs nothing. With one, it costs one enumeration, one open of the interface (preceded by a brief open of its own to read its report lengths), one request and reply, and one close per pass; a receiver that does not answer delays the pass by up to 500 ms. Nothing in the change check calls `store` or `store_rainbow`.

**With no light.** When an apply has no light, it detects. At the first settings apply after start and on every re-detect, when devices may still be arriving, it detects up to `DETECT_TRIES` (10) times, with a 2-second pause after each detection that finds nothing, and stops at the first that finds a light. A later settings apply with no light detects once, with no pause; when that one detection finds no light, the engine keeps the USB fingerprint it had before it, so a device whose interfaces appeared during that look is re-detected on the next pass. With still no light, the status is `no devices found` with keep-alive `idle`. The timeout passes that follow are quiet: there is no keep-alive to run, and a pass re-applies only when the USB fingerprint changes, a receiver's children change (within the limit of 3 above) or a PC sleep was noticed, each time with a re-detect of up to 10 tries. Otherwise a pass costs one enumeration and, with a receiver plugged in, one read of its children. A timeout pass with no light never shows keep-alive `running`.

### Store requests

The window never calls a light to store. It asks the engine with `request_store(key, *, rainbow=False, read_only=False, replace_sha256=None)`, which puts a `StoreRequest(key, rainbow, id, read_only, replace_sha256)` on the same queue as the config snapshots and returns `id`, the request's number: a counter, unique per engine, that the outcome carries back. The request carries no colour: the engine works it out from the settings it is running with, through `effective_colours()`, as for normal operation.

The worker reads everything waiting in the queue and hands it to `_process()` in order. The snapshots waiting before a request are collapsed to the newest and applied first, then the request runs, and so on; the snapshots after the last request are collapsed and applied last. A stop (`None`) ends the batch: snapshots before it are applied, nothing after it is handled. If the PC was asleep and the batch holds requests but no snapshot, the engine waits 2 seconds for USB to settle, as the keep-alive pass does, then re-detects and re-applies before handling the requests.

For a request, `_handle_request()` and `_store()` first fail at once, without touching any device and without detection, when no settings snapshot has been handled yet, when no attached light has the key, when the key is one of `cable_only()` (`connect the keyboard by its USB cable`), or when none of those lights has `can_store`. A light with a `store_effect` method (the cabled K100 RGB AIR) then takes the keyboard path below. For a hub, `read_only` or `replace_sha256` is refused (`this device has nothing to read or replace`); the window never sends them for a hub. Then, for a hub:

1. Fail at once, without touching any device, when the request is for a colour while the mode is Onboard.
2. Call `store(colour)` or `store_rainbow()` on every attached light with that key that can store.
3. Put those lights back to what the app shows: `set_color(colour)`, or `release()` in Onboard mode. This runs even if step 2 raised. No other light is touched and nothing is re-detected. A failure here is logged and sets the outcome's `restore_failed`; `ok` still describes the store itself. The light may then be left showing its stored effect, so the next pass after a queue timeout re-detects and re-applies the current settings in place of the keep-alives, as after a failed keep-alive. That is an apply of settings: the store is never repeated.
4. Put exactly one outcome on a separate outcome queue: `{"id", "key", "label", "ok", "attempted", "stored", "error", "restore_failed"}`, plus the keyboard's fields below (`None`, and `wait_s` 0, for a hub). `id` is the request's number; `stored` is `"RRGGBB"` (the colour after brightness, upper case) or `"rainbow"` on success, else `None`; `attempted` is true once `store` or `store_rainbow` was called on a light.

**The keyboard path** (`_store_keyboard()`), for the cabled K100 RGB AIR:

1. Refuse, touching no light, in this order: a colour store in Onboard mode (Restore factory effect and Read are allowed there, though the window greys the button in that mode); more than one such keyboard attached (`more than one K100 RGB AIR is connected`); another RGB program running (`close other RGB software first (found: …)`, from `winutil.other_rgb_programs()`), or a process list that cannot be read (`could not check for other RGB software`). The list of program names cannot be complete; the store's strict request routine is the second line.
2. Work out the colour as for a hub (after overall and device brightness) and the intent: `static` with that colour, `factory` (`rainbow=True`), or `read` (`read_only=True`, which wins). Call `light.store_effect(intent, rgb=…, replace_sha256=…, copy_folder=…, should_stop=…, note=self._note_time)`. The copy folder is `%LOCALAPPDATA%\LeanRGBControl`; `should_stop` is the stop flag. The store opens the interface itself and never raises; should it raise all the same, the engine counts it as written and not verified, and logs the exception's type only.
3. Put it back (phase 5), whenever the store sent its first packet: `release()`, then `set_color(colour)`, or only `release()` in Onboard mode. Both are daily packets, and `release()` closes handles 0 to 2, so handle 1 never stays on `6D62`. Each call is followed by a time note. A failure sets `restore_failed` and the re-apply on the next pass, as for a hub; after a cable pull the next pass re-detects every device (a keyboard now on the receiver gets its colour as `k100air-wl`). The app takes over the keyboard's lighting at once after a store; nothing waits for the 30 seconds the user is asked to keep it connected.
4. The outcome gains `action` (`store`, `factory` or `read`), `verdict` (one of `k100_store`'s verdicts, or `refused`), `written` (the session's hand-over mark; `attempted` equals it), `found` (the note value measured: `RRGGBB`, `factory`, `other`, `unrecognised`, `unknown`, or `None`), `other_sha256`, `copy_path` and `wait_s` (30 when written, else 0). `ok` is true for `stored`, `already holds` and `read`. A verdict `needs confirmation` carries the SHA-256 of the keyboard's content in `other_sha256`, also when the confirmation sent was for a content that has changed since (then `error` is `the keyboard's effect changed since you confirmed`); the window asks again. A request that reaches the keyboard path logs one `k100air store: …` line (action, verdict, written, write status, reason, copy path; never packet or file contents) instead of the generic line; the earlier refusals, the cable-only one included, log the generic line.

The time notes inside the store (after every request and around every wait) keep the longest gap between two notes at about 10 seconds, so a long store is never taken for a PC sleep. No keep-alive runs during a store.

The window takes the outcomes with `take_outcomes()`, which empties the outcome queue, oldest first. Outcomes are not part of the published status, so each is seen once and none is lost when two stores finish within one poll. A store does not publish a new status and is not a keep-alive failure.

`stop()` normally waits 3 seconds for the worker. While a store is in progress (from before its first packet until the light has been put back) it waits up to 10 seconds, so a store that has begun is waited for; from just before a keyboard store is called until its put-back has ended it waits up to 70 seconds (`KEYBOARD_STOP_WAIT`). A keyboard store normally takes about a second; its worst case, with every wait of the sequence used up and the put-back, is about 66 seconds. Before its write packet is handed over, the keyboard store looks at the stop flag before every request and stops (`the app is closing`, nothing written, the leave runs); after it, quitting waits. A request not yet begun when the app quits is not carried out. A request the worker reaches after the stop flag is set gets a failed outcome from `_handle_request()` (`attempted` false, error `the app is closing`) without touching any light, and the row's previous note stays. A request still in the queue when the worker ends is never handled and gets no outcome; the window notes `unknown` for it, erring on the safe side. A store that has begun is never interrupted by the flag; the worker marks a store in progress before it reads the flag, so either `stop()` waits the longer time or the store does not begin. After `stop()` returns, the window takes the outcomes that arrived during quit and records them in `stored` by the same rules as its status poll; a request it was still waiting for with no outcome gets `unknown`, because the device may have been written. It saves again only if `stored` changed, and shows no notice.

In the window, `App._storing` holds, per row key, the numbers of the requests still waiting for their outcome and when each was sent. Store stays disabled for that row while any of them is outstanding; an outcome ends only the wait of its own number, and an outcome for a number the window is not waiting for still updates the note and the notice. After 10 seconds without an outcome the status line says the device is still storing, once per request (for the keyboard: `Still waiting for an answer from K100 RGB AIR…`); after 60 seconds (90 seconds for a keyboard request) the request is given up, the row's stored value becomes `unknown` and Store comes back. After a keyboard outcome with `wait_s` 30, Store stays greyed on that row for 30 seconds and the row shows `keep connected for 30 s`. A `needs confirmation` outcome opens the confirmation; **Yes** sends a new request with `replace_sha256` set to the SHA-256 the outcome carried.

`device_list()` is unchanged. `storable()` returns the keys of the attached lights that can store, for the window to ask which rows can store. `cable_only()` returns the keys of the attached lights with `store_needs_cable` (the K100 RGB AIR on the receiver): their Store button only tells the user to connect the cable and sends nothing to the engine. `keyboard_keys()` returns the keys of the attached lights that can store through `store_effect`, which get the keyboard's menu.

## Start with Windows and single instance

**The Run entry.** Start with Windows is one value, `RUN_VALUE` (`LeanRGBControl`, type `REG_SZ`), under `RUN_KEY`, `Software\Microsoft\Windows\CurrentVersion\Run` in `HKEY_CURRENT_USER`. Only `_read_run_value()` and `_write_run_value()` touch the registry, through `winutil._registry`; `tests/conftest.py` replaces it with an object that fails any test reaching it. `autostart_command()` builds the command for this copy, both paths in double quotes: from an executable (`sys.frozen`), `"<folder of sys.executable>\LeanRGBControl.exe" tray`, naming the windowed program also when the command-line program asks (`autostart on`). It is refused (`RuntimeError`) when that folder lies under a temporary folder Windows may use (`_temporary_folders()`: Windows' own temporary path, `TEMP` and `TMP`, each made long through `GetLongPathNameW` and compared without letter case), with `Extract the zip first, then start LeanRGBControl from the extracted folder.`, because a program started from inside a zip window runs from there and the folder vanishes later; and when `LeanRGBControl.exe` is not in the folder. From source, `pythonw.exe` in the folder of `sys.executable` (so `python.exe`, `pythonw.exe` and a venv's `Scripts` all give the windowless one) and the full path of `run-tray.pyw` beside the package. A missing `pythonw.exe` or `run-tray.pyw` raises `RuntimeError` with a plain message. A command longer than `RUN_COMMAND_LIMIT` (260 characters) is refused in either case. `set_autostart(True)` writes the value, `set_autostart(False)` deletes it (a missing value is fine); a registry error becomes `RuntimeError` with the Windows text, which the window shows. `autostart_enabled()` is true only when the value holds this copy's command, compared with `os.path.normcase`, and false on any error. Task Manager's own Startup mark is neither read nor written. `run-tray.pyw` calls `leanrgbcontrol.__main__.main(["tray", *sys.argv[1:]])` and exits with its result; it adds nothing to `sys.path`.

**The guard.** `winutil.single_instance(on_show)` returns `(kind, shown)`, reading the names from `names` when it is called:

1. Create `INSTANCE_MUTEX` through `instance.create_mutex`. `EXISTS`: another copy runs (`SECOND`); with an `on_show`, set that copy's show event if it is there, and `shown` says whether it was. `FAILED`: `UNSURE`.
2. Keep the handle for the life of the process; with an `on_show`, create the show event and the `show-listener` thread. `FIRST`.

A name that cannot be made is never taken for "first". `ui.run` returns 0 on `SECOND` with `shown`; on any other answer but `FIRST` it shows `refusal_text(kind)` in a Windows message box (`winutil.message_box`, in front, no Tk, because no window exists yet) and returns 1, having built nothing: no window, no engine, no device opened. `hold` calls `single_instance(None)` before the engine is built: it makes no show event and never asks a running copy to show its window; on anything but `FIRST` it prints `refusal_text(kind, hold=True)` to stderr (for `SECOND`, `LeanRGBControl is already running. Stop it first.`) and returns 1. `refusal_text` raises `ValueError` for any kind but `SECOND` and `UNSURE`. The one-shot commands (`list`, `set`, `release`, `apply`, apply once) take no instance name.

**The command name.** `names.COMMAND_MUTEX`, `Local\LeanRGBControl-command`, says only that a command is running; it refuses nothing, and a second command runs beside the first. `main` takes it through `instance.hold_mutex` for the commands that reach a device or the settings (`list`, `set`, `release`, `hold`, `apply`, and apply once with no command), also from source, before any device or settings access. Both entries of the Windows release, `main_window` and `main_console`, take it at every start, whatever the arguments, so that a message box waiting for a click counts as running too. The handle stays in `__main__._command_handles` until the process ends; a name that cannot be made is no reason to stop. From source, `tray`, `--version`, the help, `autostart` and `--self-check` do not take it. Its only reader is the setup: its `AppMutex` lists `INSTANCE_MUTEX` and `COMMAND_MUTEX`, so setup and uninstall do not go on while the tray app, a `hold`, a tool or any command runs, from any copy. The survey and the trial tool take `INSTANCE_MUTEX` through `instance.create_mutex` for their whole run and release it at the end (see their sections below).

## Device driver interface

`discovery.find_lights()` returns light objects with:

| Member | Purpose |
|---|---|
| `key` | Stable config key |
| `label` | Display name in the window |
| `subtitle` | Kind and connection |
| `name` | Full name used in command-line output, errors and logs |
| `set_color((r, g, b))` | Take over the lighting and show the colour |
| `release()` | Give lighting back to the device's onboard effect |
| `needs_keepalive` | True if the device reverts without regular host traffic |
| `keepalive()` | Called every 5 s while in Colour or Off mode. Re-asserts the colour if the device reverted. Raises if the device is gone. |
| `close()` | Drop any held handle |
| `can_store` | True if the device can keep lighting in its own memory and the app can write it. True for `HubLight`, false for `PadLight`. On `BragiLight` it is set per light: true for a product with `stored_effect` reached by cable (the K100 RGB AIR), false otherwise. |
| `store_needs_cable` | `BragiLight` only: true for a product with `stored_effect` reached through the receiver. Its row's Store tells the user to connect the cable; the engine refuses a request for it at once. False on every other light. |
| `store_effect(intent, *, rgb=None, replace_sha256=None, copy_folder, should_stop, note)` | `BragiLight` only, and only where `can_store` is true (else `ValueError`, nothing sent). One click on the keyboard: `intent` is `read`, `static` (with `rgb`, after brightness) or `factory`. Runs `k100_store.run_effect` on the light's interface and returns its `StoreResult`; never raises. The light's normal link is not used. The engine puts the light back afterwards. |
| `store((r, g, b))` | Only where `can_store` is true. Store a static colour in the device's memory; the device shows it when the host stops driving it. On a hub: for each of the product's own channels with at least one LED, the stored-effect sequence, then one commit; the hub's output scale (`lt100_brightness` on the LT100) applies to the colour as for `set_color`. Replies are read with a 200 ms timeout and discarded. Leaves the channels in hardware mode; the engine calls `set_color` or `release` straight after. A failed write raises. |
| `store_rainbow()` | Only where `can_store` is true. As `store`, with the rainbow effect instead of a colour. |

The bytes of the stored-effect sequence are in [PROTOCOLS.md, section 3.6](PROTOCOLS.md#36-stored-effect-hardware-mode).

## Storing on the K100 RGB AIR

The keyboard keeps the effect it shows by itself in a file of its stored profile, `6D62` (136 bytes; [PROTOCOLS.md, section 2.13](PROTOCOLS.md)).

**One write routine.** `k100_store.EffectSession` is created for one click with its intent (read, static colour, factory) and an optional confirmation hash. It opens the interface itself (`open_effect_device`), not through `link.py`, so the DEBUG packet log never shows its packets. Its plain send lets through only a fixed table of packets (mode and firmware reads, ping, closes of handles 0 to 2, set software or hardware mode, open of `6D61` or `6D62` on handle 1, length, read), each followed only by zeros; anything else, command `06` included, is refused before a byte is written. Its requests are strict: any input waiting before a request, or any first input that is not the reply, stops the store; until the write, the stop flag and a 10-second limit from the first packet are looked at before every request. Its `write` is the only code path in the app for command `06` to handle 1. It sends one packet, once per session and never again, and only when the session's own records (not its arguments) show: no input from another program was seen; the intent writes; firmware 5.13.81; software mode set and every mode read since `0002`; two equal complete reads of `6D61` with the expected list and of `6D62` (136 bytes) of a class that may be replaced (factory or static, or an effect from other software with a matching confirmation); the last two packets were the open of `6D62` and its length (`08 0D 88 00 00 00`); and the image equals, byte for byte, the image for the intent built from the content read. It listens 16 ms before the write and marks the packet handed over before it calls the device.

**The sequence** (`run_effect`): firmware; hand back to hardware mode, then software mode; `6D61` and `6D62` twice each; the decision (read, refused, needs confirmation, already holds, or write, after saving a copy of an effect from other software); the write; when it gets no reply, 10 seconds of quiet and up to three pings 5 seconds apart; the read-back (two reads of `6D62`, at most 10 seconds); and from the first packet on, on every path, the leave (closes of handles 0 to 2, hardware mode, a mode read). Its result names what was measured, never more favourably: from `stored` to `not verified`. `k100_effect.py` holds the classes of content and the two images.

**The rule on the normal link.** `HidLink.send` refuses, before a byte is written, every packet whose first byte is a device ID `08` to `0F` and that would write to a handle other than 0 (command `06` or `07`), read a handle or ask its length (`08`, `09`), or open anything other than endpoint `22` or `01` on handle 0. Closes, property reads and sets, and pings pass. So the app's normal code cannot open, read or write a stored file even by a bug; every packet the normal code sends in the golden recordings passes the rule.

**The source check** (`tests/test_app_writes_only_through_the_store_session.py`) reads the app's own modules (not `onboard/` or `storetrial/`) and fails when `hidutil.open_path` is called outside `link.py` and `k100_store.py`, when the stored-file packet builders of `wire_bragi.py` are used outside `k100_store.py`, when a module other than `k100_store.py` holds or builds a write to a handle other than 0 in a form it can see, when `k100_store.py` has any device `write(` call besides the two in `EffectSession` (and the sequence's one call of the write routine), or when an app module imports the survey or trial tool. It guards against plain mistakes; it is not a proof: it cannot see packets assembled at run time or a device opened some other way. The link rule and `EffectSession`'s own checks are the run-time lines.

## Adding a device

1. Find its USB ID and HID interfaces: `python -c "import hid; [print(d) for d in hid.enumerate(0x1B1C, 0)]"`.
2. Work out which protocol family it uses. Most current Corsair peripherals use the modern peripheral protocol; older ones use the lighting hub or pad protocols. See [PROTOCOLS.md](PROTOCOLS.md).
3. **Known family:** add a `Product` record to `PRODUCTS` in `catalog.py`: config key, label, kind, family, the product IDs it has on a cable (`cable_ids`) and as a receiver child (`wireless_ids`), the HID interface match (`interface`, `usage_page`, `usage`), and for a modern peripheral its LED slot count (`leds`) and `device_brightness`. A hub also needs its config setting names and defaults (`leds_setting`, `default_leds`, `scale_setting`, `default_scale`). Within a family, the order of `PRODUCTS` is the row order in the window.
4. **New family:** add a `wire_*.py` module with the packet builders and reply parsers (pure functions, no I/O), and a light class in `lights.py` that implements the interface above using them and a link from `open_link`. In `discovery.py`, create the class for the new family in `_light()` and give the family its place in `scan()`.
   Every light class sets `can_store`: as a class attribute, or, on `BragiLight`, per light from the product's `stored_effect` and the connection. A hub-like device that can keep lighting in its own memory sets it to `True` and implements `store(rgb)` and `store_rainbow()`; the engine's `storable()` then includes its key. Any other device sets it to `False` and needs neither method. A device in a known family inherits the family's value. Writing a modern peripheral's stored file needs its own trial and design: `stored_effect` and the keyboard path above cover the K100 RGB AIR's `6D62` only.
5. Add a simulator kind for it to `KINDS` in `tests/golden/usbsim.py`, and golden scenarios with their recordings (see [Tests](#tests)).
6. Test on the hardware: `python -m leanrgbcontrol list` (stop the tray app first) should show it with the right key, and `python -m leanrgbcontrol` should show the colour without a `FAILED` line.
7. Update the device table in the README and add an entry to the CHANGELOG. New entries go under an *Unreleased* heading at the top, added when the first one is written.

**Packets are sized by the link.** `link.open_link()` reads the report lengths with `hidutil.report_lengths()` (65 out / 17 in if they read as 0), and `HidLink.send()` adds the report ID and pads every packet to the output length. The wire modules return only the bytes after the report ID. Report sizes differ per device: the K100 AIR uses 1025 bytes, the Ironclaw 65.

## Onboard memory survey (`leanrgbcontrol/onboard/`)

A separate diagnostic command, `python -m leanrgbcontrol.onboard <stage> --device k100air|ironclaw`, that reads what a keyboard or mouse connected by cable holds in its own memory. The tray app does not import it, and it does not import the engine or the window; it sets up no logging.

| Module | Responsibility |
|---|---|
| `guard.py` | `GuardedLink`: the only code in the sub-package that writes to the device. Every packet is compared whole with the eight allowed forms (property read, ping, open of a resource up to `00FF` that is not on the never-open list, length, read, close of handle 0 to 2, set software or hardware mode); anything else raises `Refused` before a byte is written. Above `00FF` it allows only an open of the six files `LISTED_FILES` (`6D60` to `6D65`) that the K100 RGB AIR's own directory, resource `11`, lists; `read` accepts them in `--ids` for `k100air` only. Reads never use a time-out below 1 ms (the HID library treats 0 as "wait for ever"). Never logs. |
| `session.py` | `Session`: one request and its reply, entering and leaving software mode, the mode check before each resource, probing or reading one resource into a `ResourceInfo`. Before every request outside the leave sequence it asks `interrupted()` and stops when a stop was asked for; it does not change signal handling. |
| `stages.py` | The stages `props`, `known`, `probe1`/`probe2` (`run_probe`) and `read`: what each sends, the stop rules, the 10-minute limit, the run limit of `read`, the test of `known`. A stage that opens resources enters software mode through the session and, unless the very first mode read got no reply, always runs the leave sequence. |
| `report.py` | Writes `report.txt`, `report.json` (no resource contents; per read request only status and size; at most the first 9 bytes of any other reply) and one `res-XXXX.bin` per resource read. |
| `__main__.py` | Arguments, the start-up checks before anything is sent (`take_mutex()`: the tray app's instance name, taken through `instance.create_mutex` with its descriptor, which lets interactive users and a medium-integrity tray app open it and keeps low-integrity processes from changing it, and held for the whole run; if it exists the tool refuses, and a name that cannot be made refuses too; device found exactly once on its cable interface; report lengths; output folder outside any git repository and not an existing folder with files in it; for `probe1`, `probe2` and `read` a passed `known` report from a run that ended without a stop and in hardware mode, for the device in a sibling folder), and the exit codes 0, 2, 3, 4. From before the device is opened until the summary is printed, Ctrl+C only asks the stage to stop: the stage ends with "interrupted" after the leave sequence, and the report is written. |

**The control open (mouse only).** An open answered with status 3 is tried once more after a close of handle 1; on the keyboard a second status 3 stops the stage. The Ironclaw RGB Wireless may answer 3 to a resource it does not have, so for the mouse `__main__.py` hands the session a control resource (`CONTROL_RESOURCES`): `01` in `known`, `02` in `probe1`, `probe2` and `read`. After the second status 3 the session closes handle 1 and opens the control on it. Status 0, and status 0 to the close after it, means the open path works and the device is in software mode: the resource is recorded as not there (open status 3, shown as `3 (checked)`). Any other answer, or none, stops the stage. The control resource itself gets no control, and the keyboard never gets one.

`probe1`, `probe2` and `read` accept an earlier `known` report only when it passed, ended without a stop (`stopped` present and null) and left the device in hardware mode (`mode_after` present and 1). Bytes read from a resource before a stop are kept in its entry and saved as a partial `.bin` file.

## Store trial (`leanrgbcontrol/storetrial/`)

A separate developer command for the K100 RGB AIR connected by cable that writes one file in the keyboard's own memory: `6D62`, the stored lighting effect (136 bytes). It is a trial of whether such a write is accepted and kept, with a way back to the factory content. The tray app and the survey tool do not import it; it reuses the survey's session, start-up checks, Ctrl+C handling and report style without changing them, and sets up no logging. What the trial showed on one keyboard is in `docs/PROTOCOLS.md`, section 2.13.

    python -m leanrgbcontrol.storetrial check
    python -m leanrgbcontrol.storetrial store --colour RRGGBB
    python -m leanrgbcontrol.storetrial restore [--accept-length N]

- `check` reads `6D61` (the profile's list of lighting layers) and `6D62` twice each and says what `6D62` holds: the factory content, a static colour, or unknown content. It never writes.
- `store` writes a static colour: the factory content with the effect header and the colour (stored blue, green, red) replaced.
- `restore` writes the factory content, kept in the sub-package as a constant.

Every command first asks the firmware version and stops unless it is the one the tool was made for; report lengths must be input 1025 and output 1025. `store` and `restore` read `6D62` before the write and save it as `before-6D62.bin`, send the write packet at most once, never a second time whatever happened, read the file back and name the outcome (from "stored and verified" to "not verified"). After every write the keyboard needs at least 30 seconds before it is unplugged or switched off.

| Module | Responsibility |
|---|---|
| `images.py` | The two contents that may ever be written: the factory image and a static image for a colour; telling factory, static and unknown content apart. |
| `guard.py` | `TrialLink`: the only code in the sub-package that writes to the device. Every packet is compared whole with the allowed forms (property read of mode or firmware version, ping, open of `6D61` or `6D62` on handle 1, length, read, close of handle 0 to 2, set software or hardware mode, and the write). It is created with the one image its run may write, or with none for `check`. The write passes only when it is that image byte for byte, to handle 1 just opened on `6D62`, and only once per guard: one image per run, one write per run, file `6D62` only. Never logs. |
| `steps.py` | The sequences of `check`, `store` and `restore`: what each sends, what stops it before the write, the write with its own wait for the reply, the read-back and the outcome. Once software mode was entered the leave sequence always runs. From the moment the write packet is handed over until the read-back is done, Ctrl+C is not acted on. |
| `report.py` | Writes `report.txt`, `report.json` (statuses, lengths, SHA-256 and the kind of content; at most the first 9 bytes of any reply; never file contents and never the bytes sent) and the `.bin` copies; the console summary. |
| `__main__.py` | Arguments and the start-up checks (as the survey's, plus the report lengths 1025 and 1025), and the exit codes: 0 done (`check` finished, stored and verified, or nothing needed writing); 2 refused before anything was sent; 3 stopped, no write packet handed to the keyboard; 4 hardware mode could not be confirmed at the end; 5 a write packet was handed to the keyboard and the outcome is not "stored and verified". 5 wins over 4. |

## Tests

Create the virtual environment once and install the dependencies, then run pytest from the repository root (Windows only: `hidutil` loads `hid.dll` and `kernel32`):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

The tests never reach a real device. `tests/conftest.py` has an autouse fixture that replaces `hid.enumerate`, `hid.device`, `hidutil.open_path` and `hidutil.report_lengths` with a function that fails the test. The golden tests install the USB simulator over these; all other tests pass a fake enumerator or a fake link to the code under test. The same fixture points `LOCALAPPDATA` and `engine.CONFIG` at a temporary folder, gives every test instance names of its own, and makes the real Windows message box and the real registry fail the test.

The window tests in `tests/test_ui.py` build the window hidden and stub everything outside it: config loading and saving, the engine, the device list, the autostart query and the dialogs. All tests in the module share one hidden Tk root, because creating a new `Tk()` for each test fails now and then on Windows.

| File | Covers |
|---|---|
| `test_wire_bragi.py`, `test_wire_hub.py`, `test_wire_pad.py` | The packet builders and reply parsers |
| `test_link.py` | Report ID, padding, size check, fallback report lengths, strict and lenient writes, the debug packet log, the rule that keeps the normal link off stored files |
| `test_k100_effect.py` | The keyboard's classes of content, note values and the two images, cross-checked against the trial tool's images |
| `test_k100_session.py` | `EffectSession`, against the keyboard model in `tests/k100_fake.py`: the packet table (every command byte), the strict requests, each condition of the write routine, one write at most, the hand-over mark, the leave |
| `test_k100_store.py` | `run_effect` against the same model: hand-written packet lists for store, factory, already holds and read, every outcome, every stop rule, the copy of an effect from other software, the waits and the time notes |
| `test_app_writes_only_through_the_store_session.py` | The source check described in [Storing on the K100 RGB AIR](#storing-on-the-k100-rgb-air), with planted sources that it must catch |
| `test_winutil.py` | The check for other RGB programs (with a fake process list) |
| `test_app_folder.py` | The app folder: where the settings file and the log are, the folder made on the first save, a byte-order mark, an unreadable file moved aside, no log file when the folder cannot be made, `config.example.json` against the defaults |
| `test_instance.py` | `instance.create_mutex`, `instance.hold_mutex` and the guard: `single_instance()` in each of its answers, the handles it keeps or closes, the names in `names.py` |
| `test_autostart.py` | The Run entry: the command from source and from an executable (`LeanRGBControl.exe` named, refused when missing or under a temporary folder, short and long path forms), writing and deleting the value, registry errors, the case-insensitive comparison, `run-tray.pyw` |
| `test_frozen_entry.py` | The two entries of the Windows release, `main_window` and `main_console`, row by row of the table in [Building the Windows release](#building-the-windows-release): the boxes and their texts, the refusals, `apply`, `autostart on\|off`, the command name, no stream handler without stderr; and the self-check |
| `test_packaging.py` | The build sources in `windows-build/`: `buildinfo.py` (excludes, notices, version resource), the spec, the entry scripts, the installer script's settings and `[Code]`, the path limits, the icon, the pinned and hashed build requirements, versions that agree; and the helpers of `build.py` (sums, zip, the folder and archive checks, the private-details scan, the tool caches, the time limit of the smoke runs, the Inno Setup version, the clean-up after a failed build) |
| `test_public_names.py` | The names a user sees, and the sweeps over the package, the tests and the documents: the old name nowhere in a published file, `.gitignore`'s lines, no task or PowerShell, other RGB software named only where allowed, no private traces, no notes to one person or about the way of working, the project's address only as `PROJECT_URL`, the changelog's heading and link line |
| `test_catalog.py` | The product records: order, display strings and protocol facts |
| `test_lights.py` | The light classes, with a fake link that records what was sent and plays back scripted replies |
| `test_discovery.py` | Detection order, cable preferred over receiver, unknown children, failures, settings, the per-receiver report of `scan()`, and `receiver_children()` |
| `test_engine.py`, `test_main.py` | `describe()`, `settings_key()`, `effective_colours()`, the engine's apply and its thread's name, store requests and their outcomes, re-detection when a receiver's children change, and the command line |
| `test_engine_sleep.py` | The engine's loop with a fake clock and a scripted queue: a sleep noticed by either clock, long batches, no light |
| `test_presets.py` | Snapshot, apply, match and label for both preset forms, and unusable or partly bad values |
| `test_ui.py` | The settings window: presets, the unsaved-changes dot, Save and Save as…, quick buttons and row states, the Store button (first-use explanation, black asks first, its right-click menu, its state while a store runs and in Onboard mode) and the stored note; the keyboard's rows (the cable notice, its own explanation and menu, the confirmation, the 30-second note, its texts) |
| `test_usbsim.py` | The USB simulator itself, and the block on real HID access |
| `test_golden.py` | The golden recordings |
| `test_golden_k100_store.py` | The simulator's stored files and its strict write, the two keyboard store recordings against the hand-written packet list of `test_k100_store.py`, and `record_new.py` |
| `test_onboard_guard.py`, `test_onboard_session.py`, `test_onboard_stages.py`, `test_onboard_cli.py` | The onboard survey, against the device model in `tests/onboard_fake.py`: the guard, the session, the stages and their stop rules, the command line and its reports |
| `test_storetrial_images.py`, `test_storetrial_guard.py`, `test_storetrial_steps.py`, `test_storetrial_cli.py` | The store trial, against the keyboard model in `tests/storetrial_fake.py`: the two images, the guard, the sequences and their outcomes, the command line, its exit codes and its reports |

**Golden recordings.** `tests/golden/usbsim.py` is a HID-level simulator of the supported devices. Each scenario in `tests/golden/scenarios.py` describes a simulated set of devices, optional settings and a list of steps (detect, set colour, keep-alive, release, close, and pokes that change the simulated device, such as making it revert). `tests/golden/runner.py` runs a scenario and records every open, write, read and close that reaches the simulated bus. The recordings in `tests/golden/recordings/` were captured from an earlier implementation of this app before it was replaced. They are frozen: the code that made them is gone, so they cannot be regenerated, and they are never edited. The exceptions are `hub_store.json` (a colour stored on the Lighting Node PRO and the rainbow on the LT100), and `k100air_store.json` and `k100air_store_refused_firmware.json` (a static colour stored on the K100 RGB AIR, and the same store refused for firmware 5.13.82, each followed by the engine's put-back), recorded from the code that has the store, because the earlier implementation could not store. They guard against later changes; `test_wire_hub.py` checks the hub's packet bytes themselves, and `test_golden_k100_store.py` checks that the keyboard store's recorded packets equal the hand-written list of `test_k100_store.py`. For the keyboard the simulator has the firmware property and the files `6D61` and `6D62`, and its write is as strict as `tests/k100_fake.py`: anything that could write a stored file other than the one proven write, and any read with a time-out below 1 ms, raises `SimViolation`, which the store step re-raises so that the run fails instead of being recorded. The store step runs with a still clock, so every read's time-out is the same on every run. `tests/test_golden.py` runs every scenario against the current code (through `tests/golden/adapter_new.py`) and requires the result to equal its recording byte for byte. Any change to what is sent to a device therefore fails `tests/test_golden.py`.

When adding a device, add a simulator kind and new scenarios. Produce their recordings with the new code: `python tests/golden/record_new.py <scenario>` runs the scenario through `run_scenario()` with `adapter_new`, on the simulator with real HID access blocked, and writes `tests/golden/recordings/<scenario>.json`. It refuses (exit 1, nothing written) when that file exists. A recording made this way only freezes what the new code sends: check the bytes against [PROTOCOLS.md](PROTOCOLS.md), and against a hand-written packet list in a test where there is one. Never alter an existing recording. `test_golden.py` also checks that every scenario has a recording and every recording a scenario.

## Building the Windows release

The release is one folder, `LeanRGBControl\`, shipped two ways: as a per-user setup and as a zip.

```
LeanRGBControl\
  LeanRGBControl.exe          windowed: tray, window, Start menu, Start with Windows
  LeanRGBControl-cli.exe      console: list, set, release, hold, apply, autostart
  README.txt                  short user guide (windows-build/README.txt)
  LICENSE.txt                 the repository's LICENSE
  THIRD-PARTY-NOTICES.txt     every licence text the components ask for
  _internal\                  Python, Tcl/Tk, Pillow, hid, six, the app's code
    pystray\*.py              plain files, replaceable (pystray is under the LGPLv3)
```

**The two entries.** `windows-build/entry_window.py` and `entry_console.py` turn off bytecode writing first (`sys.dont_write_bytecode = True`, so no `__pycache__` appears beside the plain pystray files), then call `main_window(sys.argv[1:])` or `main_console(sys.argv[1:])` from `leanrgbcontrol.__main__`. Both hold the command name at every start (see [Start with Windows and single instance](#start-with-windows-and-single-instance)). The windowed program has no console: `sys.stdout` and `sys.stderr` are `None`, so it answers with a message box or the exit code only, and `main` adds no stream handler then. It goes by the parsed command, not the first word (`-v list` is `list`): argparse's output is caught in a buffer.

| Command | `LeanRGBControl.exe` (`main_window`) | `LeanRGBControl-cli.exe` (`main_console`) | From source (`main`) |
|---|---|---|---|
| no arguments | tray and window (`tray --show`) | prints the help, exit 0; drives no device | apply once |
| `apply` | refused like `list` | apply once | apply once |
| `-h`, or arguments that do not parse | box `LeanRGBControl was started with a command it does not know. See README.txt.`, exit 2 | argparse's own text | argparse's own text |
| `tray [--show]` | tray (window with `--show`) | `Use LeanRGBControl.exe for the tray app.` on stderr, exit 2 | tray |
| `list`, `set`, `release`, `hold` | box `This command runs in LeanRGBControl-cli.exe, in the same folder.`, exit 2, nothing else built | as from source | as before |
| `autostart on` / `off` | `winutil.set_autostart`; a failure shows its text in a box, exit 1 | the same, failure on stderr | the same |
| `--version` | box `LeanRGBControl 1.0.0` with the information icon, exit 0 | prints it | prints it |
| `--self-check` | exit code only, no box | one line per check | one line per check (the frozen-only checks left out) |

**The self-check.** `selfcheck.run` checks, in order: `ui` (`leanrgbcontrol.ui` imports, with tkinter, pystray, `PIL.ImageTk` and the engine), `tcl` (`tkinter.Tcl()` evaluates `info patchlevel`, so the Tcl data is found), `tk library` (when `TK_LIBRARY` is set, `tk.tcl` is in it), `imagingtk` (`PIL._imagingtk`), `hid`, `pystray on disk` (`pystray.__file__` is a `.py` file). Only when frozen: `no bytecode` (`sys.dont_write_bytecode`) and `no tools` (neither developer tool can be found by `importlib.util.find_spec`). Each check runs inside a catch for any exception, which counts as a failed check, so the self-check never ends in an error box. `--self-check` is handled right after parsing, before any log set-up, and wins over any command.

**`windows-build/`.** The hyphen keeps the folder from ever being imported; files in it are loaded by path.

| File | What it is |
|---|---|
| `buildinfo.py` | Plain data, standard library only, read by the spec, `build.py` and the tests: the executable names, `PROJECT_URL` (equal to `names.PROJECT_URL`), `EXCLUDES` (the two developer tools, `tests`, `pytest`, `_pytest`), `PLAIN_FILE_PACKAGES` (`pystray`), `MAX_INSTALL_DIR` (150) and `MAX_RELATIVE_PATH` (100), `ISCC_VERSION`, `NOTICES` (each component with its pinned version, its modules, its licence files and the licence it is used under) and `version_info_text()` for the executables' version resources, which name the project only |
| `entry_window.py`, `entry_console.py` | The two entries above |
| `LeanRGBControl.spec` | PyInstaller: two `Analysis` (one per entry), two `EXE` (`console=False` and `True`, the icon `assets/LeanRGBControl.ico`, the version resource, no UPX), one `COLLECT` named `LeanRGBControl` that both share; pystray collected as plain `.py` files (`module_collection_mode`) |
| `LeanRGBControl.iss` | Inno Setup: the setup and its uninstaller (below) |
| `README.txt`, `notices-header.txt` | The user guide in the folder, and the hand-written start of `THIRD-PARTY-NOTICES.txt` |
| `requirements-build.txt` | Every package of the build venv, PyInstaller and its dependencies and the app's runtime packages, each with its version and SHA-256 |
| `licenses/hidapi-c-library.txt` | The notice of the HID C library compiled into the `hid` extension, which the wheel does not carry |
| `build.py` | The build script (below), standard library only |
| `archive_dump.py` | Run by `build.py` inside the build venv: writes the names and bytes of each executable's embedded archives under `.build\archives\`, read with PyInstaller's own archive reader, for the checks |
| `prepare_runner.py` | Run by the release workflow before `build.py build`: checks the tag and the interpreter, fetches and checks Inno Setup and, when needed, Python's documentation (below), standard library only |

**The tools.** PyInstaller 6.22.3 (with the other pinned packages of `requirements-build.txt`) and Inno Setup 6.7.4 (`buildinfo.ISCC_VERSION`); the build refuses any other version of either. PyInstaller is installed by `build.py` itself into `.build\venv`, from PyPI, and pip refuses any file whose SHA-256 differs from the requirement file. Inno Setup must be installed beforehand for the builder's own account ("install for me only"), into `%LOCALAPPDATA%\Programs\Inno Setup 6`; `build.py` finds `ISCC.exe` there, or at the path in `LEANRGBCONTROL_ISCC`. Inno Setup's licence allows free use for non-commercial purposes; commercial use needs a licence of its own (see its site). The interpreter that runs `build.py` must be a plain CPython 3.13, 64-bit (not a venv), with its documentation installed (`Doc\html\license.html`), because the notices take a section from it; or `LEANRGBCONTROL_PYTHON_DOCS` names a folder holding that `license.html`, whose title must name the interpreter's own version.

**`build.py build`**, from the repository root:

1. Refuses when the working tree is not clean, before anything is written; records the commit.
2. Makes `.build\venv` with the interpreter that runs it and installs `requirements-build.txt` with `--require-hashes --no-deps --only-binary=:all:`, without the user's pip configuration. The caches of pip and PyInstaller go under `.build` too.
3. Checks that the venv holds exactly the pinned versions and every licence file `NOTICES` names.
4. Writes the two version resources and runs PyInstaller on the spec; the folder appears in `.build\dist\LeanRGBControl`.
5. Copies `README.txt`, `LICENSE` as `LICENSE.txt`, and assembles `THIRD-PARTY-NOTICES.txt`: the header, then every licence file of `NOTICES` whole, including Python's `LICENSE.txt` (which holds the Tcl and Tk texts) and the section "Licenses and Acknowledgements for Incorporated Software" of that Python version's documentation.
6. Checks what was really built: no developer tool, no `tests`, no `config.json`, no `__pycache__`, no relative path over 100 characters; pystray present as plain files and in neither executable's archive; every third-party package found in the folder or the archives has an entry in `NOTICES`; no file, archive entry or (later) the setup holds this machine's repository path, home folder or account name, the design folder's name, or a forbidden word in the project's own texts. Those needles are computed from the environment at build time and never written anywhere.
7. Writes the zip: the folder as `LeanRGBControl\`, files in sorted order, every date from the commit time.
8. Runs `ISCC.exe` with `/DAppVersion=` and `/DAppURL=` (the `.iss` holds no version or address of its own; the address gives the setup's publisher, support and updates links) after checking its version.
9. Writes `SHA256SUMS.txt` (hash, two spaces, name) and `build-info.txt` (commit, Python, PyInstaller and Inno Setup versions, and every file of the folder with its size and SHA-256), then moves the four outputs into `dist\` together, and last writes the marker `.build\build-ok.txt` with the commit.

A failed build leaves nothing that looks finished: the folder is renamed `LeanRGBControl-FAILED`, `dist\` holds none of the four files, and there is no marker. `build.py` removes only what lies inside `.build` and the four names in `dist\`, and refuses when either is a link or junction.

**`build.py smoke`** runs the built programs, never the app: `LeanRGBControl-cli.exe --version`, `LeanRGBControl-cli.exe --self-check` and `LeanRGBControl.exe --self-check`, nothing else, each with a limit of 60 seconds, and only when the marker names the present commit. They get a fresh empty `LOCALAPPDATA` and working folder under `.build\smoke`, which must stay empty. `build.py venv` does steps 2 and 3 only.

**Folders.** `.build\` holds the venv, the tools' caches, PyInstaller's work, the built folder, the archive dump, the smoke folders and the marker; `dist\` holds the four files to publish: `LeanRGBControl-<version>-setup.exe`, `LeanRGBControl-<version>-win64.zip`, `SHA256SUMS.txt` and `build-info.txt`. Both are in `.gitignore` and are never committed.

**Repeatable builds** are not promised. The zip is byte-identical for an identical folder, but the executables and the setup carry data of their build. Two builds of one commit can be compared file by file through their `build-info.txt`.

**The setup** (`LeanRGBControl.iss`):

- `AppId` is a fixed GUID, never changed: setup finds an earlier install by it. Publisher, version texts and copyright name the project only.
- Per user: `PrivilegesRequired=lowest`, no dialog to install for all users. A setup started as administrator is refused in `InitializeSetup` (`Run the setup without 'Run as administrator'. LeanRGBControl installs for your own account.`): elevated, it could install into another account's profile.
- The folder is fixed, `{autopf}\LeanRGBControl` (`%LOCALAPPDATA%\Programs\LeanRGBControl`): no folder page, no folder remembered from an earlier install, and `PrepareToInstall` refuses any other folder (a `/DIR=` switch) and a folder longer than 150 characters, before anything is installed or deleted. With the 100-character limit of the build every path stays under 260, and the Run command has at most 176 characters.
- One Start menu entry, `LeanRGBControl`, with the app's `AppUserModelID` `LeanRGBControl.Tray`; no desktop or uninstall shortcut.
- On a fresh install only (no `_is1` uninstall key of this `AppId` under HKCU), the task "Start LeanRGBControl when I sign in to Windows", ticked by default, runs `LeanRGBControl.exe autostart on`: the app's own `set_autostart` stays the only writer of the Run value. Neither it nor "Start LeanRGBControl now" runs in a silent install.
- `AppMutex` lists `Local\LeanRGBControl-instance` and `Local\LeanRGBControl-command`, so setup and uninstall wait while any copy runs, with `A copy of LeanRGBControl is running. …`. `CloseApplications=no`: the app is quit from its tray icon, never closed by Windows' Restart Manager.
- An upgrade deletes `{app}\_internal` first, so no file of the older build stays behind.
- The uninstaller deletes the Run value only when it holds `"<installed folder>\LeanRGBControl.exe" tray` (letter case ignored), and then the value of the same name under `Explorer\StartupApproved\Run` (Task Manager's mark); a value that names another copy is left alone. Then it asks whether to delete `%LOCALAPPDATA%\LeanRGBControl`, default **No**; a silent uninstall keeps it.

**On GitHub's runners.** Releases are built by `.github/workflows/release.yml`, on a fresh `windows-2025` runner, with Python 3.13.17 exactly (`buildinfo.RELEASE_PYTHON`); a local build for development accepts any CPython 3.13. A tag `v*` starts it, never in a fork, one run at a time. The `build` job can only read and keeps no token in its checkout: it refuses a tagged commit that is not on `main`, runs the tests, runs `windows-build\prepare_runner.py --tag <tag>`, then `build.py build` and `build.py smoke`, and hands the four files of `dist\` on as a build artifact kept for one day. `prepare_runner.py` refuses a tag other than `v` + `__version__` and an interpreter other than 3.13.17 or without its `LICENSE.txt`. It downloads Inno Setup 6.7.4 from its maker's release address, refuses it unless its SHA-256 equals `buildinfo.INNO_SETUP_SHA256`, installs it for the current account into a folder of its own and sets `LEANRGBCONTROL_ISCC`. Only when the interpreter has no `Doc\html\license.html`, it downloads that version's HTML documentation from python.org, refuses it unless its SHA-256 equals `buildinfo.PYTHON_DOCS_SHA256`, unpacks it and sets `LEANRGBCONTROL_PYTHON_DOCS`. Everything it writes lies outside the checkout, and it fetches from no other address. The `draft` job is the only one that can write, so it runs no code of the project: it takes the four files and makes a draft release for the tag with GitHub's own command-line tool. `.github/workflows/ci.yml` runs the tests on every push to `main` and every pull request, read-only. Both install `requirements-ci.txt` with `--require-hashes` and name every action by its full commit hash.

**Signing.** Release 1.0.0 is not signed. Where Smart App Control is On, Windows blocks it; elsewhere SmartScreen shows its prompt. Signing would have to cover every binary in the folder, including Pillow's and hidapi's extensions, which are not signed by their makers.

## Release checklist

1. Bump `__version__` in `leanrgbcontrol/__init__.py` (three numbers; the build refuses any other form). The README's `Current version` and the newest `CHANGELOG.md` heading must equal it (a test checks).
2. In `CHANGELOG.md`, new entries go under an *Unreleased* heading at the top, added when the first one is written. Move them under a heading `## [X.Y.Z] - YYYY-MM-DD` with today's date, and end the file with the link line `[X.Y.Z]: <project address>/releases/tag/vX.Y.Z` (a test checks both).
3. Merge to `main`. The tests must pass there (`ci.yml`).
4. Make a plain tag `vX.Y.Z` on that commit (`git tag vX.Y.Z`) and push it. The workflow refuses a tag that differs from `v` + `__version__` or a commit that is not on `main`.
5. Wait until `release.yml` ends with a draft release for the tag holding four files: the setup, the zip, `SHA256SUMS.txt` and `build-info.txt`.
6. Download the four files into a new folder and compare the setup and the zip with `SHA256SUMS.txt`. Scan the setup and the zip with Windows Security. Unpack the zip and run `LeanRGBControl-cli.exe --version` and `LeanRGBControl-cli.exe --self-check` from it. Install the setup once.
7. Publish the draft.
8. If an antivirus program flags a file that is clean, report it to Microsoft as a software developer at `https://www.microsoft.com/en-us/wdsi/filesubmission` (the page may ask for an account).

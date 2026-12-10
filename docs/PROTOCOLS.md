# Protocol notes

These protocol details were learned from publicly available community sources and confirmed on the hardware listed. The code in this repository is an independent implementation.

Conventions used below:

- All numbers in `code` are hexadecimal bytes unless stated otherwise.
- Every transfer to a device is an HID output report. Byte 0 of every written buffer is the report ID `00`; the bytes listed for a packet start after it. Every packet is padded with `00` up to the interface's full output report length (report ID byte included).
- Report lengths are read from the HID capabilities of the interface (`HidP_GetCaps`: `OutputReportByteLength` and `InputReportByteLength`). Both include the report ID byte.
- A packet that would be longer than the output report length is not sent; it is an error.
- On Windows the HID library strips the report ID `00` from input reports, so reply byte 0 below is the first byte after the report ID. A read that times out returns no bytes.
- "Observed" marks a device behaviour seen on hardware, not a specified one. "Not confirmed on hardware" marks a path that has never been exercised on a real device.

## 1. Products

Vendor ID for every product: `1B1C`.

| Product | Cable product ID | Product IDs accepted as receiver child | HID interface match (interface, usage page, usage) | Protocol family | LED count | Device brightness value | Hub channels | Tested |
|---|---|---|---|---|---|---|---|---|
| K100 RGB AIR keyboard | `1BAB` | `1BAB` | 1, `FF42`, `0001` | Modern peripheral | 137 | 999 (decimal) | none | By cable: yes. Through the receiver: yes |
| Ironclaw RGB Wireless mouse | `1B4C` | `1B4C`, `1B66`, `2B32` | 1, `FF42`, `0001` | Modern peripheral | 6 | 1000 (decimal) | none | By cable: yes. Through the receiver: not confirmed on hardware |
| Slipstream wireless receiver | `1BA6` | (is the receiver) | 1, `FF42`, `0001` | Modern peripheral, receiver | none of its own | not set | none | Yes, with the K100 RGB AIR as its child |
| MM800 RGB Polaris mousepad | `1B3B` | none | 0, `FFC2`, any | MM800 | 15 zones | none | none | Yes; no reply from the pad has been observed, so success is judged by eye only |
| Lighting Node PRO | `0C0B` | none | any, `FFC0`, any | Lighting hub | Not queryable. 120 per channel (tool default) | none (output scale 1.0) | 2 | Yes |
| iCUE LT100 Smart Lighting Tower | `0C23` | none | any, `FFC0`, any | Lighting hub | Not queryable. 108 (tool default) | none (output scale 0.5, tool default) | 1 | Yes |

Notes on the table:

- Product IDs `1B66` and `2B32` are recognised only as receiver children. Cable detection looks for `1BAB` and `1B4C` only.
- Interface 2 of a modern peripheral only reports events to the host; nothing is sent to it. Only interface 1 with usage page `FF42` and usage `0001` is used for commands.
- Every interface that matches is a separate device. Two matching interfaces give two devices.
- Detection of cable-connected modern peripherals, hubs and the MM800 is enumeration only: nothing is opened, nothing is sent. Only the receiver is opened during detection (section 2.11).
- A hub's LED count per channel is a setting: any value is clamped to the range 0 to 204 (decimal). The Lighting Node PRO setting is either a list of numbers, one per channel in order (two, for channels 0 and 1, is the normal case), or one number used for both channels. A list of any length is used as that many channels, and colour and release cover all of them. The LT100 setting is one number.
- The hub output scale belongs to this tool, not to the device. Before any colour is sent to a hub, each of R, G and B is multiplied by the output scale (clamped to 0.0 to 1.0) and truncated to an integer. Tool default: 1.0 for the Lighting Node PRO and 0.5 for the LT100; the LT100 value is a setting. Example: `FF` at 0.5 is sent as `7F`.
- The device brightness value for the modern peripherals is written to the brightness property (range 0 to 1000) on every colour apply. The K100 RGB AIR is given 999, not 1000; 999 is the value used on the tested hardware.

## 2. Modern peripheral protocol

Used by the K100 RGB AIR, the Ironclaw RGB Wireless and the Slipstream receiver.

### 2.1 Transport

- Output report length: from the HID capabilities. Observed: K100 RGB AIR 1025 bytes (1 + 1024), Ironclaw 65 bytes (1 + 64). If the length cannot be read (the interface cannot be opened for the capabilities query, or the query fails, or it gives 0), 65 is used.
- Every packet is padded with `00` to the full output report length. Observed: if a K100 RGB AIR packet is padded only to 65 bytes, Windows pads it to 1025 with zeros; the first 18 LEDs take the colour and the rest go black, because the rest of the buffer was sent as zeros.
- Every request asks for a reply, and after every write exactly one reply is read: read size is the output report length minus 1, timeout 500 ms.
- The result of the write call itself is not checked. A write that fails shows up as the missing reply that follows.
- The input report length is not used by this family.
- The interface is opened at the start of each operation (apply colour, keep-alive, release, receiver detection) and closed at its end, also when the operation fails. Nothing is held open between operations. Cable detection does not open the interface; it only enumerates.

### 2.2 Request

After the report ID `00`:

| Byte | Content |
|---|---|
| 0 | Device ID, OR `08` when a reply is wanted. Device ID `0` is the device itself, or the receiver. `1` to `7` are children behind a receiver. Every request this tool sends sets `08`, so byte 0 is `08` for the device itself and `08 + n` for receiver child n (`09` to `0F`). |
| 1 | Command |
| 2... | Arguments |
| rest | `00` padding up to the output report length |

### 2.3 Reply

| Byte | Content |
|---|---|
| 0 | Device ID echo (not checked) |
| 1 | Command echo (not checked) |
| 2 | Status: `00` = success, anything else = failure |
| 3... | Data |

A reply shorter than 3 bytes, or no reply within 500 ms, counts as a failed status.

### 2.4 Commands

| Command | Meaning | Arguments (after the command byte) | Reply data used |
|---|---|---|---|
| `01` | Set property | `prop`, `00`, `v0`, `v1`, `v2` | status only |
| `02` | Get property | `prop`, `00` | status; value in reply bytes 3 and 4 |
| `05` | Close handle | `01`, `handle` | status only |
| `06` | Write endpoint (first packet of a buffer) | `handle`, `len0`, `len1`, `len2`, `len3`, data... | status only |
| `07` | Continue endpoint write | `handle`, data... | status only |
| `0D` | Open endpoint on a handle | `handle`, `endpoint` | status only |
| `12` | Ping | none | none (status not used) |

Property values:

- Written as 3 bytes, little-endian: `v0` = bits 0 to 7, `v1` = bits 8 to 15, `v2` = bits 16 to 23. Examples: software mode `02 00 00`; brightness 999 = `E7 03 00`; brightness 1000 = `E8 03 00`.
- Read as 2 bytes, little-endian, from reply bytes 3 (low) and 4 (high). If the status is not `00`, the property counts as unreadable and no value is taken. A reply with status `00` but fewer than 5 bytes also counts as unreadable (no value), the same as a failed status.

Write length: `len0` to `len3` are the total length of the colour buffer in bytes, 4 bytes little-endian. It is the whole buffer's length, also when the buffer continues in further packets.

### 2.5 Properties

| Property | Meaning | Values |
|---|---|---|
| `02` | Device brightness | 0 to 1000 (decimal) |
| `03` | Lighting mode | `01` hardware (the device's onboard effect), `02` software (host-driven) |
| `12` | Product ID | 16-bit, e.g. `1BAB` |
| `36` | Receiver only: bitmask of connected children | bit n set means child n is connected, n = 1 to 7 |

### 2.6 Handles, endpoints and colour buffers

Handles `0`, `1` and `2` exist. This tool opens its endpoint on handle `0`.

| Endpoint | Name | Colour buffer layout | Used by |
|---|---|---|---|
| `22` | Per-LED | `12 00`, then `R G B` for each LED slot: 2 + 3 × slots bytes | K100 RGB AIR (137 slots: 413 bytes) |
| `01` | Planar lighting | `R` × slots, then `G` × slots, then `B` × slots, no prefix: 3 × slots bytes | Ironclaw (6 LEDs: 18 bytes) |

Endpoint choice: open endpoint `22` on handle `0` first. If the status is not `00`, open endpoint `01` on handle `0` (no close in between). If that status is also not `00`, the device has no usable lighting endpoint and the apply fails. A device without endpoint `22` answers its open with a non-zero status, and any non-zero status leads to the fallback.

### 2.7 Splitting a colour buffer into packets

With R = the output report length (report ID included):

- First packet: command `06`. Header and arguments take 1 (report ID) + 2 (header) + 5 (handle and 4 length bytes) = 8 bytes, so it carries the first **R − 8** bytes of the buffer.
- Each continuation packet: command `07`. 1 + 2 + 1 (handle) = 4 bytes of overhead, so each carries the next **R − 4** bytes.
- Continuation packets are sent only while the previous packet's status was `00`. The first non-`00` status stops the transfer and the apply fails.
- The last packet carries what is left; the rest of it is `00` padding.

At R = 1025 the first packet carries 1017 bytes, so the whole K100 RGB AIR buffer (413 bytes) fits in one packet. At R = 65 the first packet carries 57 bytes, so the Ironclaw buffer (18 bytes) fits in one packet. Continuation packets occur only with larger buffers or smaller reports.

### 2.8 Sequence for a static colour

The colour is remembered first, before any byte is sent, so that the next keep-alive can apply it again if it then finds the device out of software mode.

Device connected by cable (device ID 0):

The apply starts with get property `03` (mode).

When that read gives anything other than `02`, unreadable included, the device is out of software mode, and these packets follow at once: close handles `0`, `1`, `2` (in that order), set property `03` to `02`, then get property `03` again. If this second read is not `02` (unreadable included), nothing more is sent and the apply fails with an error that names the device. When the first read gives `02`, none of these packets are sent.

With the device in software mode:

1. Set property `02` (brightness) to the device brightness value from the product table.
2. Close handle `0`.
3. Open endpoint `22` on handle `0`, falling back to endpoint `01` (section 2.6).
4. Write the colour buffer to handle `0`, with continuation packets if needed (section 2.7). A non-`00` status fails the apply with an error that names the device and gives the status. When the reply is missing or shorter than 3 bytes there is no status byte, and the status given is -1.

Child behind a receiver (device ID n, 1 to 7), on the receiver's interface:

1. Open the interface. Get property `03` at device ID `0` (the receiver itself). When it is not `02`, close handles `0`, `1`, `2` at device ID `0`, set property `03` to `02` there and get property `03` again. The value of that second read is ignored; a receiver that stays out of software mode does not stop the apply. Close the interface.
2. Open the interface again. Apply as for a device connected by cable, at device ID n. When the child's second mode read is not `02`, the error names the device and tells the user to re-plug the receiver or wake the device.
3. Close the interface.

Statuses that are ignored: close handle, set mode, set brightness. Statuses that decide the outcome: the mode read-back, the endpoint opens, the write and continuation packets.

Example, K100 RGB AIR by cable already in software mode, colour `00 4D FF` (bytes after the report ID, padding omitted):

```
08 02 03 00                         get mode           reply xx 02 00 02 00 -> status 00, mode 0002 = software
08 01 02 00 E7 03 00                set brightness 999
08 05 01 00                         close handle 0
08 0D 00 22                         open handle 0 on endpoint 22
08 06 00 9D 01 00 00 12 00 00 4D FF 00 4D FF ...   write 413 (0x19D) bytes: 12 00 + 137 x RGB
```

### 2.9 Keep-alive

- Observed on the K100 RGB AIR and the Ironclaw: once this tool stops talking to them, they leave the host's colour after a while and show their own built-in effect again. How long that takes was not measured.
- This tool runs a keep-alive every 5 s:
  1. If no colour has been set yet, do nothing (send nothing).
  2. Open the interface. Ping (`12`) at the device's own ID (the child ID for a receiver child; the receiver itself is not pinged). The ping's reply status is not used. Get property `03`. Close the interface.
  3. If the mode is anything other than `02`, including unreadable, apply the remembered colour again with the full sequence of section 2.8. If the mode is `02`, stop.
- The re-apply decision depends only on the mode read, not on whether the last apply succeeded. Example: after a colour write was rejected while the device stayed in software mode, the next keep-alive pings, reads mode `02` and stops without re-applying.
- If the interface cannot be opened, the keep-alive fails (the device is gone).
- If the re-apply fails, the keep-alive fails with that error. The caller relies on this failure: it triggers re-detection and a re-apply on every device.

### 2.10 Release (back to the onboard effect)

At the device's own ID (child ID for a receiver child; the receiver itself is not touched):

1. Open the interface.
2. Close handles `0`, `1`, `2`.
3. Set property `03` to `01`.
4. Close the interface.

All statuses are ignored. Release does not depend on a colour having been set.

### 2.11 Receiver children (detection)

For each interface of the receiver (`1BA6`) that matches the interface rule:

1. Open the interface.
2. Get property `36` at device ID `0` (packet `08 02 36 00`). Take the 16-bit value. Child n (n = 1 to 7) is connected when bit n is set. Bit 0 and bits 8 and above are ignored. If the property is unreadable or 0, the receiver has no children.
3. For each connected child n, in increasing order: get property `12` at device ID n (packet `(08 + n) 02 12 00`). The 16-bit value is the child's product ID.
   - Product ID unreadable, or not one of the product IDs accepted as a receiver child: log a warning and skip the child.
   - The product (K100 RGB AIR or Ironclaw, not the exact product ID) has already been found by cable: skip the child, so each device is driven once, by cable. Example: an Ironclaw cabled as `1B4C` causes a child `1B66` to be skipped.
   - Otherwise the child becomes a device reached through this receiver at device ID n.
4. Close the interface.

Nothing else is sent during detection: no mode change, no reset. The receiver is the only device opened during detection; cable, hub and MM800 detection is enumeration only (nothing is opened, nothing is sent). Observed: while both paired devices were plugged in by cable, the receiver's children bitmask read 0, so it listed no device behind it. The whole receiver path is not confirmed on hardware.

While it runs, this tool also sends step 2 by itself (open, get property `36` at device ID `0`, close) to each receiver on every 5-second pass, and detects again when the children listed differ from the children the last detection accounted for. Nothing is sent to a child for this.

Observed on 2026-12-01 with a K100 RGB AIR as child 1 of the receiver:

- While the keyboard was switched off, and while it was asleep, the property read successfully and listed no children (value 0). No error reply and no missing reply were seen for it.
- After the keyboard was switched on, and after it was woken by a key press, the property listed child 1 again. How soon was not measured; the tool reads it every 5 seconds. The keyboard had come back in hardware mode, showing its own effect.
- The keyboard went to sleep about 15 minutes after it was last used, also with the property being read every 5 seconds.
- When the keyboard went to sleep or was switched off, the receiver's USB interfaces did not change; only this property did.

### 2.12 Reading stored resources

The tray app sends what this section describes only for the files `6D61` and `6D62` of a K100 RGB AIR connected by cable, as part of the keyboard's Store (section 2.13). Otherwise it is sent only by the read-only survey tool `python -m leanrgbcontrol.onboard`, to a device connected by cable, and only in the forms its guard allows (see `docs/ARCHITECTURE.md`).

Reading one resource, with the device in software mode:

1. Open on handle `1`: `08 0D 01 lo hi` (resource number, 16 bits, low byte first). For numbers up to `FF` this is the same packet as the open in section 2.4.
2. Length: `08 09 01`. The reply carries the length as 32 bits, low byte first, in bytes 5 to 8.
3. Contents: `08 08 01`, repeated. Each reply has its status in byte 2 and data from byte 3 to the end of the report: 61 bytes per reply with 64-byte reports, 1021 with 1024-byte reports. The same request is sent for the first and for every further chunk.
4. Close: `08 05 01 01`.

Observed on 2026-12-02 (K100 RGB AIR by cable, firmware 5.13.81; Ironclaw RGB Wireless by cable, firmware 5.1.135):

- Replies begin with `00` on both devices.
- Get property (`02`) for every number `00` to `FF`: an unsupported number answers status 5. The K100 RGB AIR answered 48 numbers, the Ironclaw 44. Property `13` is the firmware version and `14` the bootloader version (byte 3 major, byte 4 minor, bytes 5 and 6 the build, low byte first). Property `0E` read 900000 on both, the number of milliseconds in the 15 minutes after which the keyboard was seen to go to sleep; property `3D` read 7864320 on the K100 RGB AIR and 8388608 on the Ironclaw, and `3E` a value a little below it (7856128; 8124627). The meaning of `0E`, `3D` and `3E` is a reading of the numbers, not confirmed.
- In the length reply, byte 3 equalled the low four bits of the length on every resource seen. Byte 4 was `05` on the two resources that refused to be read and `08`, `09` or `0D` on the ones that could be read.
- K100 RGB AIR, resources `0000` to `00FF` (the survey tool never opens `03`, `05`, `06`, `12`, `14`, `24`, `35`, `3B`, `3C`): nine exist. A resource that does not exist answers its open with status 1.

| Resource | Length | Read | Contents as seen |
|---|---|---|---|
| `02` | 135 | yes | one byte per key (`39`, `3B` or `00`) |
| `0F` | 6 | yes | `13 00 01 00`, then the number `6D60` |
| `11` | 16 | yes | a 4-byte header (`5B AB 06 00`), then six 16-bit numbers: `6D60` to `6D65` |
| `13` | 4 | yes | `69 6C 00 00` |
| `22` | 414 | no: a read is answered with status 9 | the per-LED colour buffer this tool writes 413 bytes to |
| `25` | 12 | yes | `1D 00 01 00 0F 00 02 00 0F 00`, then `6D60` |
| `26` | 68 | yes | `1F 00 40 00`, then 32 characters of UTF-16 text (an identifier of the individual device; not recorded here) |
| `27` | 17412 | yes | `20 00 00 00`, then about 7 KB of ASCII text written by the firmware (a trace header with the firmware and radio versions, and a dump of 7 pages of 32 numbered values each), padded with zeros |
| `2E` | 42 | no: a read is answered with status 1 | (not read) |

- The six files that resource `11` lists, all readable:

| File | Length | Contents as seen (keyboard in factory state) |
|---|---|---|
| `6D60` | 60 | `1E F1`, then a table in which the numbers `6D63`, `6D61`, `6D64` and `6D65` appear at bytes 8, 12, 14 and 22, then a length byte `1B 00` and the 27-character name `K100 AIR WL Default Profile` with a closing zero |
| `6D61` | 8 | `69 6C 01 00 08 00`, then the number `6D62` |
| `6D62` | 136 | `22 00 03 04 00 00 01 FF FF FF FF 7C`, then 124 single bytes that mostly count upwards from `04` |
| `6D63` | 34 | `3D D4 05 00`, then five 6-byte entries: a 16-bit number (`4A`, `49`, `5D`, `5C`, `5E`) and four bytes (`01 00 00 00`; `FF FF FF 00`; `00 00 FF 00`; `FF FF FF 00`; `FF FF FF 00`) |
| `6D64` | 137 | `AF 0B 00 00 00 00`, then the same per-key bytes as resource `02` |
| `6D65` | 71 | `00 42`, twelve zero bytes, `06 01`, then zeros to the end |

- Ironclaw RGB Wireless: opening resource `22`, which it does not have, was answered with status 3 (on the K100 RGB AIR a missing resource answers status 1). The survey tool then treated status 3 as a reason to stop, so the Ironclaw's resources were not surveyed that day.

Observed on 2026-12-10 (Ironclaw RGB Wireless by cable; the firmware version was not read again that day):

- A resource the mouse does not have answers its open with status 3, and again when the open is repeated after a close. How "not there" was decided: after status 3 twice, the tool closes handle `1` and opens a resource that is known to exist (`01` in the first stage, `02` afterwards). That control open answered 0, and its close 0, every time (246 times in all): the resource is taken as not there. A status 3 that clears within milliseconds would be recorded the same way.
- Resources `0000` to `00FF` (the same nine numbers are never opened): six exist, the highest is `11`.

| Resource | Length | Read | Contents as seen |
|---|---|---|---|
| `01` | not told: the open and the close answer 0, the length request answers status 1 | not tried | the colour buffer the app writes to on handle `0` |
| `02` | 10 | yes | ten bytes `01` |
| `07` | 54 | yes | three records of 18 bytes that differ from each other in three or four bytes; meaning unknown; the bytes are not recorded here, as they may belong to the individual device |
| `08` | 59 | yes | `1E F1 00 00 00 00`, then the 16-bit numbers `6D6A`, `6D6C`, `0000`, `6D6B`, `6D69`, zeros up to byte 29, a length `1A 00` and the 26-character name `IRONCLAW RGB WIRELESS HW 2` with a closing zero |
| `09` | 59 | yes | the same layout with the numbers `6D76`, `6D78`, `0000`, `6D77`, `6D75` and the name `IRONCLAW RGB WIRELESS HW 3` |
| `11` | 70 | yes | a 4-byte header (`00 00 21 00`), then 33 16-bit numbers: `6D60` to `6D80` |

- Each resource that was read was read twice, and the two copies were equal.
- In the length reply, byte 3 again equalled the low four bits of the length. Byte 4 was `0E` on `02`, `07`, `08` and `09`, and `0A` on `11`.
- Resources `08` and `09` have the layout of the keyboard's file `6D60` (`1E F1`, a table of file numbers, a length and a name), so they read as two stored profiles, each naming four of the files that `11` lists. In `11`, bytes 2 and 3 hold the number of entries on both devices (6 on the keyboard, 33 on the mouse).
- None of the 33 files `6D60` to `6D80` was opened: the survey tool opens numbers above `00FF` on the K100 RGB AIR only.

Later found (section 2.13): `6D62` is the lighting effect the keyboard shows by itself, the bytes after its 12-byte header are LED numbers, and `6D61` is a list with one entry that points at it.

Not confirmed: what the other files mean beyond what the bytes show; that `08` and `09` are profiles, and where a first profile is kept; whether opening or reading has any effect on the device (none was seen: the keyboard and the mouse behaved normally after every stage); anything about writing to them, except for `6D62` (section 2.13). The survey tool has never written to any of them.

### 2.13 Stored lighting effect of the K100 RGB AIR

The tray app sends what this section describes only when the user clicks **Store**, **Restore factory effect** or **Read what is stored** on the row of a K100 RGB AIR connected by cable (or **Yes** to replace an effect stored by other software), and only in the forms of `k100_store.EffectSession` (see `docs/ARCHITECTURE.md`). It sends at most one write packet per click, never a second time, and only one of two images: the factory content or a static colour, each built from the file just read, and only when the firmware is 5.13.81 and bytes 11 to 135 of the file are the LED list seen on the keyboard below. **Read what is stored** never writes. The separate trial tool `python -m leanrgbcontrol.storetrial` sends it too, in the forms its guard allows. What is observed below was observed with the trial tool on 2026-12-02. On 2026-12-10 the app's own sequence was run on the same keyboard: **Read what is stored** three times (once while keys were pressed and the wheel was turned; nothing unasked arrived on the interface), a store of `FFFF00`, the factory content, and a store of `004DFF`, each write answered with status 0 and read back equal; after the factory write the trial tool's `check` read the factory content. With the app quit and nothing else talking to it, the keyboard, on the receiver, kept the last colour sent and showed the stored effect by itself within a few minutes.

File `6D62` (section 2.12) is the lighting effect the keyboard shows by itself. Its layout, as far as two contents show it:

| Byte | Meaning | Factory content | Static colour |
|---|---|---|---|
| 0-1 | effect number, 16 bits, low byte first | `22 00` | `7E 20` |
| 2 | colour mode | `03` | `01` |
| 3 | speed | `04` | `00` |
| 4-5 | | `00 00` | `00 00` |
| 6 | number of colours | `01` | `01` |
| 7-10 | one colour: `FF`, blue, green, red | `FF FF FF FF` | `FF B G R` |
| 11 | number of LEDs | `7C` (124) | `7C` |
| 12-135 | one byte per LED | 124 LED numbers | the same 124 bytes |

Replacing the file, with the keyboard in software mode:

1. Close handle `1`, open on handle `1`: `08 0D 01 62 6D`, length: `08 09 01` (the reply carried `08 0D 88 00 00 00` in bytes 3 to 8).
2. Write: `08 06 01 88 00 00 00`, then the 136 bytes, in one packet (1024-byte reports).
3. Close: `08 05 01 01`. Then hardware mode as in section 2.10.

Observed on 2026-12-02 (K100 RGB AIR by cable, firmware 5.13.81), three writes: factory to static yellow `FFFF00`, back to the factory content, then static `004DFF`:

- Each write was answered with status 0, and the file read back twice, byte for byte, as what was sent.
- After the tool had put the keyboard back in hardware mode, the keyboard showed the new effect at once on all keys: yellow for `FF 00 FF FF` in bytes 7 to 10, so the order is blue, green, red.
- The static colour was still shown after the keyboard had been unplugged, switched off and on with its power switch, both on the wireless receiver and by cable again, with no program running.
- Writing the factory content back brought the factory effect back.
- The keyboard's own shortcut FN+0 (a static colour, red on first press) did not change `6D62`; FN+backtick returned the keyboard to the stored effect.

Not confirmed: anything about other effects, other lengths, more than one colour, the top light bar, other firmware versions, writing through the wireless receiver, and how many writes the memory takes.

## 3. Lighting hub protocol

Used by the Lighting Node PRO and the iCUE LT100 Smart Lighting Tower. Interface match: usage page `FFC0`, any interface number, any usage.

### 3.1 Transport

- Output report length from the HID capabilities, 65 if it cannot be read. Input report length from the HID capabilities, 17 if it cannot be read. Each is replaced on its own when it reads as 0.
- Every packet is padded with `00` to the output report length.
- If the write call reports a failure, the operation fails with an error.
- After every packet one reply is read: read size is the input report length (17 = report ID + 16 bytes), timeout 100 ms (200 ms in the stored-effect sequence, section 3.6). Every command answers with a 16-byte reply. This tool does not interpret it: the reply is read and discarded.
- The only reply that is checked: a commit that gets no reply at all fails with an error, except the commit of the stored-effect sequence. A missing reply to any other command is not an error.
- The interface is opened on first use and kept open between operations, so the keep-alive uses the same handle. It is closed on release, and before re-detection.

### 3.2 Commands

Channels are numbered from 0: the Lighting Node PRO has channels `00` and `01`, the LT100 has channel `00`.

| Packet (after the report ID) | Meaning |
|---|---|
| `38 ch mode` | Channel mode: `01` hardware (onboard effect), `02` software (host-driven) |
| `34 ch` | Lead-in: must come before the colour packets of the channel |
| `32 ch start count plane data...` | Colour values for LEDs `start` to `start + count − 1`. `count` is at most 50 (decimal, `32`). `plane` is `00` red, `01` green, `02` blue. `data` is `count` bytes, one per LED. |
| `33 FF` | Commit: show what was sent |

`start` and `count` are single bytes. With the 204 limit, `start` takes the values 0, 50, 100, 150 and 200 (decimal).

### 3.3 Sequence for a static colour

1. Multiply the colour by the hub's output scale (section 1).
2. For each channel in increasing order whose LED count is at least 1 (channels with 0 LEDs get no packets at all):
   1. `38 ch 02` (software mode)
   2. `34 ch` (lead-in)
   3. For each chunk of at most 50 LEDs, starting at LED 0: `32 ch start count 00 R...`, then `32 ch start count 01 G...`, then `32 ch start count 02 B...`. Red, green and blue are sent in that order within each chunk, before the next chunk.
3. One `33 FF` after all channels. It is sent even when every channel has 0 LEDs.

Example: 120 LEDs on a channel gives chunks of 50, 50 and 20 LEDs (`start` 0, 50, 100; decimal), nine `32` packets in all. 204 LEDs gives chunks of 50, 50, 50, 50 and 4.

The hub offers no way to ask how many LEDs hang on a channel, so the count comes from the settings; at most 204 are addressed. Observed: addressing more LEDs than a channel has caused no visible problem; LEDs past the configured count stay unlit.

### 3.4 Keep-alive

- Observed: when the host sends nothing for roughly 20 s, the hub goes back to its own hardware effect.
- This tool re-sends the commit `33 FF` every 5 s on the held handle (opening it if it is not open). Nothing else is sent. No reply to the commit fails the keep-alive.

### 3.5 Release

For every channel of the product in increasing order, including channels with 0 LEDs: `38 ch 01`. No commit follows. Then the interface is closed, also when release fails part-way.

### 3.6 Stored effect (hardware mode)

A channel in hardware mode (`38 ch 01`) runs an effect stored in the hub's memory, with no host traffic. One of the stored effects is a static colour. Writing the stored effect changes the hub's memory; it is sent only when the user asks for it.

Commands, after the report ID:

| Packet (after the report ID) | Meaning |
|---|---|
| `37 ch` | Clear the effects stored for the channel |
| `35 ch ...` (24 bytes, layout below) | Store one effect group for the channel |
| `39 ch percent` | Brightness of the stored effect, in percent. This tool always sends `64` (100 decimal) |

Stored group, 24 bytes:

| Byte | Content |
|---|---|
| 0 | `35` |
| 1 | Channel |
| 2 | Always `00` |
| 3 | LED count of the group |
| 4 | Effect: `04` static colour, `00` rainbow wave |
| 5 | `01` |
| 6 | `01` |
| 7 | `00` |
| 8 | `00` |
| 9 | R |
| 10 | G |
| 11 | B |
| 12 to 23 | `00` (twelve bytes) |

For effect `04` the colour is multiplied by the hub's output scale (section 1), as for a colour sent in software mode. Effect `00` is stored with R, G and B all `00`.

Sequence:

1. For each of the product's own channels in increasing order (two on the Lighting Node PRO, one on the LT100, also when the LED-count setting lists more) whose LED count is at least 1:
   1. `37 ch` (clear)
   2. `34 ch` (lead-in)
   3. `38 ch 01` (hardware mode)
   4. `35 ch 00 count effect 01 01 00 00 R G B`, then twelve `00` bytes
   5. `39 ch 64` (brightness 100 %)
2. One `33 FF` after all channels. It is sent even when every channel has 0 LEDs.

The LED count is the same one used for colour (section 3.3), clamped to 0 to 204 (decimal). A channel with 0 LEDs gets no packets and keeps whatever it has stored.

After every packet of this sequence, the commit included, one reply is read with the input report length as size and a 200 ms timeout. The reply is discarded; a missing reply is not an error, also for the commit. A failed write is an error. The interface is the held handle of section 3.1 (opened if it is not open) and stays open afterwards, also when the sequence fails part-way.

Example, Lighting Node PRO with 120 LEDs on each channel, static colour `00 FF 00` (bytes after the report ID, padding omitted):

```
37 00
34 00
38 00 01
35 00 00 78 04 01 01 00 00 00 FF 00 00 00 00 00 00 00 00 00 00 00 00 00
39 00 64
37 01
34 01
38 01 01
35 01 00 78 04 01 01 00 00 00 FF 00 00 00 00 00 00 00 00 00 00 00 00 00
39 01 64
33 FF
```

- The stored effect cannot be read back from the hub.
- How many times a hub's memory can be written is not documented.

Observed on 2026-12-01:

- Both hubs show the stored colour with no host traffic, for minutes; a colour sent in software mode falls back after about 20 s (section 3.4).
- The LT100 keeps the stored colour through a loss of power.
- After normal software-mode operation (sections 3.3 and 3.4) stops, both hubs fall back to the stored colour.
- Storing the rainbow wave (effect `00`) on the LT100 brought back a rainbow that, by eye, matched the one it showed before anything was stored.
- On the LT100 a stored static colour looked dimmer, by eye, than the same colour value sent in software mode. Not measured, and not compared on the Lighting Node PRO.

Not confirmed on hardware: that the Lighting Node PRO keeps the stored colour through a loss of power; storing the rainbow wave (effect `00`) on the Lighting Node PRO; whether the stored brightness value is honoured.

## 4. MM800 protocol

Used by the MM800 RGB Polaris. Interface match: interface 0, usage page `FFC2`, any usage.

### 4.1 Transport

- Output report length from the HID capabilities, 65 if it cannot be read; input report length the same way, 17 if it cannot be read.
- Every packet is padded with `00` to the output report length.
- If the write call reports a failure, the operation fails with an error.
- After each packet one read is done with the input report length as size and a 50 ms timeout. No reply from the pad has been observed; the wait happens regardless. Any reply is never examined, and its absence is not an error. The wait is kept because it also spaces the packets apart.
- The interface is opened at the start of each operation and closed at its end, also when the operation fails.

### 4.2 Packets

Bytes after the report ID; every packet is then padded with `00` to the output report length.

| # | Bytes | Meaning |
|---|---|---|
| 1 | `07 05 02 00 01` | First mode select: software |
| 2 | `07 04 02 00 00` | Second mode select: software |
| 3 | `07 22 14 00` then `R G B` × 15 (45 bytes; 49 bytes in all) | The 15 zone colours |
| 4 | `07 05 01 00 01` | First mode select: hardware |
| 5 | `07 04 01 00 00` | Second mode select: hardware |

The two mode selects carry the same value in their third byte: `02` software, `01` hardware. The first (`05`) always ends `00 01` and is sent before the second (`04`), which ends `00 00`.

The byte `14` in packet 3 is sent as is; it is not the zone count.

### 4.3 Sequences

- Static colour: packets 1, 2, 3, in that order, each followed by the 50 ms wait.
- Release: packets 4, 5, in that order, each followed by the 50 ms wait.
- No keep-alive. Observed: the pad stays in software mode with no further traffic, until it is set back to hardware mode or loses power.

## 5. Error rules

Modern peripherals:

- Report size: the real output report length; 65 if it cannot be read. Replies are read with a 500 ms timeout.
- A failed write is not an error by itself. The missing reply that follows is.
- A missing reply, or a reply shorter than 3 bytes, counts as a failed status.
- Close handle, set mode and set brightness: the status is ignored.
- Mode switch: success is decided by reading the mode back. Anything other than software mode is an error that names the device. For a receiver child the message tells the user to re-plug the receiver or wake the device. The receiver's own mode switch before a child's apply is not checked.
- Per-LED endpoint `22`: a non-zero status triggers the fallback to endpoint `01`. If that also fails, it is an error.
- Colour write and continuation packets: a non-zero status is an error and stops further continuation packets.
- The colour is remembered before the device is touched, so that the next keep-alive can apply it again if it then finds the device out of software mode.
- Keep-alive does nothing until a colour has been set. Then it pings and reads the mode; any mode other than software, including an unreadable one, re-applies the remembered colour. Software mode means no re-apply, even if the last apply failed. An interface that cannot be opened fails the keep-alive. If the re-apply fails, the keep-alive fails with that error.
- A get-property reply with status `00` but fewer than 5 bytes counts as unreadable.
- An apply error caused by a missing or short reply gives the status as -1.
- Receiver children are addressed by child number through the receiver's interface. The receiver itself is put in software mode first. The receiver reset is never sent.
- Release closes handles 0, 1 and 2 and sets hardware mode.
- Each operation opens the interface and closes it again.

Lighting hubs:

- The colour is multiplied by the hub's output scale before sending.
- Per channel with at least one LED: software mode, lead-in, then colour data in chunks of at most 50 LEDs, red, green and blue planes in that order within each chunk. One commit after all channels.
- Every command's 16-byte reply is read with a 100 ms timeout (200 ms when storing) and discarded. If the report lengths cannot be read, 65 out and 17 in are used.
- A failed write is an error. No reply at all to a commit is an error, except when storing an effect. Nothing else is an error.
- The handle stays open between calls. Keep-alive re-sends the commit.
- Release sets every channel to hardware mode, including channels with 0 LEDs, and closes the handle.
- The stored effect is written only when the user asks. Per channel of the product with at least one LED: clear, lead-in, hardware mode, the effect group, brightness 100 %. One commit after all channels. Every reply is read with a 200 ms timeout and discarded.

MM800:

- No reply from the pad has been observed. Colour: first and second mode select to software, then the 15 zone colours. Release: first and second mode select to hardware. No keep-alive.
- After each packet, wait up to 50 ms for a reply; the wait happens regardless.
- A failed write is an error.

Detection:

- Order of the devices found, which is the row order in the window: K100 RGB AIR by cable, Ironclaw by cable, receiver children (in child-number order), MM800, Lighting Node PRO, LT100.
- Cable detection matches product IDs `1BAB` and `1B4C` only. `1B66` and `2B32` are matched only as receiver children.
- A device connected by cable and also paired to the receiver is driven once, by cable.
- A receiver child with an unknown or unreadable product ID is skipped with a warning.
- A failure while detecting one product, or one receiver, does not stop the detection of the others. The Lighting Node PRO and the LT100 are detected separately.
- Cable, hub and MM800 detection is enumeration only: nothing is opened, nothing is sent. Only the receiver is opened during detection.
- A failure on one device while applying a colour or releasing does not stop the other devices.

## 6. Scope

This tool sends only the commands documented here. A hub's stored effect is written only when the user asks for it. The tool never sends firmware, fan or receiver-reset commands. Of the stored profile of a keyboard, the tray app writes one file: the stored lighting effect (`6D62`) of a K100 RGB AIR connected by cable, only when the user clicks for it, at most once per click, and only as a static colour or the factory content, in the forms of section 2.13; for that, and for **Read what is stored**, it reads `6D61` and `6D62` (section 2.12). It writes no other stored file, nothing through the wireless receiver, and nothing of a mouse's stored profile. The separate survey tool of section 2.12 reads stored resources of a keyboard or mouse connected by cable; it cannot write to them. The separate trial tool of section 2.13 writes one file, the stored lighting effect of a K100 RGB AIR connected by cable, at most once per run, and only as a static colour or the factory content.

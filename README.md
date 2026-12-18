# ASUS ROG laptop keyboard not working? "ITE Upgrade Mode" (048D:89DB) fix

**Your ASUS ROG / TUF / Zephyrus / Flow / Strix laptop's built-in keyboard stopped working completely, even in the BIOS, while USB keyboards still work?** Open Device Manager. If you see **"ITE Upgrade Mode"** or a device with hardware ID **`USB\VID_048D&PID_89DB`** in place of the ASUS keyboard (**"N-KEY Device"**, `USB\VID_0B05&PID_19B6`), this repo is for you.

`bitfix` finds the **leaked bit(s)** in your keyboard controller's firmware and builds a repaired copy of **your own firmware**. Then you write it back with [itefix](https://github.com/TeaFaris/ite-upgrade-mode-fix). You don't have to wait for someone with the same laptop to share a clean dump.

> ✅ **Tested and working:** ROG Zephyrus G14 **GA401QM** (2021), firmware `FGA01200.GA401QM.005`. The keyboard had been dead for a week. It was fixed by clearing **1 bit**, and has worked normally since.

> ⭐ **If this fixes your keyboard, please star the repo.** It helps the next person with a dead ASUS keyboard find it.

---

## Symptoms (any of these)

- The laptop keyboard stopped working suddenly. Touchpad and USB keyboards still work.
- The keyboard is dead in the **BIOS too** (F2 doesn't work at boot).
- It **worked on and off** for a while, then stopped for good.
- Keyboard backlight, Fn keys and Armoury Crate / G-Helper keyboard settings stopped working too.
- Device Manager shows **"ITE Upgrade Mode"** or **"USB Input Device" `048D:89DB`**.
- G-Helper log says `Input device not found` / `Aura Probe: no device`.
- Nothing helped: reinstalling drivers or Armoury Crate, BIOS update or downgrade, EC reset (holding the power button for 40 s), battery disconnect, Windows reinstall.

**Quick check (PowerShell):**
```powershell
Get-PnpDevice -PresentOnly | Where-Object InstanceId -match 'VID_048D&PID_89DB|VID_0B05&PID_19B6' | Format-Table Status,FriendlyName,InstanceId
```
If you see `048D&PID_89DB` and no `0B05&PID_19B6`, your keyboard chip is stuck in upgrade mode.

## Why it happens

The keyboard is run by a small **ITE microcontroller** (IT8297 family) on the mainboard. Its firmware lives in flash memory. Over the years, a flash cell can **lose charge**, and a bit that should be `0` reads as `1`. The firmware's checksum then fails. The chip refuses to start the keyboard firmware and drops into its **ISP bootloader** ("ITE Upgrade Mode"), waiting for new firmware.

- A **weak** bit can read correctly on some startups and wrong on others. That's why the keyboard works on and off before it dies completely.
- **Replacing the keyboard doesn't fix it.** The chip is on the mainboard, not in the keyboard.
- ASUS doesn't publish this firmware for most models, so there's usually nothing official to flash.

The good news: a leak only turns `0` into `1`, and the checksum tells you **exactly how much** was added. If the checksum is `0x20` too high, one bit of value `0x20` leaked. `bitfix` finds where it is and proves the fix with the checksum before writing anything.

## How to fix it (Windows)

You need an **external keyboard** and the **charger plugged in**.

### ⚡ Easy way: one zip, one double-click (Windows, no Python, no commands)

**[⬇️ Download `bitfix-v1.1-windows.zip`](https://github.com/mohamedfashraf/ite-bitfix/releases/latest/download/bitfix-v1.1-windows.zip)**. It includes everything (bitfix + [itefix](https://github.com/TeaFaris/ite-upgrade-mode-fix) v0.6.0).

1. **Extract** the zip to a folder. Don't run it from inside the zip.
2. **Double-click `bitfix.exe`.**
   *If you see "Windows protected your PC": click **More info → Run anyway**. The exe just isn't code-signed.*
   *If it says itefix can't open the chip: right-click `bitfix.exe` → **Run as administrator**.*
3. It does everything by itself and explains each step:
   1. checks the keyboard chip *(read only)*
   2. backs it up to a `backups` folder *(read only)*
   3. finds the leaked bit(s)
   4. shows what it will write and **asks you first**
4. When it asks, check that itefix reports the same leaked bit(s) bitfix found (e.g. `1 leaked bit(s) at 0x16900`). Then type **`YES`** in **capital letters** and press Enter.
5. When it says **DONE**: Start → Power → **Shut down** (not Restart), wait 10 seconds, and turn it on. ✅

The zip includes a **`START HERE.txt`** with these steps and what to do if anything looks different.

---

### Manual way (any OS, or if you want to see each step)

Use `python bitfix.py ...` with [Python 3](https://www.python.org/downloads/) (standard library only), or `bitfix.exe ...` from the zip, and [itefix](https://github.com/TeaFaris/ite-upgrade-mode-fix/releases).

### 1. Back up your chip (read only)
Download **`itefix-cli.exe`** from the [itefix releases](https://github.com/TeaFaris/ite-upgrade-mode-fix/releases). Then, in an **Admin** PowerShell:
```powershell
.\itefix-cli.exe dump -o mykeyboard.bin
```
**Keep this file safe.** It's a copy of your chip. (Running `itefix.exe` also saves a backup automatically, named like `itefix-backup-YYYYMMDD-HHMMSS.bin` in your user folder.)

### 2. Look at it
```powershell
python bitfix.py info mykeyboard.bin
```
```
app A      : 0x02000-0x1dfff  FGA01200.GA401QM.005  checksum BAD (stored 0x77f0, calc 0x77d0, bytes sum 0x20 too high)
             excess is a power of two -> most likely ONE leaked bit of value 0x20
```

### 3. Find and repair the leaked bit
```powershell
python bitfix.py repair mykeyboard.bin -o repaired.bin
```
It first looks for a **stray bit in empty padding**, which needs no reference. That's where the bit was on the GA401QM:
```
candidates : 1
   0x16900 bit 0x20  [padding] lone 0x20 with 10887 zero bytes before and 29439 after
solutions  : 1
wrote repaired.bin
   bits changed : 1   (all 1 -> 0, nothing else touched)
   checksum     : 0x77f0 = stored 0x77f0  OK
```
If that isn't enough, add a **reference dump from a related model** (see below):
```powershell
python bitfix.py repair mykeyboard.bin --ref FGA01200.GA503QC.009.bin -o repaired.bin
```
bitfix **only writes a file when there's exactly one answer** that makes the checksum correct. Otherwise it stops and tells you.

### 4. Write it back
```powershell
.\itefix-cli.exe refresh --ref repaired.bin --slots A
```
Check that it reports only the leaked bit(s) bitfix found (for example `1 leaked bit(s) at 0x16900`). Then type **`YES` in capitals**. Lowercase `yes` cancels.

### 5. Shut down, then turn the laptop on
Use Start → Power → **Shut down** (not Restart), wait 10 seconds, and power on. Your keyboard should be back.

🎉 **Did it work?** Please **⭐ star this repo** and open an issue with your laptop model and firmware string (from `bitfix info`). Every confirmed model helps the next person, and stars help people searching for this fix find it.

## Different laptop? How to compare and fix

| Your situation | What to do |
|---|---|
| Someone shared a dump of **your exact model and firmware version** | Use itefix directly: `itefix-cli refresh --ref their.bin --slots A`. It handles same-version leaks itself. |
| No dump for your model | `python bitfix.py repair yours.bin -o repaired.bin`. The padding check often finds the bit with no reference. |
| Padding check finds nothing or several options | Get a **reference from a related model** with the **same bootloader** and layout, then add `--ref`. |

**Picking a reference:** start with `python bitfix.py compare yours.bin reference.bin`.
- The **bootloader must be identical** (0 bytes differ). If it isn't, pick another reference.
- The firmware should be the **same family**. For example, `FGA012xx` / `FGA013xx` with the slot table at `0x3FC00` covers the GA401Q, GA503Q, GA402R and GU603Z.
- The [itefix firmware folder](https://github.com/TeaFaris/ite-upgrade-mode-fix/tree/main/firmware) has official images for many models. The GA401QM was fixed using `FGA01200.GA503QC.009` from there as the reference.

A different firmware version is **only used to locate the bit**. bitfix always repairs **your own** firmware, so you keep the right keymap and settings for your laptop. It never writes the reference itself.

**How bitfix finds candidates:**
- `padding`: a lone set bit inside long runs of `0x00`. Unused space should be empty, so a single bit there is almost certainly a leak.
- `aligned`: the same address in the reference, with identical bytes around it, where your dump has an extra bit set.
- `shifted`: the code moved between versions. The surrounding bytes with the bit cleared appear exactly once in the reference.

Every candidate set is checked against the **checksum excess**. Only a combination that makes the stored and calculated checksums match is accepted.

## Supported layouts

| Layout | Models (known / expected) | Status |
|---|---|---|
| `zephyrus-2021`: app A `0x2000`, app B `0x20000`, slot table `0x3FC00`, firmware `FGA012xx`/`FGA013xx`, chip ITE8259 | Zephyrus G14 GA401Q\*, G15 GA503Q\*, GA402R\*, GU603Z\* | ✅ verified on GA401QM |

Other layouts: `bitfix info` exits with "unknown flash layout". Please **open an issue** with the `info` output (and your dump if you're OK sharing it), and support can be added.

## Safety

- bitfix **never touches hardware**. It only reads your dump and writes a new file.
- It **only clears bits** (1 → 0), exactly as many as the checksum says leaked, and **never changes the bootloader**.
- itefix's `refresh` writes **app A only**. The bootloader stays intact, so even if something goes wrong, the chip can still be recovered in upgrade mode.
- **Keep your original dump.** Don't flash a different model's firmware. Answer **NO** if a tool reports far more differences than expected or asks you to override a check.
- No warranty: this is a community tool. ASUS service is the official route.

## Credits

- [TeaFaris/ite-upgrade-mode-fix](https://github.com/TeaFaris/ite-upgrade-mode-fix) (**itefix**) does the reading and writing of the chip. bitfix just figures out *what* to write when no clean dump exists for your model.
- The ROG forum users who first documented the `048D:89DB` failure.

Not affiliated with ASUS or ITE.

---

**Keywords:** ASUS keyboard not working, ROG keyboard stopped working, ITE Upgrade Mode, ITE Tech, VID_048D PID_89DB, 048D:89DB, N-KEY Device, 0B05:19B6, IT8297, ITE8291, keyboard dead in BIOS, Zephyrus G14 keyboard not working, GA401QM, GA401QC, GA401QE, GA401QH, GA401QI, Zephyrus G15 GA503Q, GA402R, Zephyrus M16 GU603Z, ROG Flow, Strix, TUF, keyboard MCU firmware, Armoury Crate keyboard not detected, G-Helper input device not found, laptop keyboard firmware corrupted.

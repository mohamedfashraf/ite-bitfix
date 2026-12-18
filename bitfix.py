#!/usr/bin/env python3
"""
bitfix - find and repair leaked bits in ASUS ITE keyboard-controller dumps.

When an ASUS laptop keyboard shows up as "ITE Upgrade Mode" (USB 048D:89DB),
the firmware in the controller's flash often has one or a few bits that leaked
from 0 to 1 (flash cells lose charge as they age). The app checksum then fails
and the chip refuses to start the keyboard firmware.

This tool works on a 256 KB dump (made with itefix or any read-only dumper).
It never talks to hardware; it only reads files and writes a repaired copy.

    python bitfix.py info     <dump.bin>
    python bitfix.py compare  <dump.bin> <reference.bin>
    python bitfix.py find     <dump.bin> [--ref reference.bin]
    python bitfix.py repair   <dump.bin> [--ref reference.bin] -o repaired.bin

Only the standard library is used (Python 3.8+).
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import os
import sys
from dataclasses import dataclass

DUMP_SIZE = 0x40000

# Known flash layouts. "sum_start" is where the summed region starts (the 2-byte
# checksum itself sits at app_start, big-endian). Checksum = -(sum of bytes) & 0xFFFF.
LAYOUTS = {
    # Zephyrus 2021-2022 family (GA401Q*, GA503Q*, GA402R*, GU603Z*): slot table at 0x3FC00,
    # firmware strings FGA012xx / FGA013xx. Verified on GA401QM FGA01200.GA401QM.005.
    "zephyrus-2021": dict(app_a=(0x2000, 0x1E000), app_b=(0x20000, 0x3C000), slot_table=0x3FC00),
}


# --------------------------------------------------------------------------- helpers

def load(path: str) -> bytes:
    with open(path, "rb") as f:
        data = f.read()
    if len(data) != DUMP_SIZE:
        sys.exit(f"error: {path} is {len(data)} bytes, expected {DUMP_SIZE} (256 KB raw dump)")
    return data


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest().upper()


def ascii_strings(b: bytes, lo: int, hi: int, min_len: int = 8):
    cur, start = bytearray(), lo
    for i in range(lo, hi):
        c = b[i]
        if 32 <= c < 127:
            if not cur:
                start = i
            cur.append(c)
        else:
            if len(cur) >= min_len:
                yield start, cur.decode()
            cur = bytearray()


def firmware_name(b: bytes, lo: int, hi: int) -> str | None:
    for _, s in ascii_strings(b, lo, min(hi, lo + 0x200)):
        if s.startswith("FGA"):
            return s.split()[0]
    return None


def bootloader_name(b: bytes) -> str | None:
    for _, s in ascii_strings(b, 0, 0x2000):
        if "BOOT" in s:
            i = s.find("IT")
            return s[i:] if i != -1 else s
    return None


def stored_checksum(b: bytes, app_start: int) -> int:
    return b[app_start] << 8 | b[app_start + 1]


def calc_checksum(b: bytes, app_start: int, app_end: int) -> int:
    return (-sum(b[app_start + 2:app_end])) & 0xFFFF


def is_blank(b: bytes, lo: int, hi: int) -> bool:
    return all(x == 0xFF for x in b[lo:hi])


@dataclass
class App:
    name: str
    start: int
    end: int
    blank: bool
    fw: str | None
    stored: int
    calc: int

    @property
    def ok(self) -> bool:
        return not self.blank and self.stored == self.calc

    @property
    def excess(self) -> int:
        """How much more the bytes sum to than they should (leaks only add)."""
        return (self.stored - self.calc) & 0xFFFF


def apps(b: bytes, layout: str) -> list[App]:
    out = []
    lay = LAYOUTS[layout]
    for name in ("app_a", "app_b"):
        lo, hi = lay[name]
        blank = is_blank(b, lo, hi)
        out.append(App(name.replace("_", " ").upper().replace("APP ", "app "), lo, hi, blank,
                       None if blank else firmware_name(b, lo, hi),
                       stored_checksum(b, lo), calc_checksum(b, lo, hi)))
    return out


def detect_layout(b: bytes) -> str:
    # Only one layout is known so far; check it looks right.
    lay = LAYOUTS["zephyrus-2021"]
    if firmware_name(b, *lay["app_a"]) or firmware_name(b, *lay["app_b"]):
        return "zephyrus-2021"
    sys.exit("error: unknown flash layout (no FGA firmware string at 0x2000 or 0x20000). "
             "Please open an issue with `bitfix.py info` output.")


def damaged_app(b: bytes, layout: str) -> App:
    bad = [a for a in apps(b, layout) if not a.blank and not a.ok]
    if not bad:
        sys.exit("nothing to fix: every non-blank app has a correct checksum.")
    return bad[0]


# --------------------------------------------------------------------------- candidate search

@dataclass(frozen=True)
class Cand:
    addr: int
    bit: int          # bit value, e.g. 0x20
    how: str          # which method found it
    note: str = ""


def bits_of(v: int):
    return [1 << i for i in range(8) if v & (1 << i)]


def find_padding(b: bytes, lo: int, hi: int, min_run: int = 64) -> list[Cand]:
    """Stray set bits inside long runs of 0x00 padding. Needs no reference."""
    out = []
    i = lo + 2
    while i < hi:
        if b[i] == 0:
            j = i
            while j < hi and b[j] == 0:
                j += 1
            # look at isolated non-zero bytes that sit between two long zero runs
            k = j
            if k < hi and b[k] != 0:
                m = k + 1
                while m < hi and b[m] == 0:
                    m += 1
                before, after = k - i, m - k - 1
                if before >= min_run and after >= min_run and bin(b[k]).count("1") <= 2:
                    for bit in bits_of(b[k]):
                        out.append(Cand(k, bit, "padding",
                                        f"lone 0x{b[k]:02x} with {before} zero bytes before and {after} after"))
            i = j + 1
        else:
            i += 1
    return out


def find_aligned(b: bytes, ref: bytes, lo: int, hi: int, window: int = 12) -> list[Cand]:
    """Same address in the reference, identical neighbourhood, dump has extra bit(s) set."""
    out = []
    for i in range(lo + 2, hi):
        x = b[i] ^ ref[i]
        if x and (b[i] & x) == x and bin(x).count("1") <= 2:
            if b[i - window:i] == ref[i - window:i] and b[i + 1:i + 1 + window] == ref[i + 1:i + 1 + window]:
                for bit in bits_of(x):
                    out.append(Cand(i, bit, "aligned", f"ref has 0x{ref[i]:02x}, dump has 0x{b[i]:02x}"))
    return out


def find_shifted(b: bytes, ref: bytes, lo: int, hi: int, window: int = 12) -> list[Cand]:
    """Code moved between versions: the neighbourhood with the bit cleared appears exactly once
    in the reference, while the neighbourhood as it is does not appear at all."""
    out = []
    for i in range(lo + 2 + window, hi - window):
        v = b[i]
        if not v:
            continue
        orig = b[i - window:i + 1 + window]
        if orig.count(0) > len(orig) - 3:   # too empty to be meaningful; padding method covers it
            continue
        if ref.find(orig) != -1:
            continue
        for bit in bits_of(v):
            ctx = b[i - window:i] + bytes([v & ~bit]) + b[i + 1:i + 1 + window]
            j = ref.find(ctx)
            if j != -1 and ref.find(ctx, j + 1) == -1:
                out.append(Cand(i, bit, "shifted", f"matches reference at 0x{j + window:05x}"))
    return out


def solve(app: App, cands: list[Cand], b: bytes, max_bits: int = 3):
    """Pick sets of candidate bits whose values add up to the checksum excess."""
    target = app.excess
    uniq = {}
    for c in cands:
        uniq.setdefault((c.addr, c.bit), c)
    pool = list(uniq.values())
    sols = []
    for n in range(1, max_bits + 1):
        for combo in itertools.combinations(pool, n):
            if sum(c.bit for c in combo) & 0xFFFF != target:
                continue
            fixed = bytearray(b)
            for c in combo:
                fixed[c.addr] &= ~c.bit & 0xFF
            if calc_checksum(fixed, app.start, app.end) == app.stored:
                sols.append(combo)
        if sols:
            break
    return sols


# --------------------------------------------------------------------------- commands

def cmd_info(a):
    b = load(a.dump)
    layout = detect_layout(b)
    print(f"file       : {a.dump}")
    print(f"sha256     : {sha256(b)}")
    print(f"layout     : {layout}")
    print(f"bootloader : {bootloader_name(b)}")
    for app in apps(b, layout):
        if app.blank:
            print(f"{app.name:10s} : 0x{app.start:05x}-0x{app.end - 1:05x}  blank")
            continue
        state = "OK" if app.ok else f"BAD (stored 0x{app.stored:04x}, calc 0x{app.calc:04x}, " \
                                    f"bytes sum 0x{app.excess:x} too high)"
        print(f"{app.name:10s} : 0x{app.start:05x}-0x{app.end - 1:05x}  {app.fw}  checksum {state}")
        if not app.ok:
            bits = bits_of(app.excess) if app.excess < 0x100 else []
            if app.excess and app.excess & (app.excess - 1) == 0:
                print(f"             excess is a power of two -> most likely ONE leaked bit of value 0x{app.excess:x}")
            elif bits:
                print(f"             excess 0x{app.excess:x} -> a few leaked bits, e.g. {', '.join(hex(x) for x in bits)}")


def cmd_compare(a):
    b, r = load(a.dump), load(a.ref)
    layout = detect_layout(b)
    lay = LAYOUTS[layout]
    regions = [("bootloader", 0, lay["app_a"][0]), ("app A", *lay["app_a"]),
               ("gap", lay["app_a"][1], lay["app_b"][0]), ("app B", *lay["app_b"]),
               ("tail", lay["app_b"][1], lay["slot_table"]), ("slot table", lay["slot_table"], DUMP_SIZE)]
    print(f"dump : {firmware_name(b, *lay['app_a'])}   bootloader {bootloader_name(b)}")
    print(f"ref  : {firmware_name(r, *lay['app_a'])}   bootloader {bootloader_name(r)}")
    for name, lo, hi in regions:
        d = [i for i in range(lo, hi) if b[i] != r[i]]
        up = [i for i in d if (b[i] & ~r[i]) and not (r[i] & ~b[i])]
        print(f"{name:11s} 0x{lo:05x}-0x{hi - 1:05x}: {len(d):6d} bytes differ "
              f"({100 * len(d) / (hi - lo):5.1f}%), {len(up)} only-extra-bits-in-dump")
    if b[:lay["app_a"][0]] != r[:lay["app_a"][0]]:
        print("\nWARNING: bootloaders differ. Do not flash anything from this reference.")
    fb, fr = firmware_name(b, *lay["app_a"]), firmware_name(r, *lay["app_a"])
    if fb and fr and fb == fr:
        print("\nSame firmware version: every 'only-extra-bits-in-dump' byte is a leaked bit. "
              "itefix `refresh --ref` handles this case directly.")
    else:
        print("\nDifferent firmware version: use `bitfix.py find` to locate the leaked bit(s) in YOUR "
              "firmware. Never write the reference itself unless you know it is right for your laptop.")


def gather(a, b, app):
    cands = find_padding(b, app.start, app.end)
    if a.ref:
        r = load(a.ref)
        cands += find_aligned(b, r, app.start, app.end)
        cands += find_shifted(b, r, app.start, app.end)
    return cands


def report(app, cands, sols):
    print(f"damaged    : {app.name} {app.fw}  stored 0x{app.stored:04x}  calc 0x{app.calc:04x}  "
          f"excess 0x{app.excess:x}")
    print(f"candidates : {len(cands)}")
    for c in cands[:20]:
        print(f"   0x{c.addr:05x} bit 0x{c.bit:02x}  [{c.how}] {c.note}")
    if len(cands) > 20:
        print(f"   ... {len(cands) - 20} more")
    print(f"solutions  : {len(sols)} (sets of candidate bits that make the checksum correct)")
    for s in sols[:10]:
        print("   " + ", ".join(f"0x{c.addr:05x}&~0x{c.bit:02x} [{c.how}]" for c in s))


def cmd_find(a):
    b = load(a.dump)
    app = damaged_app(b, detect_layout(b))
    cands = gather(a, b, app)
    report(app, cands, solve(app, cands, b))


def cmd_repair(a):
    b = load(a.dump)
    app = damaged_app(b, detect_layout(b))
    cands = gather(a, b, app)
    sols = solve(app, cands, b)
    report(app, cands, sols)
    if len(sols) != 1:
        sys.exit("\nNOT writing a repaired file: the answer is not unique. "
                 "Try with a closer --ref (same model family), or share your dump in an issue.")
    fixed = bytearray(b)
    for c in sols[0]:
        fixed[c.addr] &= ~c.bit & 0xFF
    changed = sum(bin(x ^ y).count("1") for x, y in zip(b, fixed))
    assert calc_checksum(fixed, app.start, app.end) == app.stored
    assert fixed[:app.start] == b[:app.start], "bootloader must never change"
    with open(a.output, "wb") as f:
        f.write(fixed)
    print(f"\nwrote {a.output}")
    print(f"   bits changed : {changed}   (all 1 -> 0, nothing else touched)")
    print(f"   checksum     : 0x{calc_checksum(fixed, app.start, app.end):04x} = stored 0x{app.stored:04x}  OK")
    print(f"   sha256       : {sha256(bytes(fixed))}")
    print("\nNext: itefix-cli refresh --ref <this file> --slots A   (type YES in capitals)")


def app_dir() -> str:
    import os
    return os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))


def find_itefix() -> str | None:
    import os
    import shutil
    env = os.environ.get("BITFIX_ITEFIX")
    if env:
        return env
    for d in (app_dir(), os.getcwd()):
        for name in ("itefix-cli.exe", "itefix-cli"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return shutil.which("itefix-cli") or shutil.which("itefix")


class Tee:
    """Mirror everything printed to bitfix-log.txt next to the exe, for bug reports."""
    def __init__(self, stream, path):
        self.stream, self.f = stream, open(path, "a", encoding="utf-8")

    def write(self, s):
        self.stream.write(s); self.f.write(s); self.f.flush()

    def flush(self):
        self.stream.flush(); self.f.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def step(n, total, text):
    print(f"\n{'=' * 64}\n STEP {n}/{total}: {text}\n{'=' * 64}")


def full_flow(itefix: str):
    """Double-click mode with itefix-cli next to bitfix: check, back up, repair, write."""
    import datetime
    import os
    import subprocess
    T = 4
    try:
        sys.stdout.reconfigure(line_buffering=True)   # keep our text in order with itefix's output
    except Exception:
        pass
    print("bitfix - repair an ASUS keyboard stuck in 'ITE Upgrade Mode' (048D:89DB)")
    print(f"using itefix: {itefix}")
    print("Keep the charger plugged in and the lid open. Use an external keyboard.")

    step(1, T, "checking the keyboard controller (read only)")
    r = subprocess.run([itefix, "status"])
    print(f"(itefix status exit code {r.returncode})")
    if r.returncode not in (0, 3) and os.name == "nt":
        print("\nIf itefix could not open the keyboard chip, close this window, right-click\n"
              "bitfix.exe and choose 'Run as administrator'.")
    if r.returncode == 0:
        print("\nYour keyboard controller is working normally. Nothing to fix.")
        return
    if r.returncode != 3:
        print("\nThe chip was not found in ITE Upgrade Mode, so there is nothing bitfix can do.\n"
              "If your keyboard is dead anyway, make sure you run this on the laptop itself, then\n"
              "open an issue: https://github.com/mohamedfashraf/ite-bitfix/issues")
        return

    step(2, T, "backing up your keyboard chip (read only)")
    bdir = os.path.join(app_dir(), "backups")
    os.makedirs(bdir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dump = os.path.join(bdir, f"keyboard-backup-{ts}.bin")
    r = subprocess.run([itefix, "dump", "-o", dump])
    if r.returncode != 0 or not os.path.isfile(dump) or os.path.getsize(dump) != DUMP_SIZE:
        print("\nThe backup did not complete. Nothing was written. Try again; if it keeps failing,\n"
              "open an issue with the text above.")
        return
    print(f"\nBackup saved: {dump}\nKeep it safe: it is a copy of your chip as it is now.")

    step(3, T, "finding the leaked bit(s)")
    repaired = os.path.join(bdir, f"keyboard-repaired-{ts}.bin")
    try:
        cmd_repair(argparse.Namespace(dump=dump, ref=None, output=repaired))
    except SystemExit as e:
        if str(e) and not str(e).startswith("\nNOT writing"):
            print(e)
        print("\nbitfix could not find a single safe fix on its own. Nothing was written.\n"
              "Please open an issue and attach your backup (zip it first):\n"
              f"   {dump}\n   https://github.com/mohamedfashraf/ite-bitfix/issues\n"
              "With a reference dump of a related model it can often still be fixed:\n"
              f'   bitfix.exe repair "{dump}" --ref <reference.bin> -o repaired.bin')
        return

    step(4, T, "writing the repaired firmware")
    print("itefix will compare the chip with the repaired file and show what it will change.\n"
          "It should report only the leaked bit(s) found above.\n"
          "  -> If it does, type  YES  (capital letters) and press Enter.\n"
          "  -> If it shows anything else, type  NO.\n")
    r = subprocess.run([itefix, "refresh", "--ref", repaired, "--slots", "A"])
    if r.returncode != 0:
        print("\nNothing was written (cancelled or failed). Your backup is safe; you can run bitfix again.")
        return
    print("\n" + "=" * 64)
    print(" DONE. Now: Start > Power > SHUT DOWN (not Restart),\n"
          " wait 10 seconds and turn the laptop on. Your keyboard should work.")
    print("=" * 64)
    print("\nIf it fixed your keyboard, please star https://github.com/mohamedfashraf/ite-bitfix\n"
          "so others with the same problem can find it. Thank you!")


def guided():
    itefix = find_itefix()
    if itefix:
        full_flow(itefix)
    else:
        guided_files()


def guided_files():
    """Double-click mode without itefix: repair the newest damaged dump found, explain next step."""
    import glob
    import os
    here = app_dir()
    places = [os.getcwd(), here, os.path.expanduser("~"), os.path.join(os.path.expanduser("~"), "Downloads"),
              os.path.join(os.path.expanduser("~"), "Desktop")]
    seen, dumps = set(), []
    for d in places:
        for f in glob.glob(os.path.join(d, "*.bin")):
            f = os.path.abspath(f)
            if f not in seen and os.path.getsize(f) == DUMP_SIZE and not f.endswith("-repaired.bin"):
                seen.add(f); dumps.append(f)
    print("bitfix - ASUS keyboard 'ITE Upgrade Mode' leaked-bit repair\n")
    if not dumps:
        print("No keyboard dump found.\n\nFirst make one (nothing is written to the chip):\n"
              "  1. Download itefix-cli.exe from https://github.com/TeaFaris/ite-upgrade-mode-fix/releases\n"
              "  2. In an Admin PowerShell, in the same folder:  .\\itefix-cli.exe dump -o mykeyboard.bin\n"
              "  3. Put mykeyboard.bin next to bitfix.exe and run bitfix.exe again.")
        return
    dumps.sort(key=os.path.getmtime, reverse=True)
    print("Found:")
    for f in dumps:
        print("  ", f)
    for f in dumps:
        b = load(f)
        try:
            layout = detect_layout(b)
        except SystemExit as e:
            print(f"\n{f}: {e}"); continue
        bad = [a for a in apps(b, layout) if not a.blank and not a.ok]
        if not bad:
            print(f"\n{os.path.basename(f)}: checksum OK, nothing to fix."); continue
        print(f"\nRepairing {f}\n")
        out = os.path.splitext(f)[0] + "-repaired.bin"
        ns = argparse.Namespace(dump=f, ref=None, output=out)
        try:
            cmd_repair(ns)
        except SystemExit as e:
            print(e)
            print("\nTip: download a reference dump of a related model (same bootloader) from\n"
                  "https://github.com/TeaFaris/ite-upgrade-mode-fix/tree/main/firmware and run:\n"
                  f'  bitfix.exe repair "{f}" --ref <reference.bin> -o repaired.bin')
            return
        print(f'\nWrite it (Admin PowerShell):\n  .\\itefix-cli.exe refresh --ref "{out}" --slots A\n'
              "Type YES in capitals, then Shut down and power on.\n\n"
              "If it fixed your keyboard, please star https://github.com/mohamedfashraf/ite-bitfix")
        return


def main():
    if len(sys.argv) == 1:
        try:
            log = os.path.join(app_dir(), "bitfix-log.txt")
            sys.stdout = Tee(sys.stdout, log)
            sys.stderr = Tee(sys.stderr, log)
            import datetime
            print(f"--- bitfix {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ---")
        except Exception:
            pass
        try:
            guided()
        except SystemExit as e:
            if e.code not in (None, 0):
                print(e.code)
        except BaseException:
            import traceback
            traceback.print_exc()
            print("\nSomething went wrong. Please open an issue with the text above:\n"
                  "https://github.com/mohamedfashraf/ite-bitfix/issues")
        finally:
            if getattr(sys, "frozen", False):
                try:
                    input("\nPress Enter to close...")
                except (EOFError, KeyboardInterrupt):
                    pass
        return
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("info", help="show firmware, bootloader and checksum state of a dump")
    s.add_argument("dump"); s.set_defaults(fn=cmd_info)
    s = sp.add_parser("compare", help="region-by-region diff against a reference dump")
    s.add_argument("dump"); s.add_argument("ref"); s.set_defaults(fn=cmd_compare)
    for name, fn in (("find", cmd_find), ("repair", cmd_repair)):
        s = sp.add_parser(name, help=f"{name} leaked bits" + (" and write a repaired copy" if name == "repair" else ""))
        s.add_argument("dump"); s.add_argument("--ref", help="reference dump from a related model/version")
        if name == "repair":
            s.add_argument("-o", "--output", required=True)
        s.set_defaults(fn=fn)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

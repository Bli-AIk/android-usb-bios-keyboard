#!/usr/bin/env python3
"""Relay terminal or Linux evdev keyboard input to the tablet's USB keyboard."""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tty

BASE = Path(__file__).resolve().parent
REMOTE = "/data/local/tmp/usb-bios-keyboard"
ZERO = bytes(8)
SHIFT, CTRL, ALT = 2, 1, 4

EVDEV = dict(zip(
    (16,17,18,19,20,21,22,23,24,25,30,31,32,33,34,35,36,37,38,44,45,46,47,48,49,50),
    (20,26,8,21,23,28,24,12,18,19,4,22,7,9,10,11,13,14,15,29,27,6,25,5,17,16),
    strict=True,
))
EVDEV.update({code: code + 28 for code in range(2, 12)})
EVDEV.update({code: code - 1 for code in range(59, 69)})
EVDEV.update({
    1:41, 12:45, 13:46, 14:42, 15:43, 26:47, 27:48, 28:40, 39:51,
    40:52, 41:53, 43:49, 51:54, 52:55, 53:56, 55:85, 57:44, 58:57,
    69:83, 70:71, 71:95, 72:96, 73:97, 74:86, 75:92, 76:93, 77:94,
    78:87, 79:89, 80:90, 81:91, 82:98, 83:99, 86:100, 87:68, 88:69,
    96:88, 98:84, 99:70, 102:74, 103:82, 104:75, 105:80, 106:79,
    107:77, 108:81, 109:78, 110:73, 111:76, 119:72, 127:101,
})
MODIFIERS = {29:1, 42:2, 56:4, 125:8, 97:16, 54:32, 100:64, 126:128}

SIMPLE = {ord(key): (4 + i, 0) for i, key in enumerate("abcdefghijklmnopqrstuvwxyz")}
SIMPLE.update({ord(key): (4 + i, SHIFT) for i, key in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")})
SIMPLE.update({ord(key): (30 + i, 0) for i, key in enumerate("1234567890")})
SIMPLE.update({ord(key): (30 + i, SHIFT) for i, key in enumerate("!@#$%^&*()")})
for plain, shifted, usage in zip("-=[]\\;'`,./", '_+{}|:"~<>?', (45,46,47,48,49,51,52,53,54,55,56), strict=True):
    SIMPLE[ord(plain)] = (usage, 0)
    SIMPLE[ord(shifted)] = (usage, SHIFT)
SIMPLE.update({value: (value + 3, CTRL) for value in range(1, 27)})
SIMPLE.update({8:(42,0), 9:(43,0), 10:(40,0), 13:(40,0), 32:(44,0), 127:(42,0)})

CSI = re.compile(rb"\x1b\[([0-9;]*)([A-Za-z~])$")
SS3 = {b"A":82, b"B":81, b"C":79, b"D":80, b"H":74, b"F":77,
       b"P":58, b"Q":59, b"R":60, b"S":61}
NUMBERS = {1:74, 2:73, 3:76, 4:77, 5:75, 6:78, 7:74, 8:77, 11:58, 12:59,
           13:60, 14:61, 15:62, 17:63, 18:64, 19:65, 20:66, 21:67, 23:68, 24:69}

def make_report(modifiers, usages):
    keys = sorted(usages)
    if len(keys) > 6:
        keys = [1] * 6
    return bytes((modifiers, 0, *keys)).ljust(8, b"\0")

def terminal_key(sequence):
    if sequence == b"\x1b":
        return 41, 0
    if sequence.startswith(b"\x1bO"):
        return SS3.get(sequence[2:], 0), 0
    if match := CSI.fullmatch(sequence):
        params = [int(v or b"1") for v in match[1].split(b";")]
        final = match[2]
        flags = params[1] - 1 if len(params) > 1 else 0
        modifiers = ((flags & 1) << 1) | ((flags & 2) << 1) | ((flags & 4) >> 2)
        if final == b"Z":
            return 43, modifiers | SHIFT
        if final == b"~":
            return NUMBERS.get(params[0], 0), modifiers
        return SS3.get(final, 0), modifiers
    if len(sequence) == 2 and sequence.startswith(b"\x1b"):
        usage, modifiers = SIMPLE.get(sequence[1], (0, 0))
        return usage, modifiers | ALT
    return SIMPLE.get(sequence[0], (0, 0)) if len(sequence) == 1 else (0, 0)

def read_terminal(fd):
    first = os.read(fd, 1)
    if first != b"\x1b" or not select.select([fd], [], [], .035)[0]:
        return first
    sequence = first + os.read(fd, 1)
    if sequence[1:] not in (b"[", b"O"):
        return sequence
    while len(sequence) < 24 and select.select([fd], [], [], .035)[0]:
        char = os.read(fd, 1)
        if not char:
            break
        sequence += char
        if 0x40 <= char[0] <= 0x7e:
            break
    return sequence

@contextmanager
def terminal(fd):
    original = termios.tcgetattr(fd)
    tty.setraw(fd)
    try:
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original)

def terminal_loop(process, send):
    fd = sys.stdin.fileno()
    with terminal(fd):
        while process.poll() is None:
            if not select.select([fd], [], [], .25)[0]:
                continue
            sequence = read_terminal(fd)
            if not sequence or sequence == b"\x1d":
                return
            code, modifiers = terminal_key(sequence)
            if code:
                send(make_report(modifiers, {code}))
                time.sleep(.025)
                send(ZERO)

def evdev_loop(process, send, device):
    event = struct.Struct("@llHHi")
    grab = 0x40044590
    with open(device, "rb", buffering=0) as keyboard:
        fcntl.ioctl(keyboard, grab, 1)
        try:
            keys = set()
            previous = ZERO
            while process.poll() is None:
                if not select.select([keyboard], [], [], .25)[0]:
                    continue
                data = keyboard.read(event.size * 64)
                if not data:
                    return
                for _, _, kind, code, value in event.iter_unpack(data):
                    if (kind, code) == (0, 3):
                        keys.clear()
                    elif kind == 1 and value == 1:
                        keys.add(code)
                    elif kind == 1 and value == 0:
                        keys.discard(code)
                    else:
                        continue
                    modifiers = sum(MODIFIERS.get(key, 0) for key in keys)
                    if 88 in keys and modifiers & 0x11 and modifiers & 0x44:
                        return
                    report = make_report(modifiers, {EVDEV[key] for key in keys if key in EVDEV})
                    if report != previous:
                        send(report)
                        previous = report
        finally:
            fcntl.ioctl(keyboard, grab, 0)

def stop_handler(signum, frame):
    raise KeyboardInterrupt

def adb_for(serial):
    if serial is None:
        devices = subprocess.check_output(["adb", "devices"], text=True)
        wireless = [line.split()[0] for line in devices.splitlines()[1:]
                    if line.split()[1:2] == ["device"] and is_wireless_name(line.split()[0])]
        if len(wireless) != 1:
            raise ValueError("Specify a wireless ADB device with --serial HOST:PORT")
        serial = wireless[0]
    if not is_wireless_name(serial):
        raise ValueError("Use an ADB-over-Wi-Fi address. The tablet's USB link will switch roles.")
    return ["adb", "-s", serial]

def is_wireless_name(serial):
    return ":" in serial or "_adb-tls-connect" in serial

def install(adb, ndk):
    if not ndk:
        raise ValueError("Set ANDROID_NDK_HOME or pass install --ndk /path/to/ndk")
    toolchains = Path(ndk).expanduser() / "toolchains/llvm/prebuilt"
    compiler = next(toolchains.glob("linux-*/bin/aarch64-linux-android29-clang"), None)
    if compiler is None:
        raise ValueError(f"Android NDK compiler not found under {toolchains}")
    command = adb + ["shell", "-T"]
    prepare = (
        f'test "$(id -u)" = 0 && test ! -L {REMOTE} && '
        f'test ! -e {REMOTE}/active && mkdir -p -m 700 {REMOTE} && '
        f'test "$(stat -c %u {REMOTE})" = 0 && chmod 700 {REMOTE}'
    )
    subprocess.run(command + [prepare], check=True, timeout=10)
    with tempfile.TemporaryDirectory(prefix="usb-bios-keyboard-") as build:
        binary = Path(build) / "keyboard"
        subprocess.run([str(compiler), "-O2", "-Wall", "-Wextra", "-Werror", "-static",
                        "-pthread", str(BASE / "android/keyboard.c"), "-o", str(binary)],
                       check=True)
        subprocess.run(adb + ["push", str(binary), f"{REMOTE}/keyboard"], check=True)
    subprocess.run(adb + ["push", str(BASE / "android/tablet.sh"), f"{REMOTE}/tablet.sh"],
                   check=True)
    subprocess.run(command + [f"chmod 700 {REMOTE}/keyboard {REMOTE}/tablet.sh"],
                   check=True, timeout=10)

def finish(process, command):
    process.stdin.close()
    try:
        return process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(command + ["restore"], check=True, timeout=8)
            return process.wait(timeout=3)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=3)

def run(command, device):
    if not device and not sys.stdin.isatty():
        raise ValueError("Use an interactive terminal or specify an evdev keyboard")
    if device and not os.access(device, os.R_OK):
        raise ValueError(f"Cannot open keyboard {device}")
    print("Wait for 'Boot keyboard bound to UDC' before powering on the target.", flush=True)
    if device:
        print("The selected keyboard is captured. Exit with Ctrl+Alt+F12.", flush=True)
    else:
        print("Keep this terminal focused. Exit with Ctrl+].", flush=True)
    signal.signal(signal.SIGTERM, stop_handler)
    process = subprocess.Popen(command + ["run"], stdin=subprocess.PIPE,
                               bufsize=0, start_new_session=True)

    def send(report):
        process.stdin.write(report)

    try:
        if device:
            evdev_loop(process, send, device)
        else:
            terminal_loop(process, send)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        result = finish(process, command)
    return 0 if result in (0, 143) else result

def probe(command, wait_seconds):
    process = subprocess.Popen(command + ["run"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               bufsize=0, start_new_session=True)
    flags = set()
    deadline = time.monotonic() + wait_seconds
    output = b""
    try:
        while remaining := max(0, deadline - time.monotonic()):
            if not select.select([process.stdout], [], [], remaining)[0]:
                break
            data = os.read(process.stdout.fileno(), 8192)
            if not data:
                break
            output += data
            while b"\n" in output:
                line, output = output.split(b"\n", 1)
                print(line.decode(errors="replace"), flush=True)
                if line in (b"CONFIGURED", b"Boot keyboard bound to UDC"):
                    flags.add(line)
            if len(flags) == 2:
                break
    finally:
        result = finish(process, command)
        remaining_output = process.stdout.read()
        if output or remaining_output:
            print((output + remaining_output).decode(errors="replace").strip(), flush=True)
        process.stdout.close()
    if result:
        return result
    if len(flags) != 2:
        print("USB host enumeration was not observed.", file=sys.stderr)
        return 2
    return 0

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", metavar="HOST:PORT")
    subparsers = parser.add_subparsers(dest="action", required=True)
    installer = subparsers.add_parser("install", help="build and install the Android helper")
    installer.add_argument("--ndk", default=os.environ.get("ANDROID_NDK_HOME"))
    session = subparsers.add_parser("run", help="start interactive keyboard forwarding")
    session.add_argument("--evdev", metavar="DEVICE", help="capture a Linux input device")
    check = subparsers.add_parser("probe", help="check host enumeration without pressing keys")
    check.add_argument("--timeout", type=float, default=15)
    subparsers.add_parser("status", help="show the current Android USB configuration")
    subparsers.add_parser("restore", help="finish a session and restore the original USB state")
    args = parser.parse_args()
    try:
        adb = adb_for(args.serial)
        command = adb + ["shell", "-T", f"sh {REMOTE}/tablet.sh"]
        if args.action == "install":
            install(adb, args.ndk)
            return 0
        if args.action == "run":
            return run(command, args.evdev)
        if args.action == "probe":
            return probe(command, args.timeout)
        return subprocess.run(command + [args.action], timeout=15, check=False).returncode
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        print("If USB recovery is pending, reconnect Wi-Fi ADB and run restore.", file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(main())

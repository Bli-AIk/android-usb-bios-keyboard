---
name: android-usb-bios-keyboard
description: Use a rooted Android tablet as a temporary USB HID Boot Keyboard for a PC's BIOS or UEFI, relaying Linux key events over wireless ADB. Use when asked to configure, verify, recover or troubleshoot this setup.
---

# Android USB BIOS Keyboard

Reuse the implementation and hardware notes in [Bli-AIk/android-usb-bios-keyboard](https://github.com/Bli-AIk/android-usb-bios-keyboard). Use the checkout that contains this skill when available. Otherwise find a local checkout or clone it into a task-specific working directory. Read the repository README before making device changes.

## Establish the USB baseline

1. Identify the tablet by its existing wireless ADB connection and confirm the target PC is plugged into its USB data port. Check root, SELinux, kernel version, ConfigFS, FunctionFS, UDC and the active USB mode and links. Prefer checking `/proc/config.gz` when it exists. Keep the wireless transport independent of the USB gadget. If `adb root` changes the wireless port, rediscover it with `adb mdns services` and verify a remote shell.
2. The tested script expects an ARM64 tablet with `g1/configs/b.1`, original `adb` mode and `f1 → ffs.adb`. On a different layout, inspect its USB init rules and save the original state before adapting the script. Do not assume the example paths apply. If native HID Gadget support exists, it can provide boot keyboard reports directly. The proven fallback for a kernel without `CONFIG_USB_CONFIGFS_F_HID` uses FunctionFS.
3. Use the existing `g1` with a temporary function. On the tested UMS512 vendor kernel, recreating a second top-level ConfigFS gadget caused a kernel panic in `gadgets_make`. Write the controller name plus newline to `UDC` in one syscall. With the tested Android `printf`, a separate newline write immediately unbound the UDC. Use the repository's single-write pattern, and read the binding back.

## Verify and hand over

- Build and push with `relay.py install`. Run `status` to confirm the baseline. Use `probe` while the PC is powered on to verify USB configuration and restore without pressing a key. For actual BIOS operation use `run`, or `run --evdev DEVICE` for true key releases and combinations. `Boot keyboard bound to UDC` means the tablet is ready to enumerate. `CONFIGURED` and the HID report descriptor request are host-side evidence. Confirm an intended key in the target's firmware before claiming BIOS control.
- Give the user the exact command, the target's firmware entry key and the exit shortcut. Terminal mode exits with Ctrl+]. Evdev exits with Ctrl+Alt+F12. If the user wants to press the key, leave it to them.
- For an interrupted session use `restore` over wireless ADB and confirm that the original USB mode and UDC binding returned. If the compatibility checks fail or the kernel faults, restore what is safe, retain diagnostic evidence, and report the blocker before considering any broader change.

The original setup controlled a TRIGKEY S5 in its BIOS using a PLOYER YCXY_QC01 tablet on LineageOS 20, kernel 4.14.133. It kept SELinux Enforcing and used an 8-byte Boot Keyboard report with subclass and protocol both set to 1.

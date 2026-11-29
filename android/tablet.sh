#!/system/bin/sh
set -eu
umask 077

base=/data/local/tmp/usb-bios-keyboard
state=$base/active
gadget=/config/usb_gadget/g1
config=$gadget/configs/b.1
function=$gadget/functions/ffs.bioskbd
link=$config/bioskbd
adb_mount=/dev/usb-ffs/adb
endpoint=$state/ffs
boot_id=/proc/sys/kernel/random/boot_id

say() { printf '%s\n' "$*" >&2; }
die() { say "$*"; exit 1; }
mounted() { awk -v path="$1" '$5 == path {found=1} END {exit !found}' /proc/self/mountinfo; }
mask_mounted() {
    awk -v path="$adb_mount" '$5 == path && $4 ~ /\/local\/tmp\/usb-bios-keyboard\/active\/mask$/ {found=1} END {exit !found}' /proc/self/mountinfo
}
# A ConfigFS attribute runs its store callback once for each write(2).
# Read the complete value from a regular file and send it in one write.
store() { cat "$1" > "$2"; }

owner_running() {
    [ -f "$state/owner" ] || return 1
    owner=$(cat "$state/owner")
    [ -r "/proc/$owner/cmdline" ] || return 1
    tr '\000' ' ' < "/proc/$owner/cmdline" 2>/dev/null | grep -Fq "$base/tablet.sh run"
}

show_status() {
    say "SELinux: $(getenforce)"
    say "USB mode: $(getprop sys.usb.config) / $(getprop sys.usb.state)"
    say "USB controller: $(getprop sys.usb.controller)"
    say "g1 binding: $(cat "$gadget/UDC" 2>/dev/null || true)"
    if [ -d "$config" ]; then ls -l "$config"; fi
    if [ -d "$state" ]; then say "Saved session: $state"; fi
}

stop_worker() {
    if [ -f "$state/worker" ]; then
        pid=$(cat "$state/worker")
        if [ "$(readlink "/proc/$pid/exe" 2>/dev/null)" = "$base/keyboard" ]; then
            kill -TERM "$pid" 2>/dev/null || true
        fi
    fi
}

recover() {
    [ -d "$state" ] || return 0
    if [ -f "$state/boot-id" ] && ! cmp -s "$state/boot-id" "$boot_id"; then
        say 'The tablet has already rebooted. Archiving the old session without changing USB.'
        mv "$state" "$base/previous-$(date +%s)"
        return
    fi
    if ! mkdir "$state/restoring" 2>/dev/null; then
        say "Recovery is already running. Check $state if it was interrupted."
        return 1
    fi
    recovery_result=0
    restore_usb || recovery_result=$?
    if [ "$recovery_result" -eq 0 ]; then
        # Every file here was created by this session. Keep USB state if recovery fails.
        for item in "$state"/link.* "$state"/vendor "$state"/product "$state"/udc \
            "$state"/unbind "$state"/boot-id "$state"/worker "$state"/owner "$state"/changed; do
            if [ -f "$item" ]; then rm "$item" || recovery_result=1; fi
        done
        for dir in "$endpoint" "$state/mask"; do
            if [ -d "$dir" ]; then rmdir "$dir" || recovery_result=1; fi
        done
    fi
    rmdir "$state/restoring" || recovery_result=1
    if [ "$recovery_result" -eq 0 ] && rmdir "$state"; then
        say 'Original USB gadget restored'
    else
        recovery_result=1
        say "USB recovery incomplete. Snapshot retained at $state."
    fi
    return "$recovery_result"
}

restore_usb() {
    if [ -f "$state/changed" ]; then
        if [ -L "$link" ]; then
            if [ -n "$(cat "$gadget/UDC")" ]; then
                store "$state/unbind" "$gadget/UDC" || return 1
            fi
            rm "$link" || return 1
        fi
        for saved in "$state"/link.*; do
            [ -f "$saved" ] || continue
            original=$config/${saved##*.}
            target=$(cat "$saved") || return 1
            if [ -L "$original" ]; then
                [ "$(readlink -f "$original")" = "$target" ] || return 1
            else
                ln -s "$target" "$original" || return 1
            fi
        done
        store "$state/vendor" "$gadget/idVendor" || return 1
        store "$state/product" "$gadget/idProduct" || return 1
    fi
    if mounted "$endpoint"; then umount "$endpoint" || return 1; fi
    if [ -d "$function" ]; then rmdir "$function" || return 1; fi
    if mask_mounted; then umount "$adb_mount" || return 1; fi
    if [ -f "$state/changed" ]; then
        mode=$(getprop sys.usb.config)
        case "$mode" in
            bioskbd) setprop sys.usb.config adb || return 1 ;;
            adb) ;;
            *) say "Android switched USB to $mode. Inspect before resetting."; return 1 ;;
        esac
        udc=$(cat "$state/udc") || return 1
        for round in 1 2 3 4 5 6 7 8 9 10; do
            if [ "$(cat "$gadget/UDC")" = "$udc" ] && [ "$(getprop sys.usb.state)" = adb ]; then
                return 0
            fi
            if [ -z "$(cat "$gadget/UDC")" ] && [ -e "$adb_mount/ep1" ]; then
                store "$state/udc" "$gadget/UDC" 2>/dev/null || true
            fi
            sleep .3
        done
        say 'Original UDC did not rebind'
        return 1
    fi
}

run() {
    [ "$(getprop sys.usb.configfs)" = 1 ] || die 'USB ConfigFS is inactive'
    [ "$(getprop sys.usb.config)" = adb ] || die 'Expected the original USB mode adb'
    [ "$(getprop sys.usb.state)" = adb ] || die 'Wait until Android USB mode adb is applied'
    [ -r "$boot_id" ] || die 'Kernel boot ID is unavailable'
    [ ! -e "$function" ] && [ ! -e "$link" ] || die 'A keyboard function already exists'
    [ -x "$base/keyboard" ] || die 'Install the Android helper first'
    udc=$(cat "$gadget/UDC")
    [ -n "$udc" ] && [ "$udc" = "$(getprop sys.usb.controller)" ] &&
        [ -d "/sys/class/udc/$udc" ] || die 'Expected g1 already bound to Android’s UDC'
    set -- "$gadget"/configs/*
    [ "$#" -eq 1 ] && [ "$1" = "$config" ] || die 'Expected a single g1/configs/b.1 configuration'
    [ -e "$adb_mount/ep0" ] && ! mask_mounted || die 'Expected an unmasked USB ADB FunctionFS'
    [ "$(readlink -f "$config/f1")" = "$gadget/functions/ffs.adb" ] ||
        die 'Expected f1 to link to ffs.adb'

    mkdir "$state" || die 'A session exists. Run restore before retrying.'
    worker=
    finish() {
        status=$?
        trap - EXIT
        trap '' INT HUP TERM
        if [ -n "$worker" ]; then
            stop_worker
            wait "$worker" 2>/dev/null || true
        fi
        recover || status=1
        exit "$status"
    }
    trap finish EXIT
    trap 'exit 130' INT
    trap 'exit 143' HUP TERM
    echo "$$" > "$state/owner"
    cat "$boot_id" > "$state/boot-id"
    cat "$gadget/UDC" > "$state/udc"
    cat "$gadget/idVendor" > "$state/vendor"
    cat "$gadget/idProduct" > "$state/product"
    echo > "$state/unbind"
    for original in "$config"/*; do
        [ -L "$original" ] || continue
        readlink -f "$original" > "$state/link.${original##*/}"
    done

    mkdir "$endpoint" "$state/mask" "$function"
    mount -t functionfs bioskbd "$endpoint"
    exec 3<&0
    "$base/keyboard" "$endpoint" <&3 &
    worker=$!
    echo "$worker" > "$state/worker"
    exec 3<&-
    round=0
    while [ ! -e "$endpoint/ep1" ]; do
        kill -0 "$worker" 2>/dev/null || die 'FunctionFS helper exited during startup'
        round=$((round + 1))
        [ "$round" -lt 50 ] || die 'FunctionFS interrupt endpoint never appeared'
        sleep .1
    done

    # Defer init's USB ADB rebind while keeping the adbd Wi-Fi listener running.
    : > "$state/changed"
    setprop sys.usb.config bioskbd
    mount -o bind "$state/mask" "$adb_mount"
    store "$state/unbind" "$gadget/UDC"
    for original in "$state"/link.*; do
        rm "$config/${original##*.}"
    done
    ln -s "$function" "$link"
    # pid.codes reserves 1209:0001 for local testing.
    echo 0x1209 > "$gadget/idVendor"
    echo 0x0001 > "$gadget/idProduct"
    sleep 1.3
    store "$state/udc" "$gadget/UDC"
    sleep .3
    [ "$(cat "$gadget/UDC")" = "$udc" ] || die 'Android withdrew the keyboard binding'
    say 'Boot keyboard bound to UDC'
    wait "$worker"
}

[ "$(id -u)" = 0 ] || die 'Use a rooted wireless ADB shell'
case "${1:-}" in
    status) show_status ;;
    run) run ;;
    restore)
        [ -d "$state" ] || exit 0
        if [ -f "$state/boot-id" ] && cmp -s "$state/boot-id" "$boot_id"; then
            stop_worker
            for round in 1 2 3 4 5 6 7 8 9 10; do
                [ -d "$state" ] || exit 0
                owner_running || break
                stop_worker
                sleep .3
            done
            if owner_running; then
                die 'The session is still exiting. Retry restore once it has stopped.'
            fi
        fi
        recover
        ;;
    *) die 'Expected status, run or restore' ;;
esac

# Android USB BIOS Keyboard

用有 root 的 Android 平板充当 USB 键盘，把 Linux 笔记本的按键转发给正在运行 BIOS/UEFI 的电脑。

**实机验证成功，能在 TRIGKEY S5 的 BIOS 内操作。** 实测中转端为 PLOYER YCXY_QC01（UNISOC UMS512），运行 LineageOS 20 和厂商 Linux 4.14.133 内核。笔记本通过无线 ADB 连平板，平板通过 USB 数据线连 S5。S5 进入 BIOS 后，仍可用笔记本键盘操作。仓库版另外实测了枚举、HID 报告描述符请求和退出后恢复原 USB 配置。

> A rooted Android tablet relays a Linux keyboard into a PC's BIOS over USB. Verified inside the BIOS on a TRIGKEY S5 using a LineageOS tablet and wireless ADB.

```text
Linux 键盘 → 无线 ADB → Android FunctionFS → USB HID Boot Keyboard → x86 BIOS/UEFI
```

## 所需环境

- Linux 笔记本、Python 3.10+、ADB，以及用于编译板端程序的 Android NDK。脚本使用 Python 标准库。
- ARM64 Android 平板，支持无线 ADB、`adb root`、USB device mode、ConfigFS 和 FunctionFS。当前脚本适配已经处于 `adb` USB 模式、使用 `/config/usb_gadget/g1/configs/b.1` 且 `f1` 指向 `ffs.adb` 的布局。其他设备先核对布局和 init 的 USB 配置。
- 一根 USB 数据线，把平板接到目标电脑的 USB 主机端口。笔记本保持无线 ADB 连接，板端会临时暂停有线 ADB。SELinux 可保持 Enforcing。

## 启动与退出

克隆仓库后，在仓库目录运行。下方的 `TABLET_ADDRESS` 指 `adb devices -l` 里显示的平板无线地址，例如 `192.0.2.42:37191`。

```bash
adb devices -l
adb -s TABLET_ADDRESS root
adb mdns services
adb devices -l
```

`adb root` 会短暂重启 adbd，Android 的无线调试端口可能随之改变。使用新的地址，如果尚未自动连上，就用 `adb connect TABLET_ADDRESS` 重连。只有一个在线无线设备时，下面的命令会自动选择它。多个设备在线时，把 `--serial TABLET_ADDRESS` 放在子命令前。

```bash
python3 relay.py install --ndk /path/to/android-ndk
python3 relay.py status
python3 relay.py run
```

1. 出现 `Boot keyboard bound to UDC` 后，打开目标电脑。出现 `CONFIGURED` 表示 USB 主机已启用键盘。
2. 保持转发终端焦点，按 BIOS 指定的进入键。TRIGKEY S5 在开机画面提示按 **Del**。若停在提示可前往 UEFI 固件设置的 Windows 恢复页，可按 **Esc**。
3. 按 **Ctrl+]** 退出。看到 `Original USB gadget restored` 后，USB ADB 模式和原有功能链接已恢复。

终端模式支持字母、数字、方向键、Enter、Esc、Tab、Backspace、Delete、Insert、Home、End、PageUp、PageDown、F1–F12，以及终端能编码的组合键。终端字节流无法准确表达实体键的释放、单独修饰键以及部分组合键。此模式为每个识别出的按键生成一组按下和释放报告。

需要真实按下、释放和多键组合时，选择笔记本键盘的 evdev 设备。此模式会独占所选键盘，按 **Ctrl+Alt+F12** 退出。

```bash
ls -l /dev/input/by-path/*-event-kbd
python3 relay.py run --evdev /dev/input/by-path/YOUR-KEYBOARD-event-kbd
```

## 验证与恢复

目标电脑开机时，可以用 `probe` 单独验证枚举。此命令不会发送按键，探测结束后会恢复 USB。

```bash
python3 relay.py probe --timeout 15
```

ADB 断线或转发进程被强制结束后，在无线 ADB 重连的情况下运行：

```bash
python3 relay.py --serial TABLET_ADDRESS restore
python3 relay.py --serial TABLET_ADDRESS status
```

`restore` 使用板端保存的原始 VID/PID、功能链接和 UDC。恢复后，`status` 应显示 `USB mode: adb / adb` 和原有 UDC 绑定。如果平板已经重启，恢复命令只归档上次的会话状态。操作完成后可以按需要运行 `adb -s TABLET_ADDRESS unroot`，并确认无线调试的新端口。

## 实现与排错

- 实测内核启用了 `CONFIG_USB_CONFIGFS_F_FS`，未启用 `CONFIG_USB_CONFIGFS_F_HID`。C 程序通过 FunctionFS 的 `ep0` 提供键盘描述符和控制请求，通过 `ep1` 发送按键报告。USB 接口类为 `0x03`，subclass 为 `1`，protocol 为 `1`，输入报告为 8 字节；因此固件能按 USB Boot Keyboard 使用它。Linux 端用同一条无 PTY 的 ADB shell 传输全部报告。[Linux FunctionFS 文档](https://docs.kernel.org/usb/functionfs.html) · [USB HID 1.11 附录 B](https://www.usb.org/sites/default/files/hid1_11.pdf)
- 启动时先记录原始配置，在原来的 `g1` 下创建 `ffs.bioskbd`，准备好端点后再切换链接并重新绑定控制器。会话期间临时使用 `sys.usb.config=bioskbd`，并用绑定挂载遮住有线 ADB 的端点路径，防止厂商 init 重连后抢回 USB。无线 adbd 继续运行。
- **向 `UDC` 写入控制器名称和换行时，要在一次 `write(2)` 里送出完整值。** 实测设备上的 `printf '%s\n' "$udc" > UDC` 分成了两次写入。名称先绑定成功，单独的换行又立刻解绑，表现为 FunctionFS 连续收到 BIND 和 UNBIND。脚本先存成普通文件，再用 `cat` 一次写入。
- **沿用现有 `g1`。** 在实测厂商内核上，删除额外的顶层 gadget 后再次创建，曾在 ConfigFS 的 `gadgets_make` 触发 kernel panic。仓库脚本只创建 `g1` 内的 FunctionFS 功能。
- VID/PID `1209:0001` 是非唯一的私下测试号，供本方案临时验证。分发实物设备前需要使用合法分配的 VID/PID。[pid.codes 测试号规则](https://pid.codes/1209/0001/)
- 若 UDC 绑定后始终未出现 `CONFIGURED`，先检查目标是否开机、是否使用数据线，以及平板是否处于 USB device mode。若仍无法枚举，用 `restore` 恢复原配置，记录实际错误再调整。已验证的兼容范围是上面的设备组合。

## Codex 技能

可复用的工作流在 [`skills/android-usb-bios-keyboard/SKILL.md`](skills/android-usb-bios-keyboard/SKILL.md)。把该技能目录放进 Codex 的技能目录后，可用 `$android-usb-bios-keyboard` 调用。

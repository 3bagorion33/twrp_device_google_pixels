# Card-reader OTG fix: test artifacts

Test files for the pull request "otg: skip empty card-reader slots when
picking /dev/block/otg-usb" (branch `fix/otg-skip-empty-card-reader-slots`).
Device: Pixel 10a (`stallion`, family `zumapro`), base release
**OrangeFox-R12.0-16_beta_3_1-aio**.

| File | What it is |
|---|---|
| `recovery-pixel-boot` | The fixed boot engine: tag `OrangeFox-R12.0-16_beta_3_1-aio` + the fix, arm64, static (NDK r27c, `aarch64-linux-android31`, `+crt-static`) |
| `otg_test.sh` | Field test with the same "disk has a medium" rule as the daemon |
| `OrangeFox-R12.0-16_beta_3_1_cardfix-aio-minimal.zip` | Ready installer: the beta_3_1 minimal zip with both files swapped in (MD5 `7dfdeb15e07ffe830311ea952b6e0b83`) |
| `SHA256SUMS` | Hashes of the files above |
| `tools/cardfix_repack.py` | Puts both files into a release installer zip (no AOSP build) |
| `logs/*_before.tar.gz` | `otg_test.sh` archive, stock beta_3_1 |
| `logs/*_after.tar.gz` | `otg_test.sh` archive, fixed binary + fixed `otg_test.sh`: 8/8 |

## Build the binary

```bash
git clone -b OrangeFox-R12.0-16_beta_3_1-aio https://github.com/leegarchat/twrp_device_google_pixels
cd twrp_device_google_pixels
git fetch https://github.com/3bagorion33/twrp_device_google_pixels fix/otg-skip-empty-card-reader-slots
git cherry-pick FETCH_HEAD        # applies cleanly on the beta_3_1 tag
cd include/recovery-pixel-boot
rustup target add aarch64-linux-android
export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER=$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android31-clang
export CARGO_TARGET_AARCH64_LINUX_ANDROID_RUSTFLAGS="-C target-feature=+crt-static"
cargo build --release --target aarch64-linux-android
```

## Quick test without flashing (lasts until reboot)

`recovery-pixel-boot` is already running as `fox_dm_watch`, so it cannot be
overwritten in place; a bind mount swaps it for the services that restart.

```bash
adb push recovery-pixel-boot /tmp/rpb
adb push otg_test.sh /tmp/otg_test.sh
adb shell
chmod 755 /tmp/rpb
stop otg_auto
mount -o bind /tmp/rpb /system/bin/recovery-pixel-boot
start otg_auto
# unplug the PC, attach the card reader, then in the Fox terminal:
readlink /dev/block/otg-usb        # -> /dev/block/sdf1 (the slot with the card)
sh /tmp/otg_test.sh                # run by path: plain `otg_test.sh` is the old one
```

## Put the files into the image (installer zip)

Both files live inside `/lgz_cluster.lgz` of the payload. The script unpacks
the release payload (legacy lz4 -> newc cpio -> LGZ cluster), swaps the files,
repacks the cluster with the in-tree host tool (same entry order and
metadata, level 1), refreshes their two lines in `ramdisk-files.sha256sum`
(used by Repack's verify) and writes a new installer zip:

```bash
pip install lz4
python3 tools/cardfix_repack.py \
  OrangeFox-R12.0-16_beta_3_1-aio-minimal.zip \
  OrangeFox-R12.0-16_beta_3_1_cardfix-aio-minimal.zip \
  <tree>/include/prebuilt/lgz_compress_full_x64 cardfix \
  system/bin/recovery-pixel-boot=./recovery-pixel-boot \
  system/bin/otg_test.sh=./otg_test.sh
```

Checked: the new cluster unpacks to the same 3702 entries with the same
type/mode/owner/context, only the two files differ; the new cpio has the
same 1369 entries and headers, only `lgz_cluster.lgz` and
`ramdisk-files.sha256sum` differ; in the zip only the payload (renamed to
`…_cardfix-aio.ramdisk.lz4`) and the `RECOVERY_IMG` line of `export.txt`
change. Installed like any release (Install zip in Fox, KSU/Magisk manager,
or `install-desktop` from fastboot).

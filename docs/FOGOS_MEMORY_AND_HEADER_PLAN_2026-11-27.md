# Fogos: memory placement and the U-Boot image header (plan, 2026-11-27)

Companion to `FOGOS_BOOT_CHAIN_AUDIT_2026-11-27.md`. Static only: nothing here was run on the phone, and nothing here
says the phone boots. Tool: `u-boot/fogos_memory_plan.py`; checks: `u-boot/test_fogos_memory_plan.py` (6 tests).

## What the evidence says

- **Where the ABL puts the "kernel".** The recovery kernel (Linux 5.4, `text_offset` 0x80000) is at `0xa0080000` in the
  phone's live `/proc/iomem` (`11_Fogos_Port/Documentation/fogos-ram-map.md`): base `0xa0000000` plus the header's
  text_offset. This is also the defconfig's `CONFIG_SYS_LOAD_ADDR`. The rejected candidate used `0x80008000`, which is
  inside the `hyp` reservation.
- **Why `text_offset` was `0xFFFFFFFF80000000`.** U-Boot's Kconfig says `TEXT_OFFSET = CONFIG_TEXT_BASE -
  CONFIG_LNX_KRNL_IMG_TEXT_OFFSET_BASE`, and the Snapdragon default of the second is `0x80000000`. `0 - 0x80000000`
  is exactly the observed value, so the build had `CONFIG_TEXT_BASE = 0`: `motorola_fogos_defconfig` never sets it.
  This recovers the effective setting without the lost `.config`.
- **The loader can be told another payload base.** `arch/arm64/boot/src/conventions.h` takes `-DPAYLOAD_BASE` and
  `-DPAYLOAD_MAX_SIZE`; U-Boot's `hakios.c` has the same constant, fixed in source.

## The placement (all of it passes the validator's reservation table)

| Piece | Address | Size |
|---|---|---|
| Image base (2 MiB aligned) | `0xa0000000` | |
| U-Boot Image (base + text_offset) | `0xa0080000` | `0x2a3b90` in memory (the header's `image_size`, not the stored bytes) |
| Tags (unused with a DTB) | `0xa0000100` | |
| DTB | `0xa0f00000` | 41,824 bytes |
| Ramdisk (unchanged) | `0xa1000000` | 17,960,960 bytes |
| XNUP payload window | `0xc8000000` | 64 MiB (first 64 MiB-aligned window clear of every reservation) |

## Edits needed (NOT applied: the files below are being changed by another session)

1. `platform/motorola/fogos/u-boot/files/configs/motorola_fogos_defconfig`:
   `CONFIG_TEXT_BASE=0xA0080000` and `CONFIG_LNX_KRNL_IMG_TEXT_OFFSET_BASE=0xA0000000` (header text_offset becomes 0x80000).
2. `u-boot/validate_boot_image.py`: `KERNEL_ADDR=0xA0080000`, `TAGS_ADDR=0xA0000100`, `DTB_ADDR=0xA0F00000`,
   `PAYLOAD_BASE=0xC8000000`. The same three header addresses are wherever `u-boot/pack.py` writes the v2 header (not read
   in this pass).
3. `u-boot/files/cmd/hakios.c`: `PAYLOAD_BASE 0xC8000000UL`; and build the loader with `-DPAYLOAD_BASE=0xC8000000ULL`.
   Both sides must change together, or the loader looks where U-Boot did not copy.
4. Re-run `fogos_memory_plan.py`, the validator on a new image, and `11_Fogos_Port/workbench/fogos_loader_handoff_test.py`.

## What this does not settle

- The map the ABL hands to U-Boot is **not known**. The recovery map is Linux's view; the ABL's own temporary buffers
  (where it reads boot.img before copying) and dynamic pools (CMA) are not in it. A live dump of the handoff FDT's
  memory and reserved-memory nodes would settle this (the Aurore Stage1 console prints exactly that).
- Whether the ABL honours the v2 header's address fields in the fastboot path, and where `vendor_boot` comes from there.
- Whether a U-Boot linked at `0xA0080000` is happy to be started there (it is the Qualcomm reference convention: link
  address = load address), and that `-pie` relocation covers it. Only a build and a run can tell.
- The loader still has no configuration table carrying the DTB (blocker 4): nothing here changes that.

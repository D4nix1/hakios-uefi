#!/usr/bin/env python3
"""Fogos (Moto G34 5G / SM6375): where the boot image's pieces and the XNUP payload go in RAM.

Pure arithmetic over MEASURED data, never touches a device:
  * SYSTEM_RAM: the 'System RAM' intervals of the phone's live /proc/iomem (recovery capture, 2026-11-27,
    11_Fogos_Port/Documentation/fogos-ram-map.md); /proc/iomem prints inclusive ends, converted here to exclusive.
  * FIXED_RESERVED: the reserved-memory nodes of the phone's device tree plus the recovery-observed block
    (the same table u-boot/validate_boot_image.py holds as RESERVED_RANGES).
  * KERNEL_BASE: the recovery kernel (Linux 5.4, text_offset 0x80000) sits at 0xa0080000 in that /proc/iomem, so the
    ABL put the "kernel" at 0xa0000000 + 0x80000 (this is also U-Boot's CONFIG_SYS_LOAD_ADDR for this board).

The live ABL FDT was observed in the user's Stage1 probe capture: its three RAM banks and fixed
reserved-memory entries agree with the device-tree capture. The exact U-Boot load/entry contract,
the ABL's temporary buffers, and physical bases for dynamic pools are still unknown. Treat this as a
placement satisfying the known fixed constraints, not as proof that every runtime allocation is clear.
"""
import json
import sys

MiB = 1 << 20

# /proc/iomem "System RAM", [start, end) -- ends are the file's inclusive ends + 1
SYSTEM_RAM = (
    (0x80600000, 0x80700000), (0x80800000, 0x80880000), (0x80894000, 0x80900000),
    (0x80C00000, 0x86500000), (0x8AA1C000, 0x8B800000), (0x9B800000, 0xAEFA1000),
    (0xAF0C0000, 0xBBB00000), (0xC7100000, 0xF3000000), (0xF3800000, 0x200000000),
    (0x200000000, 0x220000000), (0x220000000, 0x240000000), (0x240000000, 0x260000000),
    (0x260000000, 0x280000000),
)

FIXED_RESERVED = (
    ("hyp", 0x80000000, 0x80600000), ("xbl-aop", 0x80700000, 0x80800000),
    ("xbl-uefi", 0x80880000, 0x80894000), ("smem", 0x80900000, 0x80B00000),
    ("firmware", 0x80B00000, 0x80C00000), ("cdsp-secure-heap", 0x80C00000, 0x82A00000),
    ("splash", 0x85200000, 0x85E00000), ("dfps-data", 0x85E00000, 0x85F00000),
    ("pil-wlan", 0x86500000, 0x86700000), ("pil-adsp", 0x86700000, 0x88700000),
    ("pil-cdsp", 0x88700000, 0x8A500000), ("pil-video", 0x8A500000, 0x8AA00000),
    ("pil-ipa-fw", 0x8AA00000, 0x8AA10000), ("pil-ipa-gsi", 0x8AA10000, 0x8AA1A000),
    ("pil-gpu-ucode", 0x8AA1A000, 0x8AA1C000), ("pil-mpss-wlan", 0x8B800000, 0x9B800000),
    ("removed-memory", 0xC0000000, 0xC7100000), ("rmtfs", 0xF3900000, 0xF3B80000),
    ("debug", 0xFFB00000, 0xFFBC0000), ("last-log", 0xFFBC0000, 0xFFC40000),
    ("cmdline", 0xFFD00000, 0xFFD01000),
    ("recovery-observed-reserved", 0xF0800000, 0xF3000000),
)

KERNEL_BASE = 0xA0000000        # 2 MiB aligned: the ARM64 boot protocol's "base"; the image sits at base + text_offset
TEXT_OFFSET = 0x80000           # what the recovery's 5.4 kernel used: code at 0xa0080000
TAGS_OFFSET = 0x100
DTB_OFFSET = 0x00F00000         # below the ramdisk, above the kernel (checked below)
RAMDISK_OFFSET = 0x01000000
PAYLOAD_WINDOW = 64 * MiB       # u-boot/files/cmd/hakios.c reserves all 64 MiB before it copies XNUP
SEARCH_FROM = 0xC0000000

# sizes of the rejected candidate (docs/FOGOS_BOOT_CHAIN_AUDIT_2026-11-27.md); the U-Boot Image's in-memory size is the
# ARM64 header's image_size (0x2a3b90), larger than the bytes stored in the boot image's kernel section
UBOOT_IMAGE_SIZE = 0x002A3B90
RAMDISK_SIZE = 17_960_960
DTB_SIZE = 41_824


def align_up(value, alignment):
    return (value + alignment - 1) & ~(alignment - 1)


def inside_system_ram(start, end):
    return any(start >= low and end <= high for low, high in SYSTEM_RAM)


def conflicts(name, start, end):
    """Everything wrong with [start, end): outside System RAM, or overlapping a fixed reservation."""
    found = []
    if not inside_system_ram(start, end):
        found.append(f"{name} [{start:#x}, {end:#x}) is not inside one System RAM interval")
    for reserved, low, high in FIXED_RESERVED:
        if start < high and low < end:
            found.append(f"{name} [{start:#x}, {end:#x}) overlaps {reserved} [{low:#x}, {high:#x})")
    return found


def first_fit_window(size, alignment, avoid):
    """The lowest `alignment`-aligned window of `size` from SEARCH_FROM that is clear of everything."""
    for low, high in sorted(SYSTEM_RAM):
        if high <= SEARCH_FROM:
            continue
        start = align_up(max(low, SEARCH_FROM), alignment)
        while start + size <= high:
            if not conflicts("window", start, start + size) and \
                    not any(start < b_end and b_start < start + size for b_start, b_end in avoid):
                return start
            start += alignment
    return None


def plan():
    kernel = KERNEL_BASE + TEXT_OFFSET
    pieces = {
        "kernel": (kernel, kernel + UBOOT_IMAGE_SIZE),
        "dtb": (KERNEL_BASE + DTB_OFFSET, KERNEL_BASE + DTB_OFFSET + DTB_SIZE),
        "ramdisk": (KERNEL_BASE + RAMDISK_OFFSET, KERNEL_BASE + RAMDISK_OFFSET + RAMDISK_SIZE),
    }
    payload = first_fit_window(PAYLOAD_WINDOW, PAYLOAD_WINDOW, list(pieces.values()))
    if payload is not None:
        pieces["payload-window"] = (payload, payload + PAYLOAD_WINDOW)
    return {
        "kernel_base": KERNEL_BASE, "kernel_addr": kernel, "tags_addr": KERNEL_BASE + TAGS_OFFSET,
        "dtb_addr": pieces["dtb"][0], "ramdisk_addr": pieces["ramdisk"][0],
        "payload_base": payload,
        "uboot": {"CONFIG_TEXT_BASE": kernel, "CONFIG_LNX_KRNL_IMG_TEXT_OFFSET_BASE": KERNEL_BASE,
                  "resulting_text_offset": (kernel - KERNEL_BASE) & (2**64 - 1)},
        "pieces": pieces,
    }


def text_offset(text_base, offset_base):
    """arch/arm/lib/header.c: TEXT_OFFSET = CONFIG_TEXT_BASE - CONFIG_LNX_KRNL_IMG_TEXT_OFFSET_BASE (as 64 bits)."""
    return (text_base - offset_base) & (2**64 - 1)


def main():
    result = plan()
    problems = []
    for name, (start, end) in result["pieces"].items():
        problems += conflicts(name, start, end)
    ordered = sorted(result["pieces"].items(), key=lambda item: item[1])
    for (name_a, (_, end_a)), (name_b, (start_b, _)) in zip(ordered, ordered[1:]):
        if end_a > start_b:
            problems.append(f"{name_a} overlaps {name_b}")
    print(json.dumps({k: (hex(v) if isinstance(v, int) else v) for k, v in result.items() if k not in ("pieces", "uboot")}, indent=2))
    print("U-Boot:", {k: hex(v) for k, v in result["uboot"].items()})
    for name, (start, end) in result["pieces"].items():
        print(f"  {name:15} {start:#012x} .. {end:#012x}  ({(end - start) / MiB:.2f} MiB)")
    print("PROBLEMS:" if problems else "no known fixed constraint violated (dynamic pool bases and U-Boot entry placement remain unverified)")
    for line in problems:
        print("  -", line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

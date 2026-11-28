#!/usr/bin/env python3
"""Static validator for HakiOS Android boot-image v2 packaging; never boots a device."""
import argparse
import struct
import zlib
from pathlib import Path

PAGE = 4096
KERNEL_ADDR = 0xA0080000
KERNEL_BASE = 0xA0000000
EXPECTED_TEXT_OFFSET = 0x80000
TAGS_ADDR = 0xA0000100
RAMDISK_ADDR = 0xA1000000
DTB_ADDR = 0xA0F00000
PAYLOAD_BASE = 0xC8000000
PAYLOAD_WINDOW = 0x04000000  # U-Boot reserves the full 64 MiB before copying XNUP


def align(value, alignment):
    return (value + alignment - 1) & ~(alignment - 1)


def inside_bank(start, end):
    banks = (
        (0x80000000, 0xBBB00000),
        (0xC0000000, 0x180000000),
        (0x180000000, 0x280000000),
    )
    return any(start >= low and end <= high for low, high in banks)


# Fixed reservations observed in the Moto G34 SM6375 Device Tree. Dynamic
# pools with runtime-assigned bases are intentionally not guessed here.
RESERVED_RANGES = (
    ("hyp", 0x80000000, 0x80600000),
    ("xbl-aop", 0x80700000, 0x80800000),
    ("xbl-uefi", 0x80880000, 0x80894000),
    ("smem", 0x80900000, 0x80B00000),
    ("firmware", 0x80B00000, 0x80C00000),
    ("cdsp-secure-heap", 0x80C00000, 0x82A00000),
    ("splash", 0x85200000, 0x85E00000),
    ("dfps-data", 0x85E00000, 0x85F00000),
    ("pil-wlan", 0x86500000, 0x86700000),
    ("pil-adsp", 0x86700000, 0x88700000),
    ("pil-cdsp", 0x88700000, 0x8A500000),
    ("pil-video", 0x8A500000, 0x8AA00000),
    ("pil-ipa-fw", 0x8AA00000, 0x8AA10000),
    ("pil-ipa-gsi", 0x8AA10000, 0x8AA1A000),
    ("pil-gpu-ucode", 0x8AA1A000, 0x8AA1C000),
    ("pil-mpss-wlan", 0x8B800000, 0x9B800000),
    ("removed-memory", 0xC0000000, 0xC7100000),
    ("rmtfs", 0xF3900000, 0xF3B80000),
    ("debug", 0xFFB00000, 0xFFBC0000),
    ("last-log", 0xFFBC0000, 0xFFC40000),
    ("cmdline", 0xFFD00000, 0xFFD01000),
    # Conservative block from recovery /proc/iomem and the Stage1 ABL FDT capture.
    ("recovery-observed-reserved", 0xF0800000, 0xF3000000),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--require-payload", action="store_true")
    args = parser.parse_args()

    blob = args.image.read_bytes()
    if len(blob) < PAGE or blob[:8] != b"ANDROID!":
        raise SystemExit("FAIL: missing Android boot-image magic")

    fields = struct.unpack_from("<10I", blob, 8)
    kernel_size, kernel_addr, ramdisk_size, ramdisk_addr = fields[:4]
    second_size, _second_addr, tags_addr, page_size, version, _os_version = fields[4:]
    recovery_size = struct.unpack_from("<I", blob, 1632)[0]
    header_size = struct.unpack_from("<I", blob, 1644)[0]
    dtb_size = struct.unpack_from("<I", blob, 1648)[0]
    dtb_addr = struct.unpack_from("<Q", blob, 1652)[0]

    if version != 2 or page_size != PAGE or header_size != 1660:
        raise SystemExit(
            f"FAIL: expected boot v2/page 4096/header 1660; got v{version}/{page_size}/{header_size}"
        )
    if (kernel_addr, ramdisk_addr, tags_addr, dtb_addr) != (
        KERNEL_ADDR, RAMDISK_ADDR, TAGS_ADDR, DTB_ADDR
    ):
        raise SystemExit("FAIL: load addresses differ from the Fogos memory profile")
    if not kernel_size or not ramdisk_size or not dtb_size:
        raise SystemExit("FAIL: kernel, ramdisk and DTB must be non-empty")

    kernel_off = PAGE
    ramdisk_off = kernel_off + align(kernel_size, PAGE)
    dtb_off = ramdisk_off + align(ramdisk_size, PAGE) + align(recovery_size, PAGE)
    if dtb_off + dtb_size > len(blob):
        raise SystemExit("FAIL: image ends before the declared DTB")
    if len(blob) != dtb_off + align(dtb_size, PAGE):
        raise SystemExit("FAIL: unexpected trailing or missing image data")

    kernel = blob[kernel_off:kernel_off + kernel_size]
    ramdisk = blob[ramdisk_off:ramdisk_off + ramdisk_size]
    dtb = blob[dtb_off:dtb_off + dtb_size]
    if len(kernel) < 64 or kernel[0x38:0x3c] != b"ARM\x64":
        raise SystemExit("FAIL: kernel section is not a raw AArch64 Image")
    text_offset, image_size = struct.unpack_from("<QQ", kernel, 8)
    if text_offset != EXPECTED_TEXT_OFFSET or kernel_addr != KERNEL_BASE + text_offset:
        raise SystemExit(
            f"FAIL: ARM64 Image text_offset {text_offset:#x} does not match planned "
            f"{EXPECTED_TEXT_OFFSET:#x} / kernel address {kernel_addr:#x}"
        )
    if not image_size or image_size < kernel_size:
        raise SystemExit(
            f"FAIL: AArch64 Image memory size {image_size:#x} is smaller than "
            f"the packaged kernel section {kernel_size:#x}"
        )
    if ramdisk[:4] != b"HKUB":
        raise SystemExit("FAIL: ramdisk is not an HKUB container")
    if dtb[:4] != b"\xd0\x0d\xfe\xed" or struct.unpack_from(">I", dtb, 4)[0] != dtb_size:
        raise SystemExit("FAIL: DTB magic/totalsize mismatch")

    magic, hkub_version, count, table_size = struct.unpack_from("<4sIII", ramdisk, 0)
    if magic != b"HKUB" or hkub_version != 1 or table_size < 16 + 32 * count:
        raise SystemExit("FAIL: malformed HKUB header")
    payload_found = False
    loader_found = False
    for index in range(count):
        name, offset, size, crc, _reserved = struct.unpack_from("<16sIIII", ramdisk, 16 + 32 * index)
        name = name.split(b"\0", 1)[0].decode("ascii")
        if offset < align(table_size, 0x1000) or offset + size > len(ramdisk):
            raise SystemExit(f"FAIL: HKUB entry {name!r} is out of bounds")
        data = ramdisk[offset:offset + size]
        if zlib.crc32(data) != crc:
            raise SystemExit(f"FAIL: HKUB CRC mismatch for {name!r}")
        if name == "payload":
            payload_found = data[:4] == b"XNUP" and len(data) >= 8
            if not payload_found:
                raise SystemExit("FAIL: payload entry does not contain XNUP")
        if name == "loader":
            loader_found = data[:2] == b"MZ"
            if not loader_found:
                raise SystemExit("FAIL: loader entry is not a PE/UEFI image")
    if not loader_found:
        raise SystemExit("FAIL: HKUB loader entry is missing")
    if args.require_payload and not payload_found:
        raise SystemExit("FAIL: HKUB XNUP payload entry is missing")

    # The ARM64 Image header's image_size includes the in-memory image/BSS
    # footprint, which can exceed the bytes stored in Android's kernel section.
    ranges = [
        ("kernel", kernel_addr, kernel_addr + max(kernel_size, image_size)),
        ("ramdisk", ramdisk_addr, ramdisk_addr + ramdisk_size),
        ("dtb", dtb_addr, dtb_addr + dtb_size),
        # The loader reads XNUP from this fixed window; U-Boot reserves all 64 MiB before copying.
        ("payload-window", PAYLOAD_BASE, PAYLOAD_BASE + PAYLOAD_WINDOW),
    ]
    violations = []
    for name, start, end in ranges:
        if not inside_bank(start, end):
            violations.append(f"{name} range [{start:#x}, {end:#x}) is outside known DRAM banks")
        for reserved_name, reserved_start, reserved_end in RESERVED_RANGES:
            if start < reserved_end and reserved_start < end:
                violations.append(
                    f"{name} range [{start:#x}, {end:#x}) overlaps "
                    f"reserved {reserved_name} [{reserved_start:#x}, {reserved_end:#x})"
                )
    if violations:
        raise SystemExit("FAIL: unsafe declared memory ranges:\n  " + "\n  ".join(violations))
    for i, (name_a, start_a, end_a) in enumerate(ranges):
        for name_b, start_b, end_b in ranges[i + 1:]:
            if start_a < end_b and start_b < end_a:
                raise SystemExit(f"FAIL: {name_a} overlaps {name_b}")

    print(
        f"PASS: Android boot v2; kernel={kernel_size} bytes/{image_size} in-memory @ {kernel_addr:#x}; "
        f"HKUB={ramdisk_size} @ {ramdisk_addr:#x}; DTB={dtb_size} @ {dtb_addr:#x}; "
        f"entries={count}; payload={'yes' if payload_found else 'no'}"
    )
    print("WARNING: dynamic pool bases and ABL's temporary buffers are not validated")


if __name__ == "__main__":
    main()

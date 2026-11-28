#!/usr/bin/env python3
"""Checks of u-boot/fogos_memory_plan.py: the rejected candidate's four conflicts are found, the plan has none,
and the ARM64 header's text_offset is what the defconfig's two numbers make it. Arithmetic only; no device."""
import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fogos_memory_plan as plan  # noqa: E402

M64 = 2**64


class MemoryPlan(unittest.TestCase):
    def test_the_rejected_candidates_four_conflicts_are_found(self):
        old_kernel = plan.conflicts("kernel", 0x80008000, 0x80008000 + plan.UBOOT_IMAGE_SIZE)
        old_dtb = plan.conflicts("dtb", 0x81F00000, 0x81F00000 + plan.DTB_SIZE)
        old_payload = plan.conflicts("payload", 0xF0000000, 0xF0000000 + plan.PAYLOAD_WINDOW)
        self.assertTrue(any("hyp" in c for c in old_kernel), old_kernel)
        self.assertTrue(any("cdsp-secure-heap" in c for c in old_dtb), old_dtb)
        self.assertTrue(any("rmtfs" in c for c in old_payload), old_payload)
        self.assertTrue(any("recovery-observed-reserved" in c for c in old_payload), old_payload)

    def test_the_plan_violates_no_known_constraint(self):
        result = plan.plan()
        self.assertIsNotNone(result["payload_base"], "no 64 MiB window is free")
        for name, (start, end) in result["pieces"].items():
            self.assertEqual(plan.conflicts(name, start, end), [], name)
        ordered = sorted(result["pieces"].values())
        for (_, end_a), (start_b, _) in zip(ordered, ordered[1:]):
            self.assertLessEqual(end_a, start_b, "two pieces overlap")

    def test_the_arm64_boot_protocol_placement(self):
        result = plan.plan()
        self.assertEqual(result["kernel_base"] % (2 * plan.MiB), 0, "the image's base is 2 MiB aligned")
        self.assertEqual(result["kernel_addr"] - result["kernel_base"], 0x80000)
        self.assertEqual(result["payload_base"] % plan.PAYLOAD_WINDOW, 0)
        # what the recovery kernel proved: its code at 0xa0080000 (/proc/iomem)
        self.assertEqual(result["kernel_addr"], 0xA0080000)

    def test_text_offset_reproduces_the_bad_header_and_the_fix(self):
        # the rejected binary: text_offset 0xFFFFFFFF80000000 = CONFIG_TEXT_BASE(default 0) - 0x80000000 (Snapdragon's default)
        self.assertEqual(plan.text_offset(0, 0x80000000), 0xFFFFFFFF80000000)
        uboot = plan.plan()["uboot"]
        self.assertEqual(plan.text_offset(uboot["CONFIG_TEXT_BASE"], uboot["CONFIG_LNX_KRNL_IMG_TEXT_OFFSET_BASE"]), 0x80000)
        self.assertEqual(uboot["CONFIG_TEXT_BASE"], plan.plan()["kernel_addr"], "linked where the ABL puts it")

    def test_the_in_memory_size_is_what_is_reserved_for_the_kernel(self):
        start, end = plan.plan()["pieces"]["kernel"]
        self.assertEqual(end - start, 0x002A3B90, "the header's image_size, not the stored bytes")

    def test_the_tables_agree_with_the_validator_when_it_has_one(self):
        path = HERE / "validate_boot_image.py"
        spec = importlib.util.spec_from_file_location("validate_boot_image", path)
        validator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validator)
        theirs = getattr(validator, "RESERVED_RANGES", None)
        if theirs is None:
            self.skipTest("this validator has no RESERVED_RANGES yet")
        self.assertEqual(set(theirs), set(plan.FIXED_RESERVED), "the two reservation tables drifted apart")

    def test_the_packer_and_validator_use_the_planned_addresses(self):
        import pack
        import validate_boot_image as validator
        result = plan.plan()
        self.assertEqual(pack.KERNEL_ADDR, result["kernel_addr"])
        self.assertEqual(pack.TAGS_ADDR, result["tags_addr"])
        self.assertEqual(pack.RAMDISK_ADDR, result["ramdisk_addr"])
        self.assertEqual(pack.DTB_ADDR, result["dtb_addr"])
        self.assertEqual(validator.PAYLOAD_BASE, result["payload_base"])
        self.assertEqual(validator.EXPECTED_TEXT_OFFSET, plan.TEXT_OFFSET)
        self.assertEqual(validator.KERNEL_ADDR, pack.KERNEL_ADDR)
        self.assertEqual(validator.DTB_ADDR, pack.DTB_ADDR)


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1] + ["-v"])

"""Formats an image file like a USB stick: mkstick.py vfat|exfat FILE SERIAL.

The stand-in image has no mkfs for these, and the tests must not need the
Internet. Small, one partition-less file system, 4 KiB clusters.
"""

import os
import struct
import sys

kind, path, serial = sys.argv[1], sys.argv[2], int(sys.argv[3], 16)
size = os.path.getsize(path)
sectors = size // 512


def vfat(file):
    per_cluster = 1  # FAT32 needs at least 65525 clusters
    fat = (sectors - 32) // (128 * per_cluster + 2) + 1
    boot = bytearray(512)
    boot[0:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, 512, per_cluster, 32, 2, 0, 0, 0xF8, 0, 63, 255, 0, sectors)
    struct.pack_into("<IHHIHH", boot, 36, fat, 0, 0, 2, 1, 6)
    struct.pack_into("<BBBI11s8s", boot, 64, 0x80, 0, 0x29, serial, b"TESTSTICK  ", b"FAT32   ")
    boot[510:512] = b"\x55\xaa"
    info = bytearray(512)
    struct.pack_into("<I", info, 0, 0x41615252)
    struct.pack_into("<III", info, 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF)
    info[510:512] = b"\x55\xaa"
    for at in (0, 6):
        file.seek(at * 512)
        file.write(boot + info)
    for copy in range(2):
        file.seek((32 + copy * fat) * 512)
        file.write(struct.pack("<III", 0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF))


def exfat(file):
    fat_at, heap_at = 128, 1024
    clusters = (sectors - heap_at) // 8
    fat_length = heap_at - fat_at
    bitmap_bytes = (clusters + 7) // 8
    bitmap_clusters = (bitmap_bytes + 4095) // 4096
    # capital letters: only a to z, enough for the names here
    letters = b"".join(struct.pack("<H", n - 32 if 97 <= n <= 122 else n) for n in range(65536))
    letters_sum = 0
    for value in letters:
        letters_sum = (((letters_sum & 1) << 31) | (letters_sum >> 1)) + value & 0xFFFFFFFF
    letters_at = 2 + bitmap_clusters
    root = letters_at + len(letters) // 4096
    boot = bytearray(512)
    boot[0:11] = b"\xeb\x76\x90EXFAT   "
    struct.pack_into(
        "<QQIIIIIIHHBBBBB", boot, 64,
        0, sectors, fat_at, fat_length, heap_at, clusters, root, serial, 0x100, 0, 9, 3, 1, 0x80, 0xFF,
    )
    boot[510:512] = b"\x55\xaa"
    extended = bytes(508) + b"\x00\x00\x55\xaa"
    region = bytes(boot) + extended * 8 + bytes(1024)
    total = 0
    for i, value in enumerate(region):
        if i not in (106, 107, 112):
            total = (((total & 1) << 31) | (total >> 1)) + value & 0xFFFFFFFF
    region += struct.pack("<I", total) * 128
    file.seek(0)
    file.write(region * 2)
    table = [0xFFFFFFF8, 0xFFFFFFFF]
    ends = (letters_at - 1, root - 1, root)
    table += [0xFFFFFFFF if n in ends else n + 1 for n in range(2, root + 1)]
    file.seek(fat_at * 512)
    file.write(struct.pack(f"<{len(table)}I", *table))
    used = root - 1
    bitmap = bytearray(bitmap_bytes)
    for n in range(used):
        bitmap[n // 8] |= 1 << n % 8
    file.seek(heap_at * 512)
    file.write(bitmap)
    file.seek((heap_at + (letters_at - 2) * 8) * 512)
    file.write(letters)
    entries = struct.pack("<BB18xIQ", 0x81, 0, 2, bitmap_bytes)
    entries += struct.pack("<B3xI12xIQ", 0x82, letters_sum, letters_at, len(letters))
    file.write(entries.ljust(4096, b"\0"))


with open(path, "r+b") as image:
    {"vfat": vfat, "exfat": exfat}[kind](image)

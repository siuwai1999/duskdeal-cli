#!/usr/bin/env python3
"""Maintainer tool: refresh the bundled mall key from the OPENPOINT APK.

The LoveFood mall key is StringAdapter ordinal 15, a string stored
XOR-encoded in a table built by a static constructor inside
``libapp-core-utils.so`` (``split_config.arm64_v8a.apk``). This script:

1. extracts the .so from the arm64 split APK you pulled from your
   device (``adb shell pm path tw.net.pic.m.openpoint``),
2. emulates the constructor with Unicorn (operator-new/memcpy/memset
   PLT stubs) to materialize the string table,
3. XOR-decodes ordinal 15 and verifies it by decrypting a captured
   ``mid_v`` from a HAR sample,
4. patches ``_DEFAULT_MALL_KEY`` in ``adapters/seven_eleven_tw/auth.py``.

The key value is never printed; only lengths and SUCCESS/FAIL.

Requirements (not runtime dependencies of duskdeal-cli):
    pip install unicorn pyelftools

Usage:
    python scripts/extract_mall_key.py \
        --split-apk test/split_config.arm64_v8a.apk \
        --har test/<latest capture>.har
"""

from __future__ import annotations

import argparse
import base64
import collections
import json
import re
import struct
import sys
import tempfile
import urllib.parse
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM64, UC_MODE_LITTLE_ENDIAN, Uc, UC_HOOK_CODE
from unicorn.arm64_const import (
    UC_ARM64_REG_PC,
    UC_ARM64_REG_SP,
    UC_ARM64_REG_TPIDR_EL0,
    UC_ARM64_REG_X0,
    UC_ARM64_REG_X1,
    UC_ARM64_REG_X2,
    UC_ARM64_REG_X30,
)

CTOR_ADDRESS = 0x1CAF8
TABLE_HEADER = 0x4D090
SENTINEL = 0xDEAD0000
MALL_KEY_ORDINAL = 15
LOCAL_SP_KEY_ORDINAL = 4


def load_virtual_image(so_bytes: bytes) -> bytearray:
    with tempfile.NamedTemporaryFile(suffix=".so", delete=False) as f:
        f.write(so_bytes)
        so_path = f.name
    with open(so_path, "rb") as f:
        elf = ELFFile(f)
        segs = [s for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]
        mem_size = max(s["p_vaddr"] + s["p_memsz"] for s in segs)
        mem = bytearray(mem_size)
        for s in segs:
            mem[s["p_vaddr"] : s["p_vaddr"] + s["p_filesz"]] = so_bytes[
                s["p_offset"] : s["p_offset"] + s["p_filesz"]
            ]
        rela = elf.get_section_by_name(".rela.dyn")
        if rela is not None:
            for rel in rela.iter_relocations():
                if rel.entry.r_info_type == 1027:  # R_AARCH64_RELATIVE
                    struct.pack_into(
                        "<Q", mem, rel.entry.r_offset, rel.entry.r_addend
                    )
    return mem


def emulate_constructor(mem: bytearray) -> Uc:
    uc = Uc(UC_ARCH_ARM64, UC_MODE_LITTLE_ENDIAN)
    uc.mem_map(0, 0x1000000)
    uc.mem_write(0, bytes(mem))

    heap = [0x800000]
    tls_base = 0x700000
    uc.mem_write(tls_base + 0x28, struct.pack("<Q", 0x1122334455667788))
    uc.reg_write(UC_ARM64_REG_TPIDR_EL0, tls_base)
    calls: collections.Counter = collections.Counter()

    def alloc(size):
        size = (size + 15) & ~15
        ptr = heap[0]
        heap[0] += size
        return ptr

    def hook(uc, address, size, _):
        if address == SENTINEL:
            uc.emu_stop()
            return
        calls[address] += 1
        x0 = uc.reg_read(UC_ARM64_REG_X0)
        x1 = uc.reg_read(UC_ARM64_REG_X1)
        x2 = uc.reg_read(UC_ARM64_REG_X2)
        result = 0
        handled = True
        try:
            if address == 0x40AE0:  # operator new
                result = alloc(x0 if x0 <= 0x100000 else 0x1000)
            elif address == 0x40AF0:  # memset
                if x2 <= 0x100000 and x0 < 0x1000000:
                    uc.mem_write(x0, bytes([x1 & 0xFF]) * x2)
                result = x0
            elif address == 0x40B60:  # memcpy
                if x2 <= 0x100000 and x0 < 0x1000000 and x1 < 0x1000000:
                    uc.mem_write(x0, bytes(uc.mem_read(x1, x2)))
                result = x0
            elif address == 0x40AD0:  # operator delete
                result = 0
            elif address == 0x40B70:  # strlen
                n = 0
                while n < 0x100000 and uc.mem_read(x0 + n, 1)[0] != 0:
                    n += 1
                result = n
            elif address == 0x40AB0:  # __cxa_atexit
                result = 0
            else:
                handled = False
        except Exception:
            result = 0
        if handled:
            uc.reg_write(UC_ARM64_REG_X0, result)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.reg_write(UC_ARM64_REG_SP, 0xF00000)
    uc.reg_write(UC_ARM64_REG_X30, SENTINEL)
    uc.emu_start(CTOR_ADDRESS, SENTINEL, count=20_000_000)
    return uc


def decode_ordinal(uc: Uc, ordinal: int) -> bytes:
    begin, end = struct.unpack("<QQ", uc.mem_read(TABLE_HEADER, 16))
    if not begin or end <= begin:
        raise SystemExit("string table header was not populated by the constructor")
    entry = begin + ordinal * 32
    data_ptr, end_ptr = struct.unpack_from("<QQ", uc.mem_read(entry, 32), 0)
    xor_key = uc.mem_read(entry + 24, 1)[0]
    raw = uc.mem_read(data_ptr, end_ptr - data_ptr)
    return bytes(b ^ xor_key for b in raw)


def verify_against_har(key_bytes: bytes, har_path: str) -> bool:
    entries = json.load(open(har_path, encoding="utf-8"))["log"]["entries"]
    mid_v = None
    for e in entries:
        url = (e.get("request") or {}).get("url") or ""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if qs.get("mid_v"):
            mid_v = qs["mid_v"][0]
            break
    if not mid_v:
        print(f"no mid_v in {har_path}; skipping verification")
        return False
    ct = base64.urlsafe_b64decode(mid_v + "=" * (-len(mid_v) % 4))
    key = key_bytes[:32].ljust(32, b"\x00")
    iv = key_bytes[:12].ljust(12, b"\x00")
    try:
        payload = json.loads(AESGCM(key).decrypt(iv, ct, None))
    except Exception:
        return False
    return isinstance(payload, dict) and "MID_V" in payload and "GID" in payload


def patch_auth_py(constant: str, key: str, auth_path: Path) -> None:
    src = auth_path.read_text(encoding="utf-8")
    new, replacements = re.subn(
        rf"{constant} = (?:" + r"""(?:"[^"]*"|'[^']*')""" + r")",
        f"{constant} = {key!r}",
        src,
        count=1,
    )
    if replacements == 0:
        raise SystemExit(f"could not find {constant} in {auth_path}")
    auth_path.write_text(new, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--split-apk",
        default="test/split_config.arm64_v8a.apk",
        help="arm64 split APK containing libapp-core-utils.so",
    )
    parser.add_argument("--har", help="HAR with a captured mid_v (verification sample)")
    parser.add_argument(
        "--no-patch",
        action="store_true",
        help="verify only; do not patch auth.py",
    )
    args = parser.parse_args()

    with zipfile.ZipFile(args.split_apk) as z:
        so_bytes = z.read("lib/arm64-v8a/libapp-core-utils.so")
    print(f"extracted libapp-core-utils.so ({len(so_bytes)} bytes)")

    mem = load_virtual_image(so_bytes)
    uc = emulate_constructor(mem)
    key_bytes = decode_ordinal(uc, MALL_KEY_ORDINAL)
    local_sp_key_bytes = decode_ordinal(uc, LOCAL_SP_KEY_ORDINAL)
    print(f"ordinal {MALL_KEY_ORDINAL} decoded length={len(key_bytes)}")
    print(f"ordinal {LOCAL_SP_KEY_ORDINAL} decoded length={len(local_sp_key_bytes)}")

    if args.har:
        ok = verify_against_har(key_bytes, args.har)
        print("verification against captured mid_v:", "SUCCESS" if ok else "FAIL")
        if not ok:
            return 1

    if args.no_patch:
        print("--no-patch: auth.py unchanged")
        return 0

    auth_path = Path(__file__).resolve().parent.parent / "adapters" / "seven_eleven_tw" / "auth.py"
    patch_auth_py(
        "_DEFAULT_MALL_KEY",
        key_bytes.decode("utf-8", "surrogateescape"),
        auth_path,
    )
    print(f"patched _DEFAULT_MALL_KEY in {auth_path} (len={len(key_bytes)})")
    patch_auth_py(
        "_DEFAULT_LOCAL_SP_KEY",
        local_sp_key_bytes.decode("utf-8", "surrogateescape"),
        auth_path,
    )
    print(
        f"patched _DEFAULT_LOCAL_SP_KEY in {auth_path} "
        f"(len={len(local_sp_key_bytes)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

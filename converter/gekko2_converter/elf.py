"""Minimal ELF32/MIPS validation used before invoking PS2Recomp."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import struct


class ElfError(ValueError):
    pass


@dataclass(frozen=True)
class ElfInfo:
    entry: int
    executable_segments: int
    executable_bytes: int
    function_symbols: int
    stripped: bool

    def public_dict(self) -> dict:
        return asdict(self)


def inspect_elf(path: Path) -> ElfInfo:
    data = Path(path).read_bytes()
    if not 52 <= len(data) <= 32 * 1024 * 1024:
        raise ElfError("ELF input must be 52 bytes..32 MiB")
    if data[:7] != b"\x7fELF\x01\x01\x01":
        raise ElfError("boot file is not a little-endian ELF32 image")
    elf_type, machine = struct.unpack_from("<HH", data, 16)
    if elf_type != 2 or machine != 8:
        raise ElfError("boot ELF must be a relocated ET_EXEC MIPS image")
    entry = struct.unpack_from("<I", data, 24)[0]
    phoff = struct.unpack_from("<I", data, 28)[0]
    shoff = struct.unpack_from("<I", data, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", data, 42)
    shentsize, shnum = struct.unpack_from("<HH", data, 46)
    if phentsize < 32 or not 1 <= phnum <= 128:
        raise ElfError("invalid ELF program-header table")
    if phoff + phentsize * phnum > len(data):
        raise ElfError("truncated ELF program-header table")
    executable: list[tuple[int, int]] = []
    for index in range(phnum):
        offset = phoff + index * phentsize
        kind, file_offset, vaddr, _, file_size, mem_size, flags = struct.unpack_from(
            "<7I", data, offset
        )
        if kind != 1 or not flags & 1:
            continue
        if file_size == 0 or mem_size < file_size or file_offset + file_size > len(data):
            raise ElfError("invalid executable PT_LOAD segment")
        if vaddr & 3 or file_size & 3:
            raise ElfError("executable ELF segment is not word aligned")
        executable.append((vaddr, file_size))
    if not executable:
        raise ElfError("ELF has no executable PT_LOAD segment")
    entry_backing = sum(
        1 for base, size in executable if base <= entry and entry + 4 <= base + size
    )
    if entry == 0 or entry & 3 or entry_backing != 1:
        raise ElfError("ELF entry point has no unique executable backing")

    function_symbols = 0
    if shoff and shentsize >= 40 and shnum <= 4096 and shoff + shentsize * shnum <= len(data):
        sections = [
            struct.unpack_from("<10I", data, shoff + index * shentsize)
            for index in range(shnum)
        ]
        for section in sections:
            _, kind, _, _, offset, size, link, _, _, entsize = section
            if kind != 2 or entsize < 16 or link >= shnum or offset + size > len(data):
                continue
            string_section = sections[link]
            string_offset, string_size = string_section[4], string_section[5]
            if string_offset + string_size > len(data):
                continue
            for symbol_offset in range(offset, offset + size - entsize + 1, entsize):
                name_offset, value, symbol_size, info = struct.unpack_from(
                    "<IIIB", data, symbol_offset
                )
                if info & 15 != 2 or value == 0 or symbol_size < 4:
                    continue
                if string_offset + name_offset >= string_offset + string_size:
                    continue
                if any(
                    base <= value and value + symbol_size <= base + segment_size
                    for base, segment_size in executable
                ):
                    function_symbols += 1
    return ElfInfo(
        entry=entry,
        executable_segments=len(executable),
        executable_bytes=sum(size for _, size in executable),
        function_symbols=function_symbols,
        stripped=function_symbols == 0,
    )

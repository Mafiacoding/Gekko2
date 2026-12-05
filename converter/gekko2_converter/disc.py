"""Read PS2 ISO9660 discs without mounting or executing guest content.

The parser accepts ordinary 2048-byte ISO files and common raw CD sector
layouts produced by chdman. Only SYSTEM.CNF and its declared boot ELF are
extracted. No BIOS, complete disc, or generated guest code is ever uploaded.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path, PurePosixPath
import re
import struct

SECTOR_DATA_SIZE = 2048
MAX_BOOT_ELF_SIZE = 32 * 1024 * 1024
MAX_SYSTEM_CNF_SIZE = 64 * 1024
MAX_DIRECTORY_ENTRIES = 100_000
MAX_DIRECTORY_DEPTH = 32


class DiscError(ValueError):
    """The image is not a supported, internally consistent PS2 disc."""


@dataclass(frozen=True)
class IsoRecord:
    name: str
    extent: int
    size: int
    directory: bool


@dataclass(frozen=True)
class DiscInspection:
    volume_id: str
    sector_size: int
    data_offset: int
    boot_record: str
    boot_elf_sha256: str
    boot_elf_size: int
    input_sha256: str

    def public_dict(self) -> dict:
        return asdict(self)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalized_iso_name(name: str) -> str:
    name = name.split(";", 1)[0].rstrip(".").strip()
    return name.upper()


def _safe_boot_path(value: str) -> str:
    value = value.strip().strip('"')
    value = re.sub(r"^cdrom0?:", "", value, flags=re.IGNORECASE)
    value = value.replace("\\", "/").lstrip("/")
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise DiscError("SYSTEM.CNF contains an unsafe or empty boot path")
    if ":" in value or "\x00" in value:
        raise DiscError("SYSTEM.CNF boot path contains an unsupported prefix")
    return "/".join(path.parts)


class SectorImage:
    """Bounded ISO9660 reader over 2048-byte or raw CD sectors."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.sector_size, self.data_offset = self._detect_layout()
        pvd = self.read_sector(16)
        if pvd[0] != 1 or pvd[1:6] != b"CD001" or pvd[7] != 1:
            raise DiscError("invalid ISO9660 primary volume descriptor")
        self.volume_id = pvd[40:72].decode("ascii", "replace").strip()
        root = self._record(pvd, 156)
        if not root.directory:
            raise DiscError("ISO9660 root record is not a directory")
        self.root = root
        self._entries_read = 0

    def _detect_layout(self) -> tuple[int, int]:
        size = self.path.stat().st_size
        matches: list[tuple[int, int]] = []
        with self.path.open("rb") as image:
            for sector_size in (2048, 2352, 2336, 2448):
                if size < 17 * sector_size:
                    continue
                image.seek(16 * sector_size)
                prefix = image.read(128)
                marker = prefix.find(b"\x01CD001")
                if 0 <= marker <= 64:
                    data_offset = marker
                    image.seek(16 * sector_size + data_offset)
                    pvd = image.read(SECTOR_DATA_SIZE)
                    if len(pvd) == SECTOR_DATA_SIZE and pvd[6] == 1 and pvd[7] == 1:
                        matches.append((sector_size, data_offset))
        if len(matches) != 1:
            raise DiscError(
                "no unique ISO9660 layout; use a PS2 ISO or a CHD supported by chdman extractraw"
            )
        return matches[0]

    def read_sector(self, number: int) -> bytes:
        if number < 0:
            raise DiscError("negative ISO sector")
        with self.path.open("rb") as image:
            image.seek(number * self.sector_size + self.data_offset)
            data = image.read(SECTOR_DATA_SIZE)
        if len(data) != SECTOR_DATA_SIZE:
            raise DiscError("truncated ISO sector")
        return data

    def read_extent(self, extent: int, size: int) -> bytes:
        if extent < 0 or size < 0 or size > MAX_BOOT_ELF_SIZE:
            raise DiscError("file extent is outside the supported size range")
        output = bytearray()
        remaining = size
        sector = extent
        while remaining:
            data = self.read_sector(sector)
            take = min(remaining, len(data))
            output += data[:take]
            remaining -= take
            sector += 1
        return bytes(output)

    @staticmethod
    def _record(data: bytes, offset: int) -> IsoRecord:
        if offset < 0 or offset >= len(data):
            raise DiscError("invalid ISO directory record offset")
        length = data[offset]
        if length < 34 or offset + length > len(data):
            raise DiscError("truncated ISO directory record")
        record = data[offset : offset + length]
        extent = struct.unpack_from("<I", record, 2)[0]
        extent_be = struct.unpack_from(">I", record, 6)[0]
        size = struct.unpack_from("<I", record, 10)[0]
        size_be = struct.unpack_from(">I", record, 14)[0]
        if extent != extent_be or size != size_be:
            raise DiscError("ISO dual-endian directory fields disagree")
        name_length = record[32]
        if 33 + name_length > len(record):
            raise DiscError("truncated ISO file identifier")
        return IsoRecord(
            name=record[33 : 33 + name_length].decode("ascii", "replace"),
            extent=extent,
            size=size,
            directory=bool(record[25] & 2),
        )

    def list_directory(self, directory: IsoRecord) -> list[IsoRecord]:
        if not directory.directory or directory.size < 1:
            raise DiscError("invalid ISO directory extent")
        data = self.read_extent(directory.extent, directory.size)
        records: list[IsoRecord] = []
        offset = 0
        while offset < len(data):
            if data[offset] == 0:
                offset = (offset // SECTOR_DATA_SIZE + 1) * SECTOR_DATA_SIZE
                continue
            length = data[offset]
            if length < 34 or offset + length > len(data):
                raise DiscError("invalid ISO directory entry length")
            record = self._record(data, offset)
            if record.name not in ("\x00", "\x01"):
                records.append(record)
                self._entries_read += 1
                if self._entries_read > MAX_DIRECTORY_ENTRIES:
                    raise DiscError("ISO directory entry limit exceeded")
            offset += length
        return records

    def find(self, iso_path: str) -> IsoRecord:
        parts = [part for part in iso_path.replace("\\", "/").split("/") if part]
        if not parts or len(parts) > MAX_DIRECTORY_DEPTH:
            raise DiscError("boot path is empty or too deep")
        directory = self.root
        visited = {(directory.extent, directory.size)}
        for index, part in enumerate(parts):
            wanted = _normalized_iso_name(part)
            matches = [
                record
                for record in self.list_directory(directory)
                if _normalized_iso_name(record.name) == wanted
            ]
            if len(matches) != 1:
                raise DiscError(f"ISO path component {part!r} was not found exactly once")
            record = matches[0]
            if index + 1 < len(parts):
                if not record.directory:
                    raise DiscError("a boot-path parent is not a directory")
                key = (record.extent, record.size)
                if key in visited:
                    raise DiscError("cyclic ISO directory chain")
                visited.add(key)
                directory = record
            else:
                if record.directory:
                    raise DiscError("the PS2 boot path points to a directory")
                return record
        raise DiscError("invalid empty ISO lookup")


def parse_system_cnf(data: bytes) -> tuple[str, str]:
    if not 1 <= len(data) <= MAX_SYSTEM_CNF_SIZE or b"\x00" in data:
        raise DiscError("SYSTEM.CNF is empty, oversized, or binary")
    text = data.decode("latin-1")
    for variable in ("BOOT2", "BOOT"):
        match = re.search(
            rf"(?im)^\s*{variable}\s*=\s*([^\r\n]+)", text
        )
        if match:
            return variable, _safe_boot_path(match.group(1))
    raise DiscError("SYSTEM.CNF has no BOOT2 or BOOT entry")


def inspect_and_extract(image_path: Path, output_elf: Path) -> DiscInspection:
    """Extract the disc-declared boot ELF and return hash-bound inspection data."""
    image_path = Path(image_path)
    output_elf = Path(output_elf)
    image = SectorImage(image_path)
    system_record = image.find("SYSTEM.CNF")
    if system_record.size > MAX_SYSTEM_CNF_SIZE:
        raise DiscError("SYSTEM.CNF exceeds the safety limit")
    system_data = image.read_extent(system_record.extent, system_record.size)
    variable, boot_path = parse_system_cnf(system_data)
    boot_record = image.find(boot_path)
    if not 52 <= boot_record.size <= MAX_BOOT_ELF_SIZE:
        raise DiscError("boot ELF size is outside 52 bytes..32 MiB")
    elf_data = image.read_extent(boot_record.extent, boot_record.size)
    if output_elf.exists():
        raise DiscError("refusing to overwrite an existing extracted ELF")
    output_elf.parent.mkdir(parents=True, exist_ok=True)
    output_elf.write_bytes(elf_data)
    return DiscInspection(
        volume_id=image.volume_id,
        sector_size=image.sector_size,
        data_offset=image.data_offset,
        boot_record=f"{variable}={boot_path}",
        boot_elf_sha256=hashlib.sha256(elf_data).hexdigest(),
        boot_elf_size=len(elf_data),
        input_sha256=file_sha256(image_path),
    )

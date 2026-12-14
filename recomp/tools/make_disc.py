#!/usr/bin/env python3
"""Pack an extracted Wii or GameCube disc and its native code into one recompiled disc image.

make_disc.py <extracted folder> <image.wrd> --native <platform>=<title library> [--native ...]

The image holds the disc as the game and the Wii Menu read it, at its original
offsets, plus the title's translated code for each platform it was built for, such as
darwin-x86_64 or linux-aarch64. The console's drive reads it like a disc; a folder
holding one stands in for a drive with that disc inserted, and a burned disc in a real
drive works the same way. Nothing in it is encrypted, and it needs no keys.

Layout, little-endian:
  header, 64 bytes: "WIIRDISC", format version (u32), entry count (u32), table offset (u64)
  data, each entry's bytes aligned to 32
  table, 64 bytes an entry: kind (u32), 0 (u32), disc offset (u64), offset (u64), size (u64), name (32 bytes)
Kinds: 1 partition data at a disc offset, 2 the disc's unencrypted area at a raw offset,
3 ticket, 4 TMD, 5 certificates, 6 native code (name: platform), 7 shader recipes for
any platform (recomp/runtime/gx_recipes.c). Native code and recipes come last.

A GameCube disc has no partitions, no unencrypted area apart from its data, and no
ticket or TMD: its files are one partition at their own disc offsets, and its ID (in
boot.bin, at disc offset 0) is what tells the console it's a GameCube disc.
"""
import argparse
import os
import shutil
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "translate"))
import discs  # noqa: E402

MAGIC, VERSION = b"WIIRDISC", 1
HEADER = struct.Struct("<8sIIQ40x")
ENTRY = struct.Struct("<IIQQQ32s")
PARTITION, RAW, TICKET, TMD, CERTIFICATES, NATIVE, SHADERS = 1, 2, 3, 4, 5, 6, 7
TAIL = {NATIVE, SHADERS}  # Written last, as they change with each build.
ALIGN = 32
BOOT_DOL_OFFSET, BOOT_FST_OFFSET = 0x420, 0x424
BI2_AT, APPLOADER_AT = 0x440, 0x2440
REGION_AT = 0x4e000  # The region setting in the disc's unencrypted area.
PLATFORMS = {"darwin-x86_64", "darwin-arm64", "linux-aarch64", "linux-x86_64", "windows-x86_64"}


def word(data, at):
    return struct.unpack_from(">I", data, at)[0]


def walk_table(table, shift):
    """A disc's file table read out: (folders, files), each folder a tuple of names from
    the root, each file (names, disc offset, size). A Wii disc gives offsets in 4-byte
    words, a GameCube disc in bytes."""
    total = word(table, 8)
    names = table[total * 12:]
    folders, files = [], []

    def walk(index, end, folder):
        while index < end:
            entry = table[index * 12:index * 12 + 12]
            name_at = word(entry, 0) & 0xffffff
            name = names[name_at:names.index(b"\0", name_at)].decode("latin-1")
            if entry[0]:
                folders.append(folder + (name,))
                index = walk(index + 1, word(entry, 8), folder + (name,))
            else:
                files.append((folder + (name,), word(entry, 4) << shift, word(entry, 8)))
                index += 1
        return index

    walk(1, total, ())
    return folders, files


def system_files(boot, shift):
    """(disc offset, name in sys/) for the partition's files outside its file table."""
    return [(0, "boot.bin"), (BI2_AT, "bi2.bin"), (APPLOADER_AT, "apploader.img"),
            (word(boot, BOOT_DOL_OFFSET) << shift, "main.dol"), (word(boot, BOOT_FST_OFFSET) << shift, "fst.bin")]


def partition_files(extracted):
    """(disc offset, path) for everything in the data partition, from its own file table."""
    system = extracted / "sys"
    boot = (system / "boot.bin").read_bytes()
    shift = 0 if discs.is_gamecube(boot) else 2
    found = [(offset, system / name) for offset, name in system_files(boot, shift)]
    _, files = walk_table((system / "fst.bin").read_bytes(), shift)
    found += [(offset, extracted.joinpath("files", *names)) for names, offset, _ in files]
    return sorted(found)


def check_no_overlap(entries):
    last_end, last_name = 0, None
    for offset, path in entries:
        if offset < last_end:
            raise SystemExit(f"{path.name} at {offset:#x} overlaps {last_name}: the extracted disc isn't what its file table says")
        last_end, last_name = offset + path.stat().st_size, path.name


def write_image(extracted, output, natives, shaders=None):
    files = partition_files(extracted)
    check_no_overlap(files)
    disc = extracted / "disc"
    pieces = [(PARTITION, offset, path, path.name) for offset, path in files]
    if not discs.is_gamecube_folder(extracted):
        pieces += [(RAW, 0, disc / "header.bin", "header.bin"), (RAW, REGION_AT, disc / "region.bin", "region.bin")]
        pieces += [(TICKET, 0, extracted / "ticket.bin", "ticket.bin"), (TMD, 0, extracted / "tmd.bin", "tmd.bin"),
                   (CERTIFICATES, 0, extracted / "cert.bin", "cert.bin")]
    pieces += [(NATIVE, 0, Path(library), platform) for platform, library in natives]
    pieces += [(SHADERS, 0, Path(shaders), "shaders")] if shaders else []
    missing = [str(path) for _, _, path, _ in pieces if not path.is_file()]
    if missing:
        raise SystemExit("missing: " + ", ".join(missing))
    partial = output.with_name(output.name + ".partial")
    table = []
    with open(partial, "wb") as out:
        out.write(bytes(HEADER.size))
        for kind, disc_offset, path, name in pieces:
            out.write(bytes(-out.tell() % ALIGN))
            at = out.tell()
            with open(path, "rb") as source:
                while chunk := source.read(1 << 20):
                    out.write(chunk)
            table.append(ENTRY.pack(kind, 0, disc_offset, at, out.tell() - at, name.encode("utf-8")[:31]))
        out.write(bytes(-out.tell() % ALIGN))
        table_at = out.tell()
        out.write(b"".join(table))
        out.seek(0)
        out.write(HEADER.pack(MAGIC, VERSION, len(table), table_at))
    partial.replace(output)  # Only a finished image gets the real name.
    return len(table)


def replace_native(image, natives, shaders=None):
    """Swaps the image's native code for `natives`, and its shader recipes for the file
    `shaders` if given, without copying the disc again. Recipes not replaced are kept, and
    so is native code for other platforms, so one image plays on each computer it was
    built on, such as an Intel Mac and an Apple Silicon one.

    These are written last, so everything from the first of them on is cut off and
    written again, then the table, then the header pointing at it. Returns False,
    changing nothing, if the image isn't laid out that way."""
    rows = read_table(image)
    first = min((at for kind, _, at, _, _ in rows if kind in TAIL), default=None)
    if first is None or any(at >= first for kind, _, at, _, _ in rows if kind not in TAIL):
        return False
    kept = [row for row in rows if row[0] not in TAIL]
    missing = [library for _, library in natives if not Path(library).is_file()]
    missing += [shaders] if shaders and not Path(shaders).is_file() else []
    if missing:
        raise SystemExit("missing: " + ", ".join(map(str, missing)))
    replaced = {platform for platform, _ in natives}
    tail = [(NATIVE, name, read_bytes(image, at, size)) for kind, _, at, size, name in rows if kind == NATIVE and name not in replaced]
    tail += [(NATIVE, platform, Path(library).read_bytes()) for platform, library in natives]
    recipes = Path(shaders).read_bytes() if shaders else read_shaders(image)
    tail += [(SHADERS, "shaders", recipes)] if recipes else []
    with open(image, "r+b") as out:
        out.truncate(first)
        out.seek(first)
        table = [ENTRY.pack(kind, 0, disc_offset, at, size, name.encode("utf-8")[:31]) for kind, disc_offset, at, size, name in kept]
        for kind, name, data in tail:
            out.write(bytes(-out.tell() % ALIGN))
            at = out.tell()
            out.write(data)
            table.append(ENTRY.pack(kind, 0, 0, at, out.tell() - at, name.encode("utf-8")[:31]))
        out.write(bytes(-out.tell() % ALIGN))
        table_at = out.tell()
        out.write(b"".join(table))
        out.flush()
        os.fsync(out.fileno())
        out.seek(0)
        out.write(HEADER.pack(MAGIC, VERSION, len(table), table_at))
    return True


def read_shaders(image):
    """The shader recipes the image carries, or None."""
    for kind, _, at, size, _ in read_table(image):
        if kind == SHADERS:
            with open(image, "rb") as source:
                source.seek(at)
                return source.read(size)
    return None


def read_table(path):
    """The image's entries, as (kind, disc offset, offset, size, name)."""
    with open(path, "rb") as image:
        magic, version, count, table_at = HEADER.unpack(image.read(HEADER.size))
        if magic != MAGIC or version != VERSION:
            raise SystemExit(f"{path} isn't a recompiled disc image of version {VERSION}")
        image.seek(table_at)
        rows = [ENTRY.unpack(image.read(ENTRY.size)) for _ in range(count)]
    return [(kind, disc_offset, at, size, name.rstrip(b"\0").decode("utf-8")) for kind, _, disc_offset, at, size, name in rows]


def read_bytes(image, at, size):
    with open(image, "rb") as source:
        source.seek(at)
        return source.read(size)


def native_platforms(image):
    """The platforms the image has native code for, such as {"darwin-x86_64"}."""
    return {name for kind, _, _, _, name in read_table(image) if kind == NATIVE}


def unpack_image(image, into):
    """Writes the disc an image holds out again as an extracted disc folder, the way
    extract_disc.py leaves one, so a game prepared on one computer can be built for
    another without its disc. The image's native code and shader recipes stay in it.

    Files are found by the disc offset and size their table gives: the image names each
    by its last 31 bytes only. The folder is written beside `into` and renamed into place
    once whole. Returns `into`."""
    rows = read_table(image)
    by_place = {(disc_offset, size): at for kind, disc_offset, at, size, _ in rows if kind == PARTITION}
    # The partition's own files by where they are and their name: a game may keep a file
    # called boot.bin of its own.
    system = {(disc_offset, name): (at, size) for kind, disc_offset, at, size, name in rows if kind == PARTITION}
    others = {(kind, name): (at, size) for kind, _, at, size, name in rows if kind not in (PARTITION, NATIVE, SHADERS)}
    if (0, "boot.bin") not in system:
        raise SystemExit(f"{image} holds no disc to unpack")
    boot = read_bytes(image, *system[(0, "boot.bin")])
    shift = 0 if discs.is_gamecube(boot) else 2
    places = system_files(boot, shift)
    missing = [name for offset, name in places if (offset, name) not in system]
    if missing:
        raise SystemExit(f"{image} has no {', '.join(missing)} where its disc header says")
    table = read_bytes(image, *system[places[-1]])
    folders, files = walk_table(table, shift)
    partial = into.with_name(into.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)

    def copy(at, size, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(image, "rb") as source, open(path, "wb") as out:
            source.seek(at)
            left = size
            while left:
                chunk = source.read(min(left, 1 << 20))
                if not chunk:
                    raise SystemExit(f"{image} ends inside {path.name}")
                out.write(chunk)
                left -= len(chunk)

    for offset, name in places:
        copy(*system[(offset, name)], partial / "sys" / name)
    for names in folders:
        partial.joinpath("files", *names).mkdir(parents=True, exist_ok=True)
    for names, offset, size in files:
        if size and (offset, size) not in by_place:
            raise SystemExit(f"{image} has no {'/'.join(names)} at {offset:#x}, where its file table puts it")
        copy(by_place.get((offset, size), 0), size, partial.joinpath("files", *names))
    if not discs.is_gamecube(boot):
        for kind, name, path in ((RAW, "header.bin", "disc/header.bin"), (RAW, "region.bin", "disc/region.bin"),
                                 (TICKET, "ticket.bin", "ticket.bin"), (TMD, "tmd.bin", "tmd.bin"),
                                 (CERTIFICATES, "cert.bin", "cert.bin")):
            if (kind, name) not in others:
                raise SystemExit(f"{image} has no {name}")
            copy(*others[(kind, name)], partial / path)
    shutil.rmtree(into, ignore_errors=True)
    partial.rename(into)
    return into


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("extracted", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--native", action="append", default=[], metavar="PLATFORM=LIBRARY")
    options = parser.parse_args()
    natives = []
    for item in options.native:
        platform, _, library = item.partition("=")
        if platform not in PLATFORMS or not library:
            raise SystemExit(f"--native wants one of {', '.join(sorted(PLATFORMS))}=<library>, not {item}")
        natives.append((platform, library))
    if not natives:
        print("note: no native code given, so the image can be shown but not played", file=sys.stderr)
    count = write_image(options.extracted, options.output, natives)
    print(f"{options.output}: {count} entries, {options.output.stat().st_size / 1e9:.2f} GB")


if __name__ == "__main__":
    main()

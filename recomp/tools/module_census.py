#!/usr/bin/env python3
"""Lists the code modules a game loads at run time, and whether each will run as native code.

    python3 recomp/tools/module_census.py <game ID | games/ID.wrd | extracted disc folder>...

Most games keep much of their code in REL modules, which the SDK's OSLink places in memory
as the game runs. The build translates each one ahead of time where it can, and leaves the
rest to the interpreter, which is far slower. This prepares every module as the build
would, without compiling anything, and prints one line for each:

    rel/StaticR.rel: StaticR, REL 1, native, 15567 functions; REL24 52341, ADDR32 ...

or, for one the build can't translate, the reason it gives. A game ID reads games/<ID>.wrd.
Run it on a new disc before playing it, to see whether its modules need work.
"""
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_disc  # noqa: E402  (puts recomp/translate on the path)
import discs  # noqa: E402
import emit  # noqa: E402
import modules  # noqa: E402

RELOCATION_NAMES = {modules.ADDR32: "ADDR32", 2: "ADDR24", modules.ADDR16: "ADDR16", modules.LO: "LO", modules.HI: "HI",
                    modules.HA: "HA", 7: "ADDR14", 8: "ADDR14_TAKEN", 9: "ADDR14_NOT_TAKEN", modules.REL24: "REL24",
                    11: "REL14", 12: "REL14_TAKEN", 13: "REL14_NOT_TAKEN"}


def image_modules(image):
    """(path on the disc, module) for every module in a recompiled disc image, read in place."""
    rows = [row for row in make_disc.read_table(image) if row[0] == make_disc.PARTITION]
    system = {(disc_offset, name): (at, size) for _, disc_offset, at, size, name in rows}
    by_place = {(disc_offset, size): at for _, disc_offset, at, size, _ in rows}
    if (0, "boot.bin") not in system:
        raise SystemExit(f"{image} holds no disc")
    boot = make_disc.read_bytes(image, *system[(0, "boot.bin")])
    shift = 0 if discs.is_gamecube(boot) else 2
    table = make_disc.read_bytes(image, *system[(make_disc.word(boot, make_disc.BOOT_FST_OFFSET) << shift, "fst.bin")])
    _, files = make_disc.walk_table(table, shift)
    found = []
    for names, offset, size in sorted(files):
        if size and emit.module_file(names):
            data = make_disc.read_bytes(image, by_place[(offset, size)], size)
            found += [("/".join(names), module) for module in modules.find_modules([(names[-1], data)])
                      if not modules.is_export_list(module)]
    return boot[:6].decode("latin-1"), found


def folder_modules(folder):
    """The same for an extracted disc folder, with sys/ and files/."""
    system = folder / "sys"
    if not (system / "boot.bin").is_file():
        raise SystemExit(f"{folder} isn't an extracted disc: there's no sys/boot.bin")
    return (system / "boot.bin").read_bytes()[:6].decode("latin-1"), emit.title_modules(system)


def census(found):
    """(line, native) for each module: whether it will run natively, as the build would place it."""
    lines = []
    for number, module, base, imports, extra, why in emit.place_modules(found):
        source = found[number][0]
        kind = f"REL {module.module_id}" if module.kind == "rel" else "RSO"
        relocations = Counter(RELOCATION_NAMES.get(reloc.kind, str(reloc.kind))
                              for reloc in list(module.internal) + list(module.external) + list(module.fixed))
        if why is None:
            try:
                prepared = modules.prepare(module, base, imports, extra)
            except modules.Unsupported as reason:
                why = reason
        verdict = (f"left to the interpreter: {why}" if why is not None
                   else f"native, {len(emit.module_functions(prepared, base)[1])} functions")
        kinds = ", ".join(f"{name} {count}" for name, count in relocations.most_common())
        lines.append((f"{source}: {module.name}, {kind}, {verdict}; {kinds or 'no relocations'}", why is None))
    return lines


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if len(sys.argv) > 1 else 2
    for source in sys.argv[1:]:
        path = Path(source).expanduser()
        if not path.exists() and (ROOT / "games" / f"{source}.wrd").is_file():
            path = ROOT / "games" / f"{source}.wrd"
        if path.is_dir():
            game, found = folder_modules(path)
        elif path.is_file() and path.suffix.lower() == ".wrd":
            game, found = image_modules(path)
        else:
            raise SystemExit(f"{source}: give a game ID with games/<ID>.wrd, a .wrd image or an extracted disc folder")
        lines = census(found)
        native = sum(is_native for _, is_native in lines)
        print(f"{game}: {len(lines)} module{'' if len(lines) == 1 else 's'}, {native} native, {len(lines) - native} left to the interpreter")
        for line, _ in lines:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

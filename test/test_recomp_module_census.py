"""module_census.py: which of a disc's run-time modules will run natively, from a folder or an image."""
import io
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "recomp/tools"))

import make_disc  # noqa: E402
import module_census  # noqa: E402
from test_recomp_modules import made_up_rel  # noqa: E402

PROGRAM_AT, TABLE_AT, GOOD_AT, TWO_AT = 0x3000, 0x4000, 0x5000, 0x6000


def two_code_sections():
    """The made-up REL with its data section marked executable too: no telling which is code."""
    data = bytearray(made_up_rel())
    struct.pack_into(">I", data, 0x4c + 2 * 8, 0x200 | 1)
    return bytes(data)


def disc_with_modules(root):
    """An extracted GameCube disc whose files hold two REL modules in rel/: one the build
    can translate, one it can't."""
    system, files = root / "sys", root / "files/rel"
    system.mkdir(parents=True)
    files.mkdir(parents=True)
    good, two = made_up_rel(), two_code_sections()
    names = b"rel\0good.rel\0two.rel\0"
    table = struct.pack(">BBHII", 1, 0, 0, 0, 4)                         # Root, four entries.
    table += struct.pack(">I", 1 << 24 | 0) + struct.pack(">II", 0, 4)   # rel/, ends at 4
    table += struct.pack(">I", 4) + struct.pack(">II", GOOD_AT, len(good))
    table += struct.pack(">I", 13) + struct.pack(">II", TWO_AT, len(two))
    table += names
    boot = bytearray(0x440)
    boot[:6] = b"GTST01"
    struct.pack_into(">I", boot, 0x1c, 0xc2339f3d)  # A GameCube disc: offsets in bytes.
    struct.pack_into(">III", boot, 0x420, PROGRAM_AT, TABLE_AT, len(table))
    (system / "boot.bin").write_bytes(boot)
    (system / "bi2.bin").write_bytes(bytes(0x2000))
    (system / "apploader.img").write_bytes(b"\x11" * 0x100)
    program = bytearray(0x120)
    struct.pack_into(">I", program, 0x90, 0x20)
    (system / "main.dol").write_bytes(program)
    (system / "fst.bin").write_bytes(table)
    (files / "good.rel").write_bytes(good)
    (files / "two.rel").write_bytes(two)


class ModuleCensus(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.disc = self.folder / "disc"
        disc_with_modules(self.disc)

    def check(self, game, found):
        self.assertEqual(game, "GTST01")
        lines = module_census.census(found)
        self.assertEqual([native for _, native in lines], [True, False])
        good, two = (line for line, _ in lines)
        self.assertTrue(good.startswith("rel/good.rel: good, REL 5, native, 3 functions; "), good)
        self.assertIn("REL24 1", good)
        self.assertTrue(two.startswith("rel/two.rel: two, REL 5, left to the interpreter: "), two)
        self.assertIn("sections", two)  # The reason the build gives.

    def test_an_extracted_disc(self):
        self.check(*module_census.folder_modules(self.disc))

    def test_a_recompiled_disc_image_read_in_place(self):
        image = self.folder / "GTST01.wrd"
        library = self.folder / "title.so"
        library.write_bytes(b"native code")
        make_disc.write_image(self.disc, image, [("linux-aarch64", library)])
        self.check(*module_census.image_modules(image))

    def test_the_summary(self):
        with mock.patch.object(sys, "argv", ["module_census.py", str(self.disc)]), redirect_stdout(io.StringIO()) as said:
            self.assertEqual(module_census.main(), 0)
        self.assertTrue(said.getvalue().startswith("GTST01: 2 modules, 1 native, 1 left to the interpreter\n"), said.getvalue())


if __name__ == "__main__":
    unittest.main()

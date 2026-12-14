"""make_mac_app.py: the console as a Mac app that loads nothing from outside it but macOS."""
import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent
CONSOLE = HERE.parent / "recomp/build/wii-recomp"
sys.path.insert(0, str(HERE.parent / "recomp/tools"))

import make_mac_app  # noqa: E402


class Names(unittest.TestCase):
    def test_what_the_app_carries(self):
        self.assertTrue(make_mac_app.carried("/opt/homebrew/opt/glfw/lib/libglfw.3.dylib"))
        self.assertTrue(make_mac_app.carried("@rpath/libvulkan.1.dylib"))
        self.assertFalse(make_mac_app.carried("/usr/lib/libSystem.B.dylib"))
        self.assertFalse(make_mac_app.carried("/System/Library/Frameworks/IOKit.framework/Versions/A/IOKit"))

    def test_a_library_beside_its_loader(self):
        self.assertEqual(make_mac_app.resolve("@loader_path/libz.dylib", "/somewhere/lib/libpng.dylib"),
                         Path("/somewhere/lib/libz.dylib").resolve())


def moltenvk_installed():
    try:
        make_mac_app.moltenvk_driver()
        return True
    except SystemExit:
        return False


@unittest.skipUnless(sys.platform == "darwin" and CONSOLE.is_file() and shutil.which("codesign") and moltenvk_installed(),
                     "needs a Mac with the console built and MoltenVK installed")
class App(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.app = Path(cls.temporary.name) / "Wii Recomp.app"
        cls.libraries, cls.oldest = make_mac_app.make_app(CONSOLE, cls.app)
        cls.contents = cls.app / "Contents"

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_everything_loads_from_the_app_or_macos(self):
        frameworks = {path.name for path in (self.contents / "Frameworks").iterdir()}
        self.assertEqual(frameworks, set(self.libraries))
        self.assertIn("libMoltenVK.dylib", frameworks)
        for binary in [self.contents / "MacOS/wii-recomp"] + sorted((self.contents / "Frameworks").iterdir()):
            for name in make_mac_app.linked(binary):
                if make_mac_app.carried(name):
                    self.assertTrue(name.startswith("@rpath/") and name[len("@rpath/"):] in frameworks, f"{binary.name} loads {name}")
        self.assertEqual(make_mac_app.rpaths(self.contents / "MacOS/wii-recomp"), ["@executable_path/../Frameworks"])

    def test_vulkan_finds_the_apps_moltenvk(self):
        driver = self.contents / "Resources/vulkan/icd.d/MoltenVK_icd.json"
        library = (driver.parent / json.loads(driver.read_text())["ICD"]["library_path"]).resolve()
        self.assertEqual(library, (self.contents / "Frameworks/libMoltenVK.dylib").resolve())

    def test_described_and_signed(self):
        with open(self.contents / "Info.plist", "rb") as plist:
            info = plistlib.load(plist)
        self.assertEqual((info["CFBundleExecutable"], info["CFBundlePackageType"]), ("wii-recomp", "APPL"))
        self.assertEqual(info["LSMinimumSystemVersion"], self.oldest)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(self.app)], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()

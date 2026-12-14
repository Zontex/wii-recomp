#!/usr/bin/env python3
"""Packs the console into a Mac app that carries its own libraries, so it runs without Homebrew.

    python3 recomp/tools/make_mac_app.py [--console recomp/build/wii-recomp] [--out "recomp/build/app/Wii Recomp.app"]

The app holds the console in Contents/MacOS, and in Contents/Frameworks every library it
loads that isn't part of macOS (GLFW, SDL3, the Vulkan loader, shaderc), with what they
load in turn, and MoltenVK, which Vulkan reaches through the driver file in
Contents/Resources/vulkan/icd.d. Each one is told to find the others in the app, not
where Homebrew put them, and everything is signed for this Mac alone ("ad hoc"): signing
for other Macs is a step of its own.

Inside an app the console keeps its saves, caches and settings in
~/Library/Application Support/Wii Recomp, as an app isn't to change once it's signed.
Games are played as before, with an image built for this kind of Mac:

    "recomp/build/app/Wii Recomp.app/Contents/MacOS/wii-recomp" games/SB4E01.wrd

An app runs on the macOS its libraries were built for, which for Homebrew's is the one
installed: the oldest it takes is given as it's made.
"""
import argparse
import json
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME, IDENTIFIER, EXECUTABLE = "Wii Recomp", "io.github.zontex.wii-recomp", "wii-recomp"
SYSTEM = ("/usr/lib/", "/System/")  # Part of macOS: never carried.
HOMEBREW = Path("/opt/homebrew" if platform.machine() == "arm64" else "/usr/local")


def run(*command):
    return subprocess.run([str(part) for part in command], check=True, capture_output=True, text=True).stdout


def linked(binary):
    """The libraries a binary loads, as otool names them: its own name first for a library."""
    lines = run("otool", "-L", binary).splitlines()[1:]
    return [line.strip().split(" (compatibility")[0] for line in lines if line.strip()]


def own_name(binary):
    """A library's own install name, or None for a program."""
    found = run("otool", "-D", binary).splitlines()[1:]
    return found[0].strip() if found else None


def rpaths(binary):
    """The folders a binary's @rpath names stand for, as written in it."""
    text = run("otool", "-l", binary)
    return re.findall(r"cmd LC_RPATH\n\s+cmdsize \d+\n\s+path (.+?) \(offset \d+\)", text)


def resolve(name, binary):
    """Where a library a binary names is on this Mac: @rpath and @loader_path followed."""
    if name.startswith("@loader_path/"):
        return (Path(binary).parent / name[len("@loader_path/"):]).resolve()
    if name.startswith("@rpath/"):
        for folder in rpaths(binary) + [str(HOMEBREW / "lib")]:
            folder = folder.replace("@loader_path", str(Path(binary).parent))
            if (Path(folder) / name[len("@rpath/"):]).exists():
                return (Path(folder) / name[len("@rpath/"):]).resolve()
        raise SystemExit(f"{binary} loads {name}, which isn't in any folder it names")
    return Path(name).resolve()


def carried(name):
    """Whether a library a binary names comes with the app: everything outside macOS."""
    return not name.startswith(SYSTEM) and not name.startswith("@executable_path/")


def moltenvk_driver():
    """MoltenVK's Vulkan driver file and its library, as Homebrew installed them."""
    for folder in (HOMEBREW / "etc/vulkan/icd.d", HOMEBREW / "share/vulkan/icd.d"):
        driver = folder / "MoltenVK_icd.json"
        if driver.is_file():
            description = json.loads(driver.read_text())
            return description, (driver.parent / description["ICD"]["library_path"]).resolve()
    raise SystemExit("MoltenVK isn't installed: brew install molten-vk")


def gather(console, extra):
    """{file name in Frameworks: library on this Mac} for everything the console and the
    extra libraries load, followed all the way down."""
    found, pending = {}, [(name, console) for name in linked(console) if carried(name)]
    pending += [(str(path), path) for path in extra]
    while pending:
        name, loader = pending.pop()
        path = resolve(name, loader)
        file_name = Path(name).name
        if file_name in found:
            if found[file_name] != path:
                raise SystemExit(f"two libraries are called {file_name}: {found[file_name]} and {path}")
            continue
        found[file_name] = path
        own = own_name(path)
        pending += [(dependency, path) for dependency in linked(path) if carried(dependency) and dependency != own]
    return found


def point_at_frameworks(binary, names, own=None):
    """Makes a binary in the app load the app's copies, by @rpath, and nothing from Homebrew."""
    changes = []
    for name in linked(binary):
        if carried(name) and name != own_name(binary) and Path(name).name in names:
            changes += ["-change", name, f"@rpath/{Path(name).name}"]
    if own:
        changes += ["-id", f"@rpath/{own}"]
    for folder in rpaths(binary):
        changes += ["-delete_rpath", folder]
    changes += ["-add_rpath", "@executable_path/../Frameworks" if own is None else "@loader_path"]
    run("install_name_tool", *changes, binary)


def oldest_macos(binaries):
    """The newest of the binaries' minimum macOS versions: the oldest the app runs on."""
    versions = []
    for binary in binaries:
        found = re.search(r"minos (\d+(?:\.\d+)*)", run("otool", "-l", binary))
        if found:
            versions.append(tuple(int(part) for part in found.group(1).split(".")))
    return ".".join(map(str, max(versions))) if versions else "11.0"


def make_app(console, app):
    console = Path(console).resolve()
    if not console.is_file():
        raise SystemExit(f"there's no console at {console}: build one first, as add_game.py does")
    driver, moltenvk = moltenvk_driver()
    libraries = gather(console, [moltenvk])
    partial = app.with_name(app.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    contents = partial / "Contents"
    for folder in ("MacOS", "Frameworks", "Resources/vulkan/icd.d"):
        (contents / folder).mkdir(parents=True)
    program = contents / "MacOS" / EXECUTABLE
    shutil.copy2(console, program)
    copies = []
    for file_name, path in sorted(libraries.items()):
        copy = contents / "Frameworks" / file_name
        shutil.copyfile(path, copy)
        copy.chmod(0o755)
        copies.append(copy)
    for copy in copies:
        point_at_frameworks(copy, libraries, own=copy.name)
    point_at_frameworks(program, libraries)
    driver["ICD"]["library_path"] = f"../../../Frameworks/{moltenvk.name}"  # From Resources/vulkan/icd.d.
    (contents / "Resources/vulkan/icd.d/MoltenVK_icd.json").write_text(json.dumps(driver, indent=4) + "\n")
    oldest = oldest_macos([program] + copies)
    version = run("git", "-C", ROOT, "describe", "--always", "--dirty").strip()
    with open(contents / "Info.plist", "wb") as out:
        plistlib.dump({"CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleIdentifier": IDENTIFIER,
                       "CFBundleExecutable": EXECUTABLE, "CFBundlePackageType": "APPL", "CFBundleVersion": version,
                       "CFBundleShortVersionString": version, "CFBundleInfoDictionaryVersion": "6.0",
                       "LSMinimumSystemVersion": oldest, "NSHighResolutionCapable": True}, out)
    # Changing the libraries undid their signatures: each is signed again, the app last.
    for binary in copies + [program]:
        run("codesign", "--force", "--sign", "-", binary)
    run("codesign", "--force", "--sign", "-", partial)
    shutil.rmtree(app, ignore_errors=True)
    partial.rename(app)
    return libraries, oldest


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--console", default=ROOT / "recomp/build" / EXECUTABLE)
    parser.add_argument("--out", type=Path, default=ROOT / "recomp/build/app" / f"{NAME}.app")
    options = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("a Mac app is made on a Mac")
    libraries, oldest = make_app(options.console, options.out.resolve())
    print(f"{options.out}: the console and {len(libraries)} libraries ({', '.join(sorted(libraries))}), for macOS {oldest} and later")


if __name__ == "__main__":
    main()

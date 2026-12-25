#!/usr/bin/env python3
"""Build the standalone rustdesk-sync program for the OS this runs on.

    python -m pip install -r build-requirements.txt
    python build.py

Writes dist/rustdesk-sync-<version>-<os>-<arch>.zip. PyInstaller can't build for
another OS; .github/workflows/build.yml builds for Windows and macOS.
"""

import os
import platform
import shutil
import subprocess
import sys
import zipfile

import nacl  # noqa: F401  (both must be installed, or the build would lack them)
import truststore  # noqa: F401

from rustdesk_sync import VERSION

ROOT = os.path.dirname(os.path.abspath(__file__))
OS = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}[platform.system()]
ARCH = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(
    platform.machine().lower(), platform.machine().lower())

UNBLOCK = {
    "windows": "Windows may warn that the program is from an unknown publisher, because it\n"
               "isn't signed. Before unzipping: right-click the zip > Properties > Unblock.",
    "macos": "macOS blocks downloaded programs that aren't signed. Allow this one with:\n"
             "   xattr -d com.apple.quarantine rustdesk-sync",
    "linux": "",
}[OS]
RUN = ".\\rustdesk-sync.exe" if OS == "windows" else "./rustdesk-sync"
GUIDE = f"""rustdesk-sync {VERSION}

{UNBLOCK}

1. Put this folder somewhere permanent; the background service runs from here.
2. Open a terminal in it and run:

   {RUN} connect https://YOUR-SERVER
   {RUN} once -n              (shows what would sync, changes nothing)
   {RUN} service install      (syncs in the background from now on)

To update: `{RUN} service uninstall`, replace the files, `{RUN} service install`.
"""


def main():
    os.chdir(ROOT)
    for d in ("build", "dist"):
        shutil.rmtree(d, ignore_errors=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN",
                    "rustdesk-sync.spec"], check=True)
    name = f"rustdesk-sync-{VERSION}-{OS}-{ARCH}"
    out = os.path.join("dist", name + ".zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if OS == "windows":
            base = os.path.join("dist", "rustdesk-sync")
            for folder, _dirs, files in os.walk(base):
                for f in files:
                    path = os.path.join(folder, f)
                    z.write(path, os.path.join(name, os.path.relpath(path, base)))
        else:
            z.write(os.path.join("dist", "rustdesk-sync"), f"{name}/rustdesk-sync")  # keeps the x bit
        z.writestr(f"{name}/README.txt", GUIDE.replace("\n", "\r\n") if OS == "windows" else GUIDE)
    print("wrote", out)


if __name__ == "__main__":
    main()

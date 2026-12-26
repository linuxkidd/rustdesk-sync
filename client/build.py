#!/usr/bin/env python3
"""Build the installer for the OS this runs on, into dist/.

    python -m pip install -r client/build-requirements.txt      (Windows and macOS)
    python client/build.py

Windows: .msi (needs WiX 5: dotnet tool install --global wix --version 5.0.2).
macOS: .dmg. Linux: .deb and .rpm (needs dpkg-deb and rpmbuild).
.github/workflows/build.yml builds all of them.
"""

import os
import platform
import shutil
import subprocess
import sys

from rustdesk_sync import VERSION

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCH = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(
    platform.machine().lower(), platform.machine().lower())
NAME = "rustdesk-sync"


def run(*cmd):
    subprocess.run(cmd, check=True)


def pyinstaller():
    import nacl  # noqa: F401  (both must be installed, or the build would lack them)
    import truststore  # noqa: F401
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", f"client/packaging/{NAME}.spec")


def msi(version, out):
    from PIL import Image
    icon = os.path.join("build", "app.ico")
    Image.open("client/packaging/icon.png").save(icon, sizes=[(n, n) for n in (16, 32, 48, 256)])
    run("wix", "build", "client/packaging/rustdesk-sync.wxs", "-arch", "x64", "-o", out,
        "-d", f"Version={version}", "-d", f"Icon={icon}", "-d", "Dist=" + os.path.join(ROOT, "dist", NAME))


def windows():
    pyinstaller()
    msi(VERSION, f"dist/{NAME}-{VERSION}-windows-{ARCH}.msi")


def macos():
    import dmgbuild
    pyinstaller()
    app = NAME + ".app"
    dmgbuild.build_dmg(f"dist/{NAME}-{VERSION}-macos-{ARCH}.dmg", NAME, settings={
        "files": [os.path.join("dist", app)], "symlinks": {"Applications": "/Applications"},
        "icon_locations": {app: (140, 120), "Applications": (500, 120)},
        "background": "builtin-arrow", "window_rect": ((200, 200), (640, 280)),
        "default_view": "icon-view", "icon_size": 128})


def linux():
    """The Python files as they are, run by the distribution's own Python."""
    root = os.path.join(ROOT, "build", "root")

    def put(path, mode=0o644, src=None, text=None):
        dst = os.path.join(root, path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if src:
            shutil.copyfile(src, dst)
        else:
            with open(dst, "w") as fh:
                fh.write(text)
        os.chmod(dst, mode)

    os.umask(0o022)
    for mod in ("client/rustdesk_sync", "client/rdtray", "client/rdwindow", "lib/rdcontrol", "lib/rdcore",
                "lib/rdkeychain", "lib/rdservice", "lib/rdvault"):
        put(f"usr/lib/{NAME}/{os.path.basename(mod)}.py", src=mod + ".py")
    for icon in ("normal", "attention", "off"):
        put(f"usr/lib/{NAME}/icons/{icon}.png", src=f"client/icons/{icon}.png")
    put(f"usr/share/icons/hicolor/scalable/apps/{NAME}.svg", src="client/packaging/icon.svg")
    put(f"usr/share/applications/com.linuxkidd.{NAME}.desktop", src=f"client/packaging/{NAME}.desktop")
    put(f"usr/bin/{NAME}", 0o755, text="#!/bin/sh\n"
        f'exec /usr/bin/python3 -B /usr/lib/{NAME}/rustdesk_sync.py "$@"\n')
    for doc in ("README.md", "LICENSE", f"client/{NAME}.example.toml"):
        put(f"usr/share/doc/{NAME}/{os.path.basename(doc)}", src=doc)

    run("rpmbuild", "-bb", "--quiet", "--define", f"_topdir {ROOT}/build/rpm", "--define", f"_rpmdir {ROOT}/dist",
        "--define", "_rpmfilename %{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}.rpm",
        "--define", f"app_version {VERSION}", "--define", f"app_root {root}",
        f"client/packaging/{NAME}.rpm.spec")
    put("DEBIAN/control", text=f"""Package: {NAME}
Version: {VERSION}-1
Architecture: all
Maintainer: linuxkidd <linuxkidd@users.noreply.github.com>
Depends: python3 (>= 3.11), libsodium23 | libsodium26, ca-certificates, libsecret-tools
Recommends: python3-tk, python3-gi, gir1.2-gtk-3.0, gir1.2-ayatanaappindicator3-0.1, libnotify-bin
Section: net
Priority: optional
Homepage: https://github.com/linuxkidd/rustdesk-sync
Description: Sync saved RustDesk peers across PCs
 Keeps the saved connections of the RustDesk remote desktop client in sync
 between your PCs, through a small server you host that can't read them.
""")
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", root, f"dist/{NAME}_{VERSION}-1_all.deb")
    shutil.rmtree(os.path.join(root, "DEBIAN"))  # tests run what's left


def main():
    os.chdir(ROOT)
    for d in ("build", "dist"):
        shutil.rmtree(d, ignore_errors=True)
        os.mkdir(d)
    {"Windows": windows, "Darwin": macos, "Linux": linux}[platform.system()]()
    print("wrote", *(f for f in sorted(os.listdir("dist")) if f.endswith((".msi", ".dmg", ".deb", ".rpm"))))


if __name__ == "__main__":
    main()

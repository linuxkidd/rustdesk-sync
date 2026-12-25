# PyInstaller recipe for Windows and macOS; run it through build.py.
# Windows: rustdesk-sync.exe (console) and rustdesk-syncw.exe (background, no
# window). macOS: rustdesk-sync.app.
import sys

sys.path.insert(0, SPECPATH)
from rustdesk_sync import VERSION

windows = sys.platform == "win32"
a = Analysis(["rustdesk_sync.py"], pathex=["."], datas=[("packaging/icons", "icons")],
             hiddenimports=["_cffi_backend", "rdwindow", "rdtray",
                            "pystray._win32" if windows else "pystray._darwin"],
             excludes=["unittest", "pydoc"])
pyz = PYZ(a.pure)
exes = [EXE(pyz, a.scripts, exclude_binaries=True, name=n, console=c, upx=False,
            icon="packaging/icon.png")
        for n, c in [("rustdesk-sync", True)] + [("rustdesk-syncw", False)] * windows]
coll = COLLECT(*exes, a.binaries, a.datas, name="rustdesk-sync", upx=False)
if not windows:
    BUNDLE(coll, name="rustdesk-sync.app", icon="packaging/icon.png", version=VERSION,
           bundle_identifier="com.linuxkidd.rustdesk-sync",
           info_plist={"LSUIElement": True, "LSBackgroundOnly": False})

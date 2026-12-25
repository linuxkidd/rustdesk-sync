# PyInstaller recipe; run it through build.py.
# Windows: a folder with rustdesk-sync.exe (console) and rustdesk-syncw.exe
# (background, no window). macOS and Linux: a single file.
import sys

a = Analysis(["rustdesk_sync.py"], pathex=["."], hiddenimports=["_cffi_backend"],
             excludes=["tkinter", "unittest", "pydoc"])
pyz = PYZ(a.pure)
if sys.platform == "win32":
    exes = [EXE(pyz, a.scripts, exclude_binaries=True, name=n, console=c, upx=False)
            for n, c in (("rustdesk-sync", True), ("rustdesk-syncw", False))]
    COLLECT(*exes, a.binaries, a.datas, name="rustdesk-sync", upx=False)
else:
    EXE(pyz, a.scripts, a.binaries, a.datas, name="rustdesk-sync", console=True, upx=False)

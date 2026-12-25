# PyInstaller recipe; run it through build.py.
# Windows: a folder with rdsync.exe (console) and rdsyncw.exe (background, no
# window). macOS and Linux: a single file.
import sys

a = Analysis(["rdsync.py"], pathex=["."], hiddenimports=["_cffi_backend"],
             excludes=["tkinter", "unittest", "pydoc"])
pyz = PYZ(a.pure)
if sys.platform == "win32":
    exes = [EXE(pyz, a.scripts, exclude_binaries=True, name=n, console=c, upx=False)
            for n, c in (("rdsync", True), ("rdsyncw", False))]
    COLLECT(*exes, a.binaries, a.datas, name="rdsync", upx=False)
else:
    EXE(pyz, a.scripts, a.binaries, a.datas, name="rdsync", console=True, upx=False)

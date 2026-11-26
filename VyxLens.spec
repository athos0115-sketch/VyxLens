# -*- mode: python ; coding: utf-8 -*-
"""VyxLens PyInstaller --onedir 릴리즈 빌드 스펙."""

from __future__ import annotations

import os

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

PROJECT_ROOT = os.path.abspath(SPECPATH)
ICON_PATH = os.path.join(PROJECT_ROOT, "assets", "windows", "vyxlens.ico")

datas = [
    (os.path.join(PROJECT_ROOT, "assets", "windows", "*"), os.path.join("assets", "windows")),
    (os.path.join(PROJECT_ROOT, "assets", "vyxlens_master.png"), "assets"),
]
for pkg in (
    "argostranslate",
    "stanza",
    "spacy",
    "minisbd",
    "sacremoses",
    "ctranslate2",
    "winrt",
):
    datas += collect_data_files(pkg)

binaries = []
for pkg in ("winrt", "ctranslate2", "torch"):
    binaries += collect_dynamic_libs(pkg)

hiddenimports = [
    "PyQt6",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "PyQt6.QtNetwork",
    "PyQt6.sip",
    "mss",
    "mss.windows",
    "PIL",
    "numpy",
    "ctypes",
    "ctypes.wintypes",
    "argostranslate",
    "ctranslate2",
    "sentencepiece",
    "sacremoses",
    "minisbd",
    "stanza",
    "spacy",
    "torch",
]
hiddenimports += collect_submodules("winrt")
hiddenimports += collect_submodules("argostranslate")

a = Analysis(
    [os.path.join(PROJECT_ROOT, "main.py")],
    pathex=[PROJECT_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VyxLens",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON_PATH,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="VyxLens",
)

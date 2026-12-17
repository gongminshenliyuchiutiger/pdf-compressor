# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 已移除之重型依賴與無關科學/GUI 套件
        'fitz', 'pymupdf', 'PySide6', 'qtawesome', 'customtkinter',
        'matplotlib', 'tkinter', 'unittest', 'pydoc', 'doctest',
        'pandas', 'numpy', 'scipy', 'torch', 'cv2', 'cv2.cv2',
        'setuptools', 'distutils', 'pkg_resources', 'pip',
        'xmlrpc', 'sqlite3', 'curses', 'asyncio', 'ssl', '_ssl', '_hashlib',
        'cryptography', 'Crypto',
        'PIL.ImageTk', 'PIL.ImageQt', 'PIL.AvifImagePlugin', 'PIL.WebPImagePlugin',
        'PyQt6.QtNetwork', 'PyQt6.QtQml', 'PyQt6.QtQuick', 'PyQt6.QtSql',
        'PyQt6.QtSvg', 'PyQt6.QtPdf', 'PyQt6.QtOpenGL', 'PyQt6.QtWebSockets',
        'PyQt6.QtMultimedia', 'PyQt6.QtBluetooth', 'PyQt6.QtDBus',
    ],
    noarchive=False,
    optimize=2,
)

# 精準過濾未使用的巨型 DLL、Qt 插件與 Pillow 額外編解碼器
_DROP_BINARY_KEYWORDS = (
    'opengl32sw.dll',
    'd3dcompiler_47.dll',
    'qt6pdf.dll',
    'qt6network.dll',
    'qt6svg.dll',
    'qt6qml',
    'qt6quick',
    'qt6opengl',
    'qt6dbus',
    'qt6virtualkeyboard',
    'libssl-3',
    'libcrypto-3',
    '_hashlib',
    '_ssl',
    '_avif',
    '_webp',
    '_imagingtk',
    '_imagingmorph',
    '_imagingmath',
    'qjpeg.dll',
    'qwebp.dll',
    'qsvg.dll',
    'qtiff.dll',
    'qgif.dll',
    'qico.dll',
    'qwbmp.dll',
    'qtga.dll',
    'qicns.dll',
    'qpdf.dll',
    'qsvgicon.dll',
    'qwindowsvistastyle.dll',
    'qmodernwindowsstyle.dll',
    'qdirect2d.dll',
    'qminimal.dll',
    'qoffscreen.dll',
    'qcertonlybackend.dll',
    'qschannelbackend.dll',
    'qnetworklistmanager.dll',
)

def _keep_binary(entry):
    name = entry[0].lower().replace('\\', '/')
    for kw in _DROP_BINARY_KEYWORDS:
        if kw in name:
            return False
    return True

def _keep_data(entry):
    name = entry[0].lower().replace('\\', '/')
    # 排除 Qt6 多國語系翻譯檔（本程式已內建繁體中文介面）
    if 'qt6/translations/' in name:
        return False
    return True

a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if _keep_data(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='pdf-compressor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

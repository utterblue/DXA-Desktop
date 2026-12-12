# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['client/dxa_client.py'],
    pathex=['client', '.'],
    binaries=[],
    datas=[('core/assets/regions.json', 'core/assets')],
    hiddenimports=[
        'version', 'api', 'local_api', 'store', 'audio', 'media', 'dialogs', 'hotkeys',
        'wake', 'device_panel', 'reminder_panel',
        'core', 'core.settings', 'core.db', 'core.llm', 'core.asr', 'core.tts',
        'core.skills', 'core.engine', 'core.regions', 'core.secrets',
        'sounddevice', 'keyboard', 'pystray', 'pystray._win32',
        'PIL', 'PIL.ImageDraw', 'PIL.Image',
    ],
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
    a.binaries,
    a.datas,
    [],
    name='DXA-Desktop',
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

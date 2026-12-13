# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：单文件 exe，内置 faster-whisper 语音识别。

- 不打包模型权重（base 约 150MB）：首次识别才下载，缓存到 %USERPROFILE%\.dxa-desktop\models。
- 关闭 UPX：ctranslate2 / onnxruntime 的 DLL 被压缩后偶发加载失败，宁可 exe 大一点。
"""

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

datas = [('core/assets/regions.json', 'core/assets')]
binaries = []
hiddenimports = []

# 语音识别链路里的包都要显式收集：它们大量使用延迟导入与自带二进制
for package in ("faster_whisper", "ctranslate2", "tokenizers", "huggingface_hub",
                "onnxruntime", "av"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    except Exception:  # noqa: BLE001 - 没装这个包就跳过
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# ctranslate2 4.6 / onnxruntime 1.32 都是用 VS2022 14.4x 工具链编译的，而某些 wheel
# 会顺手带上 msvcp140.dll 14.26。加载时 Windows 先命中 exe 同目录的旧 DLL，于是
# 一 import 就 access violation——源码运行用系统 DLL，所以完全看不出来。
# 处理办法：把这些 VC 运行库从包里剔掉，再显式换成系统里的新版本。
_VC_DLLS = ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
            "vcruntime140.dll", "vcruntime140_1.dll",
            "concrt140.dll", "vccorlib140.dll")


def _is_vc(item) -> bool:
    return item[0].replace("\\", "/").rsplit("/", 1)[-1].lower() in _VC_DLLS


def _system_vc():
    """System32 里的 VC 运行库，返回 [(文件名, 绝对路径)]。"""
    import os

    system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    found = []
    for name in _VC_DLLS:
        src = os.path.join(system32, name)
        if os.path.isfile(src):
            found.append((name, src))
    return found


# Analysis 之前的 binaries 是 (源文件, 目标目录) 二元组
binaries = [item for item in binaries if not _is_vc(item)]
binaries += [(src, ".") for _name, src in _system_vc()]


a = Analysis(
    ['client/dxa_client.py'],
    pathex=['client', '.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + [
        'version', 'api', 'local_api', 'store', 'audio', 'media', 'dialogs', 'hotkeys',
        'wake', 'reminder_panel', 'selftest',
        'core', 'core.settings', 'core.db', 'core.llm', 'core.asr', 'core.tts',
        'core.skills', 'core.engine', 'core.regions', 'core.secrets',
        'sounddevice', 'keyboard', 'pystray', 'pystray._win32',
        'PIL', 'PIL.ImageDraw', 'PIL.Image', 'edge_tts',
        # faster-whisper 的 VAD 是延迟 import，静态分析扫不到，必须显式列出
        'onnxruntime', 'onnxruntime.capi', 'onnxruntime.capi._pybind_state',
        'onnxruntime.capi.onnxruntime_inference_collection',
        'faster_whisper.vad', 'faster_whisper.feature_extractor',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

# Analysis 会根据自己的依赖扫描再塞一遍 vcruntime/msvcp140，这里按目标路径统一收口
a.binaries = [item for item in a.binaries if not _is_vc(item)]
a.binaries += [(name, src, "BINARY") for name, src in _system_vc()]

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
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

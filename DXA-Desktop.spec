# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：单文件 exe。

默认做「轻量版」：不打包 faster-whisper / ctranslate2 / onnxruntime / numpy，
语音识别走在线接口（OpenAI 兼容 /audio/transcriptions），exe 从 113MB 降到十几 MB。

想要完全离线的本地识别，用环境变量开全量版：

    set DXA_LOCAL_ASR=1
    .venv\\Scripts\\python -m PyInstaller --clean --noconfirm DXA-Desktop.spec

全量版约 60MB，功能多一条「离线也能识别」。模型权重始终不进 exe。
"""
import os

from PyInstaller.utils.hooks import collect_all

LOCAL_ASR = os.environ.get("DXA_LOCAL_ASR", "0") == "1"

# 本地识别真正需要的只有这四样：ctranslate2 推理、tokenizers 分词、
# faster_whisper 本体、huggingface_hub 用来在缺模型时下载。
ASR_PACKAGES = ("faster_whisper", "ctranslate2", "tokenizers", "huggingface_hub")

# 下面这些「看着像识别依赖、实际用不到」的，全量版也一并排除（轻量版同理）：
#   onnxruntime 44MB —— 只服务于 Silero VAD，核心已改成 vad_filter=False；
#   av 75MB（x265/avcodec/avfilter…）—— 只服务于 decode_audio，我们喂 numpy 数组；
#   hf_xet 10MB —— HuggingFace 的分块上传/下载协议，模型走本地目录时用不到；
#   PIL/pystray —— 托盘去掉后全项目零引用。
ASR_EXCLUDES = ("onnxruntime", "av", "hf_xet", "PIL", "pystray")
UI_EXTRAS = ("PIL", "pystray")

datas = [('core/assets/regions.json', 'core/assets')]
binaries = []
hiddenimports = []

if LOCAL_ASR:
    # 语音识别链路里的包都要显式收集：它们大量使用延迟导入与自带二进制
    for package in ASR_PACKAGES:
        try:
            pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
        except Exception:  # noqa: BLE001 - 没装这个包就跳过
            continue
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    extra_hidden = [
        'faster_whisper.vad', 'faster_whisper.feature_extractor',
    ]
    # cudnn64_9.dll 是 ct2 的 CUDA 后端依赖（0.4MB），CPU 识别用不到；
    # scipy/pandas/matplotlib 是 collect_all 偶尔顺带拖进来的，没有引用。
    excludes = list(ASR_EXCLUDES) + ["scipy", "pandas", "matplotlib"]
else:
    extra_hidden = []
    excludes = list(ASR_PACKAGES) + list(ASR_EXCLUDES) + [
        "numpy", "numpy.core", "scipy", "pandas", "matplotlib"]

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
        'sounddevice', 'keyboard', 'edge_tts',
    ] + extra_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# Analysis 会根据自己的依赖扫描再塞一遍 vcruntime/msvcp140，这里按目标路径统一收口
a.binaries = [item for item in a.binaries if not _is_vc(item)]
a.binaries += [(name, src, "BINARY") for name, src in _system_vc()]

# 注意：ctranslate2.dll 把 cudnn64_9.dll 写在**静态导入表**里（不是 delay-load），
# 少了它整个 DLL 都加载不起来，所以哪怕只用 CPU 也必须留着（仅 0.4MB）。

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

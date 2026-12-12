"""DXA Desktop 本地内核。

单机版把原来跑在 NAS 上的能力收进本进程：配置、SQLite、大模型、语音识别与合成、
技能路由都在这里实现，客户端只负责界面与声音。
"""
from __future__ import annotations

from .settings import Settings, data_dir

__all__ = ["Settings", "data_dir", "APP_NAME"]

APP_NAME = "DXA Desktop"

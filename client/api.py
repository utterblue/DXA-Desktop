"""兼容层：单机版没有 HTTP 客户端，只保留错误类型供界面层判断。

界面代码里大量 `from api import ApiError` 依旧可用，避免为了删一个类去改十几个文件。
真正的数据访问全部在 `local_api.LocalApi` 里，直接落到本机 SQLite 与本地模型。
"""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status

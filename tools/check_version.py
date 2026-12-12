#!/usr/bin/env python
"""版本号一致性检查：version.py 与部署/文档/发布脚本中的版本必须一致。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from version import APP_VERSION  # noqa: E402

TARGETS = [
    "README.md",
    "docs/CHANGELOG.md",
    "docs/ARCHITECTURE.md",
]


def main() -> int:
    errors: list[str] = []
    for rel in TARGETS:
        path = ROOT / rel
        if not path.exists():
            continue
        lines = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if "PolyForm" not in line and "移除" not in line  # 许可证与历史说明中的旧版本号
        ]
        versions = set(re.findall(r"(?<![\d.])v?(\d+\.\d+\.\d+)(?![\d.])", "\n".join(lines)))
        # CHANGELOG 保留历史版本，只要求包含当前版本
        if rel == "docs/CHANGELOG.md":
            if APP_VERSION not in versions:
                errors.append(f"{rel}: 缺少 {APP_VERSION} 记录")
            continue
        stale = {v for v in versions if v != APP_VERSION}
        if stale:
            errors.append(f"{rel}: 发现旧版本 {sorted(stale)}，应为 {APP_VERSION}")
    if errors:
        print("版本号不一致：")
        for item in errors:
            print(" -", item)
        return 1
    print(f"版本号一致：v{APP_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

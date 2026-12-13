#!/usr/bin/env python
"""DXA 一键发布：构建客户端 → 打包 → 提交并打标签 → 创建 GitHub Release 并上传资产。

以后更新代码，只需改好代码、确认版本号，然后执行一次：

    python tools/release.py --version 1.6.0

它会自动完成：
  1. 用 PyInstaller 重新打包 client（可 --skip-build 复用现成 exe）
  2. 生成 output/release/DXA-Desktop-v<版本>.zip
  3. git add -A / commit（可 --no-commit 跳过）
  4. 打标签 v<版本> 并推送 main 与标签（可 --no-push 跳过）
  5. 创建（或更新）GitHub Release，并把 zip 作为资产上传（同名资产自动覆盖）
  6. 把 zip 上传为 GitHub Release 资产

GitHub 令牌来源：环境变量 GITHUB_TOKEN / GH_TOKEN，缺省时读取本机 git 凭据
（git credential fill，Windows 凭据管理器里已保存过 push 密码即可）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
UPLOAD_API = "https://uploads.github.com"

README_TEMPLATE = """DXA Desktop 单机语音助手 v{version}
==============================

1. 解压到固定目录，例如 C:\\Apps\\DXA-Desktop（不要放 C:\\Program Files，
   也不要长期留在「下载」文件夹，否则系统每次启动都可能拦一次）。
2. 先装一个模型运行时：推荐 Ollama（Windows 安装包一路下一步），然后拉一个模型：
       ollama pull qwen2.5:3b
   内存 8G 选 3b，16G 以上可以 7b。
3. 双击 DXA-Desktop.exe 启动。
   若出现「Windows 已保护你的电脑」（SmartScreen 对未签名程序的提示）：
   点「更多信息」→「仍要运行」即可；想以后不再提示，用管理员 PowerShell 执行
   tools\\sign_local.ps1 把发布者导入本机受信任列表（只影响本机）。
4. 菜单「设置 → 模型」：地址默认 http://127.0.0.1:11434/v1，模型名填 qwen2.5:3b，
   点「测试连接」能看到模型列表即可（双击列表名字直接填入）。
5. 点麦克风、按快捷键或直接打字回车开始对话。

说明：
- 语音识别已内置（faster-whisper），首次识别会把 base 模型（约 150MB）下到
  %USERPROFILE%\\.dxa-desktop\\models；也可手工把模型目录放进去以完全离线。
- 语音合成默认 Edge 在线语音，失败自动回落 Windows 自带 SAPI（纯离线）。
- 遇到问题先跑一次自检，结果写在 %USERPROFILE%\\.dxa-desktop\\selftest.log：
       DXA-Desktop.exe --selftest
- 设置分两处文件，同一个目录：%USERPROFILE%\\.dxa-desktop\\settings.json（模型/语音）
  与 client.json（音量/置顶/快捷键/唤醒词）。删掉整个 .dxa-desktop 即恢复初始状态。
  从 v1.6 客户端升级的用户，原 %USERPROFILE%\\.dxa\\client.json 的界面偏好会自动搬过来。

版本：v{version}    构建时间：{built}
"""


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def run(cmd: list[str], check: bool = True, capture: bool = False) -> str:
    result = subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                            capture_output=capture)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"命令失败：{' '.join(cmd)}\n{detail}")
    return (result.stdout or "").strip()


def detect_version() -> str:
    """版本号单一来源：根目录 version.py。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from version import APP_VERSION
    return APP_VERSION


def git(*args: str, check: bool = True) -> str:
    return run(["git", *args], check=check, capture=True)


def remote_repo() -> tuple[str, str]:
    url = git("remote", "get-url", "origin")
    hit = re.search(r"github\.com[:/](?P<owner>[^/]+)/(?P<repo>[^/.]+)", url)
    if not hit:
        raise SystemExit(f"无法从 origin 解析 GitHub 仓库：{url}")
    return hit.group("owner"), hit.group("repo")


def github_token() -> str:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(key):
            return os.environ[key]
    try:
        out = subprocess.run(["git", "credential", "fill"], cwd=ROOT, text=True,
                             input="protocol=https\nhost=github.com\n\n",
                             capture_output=True, timeout=20)
        for line in out.stdout.splitlines():
            if line.startswith("password="):
                return line.split("=", 1)[1].strip()
    except Exception:  # noqa: BLE001 - 拿不到令牌时给出可读提示
        pass
    raise SystemExit("未找到 GitHub 令牌：请设置 GITHUB_TOKEN，或先 git push 一次以保存凭据。")


def api(path: str, token: str, method: str = "GET", payload: dict | None = None,
        allow_404: bool = False) -> dict | None:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "dxa-release-script",
    })
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = resp.read()
            return json.loads(body or b"{}")
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return None
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"GitHub API {method} {path} 失败：{exc.code} {detail}") from exc


# --------------------------------------------------------------------------- #
# 各步骤
# --------------------------------------------------------------------------- #
def build_client(version: str) -> Path:
    spec = ROOT / "DXA-Desktop.spec"
    if not spec.exists():
        raise SystemExit("缺少 DXA-Desktop.spec，无法打包客户端")
    if shutil.which("pyinstaller") is None:
        try:
            import PyInstaller  # noqa: F401
        except ImportError as exc:
            raise SystemExit("未安装 PyInstaller：pip install pyinstaller（建议在 .venv 里执行本脚本）") from exc
    print("→ PyInstaller 打包客户端…（内置 faster-whisper，约 2 分钟）")
    run([sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", spec.name], capture=True)
    exe = ROOT / "dist" / "DXA-Desktop.exe"
    if not exe.exists():
        raise SystemExit("打包后未找到 dist/DXA-Desktop.exe")
    return exe


def sign_exe(exe: Path) -> bool:
    """用本机自签名证书签名，消除 SmartScreen 对未签名 exe 的拦截。

    只影响本机：证书由 tools/sign_local.ps1 生成并导入「受信任的发布者」。
    签名失败不算致命（没有 signtool 的机器上会跳过），仅提示。
    """
    script = ROOT / "tools" / "sign_local.ps1"
    if os.name != "nt" or not script.exists():
        return False
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        print("！ 找不到 PowerShell，跳过签名")
        return False
    print("→ 给 exe 签名（自签名证书，仅本机受信任）…")
    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(script), "-Exe", str(exe)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
        print("！ 签名未完成（可忽略，但首次运行会弹 SmartScreen）：" + " / ".join(tail))
        return False
    print("→ 签名完成：" + (result.stdout or "").strip().splitlines()[-1])
    return True


def package(exe: Path, version: str) -> Path:
    out_dir = ROOT / "output" / "release"
    out_dir.mkdir(parents=True, exist_ok=True)
    note = out_dir / "使用说明.txt"
    note.write_text(README_TEMPLATE.format(version=version, built=time.strftime("%Y-%m-%d %H:%M")),
                    encoding="utf-8")
    shutil.copy2(exe, out_dir / "DXA-Desktop.exe")
    zip_path = out_dir / f"DXA-Desktop-v{version}.zip"
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe, "DXA-Desktop.exe")
        zf.write(note, "使用说明.txt")
    print(f"→ 发布包：{zip_path.relative_to(ROOT)}（{zip_path.stat().st_size / 1048576:.1f} MB）")
    return zip_path


def changelog_body(version: str) -> str:
    path = ROOT / "docs" / "CHANGELOG.md"
    body = ""
    if path.exists():
        text = path.read_text(encoding="utf-8")
        # 小节标题形如 "## v1.5.0（2026-12-06）"，标题后到下一个 "## " 之前即为该版本说明
        hit = re.search(rf"^## v{re.escape(version)}[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if hit:
            body = hit.group(1).strip().rstrip("-").strip()
    head = f"## DXA v{version}\n\n"
    install = (
        "\n\n---\n\n"
        "### 下载与安装\n\n"
        f"- **Windows 客户端**：`DXA-Desktop-v{version}.zip`（解压后双击 `DXA-Desktop.exe`）\n"
        "- **运行前提**：本机已装 Ollama 或任意 OpenAI 兼容模型服务"
        "（默认地址 `http://127.0.0.1:11434/v1`）。语音识别已内置，无需另装依赖；"
        "首次识别会下载约 150MB 的 base 模型。\n"
        "- **自检**：`DXA-Desktop.exe --selftest`，结果写在 "
        "`%USERPROFILE%\\.dxa-desktop\\selftest.log`。\n"
        "- **数据位置**：`%USERPROFILE%\\.dxa-desktop`（配置、SQLite、模型缓存），"
        "删除该目录即恢复初始状态。\n"
    ).format(version=version)
    return head + (body or "该版本暂无详细变更说明。") + install


def commit_and_tag(version: str, commit: bool, push: bool, force_tag: bool) -> None:
    tag = f"v{version}"
    if commit:
        dirty = git("status", "--porcelain", check=False)
        if dirty:
            print("→ 提交改动…")
            git("add", "-A")
            git("commit", "-m", f"release: v{version}")
        else:
            print("→ 工作区干净，跳过提交")
    existing = git("tag", "-l", tag, check=False)
    if existing and not force_tag:
        print(f"→ 标签 {tag} 已存在，沿用")
    else:
        git("tag", "-f", "-a", tag, "-m", f"DXA {tag}")
        print(f"→ 已创建标签 {tag}")
    if push:
        branch = git("rev-parse", "--abbrev-ref", "HEAD", check=False) or "main"
        print(f"→ 推送 {branch} 与 {tag}…")
        git("push", "origin", branch)
        git("push", "origin", tag, "--force") if force_tag else git("push", "origin", tag)


def publish_release(version: str, token: str, assets: list[Path]) -> str:
    owner, repo = remote_repo()
    tag = f"v{version}"
    body = changelog_body(version)
    rel = api(f"/repos/{owner}/{repo}/releases/tags/{tag}", token, allow_404=True)
    if rel:
        print(f"→ 更新已有 Release {tag}")
        rel = api(f"/repos/{owner}/{repo}/releases/{rel['id']}", token, "PATCH",
                  {"name": f"DXA v{version}", "body": body, "prerelease": False, "draft": False})
    else:
        print(f"→ 创建 Release {tag}")
        rel = api(f"/repos/{owner}/{repo}/releases", token, "POST", {
            "tag_name": tag, "target_commitish": "main",
            "name": f"DXA v{version}", "body": body, "draft": False, "prerelease": False,
        })

    existing = api(f"/repos/{owner}/{repo}/releases/{rel['id']}/assets?per_page=100", token)
    for asset in existing if isinstance(existing, list) else []:
        api(f"/repos/{owner}/{repo}/releases/assets/{asset['id']}", token, "DELETE")
    for path in assets:
        if not path.exists():
            print(f"! 跳过不存在的资产：{path}")
            continue
        query = urllib.parse.urlencode({"name": path.name})
        req = urllib.request.Request(
            f"{UPLOAD_API}/repos/{owner}/{repo}/releases/{rel['id']}/assets?{query}",
            data=path.read_bytes(), method="POST", headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/octet-stream",
                "User-Agent": "dxa-release-script",
            })
        with urllib.request.urlopen(req, timeout=300) as resp:
            info = json.loads(resp.read() or b"{}")
        size = info.get("size", 0) / 1048576
        print(f"→ 已上传 {path.name}（{size:.1f} MB）")
    return rel.get("html_url", "")


def main() -> int:
    parser = argparse.ArgumentParser(description="DXA 一键发布到 GitHub Release")
    parser.add_argument("--version", default="", help="版本号，缺省读取 version.py")
    parser.add_argument("--skip-build", action="store_true", help="复用 dist/DXA-Desktop.exe，不重新打包")
    parser.add_argument("--no-commit", action="store_true", help="只打标签，不自动提交")
    parser.add_argument("--no-push", action="store_true", help="不推送 git（仅本地打标签）")
    parser.add_argument("--force-tag", action="store_true", help="标签已存在时重建并覆盖推送")
    parser.add_argument("--no-github", action="store_true", help="只做构建/提交/打标签，不碰 GitHub")
    parser.add_argument("--no-sign", action="store_true", help="跳过 exe 签名")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不改动任何东西")
    args = parser.parse_args()

    version = args.version or detect_version()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit(f"版本号格式应为 x.y.z：{version}")
    print(f"== DXA 发布 v{version} ==")
    print(f"仓库：{remote_repo()[0]}/{remote_repo()[1]}")

    exe = ROOT / "dist" / "DXA-Desktop.exe"
    if args.skip_build:
        if not exe.exists():
            raise SystemExit("dist/DXA-Desktop.exe 不存在，无法跳过一次打包")
        print("→ 复用现有 dist/DXA-Desktop.exe")
    elif args.dry_run:
        print("→ 计划：PyInstaller 重新打包客户端")
    else:
        exe = build_client(version)

    if not args.dry_run and not args.skip_build and not args.no_sign:
        sign_exe(exe)

    if args.dry_run:
        print(f"→ 计划：签名 exe（--no-sign 可跳过）")
        print(f"→ 计划：生成 output/release/DXA-Desktop-v{version}.zip")
        print(f"→ 计划：提交 + 标签 v{version} + 推送" if not args.no_commit else
              f"→ 计划：标签 v{version} + 推送")
        print("→ 计划：创建/更新 GitHub Release 并上传 zip")
        return 0

    zip_path = package(exe, version)
    digest = hashlib.md5(exe.read_bytes()).hexdigest()
    print(f"→ exe MD5 {digest}")

    commit_and_tag(version, not args.no_commit, not args.no_push, args.force_tag)

    if args.no_github:
        print("已跳过 GitHub Release。")
        return 0

    url = publish_release(version, github_token(),
                          [zip_path])
    print(f"\n完成：{url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

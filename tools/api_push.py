"""把本地 HEAD 整份同步到一个「只有 API 可达」的 GitHub 仓库。

背景：某些时段只有 api.github.com 能通，github.com 与代理都不可用，`git push` 必然失败。
做法：读 **git 索引里的 blob**（而不是工作区文件，避免 CRLF 混进仓库），
与远端现有树逐文件比对，只上传变化的 blob，再拼一棵完整树、建提交、移动 main。
每步写 checkpoint，网络抖动后重跑会跳过已完成的部分。

用法：python tools/api_push.py [--force]
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("no_proxy", "api.github.com")
os.environ.setdefault("NO_PROXY", "api.github.com")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import release  # noqa: E402

STATE = ROOT / "output" / "api_push_state.json"


def sh(*args: str) -> str:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def blob_bytes(rev_path: str) -> bytes:
    """直接取 git 里的 blob 字节（已按 .gitattributes/autocrlf 归一化）。"""
    return subprocess.run(["git", "cat-file", "blob", rev_path], cwd=ROOT,
                          capture_output=True).stdout


def load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"parent": "", "uploaded": {}, "blobs": {}, "tree": "", "commit": ""}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def call(path: str, token: str, method: str = "GET", payload: dict | None = None,
         attempts: int = 5) -> dict:
    last: Exception | None = None
    for i in range(attempts):
        try:
            return release.api(path, token, method, payload) or {}
        except SystemExit as exc:
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(1.5 * (i + 1))
    raise SystemExit(f"API 调用失败：{path} → {last}")


def main(force: bool = False) -> int:
    token = release.github_token()
    owner, repo = release.remote_repo()
    base = f"/repos/{owner}/{repo}"

    head = call(f"{base}/git/ref/heads/main", token)["object"]["sha"]
    state = load_state()
    if state.get("parent") and state["parent"] != head and not force:
        state = {"parent": head, "uploaded": {}, "blobs": {}, "tree": "", "commit": ""}
    state["parent"] = head
    save_state(state)
    print("父提交:", head[:7], "| 已上传:", len(state["uploaded"]))

    old_tree = call(f"{base}/git/trees/{head}?recursive=1", token)
    existing = {e["path"]: e["sha"] for e in old_tree.get("tree", []) if e["type"] == "blob"}
    print("远端现有文件:", len(existing))

    files = sh("git", "ls-files").split()
    print("本地跟踪文件:", len(files))
    # 模式位必须跟本地索引一致：早先按后缀猜 100755，远端树因此永远比本地多一批
    # 可执行位，每次 git fetch 都冒出一堆 mode change。
    modes = {}
    for line in sh("git", "ls-files", "-s").splitlines():
        meta, rel = line.split("\t", 1)
        modes[rel] = meta.split()[0]

    entries = []
    uploaded = 0
    for rel in files:
        index_sha = sh("git", "rev-parse", f"HEAD:{rel}")
        if existing.get(rel) == index_sha:
            entries.append({"path": rel, "mode": modes.get(rel, "100644"),
                            "type": "blob", "sha": index_sha})
            continue
        key = f"{rel}:{index_sha}"
        cached = state["uploaded"].get(key)
        if not cached:
            content = blob_bytes(f"HEAD:{rel}")
            blob = call(f"{base}/git/blobs", token, "POST",
                        {"content": base64.b64encode(content).decode(), "encoding": "base64"})
            cached = blob["sha"]
            state["uploaded"][key] = cached
            save_state(state)
            uploaded += 1
            print(f"  上传 {rel}")
            time.sleep(0.15)
        mode = modes.get(rel, "100644")
        entries.append({"path": rel, "mode": mode, "type": "blob", "sha": cached})

    print(f"新上传 {uploaded} 个 blob，其余复用远端现有树")
    tree = call(f"{base}/git/trees", token, "POST", {"tree": entries})
    print("tree:", tree["sha"])
    state["tree"] = tree["sha"]
    save_state(state)

    message = sh("git", "log", "-1", "--pretty=%B")
    commit = call(f"{base}/git/commits", token, "POST",
                  {"message": message, "tree": tree["sha"], "parents": [head]})
    print("commit:", commit["sha"])
    state["commit"] = commit["sha"]
    save_state(state)

    ref = call(f"{base}/git/refs/heads/main", token, "PATCH",
               {"sha": commit["sha"], "force": True})
    print("main →", ref["object"]["sha"])
    STATE.unlink(missing_ok=True)
    print("完成：", len(entries), "个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main("--force" in sys.argv))

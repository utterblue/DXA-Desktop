"""把全量版 zip 追加到已有 Release（不删除、不重传轻量版资产）。

用法：python tools/add_release_asset.py v2.1.0 output/release/DXA-Desktop-v2.1.0-full.zip
"""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import release


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    tag, asset = sys.argv[1], Path(sys.argv[2])
    if not asset.exists():
        print(f"找不到资产：{asset}")
        return 1

    token = release.github_token()
    owner, repo = release.remote_repo()
    rel = release.api(f"/repos/{owner}/{repo}/releases/tags/{tag}", token, allow_404=True)
    if not rel:
        print(f"远端没有 {tag} 这个 Release")
        return 1

    body = release.changelog_body(tag.lstrip("v"))
    rel = release.api(f"/repos/{owner}/{repo}/releases/{rel['id']}", token, "PATCH",
                      {"body": body})
    print(f"→ 已刷新 Release 说明（含两个包的下载指引）：{rel.get('html_url', '')}")

    existing = release.api(f"/repos/{owner}/{repo}/releases/{rel['id']}/assets?per_page=100",
                           token)
    for item in existing if isinstance(existing, list) else []:
        if item.get("name") == asset.name:
            release.api(f"/repos/{owner}/{repo}/releases/assets/{item['id']}", token, "DELETE")
            print(f"→ 删掉同名旧资产 {item['name']}（{item.get('size', 0) / 1048576:.1f} MB）")

    query = urllib.parse.urlencode({"name": asset.name})
    req = urllib.request.Request(
        f"{release.UPLOAD_API}/repos/{owner}/{repo}/releases/{rel['id']}/assets?{query}",
        data=asset.read_bytes(), method="POST", headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
            "User-Agent": "dxa-release-script",
        })
    with urllib.request.urlopen(req, timeout=900) as resp:
        info = json.loads(resp.read() or b"{}")
    print(f"→ 已上传 {asset.name}（{info.get('size', 0) / 1048576:.1f} MB）")

    final = release.api(f"/repos/{owner}/{repo}/releases/{rel['id']}/assets?per_page=100", token)
    print("当前资产：")
    for item in final if isinstance(final, list) else []:
        print(f"  · {item['name']}  {item['size'] / 1048576:.1f} MB  {item['browser_download_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

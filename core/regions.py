"""省市县区划索引：为「城市选择」与「天气定位」提供确定性的行政编码与经纬度。

数据由 tools/build_regions.py 生成（阿里云 DataV 行政区划边界，含 center 坐标），
运行时只读本地 JSON，不联网、不依赖拼音库。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Optional

_DATA_FILE = Path(__file__).resolve().parent / "assets" / "regions.json"

_lock = threading.Lock()
_tree: list[dict] = []
_by_code: dict[str, dict] = {}
_index: list[dict] = []


def _label(province: str, city: str, district: str) -> str:
    parts: list[str] = []
    for name in (province, city, district):
        if name and (not parts or parts[-1] != name):
            parts.append(name)
    return "".join(parts)


def _load() -> None:
    global _tree
    if _tree:
        return
    with _lock:
        if _tree:
            return
        data = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
        provinces = data.get("provinces") or []
        index: list[dict] = []
        for province in provinces:
            for city in province.get("cities") or []:
                for district in city.get("districts") or []:
                    entry = {
                        "code": district.get("code") or "",
                        "province": province.get("name") or "",
                        "city": city.get("name") or "",
                        "district": district.get("name") or "",
                        "lat": district.get("lat"),
                        "lon": district.get("lon"),
                        "py": district.get("py") or "",
                        "init": district.get("init") or "",
                        "province_py": province.get("py") or "",
                        "city_py": city.get("py") or "",
                    }
                    entry["label"] = _label(entry["province"], entry["city"], entry["district"])
                    entry["short"] = entry["district"] or entry["city"] or entry["province"]
                    entry["level"] = "district"
                    index.append(entry)
        _by_code.clear()
        for entry in index:
            _by_code[entry["code"]] = entry
        # 市级条目：老数据只有“哈尔滨”这类城市名时，用市中心坐标而不是随便取一个区
        for province in provinces:
            for city in province.get("cities") or []:
                c_entry = {
                    "code": city.get("code") or "",
                    "province": province.get("name") or "",
                    "city": city.get("name") or "",
                    "district": "",
                    "lat": city.get("lat"),
                    "lon": city.get("lon"),
                    "py": city.get("py") or "",
                    "init": city.get("init") or "",
                    "level": "city",
                }
                c_entry["label"] = _label(c_entry["province"], c_entry["city"], "")
                c_entry["short"] = c_entry["city"]
                if c_entry["lat"] is None:
                    continue
                _by_code.setdefault(c_entry["code"], c_entry)
                index.append(c_entry)

        # 省级条目：只选到省时也能定位到省会坐标
        for province in provinces:
            p_entry = {
                "code": province.get("code") or "",
                "province": province.get("name") or "",
                "city": province.get("name") or "",
                "district": province.get("name") or "",
                "lat": province.get("lat"),
                "lon": province.get("lon"),
                "py": province.get("py") or "",
                "init": province.get("init") or "",
                "level": "province",
            }
            p_entry["label"] = p_entry["short"] = province.get("name") or ""
            _by_code.setdefault(p_entry["code"], p_entry)
            index.append(p_entry)
        _tree = provinces
        _index[:] = index


def provinces() -> list[dict]:
    """返回省 → 市 → 区县 的完整树（供前端级联选择）。"""
    _load()
    return _tree


def resolve(code: str) -> Optional[dict]:
    """按行政区编码取坐标与名称；编码为空或不存在返回 None。"""
    if not code:
        return None
    _load()
    entry = _by_code.get(str(code).strip())
    return dict(entry) if entry else None


def _norm(text: str) -> str:
    t = (text or "").strip().replace(" ", "")
    for suffix in ("特别行政区", "自治区", "自治州", "地区", "盟", "省", "市", "区", "县"):
        if t.endswith(suffix) and len(t) > len(suffix):
            t = t[: -len(suffix)]
    return t


def best_match(text: str) -> Optional[dict]:
    """把历史文本（如“北京”“哈尔滨”“海淀区”）匹配到唯一区划。

    区县名优先，其次是市名（使用市中心坐标），最后是省名；这样只写了城市名时
    不会随机落到某个区县，天气与播报仍与该城市一致。
    """
    q = (text or "").strip()
    if not q:
        return None
    _load()
    if q.isdigit():
        return resolve(q)
    norm = _norm(q)

    def name_of(entry: dict) -> str:
        if entry.get("level") == "district":
            return entry.get("district") or ""
        if entry.get("level") == "city":
            return entry.get("city") or ""
        return entry.get("province") or ""

    for level in ("district", "city", "province"):
        for entry in _index:
            if entry.get("level") != level:
                continue
            name = name_of(entry)
            if q == name or (norm and norm == _norm(name)):
                if entry.get("lat") is not None:
                    return dict(entry)
    for level in ("district", "city", "province"):
        for entry in _index:
            if entry.get("level") != level or entry.get("lat") is None:
                continue
            label = entry.get("label") or ""
            if q == label or (norm and norm in _norm(label)):
                return dict(entry)
    return None


def search(query: str, limit: int = 30) -> list[dict]:
    """按名称 / 全拼 / 首字母 / 编码检索，供“快速索引”。"""
    q = (query or "").strip().lower()
    if not q:
        return []
    _load()
    scored: list[tuple[int, dict]] = []
    for entry in _index:
        name = (entry.get("district") or entry.get("city") or "").lower()
        label = (entry.get("label") or "").lower()
        py = (entry.get("py") or "").lower()
        init = (entry.get("init") or "").lower()
        if q == entry.get("code") or q == name or q == py or q == init:
            score = 0
        elif name.startswith(q) or py.startswith(q) or init.startswith(q):
            score = 1
        elif q in name or q in label or (len(q) > 1 and q in py):
            score = 2
        elif q in init:
            score = 3
        else:
            continue
        scored.append((score, entry))
    scored.sort(key=lambda item: (item[0], len(item[1].get("label") or "")))
    seen: set[str] = set()
    results: list[dict] = []
    for _score, entry in scored:
        key = entry.get("label") or entry.get("code")
        if key in seen:
            continue
        seen.add(key)
        results.append({
            "code": entry.get("code"), "label": entry.get("label"),
            "province": entry.get("province"), "city": entry.get("city"),
            "district": entry.get("district"), "lat": entry.get("lat"),
            "lon": entry.get("lon"), "level": entry.get("level", "district"),
        })
        if len(results) >= max(1, min(limit, 100)):
            break
    return results


def label_of(text: str, code: str = "") -> str:
    """把用户城市文本规整为可播报的完整名称；无法匹配时原样返回。"""
    loc = resolve(code) or best_match(text)
    return (loc.get("label") if loc else "") or (text or "")


def stats() -> dict[str, Any]:
    _load()
    return {
        "provinces": len(_tree),
        "cities": sum(len(p.get("cities") or []) for p in _tree),
        "districts": sum(len(c.get("districts") or []) for p in _tree for c in (p.get("cities") or [])),
    }

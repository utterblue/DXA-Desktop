"""生成省/市/县区三级行政区划索引（含经纬度与拼音），供控制台与客户端选择城市。

数据来源：阿里云 DataV 行政区划边界（geo.datav.aliyun.com，含 center 坐标）。
仅用于构建期，不进入运行时依赖；产物为 server/app/data/regions.json。

用法： python tools/build_regions.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pypinyin import lazy_pinyin

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "server" / "app" / "assets" / "regions.json"
BASE = "https://geo.datav.aliyun.com/areas_v3/bound/{code}_full.json"

_cache: dict[str, list] = {}


def fetch(code: str) -> list:
    if code in _cache:
        return _cache[code]
    url = BASE.format(code=code)
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 DXA-build"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            features = data.get("features") or []
            _cache[code] = features
            return features
        except Exception:  # noqa: BLE001
            if attempt == 2:
                _cache[code] = []
                return []
            time.sleep(0.8 * (attempt + 1))
    return []


def point(props: dict) -> tuple[float, float] | tuple[None, None]:
    for key in ("center", "centroid"):
        v = props.get(key)
        if isinstance(v, list) and len(v) == 2 and v[0] and v[1]:
            # DataV 的 center/centroid 顺序是 [经度, 纬度]
            return round(float(v[1]), 4), round(float(v[0]), 4)
    return None, None


def py_of(name: str) -> tuple[str, str]:
    parts = lazy_pinyin(name)
    full = "".join(parts).lower()
    init = "".join(p[0] for p in parts if p).lower()
    return full, init


def node(props: dict) -> dict:
    name = (props.get("name") or "").strip()
    full, init = py_of(name)
    lat, lon = point(props)
    return {
        "code": str(props.get("adcode") or ""),
        "name": name,
        "py": full,
        "init": init,
        "lat": lat,
        "lon": lon,
    }


def build_city(city_props: dict) -> dict:
    city = node(city_props)
    code = city["code"]
    districts = []
    if city_props.get("childrenNum"):
        for f in fetch(code):
            p = f.get("properties") or {}
            if not p.get("name"):
                continue
            if p.get("level") not in ("district", "city"):
                continue
            d = node(p)
            if d["lat"] is None:
                d["lat"], d["lon"] = city["lat"], city["lon"]
            districts.append(d)
    if not districts:
        d = dict(city)
        districts = [d]
    city["districts"] = districts
    return city


def build_province(prov_props: dict) -> dict:
    prov = node(prov_props)
    children = fetch(prov["code"]) if prov_props.get("childrenNum") else []
    levels = {(f.get("properties") or {}).get("level") for f in children}
    if "city" in levels:
        city_props = [
            f.get("properties") or {} for f in children
            if (f.get("properties") or {}).get("level") == "city" and (f.get("properties") or {}).get("name")
        ]
        with ThreadPoolExecutor(max_workers=6) as pool:
            cities = list(pool.map(build_city, city_props))
    else:
        # 直辖市 / 特别行政区：省下直接是区县，补一层同名“市”
        city = {
            "code": prov["code"], "name": prov["name"], "py": prov["py"],
            "init": prov["init"], "lat": prov["lat"], "lon": prov["lon"], "districts": [],
        }
        for f in children:
            p = f.get("properties") or {}
            if not p.get("name"):
                continue
            d = node(p)
            if d["lat"] is None:
                d["lat"], d["lon"] = prov["lat"], prov["lon"]
            city["districts"].append(d)
        if not city["districts"]:
            city["districts"] = [dict(node(prov_props))]
        cities = [city]
    prov["cities"] = cities
    return prov


def main() -> int:
    top = fetch("100000")
    provinces_props = []
    for f in top:
        p = f.get("properties") or {}
        if not p.get("name") or not p.get("adcode"):
            continue
        provinces_props.append(p)
    print(f"省级 {len(provinces_props)} 个，开始抓取…", flush=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        provinces = list(pool.map(build_province, provinces_props))
    provinces = [p for p in provinces if p["cities"]]
    district_count = sum(len(c["districts"]) for p in provinces for c in p["cities"])
    city_count = sum(len(p["cities"]) for p in provinces)
    payload = {"version": time.strftime("%Y%m%d"), "provinces": provinces}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size = OUT.stat().st_size
    print(f"省 {len(provinces)} / 市 {city_count} / 区县 {district_count}，文件 {size/1024:.0f} KB -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
天气获取模块（Open-Meteo，免费、无需 Key）。

根据城市名或经纬度获取当前天气，映射为宠物可用的天气类别。

用法：
  python weather.py              # 用配置里的城市/坐标
  python weather.py 上海          # 指定城市
  python weather.py 39.9 116.4   # 指定经纬度

输出 JSON：{"ok":true, "weather":"晴", "category":"sunny", "code":0, ...}
天气类别 category：
  sunny   晴      → 心情基准 60~70%
  cloudy  多云    → 心情基准 50~60%
  overcast 阴     → 心情基准 40~50%
  rain    雨      → 心情基准 40~50%
  snow    雪      → 心情基准 45~55%
  fog     雾/霾   → 心情基准 40~50%
  storm   雷暴    → 心情基准 35~45%
  unknown 未知    → 心情基准 55%
"""

import json
import sys
import urllib.request
import urllib.parse

from .config_util import load_config

# 默认城市/坐标（北京）
DEFAULT_LAT = 39.9042
DEFAULT_LON = 116.4074
DEFAULT_CITY = "北京"

# WMO weather code → (类别, 中文)
WMO_MAP = {
    0: ("sunny", "晴"),
    1: ("sunny", "晴间多云"),
    2: ("cloudy", "多云"),
    3: ("overcast", "阴"),
    45: ("fog", "雾"),
    48: ("fog", "雾凇"),
    51: ("rain", "小雨"),
    53: ("rain", "小雨"),
    55: ("rain", "中雨"),
    56: ("rain", "冻雨"),
    57: ("rain", "冻雨"),
    61: ("rain", "小雨"),
    63: ("rain", "中雨"),
    65: ("rain", "大雨"),
    66: ("rain", "冻雨"),
    67: ("rain", "冻雨"),
    71: ("snow", "小雪"),
    73: ("snow", "中雪"),
    75: ("snow", "大雪"),
    77: ("snow", "雪粒"),
    80: ("rain", "阵雨"),
    81: ("rain", "阵雨"),
    82: ("rain", "强阵雨"),
    85: ("snow", "阵雪"),
    86: ("snow", "强阵雪"),
    95: ("storm", "雷暴"),
    96: ("storm", "雷暴伴冰雹"),
    99: ("storm", "雷暴伴冰雹"),
}


def _geocode(city: str) -> tuple:
    """用 Open-Meteo geocoding 把城市名转经纬度。"""
    url = "https://geocoding-api.open-meteo.com/v1/search?count=1&language=zh&format=json&name=" + urllib.parse.quote(city)
    req = urllib.request.Request(url, headers={"User-Agent": "deepseek-pet/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    results = data.get("results", [])
    if not results:
        return None
    r = results[0]
    return (r.get("latitude"), r.get("longitude"), r.get("name", city))


def _fetch_weather(lat: float, lon: float) -> dict:
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        f"&current=weather_code&timezone=auto"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "deepseek-pet/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    code = data["current"]["weather_code"]
    category, label = WMO_MAP.get(code, ("unknown", "未知"))
    return {
        "ok": True,
        "code": code,
        "category": category,
        "weather": label,
        "time": data["current"]["time"],
        "timezone": data.get("timezone", ""),
    }


def get_weather(city: str = None, lat: float = None, lon: float = None) -> dict:
    cfg = load_config()

    # 经纬度优先级：参数 > 配置 > 默认
    if lat is None and lon is None:
        lat = cfg.get("latitude")
        lon = cfg.get("longitude")

    # 城市名优先级：参数 > 配置
    if city is None:
        city = cfg.get("city")

    try:
        if lat is not None and lon is not None:
            return _fetch_weather(lat, lon)
        if city:
            loc = _geocode(city)
            if loc:
                lat, lon, name = loc
                res = _fetch_weather(lat, lon)
                res["city"] = name
                return res
        # 兜底：默认北京
        res = _fetch_weather(DEFAULT_LAT, DEFAULT_LON)
        res["city"] = DEFAULT_CITY
        return res
    except Exception as e:
        return {"ok": False, "error": f"获取天气失败：{e}", "category": "unknown", "weather": "未知"}


def parse_location(args: list) -> dict:
    """把命令行参数解析成 get_weather 的关键字参数。

    - 无参数             → {}（用配置里的默认城市/坐标）
    - "39.9" "116.4"     → {"lat": .., "lon": ..}
    - 其它               → {"city": "空格连接后的字符串"}
    """
    if len(args) == 2:
        try:
            return {"lat": float(args[0]), "lon": float(args[1])}
        except ValueError:
            pass
    if args:
        return {"city": " ".join(args)}
    return {}


def main() -> None:
    result = get_weather(**parse_location(sys.argv[1:]))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

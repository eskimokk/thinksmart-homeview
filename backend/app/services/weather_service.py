import re
import time
from typing import Any

from app.config import config_store
from app.http_client import get_http_client

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WEATHER_FRESH_TTL_SEC = 600.0  # Serve fresh cache for 10 min without external HTTPS roundtrip
_WEATHER_CACHE_TTL_SEC = 3600.0
_WEATHER_CACHE_MAX_ENTRIES = 32
_GEOCODE_CACHE_TTL_SEC = 86400.0
_weather_cache: dict[tuple[str, float, float], tuple[float, dict[str, Any]]] = {}
_geocode_cache: dict[str, tuple[float, tuple[str, float, float]]] = {}

CITY_ZH_ALIASES = {
    "shanghai": "上海",
    "beijing": "北京",
    "shenzhen": "深圳",
    "guangzhou": "广州",
    "hangzhou": "杭州",
    "chengdu": "成都",
    "taipei": "台北",
    "nanjing": "南京",
    "suzhou": "苏州",
    "wuhan": "武汉",
    "chongqing": "重庆",
    "tianjin": "天津",
    "xi'an": "西安",
    "xian": "西安",
    "hong kong": "香港",
}


def normalize_zh_city_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        return cleaned
    return CITY_ZH_ALIASES.get(cleaned.lower(), cleaned)


WMO_LABELS = {
    0: "晴朗",
    1: "大部晴朗",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "冻雾",
    51: "毛毛雨",
    53: "小毛毛雨",
    55: "浓毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "小冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "阵雨",
    81: "强阵雨",
    82: "暴雨",
    85: "小阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}


async def geocode_city(city: str) -> tuple[str, float, float] | None:
    """Resolve any city name to (display_name, lat, lon) using Open-Meteo's free geocoding API."""
    query = city.strip()
    cache_key = query.lower()
    cached = _geocode_cache.get(cache_key)
    if cached and (time.monotonic() - cached[0]) <= _GEOCODE_CACHE_TTL_SEC:
        return cached[1]
    resp = await get_http_client().get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": query, "count": 1, "language": "zh", "format": "json"},
        timeout=8.0,
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results:
        return None
    top = results[0]
    api_name = str(top.get("name") or query).strip()
    # Preserve Chinese city names even when Open-Meteo GeoNames returns Latin/pinyin (e.g. "Shenzhen")
    if _CJK_RE.search(query) and not _CJK_RE.search(api_name):
        display_name = query
    else:
        display_name = normalize_zh_city_name(api_name)
    resolved = (display_name, float(top["latitude"]), float(top["longitude"]))
    _geocode_cache[cache_key] = (time.monotonic(), resolved)
    if len(_geocode_cache) > _WEATHER_CACHE_MAX_ENTRIES:
        oldest = min(_geocode_cache, key=lambda k: _geocode_cache[k][0])
        _geocode_cache.pop(oldest, None)
    return resolved


async def fetch_weather(city: str | None = None, *, force: bool = False) -> dict[str, Any]:
    """Fetch current weather + today/tomorrow forecast from Open-Meteo (free, no API key)."""
    wc = config_store.config.weather
    display_city, lat, lon = normalize_zh_city_name(wc.city), wc.latitude, wc.longitude

    if city and city.strip():
        req_norm = normalize_zh_city_name(city)
        if req_norm.lower() != display_city.lower() and city.strip().lower() != wc.city.strip().lower():
            try:
                geo = await geocode_city(city.strip())
            except Exception as exc:
                return {"city": req_norm, "error": f"城市定位失败：{exc}"}
            if not geo:
                return {"city": req_norm, "error": f"未找到城市「{req_norm}」的位置信息"}
            display_city, lat, lon = geo

    cache_key = (display_city, round(lat, 3), round(lon, 3))
    cached_fresh = _weather_cache.get(cache_key)
    if not force and cached_fresh and (time.monotonic() - cached_fresh[0]) <= _WEATHER_FRESH_TTL_SEC:
        return cached_fresh[1].copy()

    try:
        resp = await get_http_client().get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min",
                "forecast_days": 2,
                "timezone": "auto",
            },
            timeout=8.0,
        )
        resp.raise_for_status()
        data = resp.json()
        cur = data.get("current", {})
        daily = data.get("daily", {})
        code = int(cur.get("weather_code", 0))
        daily_codes = daily.get("weather_code") or []
        maxs = daily.get("temperature_2m_max") or []
        mins = daily.get("temperature_2m_min") or []

        tomorrow = None
        if len(maxs) >= 2 and len(mins) >= 2:
            t_code = int(daily_codes[1]) if len(daily_codes) >= 2 else 0
            tomorrow = {
                "condition": WMO_LABELS.get(t_code, f"天气码 {t_code}"),
                "temp_max": maxs[1],
                "temp_min": mins[1],
            }

        result = {
            "city": display_city,
            "temp": cur.get("temperature_2m"),
            "humidity": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "condition": WMO_LABELS.get(code, f"天气码 {code}"),
            "temp_max": maxs[0] if maxs else None,
            "temp_min": mins[0] if mins else None,
            "tomorrow": tomorrow,
        }
        cache_key = (display_city, round(lat, 3), round(lon, 3))
        now = time.monotonic()
        for key, (cached_at, _) in list(_weather_cache.items()):
            if now - cached_at > _WEATHER_CACHE_TTL_SEC:
                _weather_cache.pop(key, None)
        _weather_cache[cache_key] = (now, result.copy())
        while len(_weather_cache) > _WEATHER_CACHE_MAX_ENTRIES:
            oldest_key = min(_weather_cache, key=lambda k: _weather_cache[k][0])
            _weather_cache.pop(oldest_key, None)
        return result
    except Exception as exc:
        cache_key = (display_city, round(lat, 3), round(lon, 3))
        cached = _weather_cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) <= _WEATHER_CACHE_TTL_SEC:
            return {**cached[1], "stale": True}
        return {"city": display_city, "error": str(exc)}

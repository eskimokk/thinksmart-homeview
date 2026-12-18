from typing import Any

from app.config import config_store
from app.http_client import get_http_client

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
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "阵雨",
    81: "强阵雨",
    95: "雷阵雨",
}


async def geocode_city(city: str) -> tuple[str, float, float] | None:
    """Resolve any city name to (display_name, lat, lon) using Open-Meteo's free geocoding API."""
    resp = await get_http_client().get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": city, "count": 1, "language": "zh", "format": "json"},
        timeout=8.0,
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results:
        return None
    top = results[0]
    return str(top.get("name") or city), float(top["latitude"]), float(top["longitude"])


async def fetch_weather(city: str | None = None) -> dict[str, Any]:
    """Fetch current weather + today/tomorrow forecast from Open-Meteo (free, no API key)."""
    wc = config_store.config.weather
    display_city, lat, lon = wc.city, wc.latitude, wc.longitude

    if city and city.strip() and city.strip().lower() != wc.city.strip().lower():
        geo = await geocode_city(city.strip())
        if not geo:
            return {"city": city, "error": f"未找到城市「{city}」的位置信息"}
        display_city, lat, lon = geo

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

        return {
            "city": display_city,
            "temp": cur.get("temperature_2m"),
            "humidity": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "condition": WMO_LABELS.get(code, f"天气码 {code}"),
            "temp_max": maxs[0] if maxs else None,
            "temp_min": mins[0] if mins else None,
            "tomorrow": tomorrow,
        }
    except Exception as exc:
        return {"city": display_city, "error": str(exc)}

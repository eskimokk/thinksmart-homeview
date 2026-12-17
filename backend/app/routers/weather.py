from fastapi import APIRouter, Query

from app.services.weather_service import fetch_weather

router = APIRouter()


@router.get("/current")
async def get_current_weather(city: str | None = Query(default=None)):
    return await fetch_weather(city)

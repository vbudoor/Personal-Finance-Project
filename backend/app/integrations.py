from __future__ import annotations

import os
from typing import Any

import httpx


async def convert_amount(amount: float, source: str, target: str) -> tuple[float, float]:
    if source.upper() == target.upper():
        return round(amount, 2), 1.0
    endpoint = f"https://open.er-api.com/v6/latest/{source.upper()}"
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(endpoint)
        response.raise_for_status()
    payload = response.json()
    rate = payload.get("rates", {}).get(target.upper())
    if payload.get("result") != "success" or rate is None:
        raise ValueError(f"Could not retrieve an exchange rate from {source} to {target}.")
    return round(amount * float(rate), 2), float(rate)


async def geocode_location(query: str) -> dict[str, Any]:
    endpoint = "https://geocoding-api.open-meteo.com/v1/search"
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(endpoint, params={"name": query, "count": 1, "language": "en"})
        response.raise_for_status()
    results = response.json().get("results") or []
    if not results:
        raise ValueError(f"No location found for '{query}'.")
    place = results[0]
    location = {
        "name": place["name"],
        "country": place.get("country", ""),
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "timezone": place.get("timezone"),
    }
    host = os.getenv("OPEN_METEO_FORECAST_URL", "https://api.open-meteo.com/v1/forecast")
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(
            host,
            params={
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "current": "temperature_2m",
                "timezone": "auto",
            },
        )
        response.raise_for_status()
    current = response.json().get("current", {})
    location["temperature_c"] = current.get("temperature_2m")
    return location

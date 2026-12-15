"""Serve short-range rain forecasts over local MCP Streamable HTTP."""

import json
import logging
import math
import time
import warnings
from contextlib import closing
from typing import Annotated
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel, Field

from completion_log import DEFAULT_LOG_BYTES, LOG_DIR, TRACE_HEADER, CompletionLog, trace_id_from_header

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
BUCKET_SECONDS = 15 * 60
HOST = "127.0.0.1"
PORT = 8000
LOG = logging.getLogger("weather_mcp")
with warnings.catch_warnings():
    # MCP 1.x can emit this warning for an unused server-lifespan setting.
    warnings.filterwarnings("ignore", message="Field 'lifespan' has an incomplete definition.*")
    mcp = FastMCP("Weather", host=HOST, port=PORT, stateless_http=True, json_response=True)


class ForecastWindow(BaseModel):
    starts_at: int
    ends_at: int
    rain_mm: float


class RainForecast(BaseModel):
    source: str
    windows: list[ForecastWindow]


@mcp.tool()
def get_rain_forecast(
    latitude: Annotated[float, Field(ge=-90, le=90)],
    longitude: Annotated[float, Field(ge=-180, le=180)],
    minutes: Annotated[int, Field(ge=1, le=120)] = 30,
    *,
    ctx: Context,
) -> RainForecast:
    """Get forecast rain and showers in 15-minute windows covering the lookahead."""
    LOG.info("Forecast requested for %.4f, %.4f (%d minutes).", latitude, longitude, minutes)
    query = urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "minutely_15": "rain,showers",
            "forecast_minutely_15": minutes // 15 + 3,
            "timeformat": "unixtime",
        }
    )
    request = ctx.request_context.request
    transcript = request.app.state.transcript
    trace_id = trace_id_from_header(request.headers.get(TRACE_HEADER, ""))
    url = f"{FORECAST_URL}?{query}"
    inbound = f"API OPEN-METEO -> WEATHER [{trace_id}]"
    LOG.info("Fetching rain and showers from Open-Meteo.")
    transcript.write_http(f"API WEATHER -> OPEN-METEO [{trace_id}] GET {url}", b"")
    try:
        with urlopen(url, timeout=12) as response:
            status = response.status
            body = response.read()
    except HTTPError as error:
        with error:
            transcript.write_http(f"{inbound} HTTP {error.code}", error.read())
        LOG.warning("Open-Meteo request failed: %s", error)
        raise
    except OSError as error:
        transcript.write(f"{inbound} ERROR", str(error))
        LOG.warning("Open-Meteo request failed: %s", error)
        raise
    transcript.write_http(f"{inbound} HTTP {status}", body)
    try:
        series = json.loads(body)["minutely_15"]
    except (ValueError, KeyError) as error:
        LOG.warning("Open-Meteo response could not be read: %s", error)
        raise

    by_end_time = {
        end_time: (rain, showers)
        for end_time, rain, showers in zip(
            series["time"], series["rain"], series["showers"], strict=True
        )
    }
    now = int(time.time())
    first_end = (now // BUCKET_SECONDS + 1) * BUCKET_SECONDS
    windows = []
    for end_time in range(first_end, now + minutes * 60 + BUCKET_SECONDS, BUCKET_SECONDS):
        rain, showers = by_end_time.get(end_time, (None, None))
        if rain is None or not math.isfinite(rain) or rain < 0:
            raise ValueError("Open-Meteo has incomplete rain data for the requested window.")
        if showers is not None and (not math.isfinite(showers) or showers < 0):
            raise ValueError("Open-Meteo returned invalid shower data.")
        windows.append(
            ForecastWindow(
                starts_at=end_time - BUCKET_SECONDS,
                ends_at=end_time,
                rain_mm=round(rain + (showers or 0), 3),
            )
        )

    LOG.info("Returning %d forecast windows.", len(windows))
    return RainForecast(source="Open-Meteo", windows=windows)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S", force=True
    )
    LOG.info("Starting Weather MCP at http://%s:%d/mcp.", HOST, PORT)
    LOG.info("Tool available for discovery: get_rain_forecast.")
    app = mcp.streamable_http_app()
    with closing(CompletionLog(LOG_DIR, DEFAULT_LOG_BYTES)) as transcript:
        app.state.transcript = transcript
        uvicorn.run(app, host=HOST, port=PORT)

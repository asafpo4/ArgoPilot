"""A fake Open-Meteo for the UI tests. Python standard library only.

It answers the one request weather-service makes (see services/weather-service/provider.py):

    GET /v1/forecast?latitude=..&longitude=..&daily=et0_fao_evapotranspiration,precipitation_sum
                    &forecast_days=7&timezone=auto

with 7 days of fixed ET0 and rain. weather-service rejects a forecast whose first day is not today
in the returned time zone, so the dates are computed on every request: they start at today in ZONE.
Every request is logged to stderr, so the test output shows what reached the fake.

Usage: python fake_open_meteo.py <port>     (listens on 127.0.0.1 only)
"""

import datetime as dt
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

PATH = "/v1/forecast"
ET0 = "et0_fao_evapotranspiration"
RAIN = "precipitation_sum"
DAYS = 7

# The seeded plots are in Israel, so "timezone=auto" resolves to this zone, as Open-Meteo would do.
ZONE_NAME = "Asia/Jerusalem"
ZONE = ZoneInfo(ZONE_NAME)

# Believable December values for the coast of Israel, in mm per day. One rainy spell mid-week.
ET0_MM = [2.1, 2.3, 1.8, 1.4, 1.9, 2.2, 2.4]
RAIN_MM = [0.0, 0.0, 4.6, 1.2, 0.0, 0.0, 0.0]


def forecast(lat: float, lon: float) -> dict:
    now = dt.datetime.now(ZONE)
    today = now.date()
    offset = now.utcoffset()
    assert offset is not None
    return {
        "latitude": lat,
        "longitude": lon,
        "generationtime_ms": 0.1,
        "utc_offset_seconds": int(offset.total_seconds()),
        "timezone": ZONE_NAME,
        "timezone_abbreviation": now.tzname(),
        "elevation": 40.0,
        "daily_units": {"time": "iso8601", ET0: "mm", RAIN: "mm"},
        "daily": {
            "time": [(today + dt.timedelta(days=i)).isoformat() for i in range(DAYS)],
            ET0: ET0_MM,
            RAIN: RAIN_MM,
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeOpenMeteo/1"

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        url = urlsplit(self.path)
        if url.path == "/health":
            self._send(200, {"status": "ok"})
            return
        if url.path != PATH:
            self._send(404, {"error": True, "reason": "Not found"})
            return
        query = {name: values[-1] for name, values in parse_qs(url.query).items()}
        try:
            lat = float(query["latitude"])
            lon = float(query["longitude"])
        except (KeyError, ValueError):
            self._send(400, {"error": True, "reason": "latitude and longitude are required"})
            return
        if set(query.get("daily", "").split(",")) != {ET0, RAIN} or query.get("forecast_days") != str(DAYS):
            self._send(400, {"error": True, "reason": "unexpected daily or forecast_days"})
            return
        self._send(200, forecast(lat, lon))


def main() -> None:
    port = int(sys.argv[1])
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"fake Open-Meteo on http://127.0.0.1:{port}{PATH}", file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

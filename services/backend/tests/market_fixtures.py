"""Synthetic provider responses (never real market data)."""

import json
import math
from datetime import UTC, date, datetime, timedelta

from alphasense.market_transport import MarketResponse

RETRIEVED = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def closes(
    count: int, drift: float = 0.001, wave: float = 0.02, start: float = 100.0
) -> list[float]:
    return [start * math.exp(drift * i) * (1 + wave * math.sin(i / 7)) for i in range(count)]


def yahoo_chart(
    values: list[float],
    *,
    instrument: str = "EQUITY",
    end: date = date(2026, 12, 11),
    include_today: bool = True,
    null_at: int | None = None,
) -> MarketResponse:
    days: list[date] = []
    day = end
    while len(days) < len(values):
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    stamps = [int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC).timestamp()) for d in days]
    close_list: list[float | None] = list(values)
    if null_at is not None:
        close_list[null_at] = None
    if include_today:
        stamps.append(int(RETRIEVED.timestamp()) - 3600)
        close_list.append(values[-1] * 1.5)
    payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "USD",
                        "symbol": "SYN",
                        "instrumentType": instrument,
                        "exchangeTimezoneName": "America/New_York",
                        "fullExchangeName": "Synthetic",
                        "longName": "Synthetic Corp",
                    },
                    "timestamp": stamps,
                    "indicators": {
                        "quote": [
                            {
                                "open": close_list,
                                "high": [None if v is None else v * 1.01 for v in close_list],
                                "low": [None if v is None else v * 0.99 for v in close_list],
                                "close": close_list,
                                "volume": [1000 for _ in close_list],
                            }
                        ],
                        "adjclose": [{"adjclose": close_list}],
                    },
                }
            ],
            "error": None,
        }
    }
    return MarketResponse(
        url="https://query1.finance.yahoo.com/v8/finance/chart/SYN",
        content=json.dumps(payload).encode(),
        retrieved_at=RETRIEVED,
    )

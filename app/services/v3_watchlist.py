"""Read V1's cached quotes and watchlist over the loopback API."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, build_opener

from fastapi import HTTPException

from app.ai.ollama_client import NoRedirect
from app.schemas.models import Quote


V1_API_URL = "http://127.0.0.1:8000/api/v1/"


def _read_v1(path):
    with build_opener(ProxyHandler({}), NoRedirect()).open(
        V1_API_URL + path, timeout=4,
    ) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError("V1 response too large")
    return json.loads(raw)


def read_v1_watchlist():
    try:
        symbols = _read_v1("watchlist")
        if not isinstance(symbols, list) or not all(isinstance(symbol, str) for symbol in symbols):
            raise ValueError("invalid watchlist")
        return symbols
    except HTTPError as exc:
        exc.close()
        raise HTTPException(503, "暫時無法讀取 8000 的自選股，可改選市場或指定股票。") from exc
    except (URLError, OSError, ValueError) as exc:
        raise HTTPException(503, "暫時無法讀取 8000 的自選股，可改選市場或指定股票。") from exc


def read_v1_quote(symbol):
    try:
        result = Quote.model_validate(_read_v1("quotes/" + quote(symbol, safe="")))
        if result.symbol.upper() != symbol.upper():
            raise ValueError("quote symbol mismatch")
        return result
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status == 404:
            return None
        raise ValueError("8000 即時報價 API 暫時無法使用") from exc
    except (URLError, OSError, ValueError) as exc:
        raise ValueError("8000 即時報價 API 暫時無法使用") from exc


def resolve_watchlist(request):
    state = request.app.state
    external_reader = getattr(state, "watchlist_reader", None)
    if external_reader is not None:
        return external_reader()
    capital = getattr(state, "capital_service", None)
    if capital is None:
        raise HTTPException(503, "自選股服務尚未啟動")
    return capital.watchlist()

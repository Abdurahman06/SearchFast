"""Проверка подлинности пользователя Telegram на сервере.

Mini App при запуске получает от Telegram строку initData и передаёт её серверу
в заголовке ``Authorization: tma <initData>``. Сервер проверяет подпись:

    secret_key = HMAC_SHA256(key="WebAppData", msg=<токен бота>)
    hash       = hex(HMAC_SHA256(key=secret_key, msg=data_check_string))

где data_check_string — все поля, кроме hash, в виде ``key=value``,
отсортированные по ключу и соединённые переводом строки
(https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app).

Telegram-бот обращается к API от имени пользователя заголовками
``Authorization: bot <секрет>`` и ``X-Telegram-User: <id>``. Секрет выводится
из токена бота, поэтому токен по сети не передаётся.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

MAX_AGE_S = 24 * 3600          # initData старше суток не принимается


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class TgUser:
    id: int
    first_name: str = ""
    username: str | None = None
    language_code: str | None = None


def _secret(token: str) -> bytes:
    return hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()


def sign_init_data(fields: dict[str, str], token: str) -> str:
    """Формирует подписанную строку initData (для тестов и локальной демонстрации)."""
    from urllib.parse import urlencode
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    h = hmac.new(_secret(token), dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": h})


def validate_init_data(init_data: str, token: str, max_age_s: int = MAX_AGE_S,
                       now: float | None = None) -> TgUser:
    if not token:
        raise AuthError("сервер не настроен: нет токена бота")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=False))
    received = pairs.pop("hash", None)
    if not received:
        raise AuthError("нет подписи initData")
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    expected = hmac.new(_secret(token), dcs.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise AuthError("подпись initData не совпадает")
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        raise AuthError("неверный auth_date") from None
    if max_age_s and (now or time.time()) - auth_date > max_age_s:
        raise AuthError("initData устарели, откройте приложение заново")
    try:
        u = json.loads(pairs.get("user", ""))
        return TgUser(int(u["id"]), u.get("first_name", ""), u.get("username"), u.get("language_code"))
    except (ValueError, KeyError, TypeError):
        raise AuthError("в initData нет пользователя") from None


def bot_secret(token: str) -> str:
    """Секрет, которым бот подписывает свои запросы к API (не сам токен)."""
    return hmac.new(b"SearchFastBot", token.encode(), hashlib.sha256).hexdigest()

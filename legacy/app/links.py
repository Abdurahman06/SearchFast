from urllib.parse import urlencode, urlparse


def avito_search_url(query: str) -> str:
    return 'https://www.avito.ru/all?' + urlencode({'q': query})


def web_url(value: str) -> str | None:
    parsed = urlparse(value)
    return value if parsed.scheme in {'http', 'https'} and parsed.netloc else None

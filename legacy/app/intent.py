"""Преобразование свободного запроса в JSON-представление для диплома."""

from dataclasses import asdict

from .search import parse_query


def query_to_json(query: str) -> dict:
    criteria = parse_query(query)
    result = asdict(criteria)
    result["brands"] = sorted(result["brands"])
    return result

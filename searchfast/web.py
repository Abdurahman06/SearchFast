"""Веб-интерфейс SearchFast (FastAPI).

    python -X utf8 -m uvicorn searchfast.web:app --port 8770
    http://127.0.0.1:8770/demo  — демонстрация: поиск и подбор аналогов
    http://127.0.0.1:8770/app   — Telegram Mini App
    http://127.0.0.1:8770/docs  — описание API (OpenAPI)
    http://127.0.0.1:8770/label — разметка эталона для главы 3
"""

from __future__ import annotations

import json
from pathlib import Path

import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .app_api import router as app_router
from .demo_api import router as demo_router
from .dictionary import category
from .evaluation import EVAL_DIR, load_qrels, load_queries, save_judgment

app = FastAPI(title="SearchFast")
# Mini App с постоянного адреса GitHub Pages обращается к серверу с другого домена
app.add_middleware(CORSMiddleware,
                   allow_origins=[o for o in os.environ.get("SF_PAGES_ORIGIN", "https://abdurahman06.github.io").split(",") if o],
                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Authorization", "Content-Type", "X-Telegram-User"])
app.include_router(demo_router)
app.include_router(app_router)


@app.on_event("startup")
def _warm():
    import os
    import threading
    if os.environ.get("SF_DEMO_WARMUP") == "1":       # для защиты: модели и индекс готовы до первого запроса
        from .demo_api import warmup

        def warm_all():
            # модели грузим по очереди: параллельная загрузка двух моделей sentence-transformers
            # ломается («Cannot copy out of meta tensor»)
            warmup()                                   # индекс и модель поиска
            from . import media, vision
            media._asr_model()                         # голос
            media._ocr_engine()                        # текст на фото
            vision._load()                             # что на фото
        threading.Thread(target=warm_all, daemon=True).start()

    def reloader():                                    # после синхронизации прайсов индекс пересобирается сам
        import logging
        import time
        from .demo_api import _state, reload_if_changed
        period = int(os.environ.get("SF_RELOAD_S", "300"))
        while True:
            time.sleep(period)
            if not _state:
                continue
            try:
                if reload_if_changed():
                    logging.getLogger("searchfast").warning("каталог обновлён, индекс пересобран")
            except Exception:                          # noqa: BLE001 — сервер должен продолжать работу
                logging.getLogger("searchfast").exception("ошибка пересборки индекса")
    threading.Thread(target=reloader, daemon=True).start()
STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _pool() -> dict:
    p = EVAL_DIR / "pool.json"
    if not p.exists():
        raise HTTPException(503, "Пул не собран: запустите tools/eval_pool.py")
    return json.loads(p.read_text(encoding="utf-8"))["pool"]


def _products() -> dict:
    return json.loads((EVAL_DIR / "products.json").read_text(encoding="utf-8"))


@app.get("/")
def root():
    return RedirectResponse("/demo")


@app.get("/demo", response_class=HTMLResponse)
def demo_page():
    return (STATIC / "demo.html").read_text(encoding="utf-8")


@app.get("/app", response_class=HTMLResponse)
def mini_app_page():
    """Telegram Mini App (в браузере без Telegram работает при SF_DEV_AUTH=1)."""
    return (STATIC / "app.html").read_text(encoding="utf-8")


@app.get("/label", response_class=HTMLResponse)
def label_page():
    return (STATIC / "label.html").read_text(encoding="utf-8")


@app.get("/api/label/queries")
def label_queries():
    pool, qrels = _pool(), load_qrels()
    out = []
    for q in load_queries():
        cand = pool.get(q["id"], [])
        done = sum(1 for k in cand if k in qrels.get(q["id"], {}))
        out.append({**q, "category_ru": category(q["category"]).name_ru, "total": len(cand), "done": done})
    return out


@app.get("/api/label/{qid}")
def label_query(qid: str):
    queries = {q["id"]: q for q in load_queries()}
    if qid not in queries:
        raise HTTPException(404, "нет такого запроса")
    pool, products, qrels = _pool(), _products(), load_qrels().get(qid, {})
    q = queries[qid]
    items = [{"key": k, **products.get(k, {"title": k}), "grade": qrels.get(k)} for k in pool.get(qid, [])]
    return {**q, "category_ru": category(q["category"]).name_ru, "items": items}


class Judgment(BaseModel):
    key: str
    grade: int = Field(ge=0, le=3)
    annotator: str = Field(min_length=1, max_length=60)


@app.post("/api/label/{qid}")
def label_save(qid: str, j: Judgment):
    if j.key not in _pool().get(qid, []):
        raise HTTPException(400, "товара нет в пуле этого запроса")
    save_judgment(qid, j.key, j.grade, j.annotator)
    return {"ok": True}


# ------------------------------------------------------------------ выборочная проверка ИИ-разметки человеком

def _batch_texts() -> dict:
    texts = {}
    for p in sorted((EVAL_DIR / "annotation").glob("batch_*.json")):
        for q in json.loads(p.read_text(encoding="utf-8"))["queries"]:
            for c in q["candidates"]:
                texts[c["key"]] = {"title": c["title"], "description": c["description"]}
    return texts


@app.get("/check", response_class=HTMLResponse)
def check_page():
    return (STATIC / "check.html").read_text(encoding="utf-8")


@app.get("/api/check")
def check_items():
    p = EVAL_DIR / "spotcheck.json"
    if not p.exists():
        raise HTTPException(503, "выборка не собрана: tools/merge_annotations.py")
    items = json.loads(p.read_text(encoding="utf-8"))["items"]
    res_p = EVAL_DIR / "spotcheck_results.json"
    done = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
    queries = {q["id"]: q for q in load_queries()}
    texts = _batch_texts()
    return [{**it, "n": i, "query": queries[it["qid"]]["text"], "type": queries[it["qid"]]["type"],
             **texts.get(it["key"], {"title": it["key"], "description": ""}),
             "answer": done.get(f"{it['qid']}|{it['key']}")} for i, it in enumerate(items)]


class CheckAnswer(BaseModel):
    qid: str
    key: str
    agree: bool
    grade: int | None = Field(default=None, ge=0, le=3)


@app.post("/api/check")
def check_save(a: CheckAnswer):
    res_p = EVAL_DIR / "spotcheck_results.json"
    done = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
    done[f"{a.qid}|{a.key}"] = {"agree": a.agree, "grade": a.grade}
    tmp = res_p.with_suffix(".tmp")
    tmp.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(res_p)
    return {"ok": True, "answered": len(done)}

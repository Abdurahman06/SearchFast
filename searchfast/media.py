"""Голосовой поиск и поиск по фото — всё локально, на процессоре, без внешних сервисов.

Голос: модель Whisper (faster-whisper, CTranslate2, int8). Подсказка initial_prompt с терминами
предметной области помогает правильно писать «PoE», «SFP», бренды и артикулы.
Размер модели — переменная SF_ASR_MODEL: small (по умолчанию, ~480 МБ) или base (~150 МБ, для слабых машин).

Фото: распознавание текста RapidOCR (ONNX). Монтажник фотографирует шильдик, коробку или ценник;
из распознанных строк выделяются артикулы, известные каталогу. Сопоставление устойчиво к типичным
ошибкам OCR (O/0, I/1, S/5, B/8, Z/2) и к пропущенным пробелам («Model:TL-SG1008MP»).
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .text import mpn_norm

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "data" / "models" / "whisper"

DOMAIN_PROMPT = ("Поиск оборудования: коммутатор PoE на 8 портов, гигабитный, SFP-модуль, оптика, IP-камера 4 Мп, "
                 "видеорегистратор NVR, жёсткий диск 4 ТБ для видеонаблюдения, витая пара UTP cat5e, "
                 "TP-Link, Hikvision, HiWatch, Dahua, Ubiquiti, Mikrotik, Tenda, D-Link, Seagate, Western Digital.")

_asr = None
_ocr = None
_lock = threading.Lock()


# ------------------------------------------------------------------ голос

@dataclass
class Transcript:
    text: str
    language: str | None
    duration_s: float
    took_ms: float


def _asr_model():
    global _asr
    with _lock:
        if _asr is None:
            from faster_whisper import WhisperModel
            _asr = WhisperModel(os.environ.get("SF_ASR_MODEL", "small"), device="cpu", compute_type="int8",
                                download_root=str(MODELS), cpu_threads=max(1, (os.cpu_count() or 2) - 1))
    return _asr


def transcribe(audio: bytes) -> Transcript:
    """Распознаёт голосовое (ogg/opus из Telegram, webm/mp4 из браузера, wav, mp3)."""
    t = time.perf_counter()
    segments, info = _asr_model().transcribe(io.BytesIO(audio), language="ru", beam_size=1, vad_filter=True,
                                             initial_prompt=DOMAIN_PROMPT, condition_on_previous_text=False)
    text = " ".join(s.text.strip() for s in segments).strip()
    return Transcript(_clean(text), info.language, round(info.duration, 1), round((time.perf_counter() - t) * 1000))


def _clean(text: str) -> str:
    """Whisper иногда добавляет точку в конце и повторяет подсказку на тишине."""
    text = text.strip().rstrip(".!")
    if not text or text in DOMAIN_PROMPT:
        return ""
    for pat, rep in _SPOKEN:
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)
    return text


# как термины произносят вслух → как они пишутся в каталоге
_SPOKEN = [(r"\bп[оа]е\+?(?=\W|$)", "PoE"), (r"\bпое плюс\b", "PoE+"), (r"\bайпи\b", "IP"), (r"\bсфп\b", "SFP"),
           (r"\bэн ?ви ?ар\b", "NVR"), (r"\bтерабайт\w*", "ТБ"), (r"\bгигабит\w* (?=порт)", "1 Гбит/с ")]


# ------------------------------------------------------------------ фото

_FOLD = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2"})


def fold(code: str) -> str:
    """Свёртка символов, которые OCR часто путает: сравниваем коды в свёрнутом виде."""
    return mpn_norm(code).translate(_FOLD)


@dataclass
class PhotoText:
    lines: list[tuple[str, float]]            # (строка, уверенность)
    codes: list[str] = field(default_factory=list)   # найденные артикулы каталога (нормализованные)
    took_ms: float = 0.0


def _ocr_engine():
    global _ocr
    with _lock:
        if _ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            _ocr = RapidOCR()
    return _ocr


def read_photo(image: bytes, max_side: int = 1600) -> PhotoText:
    """OCR фотографии. Большие снимки с телефона уменьшаются — так быстрее и не хуже."""
    from PIL import Image, ImageOps
    import numpy as np
    t = time.perf_counter()
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(image))).convert("RGB")
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side))
    res, _ = _ocr_engine()(np.asarray(im)[:, :, ::-1])     # RapidOCR ждёт BGR, как OpenCV
    lines = [(txt, float(conf)) for _, txt, conf in (res or []) if txt and float(conf) >= 0.5]
    return PhotoText(lines, took_ms=round((time.perf_counter() - t) * 1000))


def find_codes(lines: list[str], sku_keys, min_len: int = 6) -> list[str]:
    """Артикулы каталога, встречающиеся в строках OCR (подстрокой, в свёрнутом виде).
    Возвращает нормализованные ключи; короткий ключ отбрасывается, если он часть найденного длинного."""
    folded_lines = [fold(re.sub(r"[^\w\-/.]", "", ln)) for ln in lines]
    by_fold: dict[str, list[str]] = {}
    for key in sku_keys:
        if len(key) >= min_len and re.search(r"\d", key) and re.search(r"[A-Z]", key):
            by_fold.setdefault(key.translate(_FOLD), []).append(key)
    found: list[tuple[int, str]] = []
    for fk, keys in by_fold.items():
        for i, fl in enumerate(folded_lines):
            if fk in fl:
                found.extend((i, k) for k in keys)
                break
    found.sort(key=lambda x: (x[0], -len(x[1])))
    out: list[str] = []
    for _, k in found:
        if k not in out and not any(k != o and k.translate(_FOLD) in o.translate(_FOLD) for o in out):
            out.append(k)
    return out


def photo_query(lines: list[str], limit: int = 6) -> str:
    """Текст для обычного поиска, если артикул не найден: самые «содержательные» строки."""
    good = [ln for ln in lines if len(re.findall(r"[A-Za-zА-Яа-я]{3,}", ln)) >= 1 and not re.match(r"^(S/?N|SN)\b", ln, re.I)]
    return " ".join(good[:limit])[:200]

"""Распознавание оборудования по фото (без артикула): что это за устройство и какого вида.

Модель CLIP (clip-ViT-B-32, ~600 МБ, CPU) сравнивает фото с текстовыми описаниями видов оборудования
(zero-shot: обучать на своих фото не нужно). Описания посторонних предметов (телефон, ноутбук, роутер,
животные, еда…) нужны, чтобы честно отвечать «на фото не оборудование из каталога».

Результат — вид оборудования, категория каталога и поисковый запрос на русском, например
«IP-камера купольная». Дальше работает обычный гибридный поиск.
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass

MODEL = "clip-ViT-B-32"

# (ключ, описания для CLIP, категория каталога или None, подпись для пользователя, поисковый запрос)
KINDS: list[tuple[str, list[str], str | None, str, str]] = [
    ("switch_desktop", ["a photo of a small desktop ethernet network switch with RJ45 ports",
                        "a photo of an unmanaged gigabit switch"], "net.switch",
     "настольный коммутатор", "коммутатор настольный"),
    ("switch_rack", ["a photo of a 19 inch rackmount network switch with many ethernet ports",
                     "a photo of a managed PoE switch in a server rack"], "net.switch",
     "коммутатор для стойки", "коммутатор в стойку 19"),
    ("cam_dome", ["a photo of a dome security camera", "a photo of a ceiling mounted dome CCTV camera"],
     "cctv.ip_camera", "купольная IP-камера", "IP-камера купольная"),
    ("cam_bullet", ["a photo of a bullet security camera on a wall bracket",
                    "a photo of an outdoor cylindrical CCTV camera"],
     "cctv.ip_camera", "цилиндрическая уличная IP-камера", "IP-камера цилиндрическая уличная"),
    ("cam_ptz", ["a photo of a PTZ speed dome camera", "a photo of a pan tilt zoom surveillance camera"],
     "cctv.ip_camera", "поворотная PTZ-камера", "IP-камера поворотная PTZ"),
    ("cam_box", ["a photo of a box security camera", "a photo of a CCTV camera body with lens mount"],
     "cctv.ip_camera", "IP-камера (корпусная)", "IP-камера"),
    ("nvr", ["a photo of a network video recorder box with ports on the back",
             "a photo of a CCTV DVR NVR recorder"], "cctv.nvr",
     "сетевой видеорегистратор", "сетевой видеорегистратор NVR"),
    ("hdd", ["a photo of a 3.5 inch hard disk drive", "a photo of an open hard drive with a platter",
             "a photo of a SATA hard drive with a label"], "storage.hdd",
     "жёсткий диск", "жесткий диск"),
    ("sfp", ["a photo of an SFP optical transceiver module", "a photo of a small fiber optic transceiver"],
     "net.sfp", "SFP-модуль", "SFP модуль оптический"),
    ("cable", ["a photo of an ethernet patch cable with an RJ45 connector",
               "a photo of a box or coil of twisted pair network cable"], "cable.twisted_pair",
     "кабель витая пара", "кабель витая пара"),
    ("wifi", ["a photo of a wifi router with antennas", "a photo of a home wireless router",
              "a photo of a ceiling mounted wireless access point"], "net.wifi",
     "Wi-Fi роутер или точка доступа", "Wi-Fi роутер точка доступа"),
    ("psu", ["a photo of a power supply adapter", "a photo of a 12V power supply box for CCTV cameras"], "power.psu",
     "блок питания", "блок питания 12 В"),
    ("poe_inj", ["a photo of a PoE injector", "a photo of a small network adapter with two ethernet ports"], "net.poe",
     "PoE-инжектор", "PoE инжектор"),
    # посторонние предметы
    ("x_phone", ["a photo of a smartphone", "a photo of a mobile phone screen"], None, "телефон", ""),
    ("x_laptop", ["a photo of a laptop computer", "a photo of a tablet"], None, "ноутбук или планшет", ""),
    ("x_pc", ["a photo of a computer motherboard", "a photo of a desktop computer"], None, "компьютер", ""),
    ("x_animal", ["a photo of a cat", "a photo of a dog", "a photo of an animal"], None, "животное", ""),
    ("x_food", ["a photo of food", "a photo of a cup of coffee", "a photo of a drink"], None, "еда или посуда", ""),
    ("x_person", ["a photo of a person", "a selfie"], None, "человек", ""),
    ("x_scene", ["a photo of a building", "a photo of a landscape", "a photo of a room interior",
                 "a photo of a car"], None, "сцена или здание", ""),
    ("x_text", ["a screenshot of text", "a photo of a document", "a chart or diagram"], None, "текст или схема", ""),
]

_model = None
_text = None
_lock = threading.Lock()


@dataclass
class Seen:
    kind: str
    label: str                 # что на фото, по-русски
    category: str | None       # код категории каталога; None — не оборудование из каталога
    query: str                 # поисковый запрос
    confidence: float          # вероятность вида (0–1)
    category_conf: float       # суммарная вероятность всех видов этой категории
    alternatives: list[dict]                 # [{label, confidence, query, category}]
    took_ms: float

    @property
    def in_catalog(self) -> bool:
        return self.category is not None


def _load():
    global _model, _text
    with _lock:
        if _model is None:
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(MODEL, device="cpu")
            prompts = [p for _, ps, *_ in KINDS for p in ps]
            _text = _model.encode(prompts, convert_to_tensor=True, normalize_embeddings=True)
    return _model, _text


def recognize(image: bytes | "object", max_side: int = 640) -> Seen:
    import torch
    from PIL import Image, ImageOps
    t = time.perf_counter()
    model, text = _load()
    im = image if not isinstance(image, (bytes, bytearray)) else Image.open(io.BytesIO(image))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((max_side, max_side))
    emb = model.encode([im], convert_to_tensor=True, normalize_embeddings=True)
    logits = (100.0 * emb @ text.T)[0]                       # масштаб CLIP
    # вероятность вида = сумма по его описаниям (softmax по всем описаниям)
    probs = torch.softmax(logits, dim=0).tolist()
    per_kind, i = [], 0
    for key, ps, cat, label, query in KINDS:
        per_kind.append((key, sum(probs[i:i + len(ps)]), cat, label, query))
        i += len(ps)
    per_kind.sort(key=lambda x: -x[1])
    key, p, cat, label, query = per_kind[0]
    cat_conf = sum(pk[1] for pk in per_kind if pk[2] == cat) if cat else p
    return Seen(key, label, cat, query, round(p, 3), round(cat_conf, 3),
                [{"label": pk[3], "confidence": round(pk[1], 3), "query": pk[4], "category": pk[2]}
                 for pk in per_kind[1:4] if pk[2]], round((time.perf_counter() - t) * 1000))

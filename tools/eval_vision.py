"""Оценка распознавания оборудования по фото (searchfast/vision.py).

    python -X utf8 tools/eval_vision.py ПАПКА [--out data/eval/vision_results.json]

Файлы называются <класс>_<номер>.jpg; классы: switch, camera, nvr, hdd, sfp, cable, other
(other — посторонние предметы: система должна ответить «не из каталога»).
Использованный набор: 58 фото с Wikimedia Commons (свободные лицензии), отобраны вручную
так, чтобы устройство было однозначно видно; сами фото в репозиторий не входят.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from searchfast.vision import MODEL, recognize  # noqa: E402

GT = {"cable": "cable.twisted_pair", "camera": "cctv.ip_camera", "hdd": "storage.hdd", "nvr": "cctv.nvr",
      "sfp": "net.sfp", "switch": "net.switch", "other": None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data" / "eval" / "vision_results.json"))
    a = ap.parse_args()
    from PIL import Image
    ok, tot, ms, errors = collections.Counter(), collections.Counter(), [], []
    for f in sorted(Path(a.folder).glob("*.jpg")):
        cls = f.stem.rsplit("_", 1)[0]
        if cls not in GT:
            continue
        s = recognize(Image.open(f))
        ms.append(s.took_ms)
        tot[cls] += 1
        if s.category == GT[cls]:
            ok[cls] += 1
        else:
            errors.append({"file": f.name, "expected": cls, "got": s.label, "confidence": s.confidence})
    eq = [c for c in GT if c != "other"]
    res = {"generated_at": datetime.now(timezone.utc).isoformat(), "model": MODEL,
           "by_class": {c: {"correct": ok[c], "total": tot[c]} for c in GT},
           "equipment_accuracy": round(sum(ok[c] for c in eq) / max(1, sum(tot[c] for c in eq)), 3),
           "out_of_domain_rejected": round(ok["other"] / max(1, tot["other"]), 3),
           "overall_accuracy": round(sum(ok.values()) / max(1, sum(tot.values())), 3),
           "median_ms": sorted(ms)[len(ms) // 2] if ms else None, "errors": errors}
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in GT:
        print(f"{c:7} {ok[c]}/{tot[c]}")
    print(f"оборудование {res['equipment_accuracy']:.0%}, посторонние отклонены {res['out_of_domain_rejected']:.0%}, "
          f"медиана {res['median_ms']} мс → {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

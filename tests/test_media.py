"""Голосовой поиск и поиск по фото: нормализация речи, поиск артикулов в тексте OCR, распознавание шильдика.
Распознавание речи (Whisper) проверяется вручную: тест не должен скачивать модель на 480 МБ."""

import io
from pathlib import Path
import unittest

from searchfast.media import _clean, find_codes, fold, photo_query

SKUS = {"TLSG1008MP", "TLSG1008P", "WD23PURZ", "DS2CD1023G0IU", "ST4000VX015", "SG105"}


class SpokenTextTest(unittest.TestCase):
    def test_terms(self):
        self.assertEqual(_clean("Нужен коммутатор на 8 портов с питанием по пое."), "Нужен коммутатор на 8 портов с питанием по PoE")
        self.assertEqual(_clean("айпи камера"), "IP камера")
        self.assertEqual(_clean("модуль сфп на 20 км"), "модуль SFP на 20 км")
        self.assertEqual(_clean("диск 4 терабайта"), "диск 4 ТБ")

    def test_silence(self):
        self.assertEqual(_clean(" . "), "")


class FindCodesTest(unittest.TestCase):
    def test_glued_text(self):
        self.assertEqual(find_codes(["Model:TL-SG1008MP", "8-PortGigabitSwitch"], SKUS), ["TLSG1008MP"])

    def test_longest_wins(self):
        """Похожий, но другой артикул (TL-SG1008P без PoE+) не должен попасть в найденные."""
        self.assertNotIn("TLSG1008P", find_codes(["TL-SG1008MP"], SKUS))

    def test_ocr_confusions(self):
        # O вместо 0 и S вместо 5 — типичные ошибки OCR
        self.assertEqual(find_codes(["P/N: DS-2CD1O23GO-IU"], SKUS), ["DS2CD1023G0IU"])
        self.assertEqual(find_codes(["ST4OOOVXO15 4TB"], SKUS), ["ST4000VX015"])

    def test_short_codes_ignored(self):
        self.assertEqual(find_codes(["SG105 switch"], SKUS), [], "коды короче 6 символов дают ложные совпадения")

    def test_nothing(self):
        self.assertEqual(find_codes(["Made in China", "100-240V"], SKUS), [])

    def test_fold_is_symmetric(self):
        self.assertEqual(fold("DS-2CD1O23GO-IU"), fold("DS2CD1023G0IU"))

    def test_photo_query_skips_serial(self):
        self.assertEqual(photo_query(["S/N: 2231507004521", "Hikvision", "IP Camera 4MP"]), "Hikvision IP Camera 4MP")


try:
    import rapidocr_onnxruntime  # noqa: F401
    from PIL import Image, ImageDraw, ImageFont
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False


@unittest.skipUnless(HAVE_OCR, "нет rapidocr — запустите из .venv")
class OcrTest(unittest.TestCase):
    def test_label_photo(self):
        from searchfast.media import read_photo
        im = Image.new("RGB", (720, 300), (236, 236, 228))
        d = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=40)
        d.text((30, 40), "tp-link", font=font, fill=(25, 25, 25))
        d.text((30, 120), "Model: TL-SG1008MP", font=font, fill=(25, 25, 25))
        d.text((30, 200), "S/N: 2231507004521", font=font, fill=(25, 25, 25))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=75)
        ph = read_photo(buf.getvalue())
        self.assertEqual(find_codes([t for t, _ in ph.lines], SKUS), ["TLSG1008MP"])


if __name__ == "__main__":
    unittest.main()


try:
    from searchfast import vision
    HAVE_CLIP = (Path(__file__).resolve().parent.parent / "data" / "models").exists()
except ImportError:
    HAVE_CLIP = False


@unittest.skipUnless(HAVE_CLIP, "модель CLIP не скачана")
class VisionTest(unittest.TestCase):
    def test_every_kind_maps_to_catalog_or_rejects(self):
        from searchfast.dictionary import category
        for key, prompts, cat, label, query in vision.KINDS:
            self.assertTrue(prompts and label)
            if cat:
                category(cat)                       # категория существует в словаре
                self.assertTrue(query)
            else:
                self.assertEqual(query, "")

    def test_blank_image_is_not_equipment_with_high_confidence(self):
        s = vision.recognize(Image.new("RGB", (320, 240), (240, 240, 240)))
        self.assertFalse(s.in_catalog and s.category_conf > 0.9)

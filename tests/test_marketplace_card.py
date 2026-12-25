"""#marketplace (app.html): sales-hook UTP prompt, native AI infographic prompt and the four manual badge styles. Static checks of the page source."""
import pathlib
import re
import unittest

HTML = (pathlib.Path(__file__).resolve().parent.parent / "app.html").read_text(encoding="utf-8")


def const(name):
    m = re.search(r"const " + name + r"=(.*?);\n", HTML, re.S)
    assert m, name
    return m.group(1)


class MarketplaceCard(unittest.TestCase):
    def test_utp_prompt_demands_sales_hooks_and_forbids_filler(self):
        p = const("MKT_VISION")
        for hook in ("Держит тепло 24 ч", "Герметичная крышка", "Сталь 316 · 1000 мл", "Не протекает в сумке"):
            self.assertIn(hook, p)
        self.assertIn("2–4 слов", p)
        self.assertIn("ЗАПРЕЩЕНЫ", p)
        self.assertIn("удобно брать с собой", p)
        self.assertIn("не выдумывай", p)

    def test_native_infographic_prompt_carries_texts(self):
        self.assertIn("const PROMPT=(bg,t)=>", HTML)
        for needle in ("main product title:", "top corner sales badge:", "benefit callout", "EXACTLY as written", "Montserrat", "prompt:PROMPT(bg,st.native?sl.text:null)"):
            self.assertIn(needle, HTML)
        self.assertIn("No text, no letters, no watermarks.", HTML)  # plain mode without texts keeps the old clean-photo prompt

    def test_native_default_on_and_manual_overlay_off(self):
        self.assertIn("const st={on:false,native:true", HTML)
        self.assertIn("Ручные плашки поверх фото", HTML)

    def test_four_badge_styles(self):
        themes = const("MKT_THEME")
        for tid, name in (("glass", "Стекло"), ("grad", "Маркетплейс Градиент"), ("white", "Контрастный Белый"), ("dark", "Премиум Тёмный")):
            self.assertIn("['%s','%s'" % (tid, name), themes)
        self.assertEqual(len(re.findall(r"\['(?:glass|grad|white|dark)','", themes)), 4)
        self.assertIn("800 ", HTML)
        self.assertIn("Montserrat, Manrope", HTML)


if __name__ == "__main__":
    unittest.main()

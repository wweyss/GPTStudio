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


class MarketplaceFreedom(unittest.TestCase):
    def test_brand_product_custom_bg_and_logo(self):
        for needle in ("brand name:", "the product is:", "'Свой фон'", "Загрузить логотип", "drawLogo", "gs.mkt.brand", "Логотип больше 2 МБ"):
            self.assertIn(needle, HTML)
        self.assertIn("'brand'", HTML)

    def test_drag_and_drop_and_no_card_lift(self):
        for needle in ("root.addEventListener('drop'", "addFiles(fs)", ".mkt .card:hover{transform:none"):
            self.assertIn(needle, HTML)

    def test_workspace_is_full_width(self):
        self.assertIn("main:has(>.reel-wide){max-width:none}", HTML)


class MarketplaceNoHardcode(unittest.TestCase):
    """Nothing is baked into generations: no sales claims in prompts or presets, variant backgrounds are invented by the model."""

    def test_copywriter_prompt_has_no_sales_claim_and_badge_is_optional(self):
        p = const("MKT_VISION")
        for claim in ("ХИТ ПРОДАЖ", "ТОП ПРОДАЖ", "ХИТ"):
            self.assertNotIn(claim, p)
        self.assertIn("пустая строка", p)
        self.assertIn("никаких заявлений о продажах", p)

    def test_niche_presets_set_only_the_background(self):
        niche = const("MKT_NICHE")
        for claim in ("ХИТ", "ТОП", "НОВИНКА", "ВЫГОДНО", "Стильная", "парабен"):
            self.assertNotIn(claim, niche)

    def test_extra_variants_are_designed_by_the_model_not_taken_from_the_preset_list(self):
        self.assertIn("const BG_MOOD=", HTML)
        self.assertIn("design yourself", HTML)
        self.assertIn("jobs.push([sl,v?bgAuto(v):bgOf(b0)])", HTML)
        self.assertNotIn("bgOf(b0+v)", HTML)  # the old cycle through the four fixed backdrops


class MarketplaceClearAndPreview(unittest.TestCase):
    def test_clear_resets_everything_but_brand_and_logo(self):
        i = HTML.index("function clearAll()")
        body = HTML[i:HTML.index("function addFiles", i)]
        for needle in ("slides.push(newSlide())", "text.brand=brand", "bgIn.hidden=true", "modeC", "varC", "nicheC"):
            self.assertIn(needle, body)
        self.assertNotIn("logo.img", body)  # the logo survives
        self.assertIn("if(st.busy)return", body)  # no clearing in the middle of a generation

    def test_empty_preview_opens_upload_and_accepts_drops(self):
        self.assertIn("cv.onclick=()=>{if(st.img||st.busy||moved)return;upl.click()}", HTML)
        self.assertIn("cv.ondrop=", HTML)
        self.assertIn(".mkt-cv.empty{cursor:pointer}", HTML)


if __name__ == "__main__":
    unittest.main()

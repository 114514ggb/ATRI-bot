"""Exercise the actual Pillow renderer without a browser, a database or a QQ connection."""

from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image, ImageColor

from atribot.commands.bromidic.token_report import get_theme, render_report
from atribot.commands.bromidic.token_report.data import build_report
from atribot.commands.bromidic.token_report.render import ASSETS, GRAY, PALETTE


def _render(report, theme=None):
    raw = render_report(theme or get_theme("洛可可"), "用户", 12345678, report)
    with Image.open(BytesIO(raw)) as image:
        assert image.format == "PNG"
        assert image.size == (1920, 1080)
        return image.convert("RGB")


def test_token_card_matches_registered_role_and_keeps_portrait_colors():
    role = "洛可可"
    theme = get_theme(role)
    assert theme.portrait == role + ".png"
    with Image.open(ASSETS / theme.portrait) as asset:
        assert asset.mode == "RGBA" and asset.getextrema()[3] == (0, 255)
    default_theme = get_theme("猫娘ATRI")
    assert default_theme.portrait == "猫娘ATRI.png"
    assert get_theme("none") is default_theme
    assert get_theme("未来新增未定制人设") is default_theme
    assert get_theme("") is default_theme
    assert get_theme(None) is default_theme

    empty = build_report({}, [])
    pink = _render(empty)
    alternate = _render(empty, replace(theme, hue_shift=135))
    assert pink.getpixel((100, 100)) != alternate.getpixel((100, 100))
    assert pink.getpixel((1490, 300)) == alternate.getpixel((1490, 300))


@pytest.mark.parametrize("role", ["洛可可", "Molili", "亚托莉", "ATRI", "Neuro", "玛丽（偶像）", "猫娘ATRI", "小鸟游星野", "言叶", "洛灵", "千绘莉", "未来新人设"])
def test_four_rows_fit_and_table_matches_ring_including_gray_others(role):
    rows = [
        dict(model=f"vendor/test-model-with-an-extremely-long-version-{i}",
             model_total=1_000_000_000, prompt_tokens=800_000_000, completion_tokens=200_000_000,
             cached_tokens=500_000_000, cache_prompt_tokens=800_000_000)
        for i in range(5)
    ]
    report = build_report(rows[0], rows)
    theme = get_theme(role)
    image = _render(report, theme)
    ring = image.crop((132, 671, 448, 987))
    colors = set(ring.get_flattened_data())
    for y, palette in zip((716, 794, 874, 952), (*theme.palette, GRAY), strict=True):
        for x, color in zip((1172, 1466, 1655), palette, strict=True):
            rgb = ImageColor.getrgb(color)
            assert image.getpixel((x, y)) == rgb
            assert rgb in colors
    assert image.crop((514, 993, 1810, 1010)).getextrema() == ((255, 255),) * 3


def test_molili_uses_its_own_frame_palette_and_aligned_hem():
    theme = get_theme("Molili")
    assert theme.portrait == "Molili.png" and theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#faf8ff")
    assert ImageColor.getrgb("#9475d6") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The hem, book base and hair tips sit flush on the panel top edge (y=548).
    white = (255, 255, 255)
    for x in (1350, 1490):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white


def test_rococo_hem_aligns_flush_with_panel_edge():
    theme = get_theme("洛可可")
    image = _render(build_report({}, []), theme)
    white = (255, 255, 255)
    for x in (1350, 1490):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white


def test_atri_shared_across_standard_roles_with_seaside_frame_and_aligned_hands():
    roles = ("亚托莉", "ATRI", "ATRI_English", "ATRI_heart", "ATRI_simplify", "ATRI_unstable")
    theme = get_theme("亚托莉")
    assert theme is not None and theme.portrait == "ATRI.png" and theme.frame == "ATRI-frame.png"
    assert theme.palette != PALETTE
    for role in roles:
        assert get_theme(role) is theme
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#f5fbff")
    assert ImageColor.getrgb("#2e8ead") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The blouse hem aligns to the panel edge (y=548); the hands and neckerchief tip drape onto the white panel.
    white = (255, 255, 255)
    for x in (1450, 1530):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    for x in (1360, 1490, 1615):
        assert image.getpixel((x, 566)) != white
        assert image.getpixel((x, 586)) == white


def test_neuro_uses_its_own_frame_palette_and_aligned_hem():
    theme = get_theme("Neuro")
    assert theme is not None and theme.portrait == "Neuro.png" and theme.frame == "Neuro-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#fdfbf5")
    assert ImageColor.getrgb("#2ca591") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The cardigan hem sits flush on the panel edge (y=548) and the pointing hand stays clear of left metrics.
    white = (255, 255, 255)
    for x in (1420, 1540):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.getpixel((1115, 368)) == ImageColor.getrgb("#fdfbf5")


def test_mari_idol_uses_cathedral_stage_frame_and_aligned_hem():
    theme = get_theme("玛丽（偶像）")
    assert theme is not None and theme.portrait == "玛丽（偶像）.png" and theme.frame == "玛丽（偶像）-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#fff9f6")
    assert ImageColor.getrgb("#e27d5f") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The dress hem and curls sit flush on the panel top edge (y=548); presenting hand stays clear of left metrics.
    white = (255, 255, 255)
    for x in (1460, 1540):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.getpixel((1115, 388)) == ImageColor.getrgb("#fff9f6")


def test_catgirl_atri_is_default_fallback_with_maid_cafe_frame_and_aligned_hem():
    theme = get_theme("猫娘ATRI")
    assert get_theme("尚未制作的新角色") is theme
    assert theme.portrait == "猫娘ATRI.png" and theme.frame == "猫娘ATRI-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#f7f9fb")
    assert ImageColor.getrgb("#cf4d62") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The maid apron hem sits flush on y=548 while the pointing frill cuff slightly overlaps the white edge.
    white = (255, 255, 255)
    for x in (1460, 1560):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.crop((1280, 549, 1385, 560)).getextrema() != ((255, 255),) * 3
    assert image.crop((1280, 562, 1385, 575)).getextrema() == ((255, 255),) * 3


def test_hoshino_uses_ocean_wave_frame_and_aligned_whale():
    theme = get_theme("小鸟游星野")
    assert theme.portrait == "小鸟游星野.png" and theme.frame == "小鸟游星野-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#f4fcfe")
    assert ImageColor.getrgb("#3d95de") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The plush whale rests on the panel edge (y=548) while Hoshino's pointing hand stays clear of left metrics.
    assert image.crop((1360, 546, 1520, 555)).getextrema() != ((255, 255),) * 3
    assert image.crop((1360, 560, 1520, 575)).getextrema() == ((255, 255),) * 3
    assert image.getpixel((1115, 390)) == ImageColor.getrgb("#f4fcfe")


def test_kotoha_uses_winter_tree_frame_and_aligned_hem():
    theme = get_theme("言叶")
    assert theme.portrait == "言叶.png" and theme.frame == "言叶-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#f9fafe")
    assert ImageColor.getrgb("#6377bc") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The white dress hem and daisy stems sit flush on y=548 while wide twin-tails stay clear of left metrics.
    white = (255, 255, 255)
    for x in (1420, 1500, 1580):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.getpixel((1115, 450)) == ImageColor.getrgb("#f9fafe")


def test_luoling_uses_argyle_frame_and_aligned_hem():
    theme = get_theme("洛灵")
    assert theme.portrait == "洛灵.png" and theme.frame == "洛灵-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#fcf8f8")
    assert ImageColor.getrgb("#a65b67") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The indigo dress hem sits flush on y=548 while the swishing cat tail stays clear of left metrics.
    white = (255, 255, 255)
    for x in (1450, 1540, 1630):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.getpixel((1115, 330)) == ImageColor.getrgb("#fcf8f8")


def test_chieri_uses_patisserie_frame_and_aligned_hem():
    theme = get_theme("千绘莉")
    assert theme.portrait == "千绘莉.png" and theme.frame == "千绘莉-frame.png"
    assert theme.palette != PALETTE
    with Image.open(ASSETS / theme.portrait) as sprite:
        assert sprite.mode == "RGBA" and sprite.getextrema()[3] == (0, 255)
    image = _render(build_report({}, []), theme)
    assert image.getpixel((20, 20)) == ImageColor.getrgb("#faf7fd")
    assert ImageColor.getrgb("#7852a8") in image.crop((95, 235, 320, 390)).get_flattened_data()
    # The plum dress hem sits flush on y=548 while the pointing chocolate pen stays clear of left metrics.
    white = (255, 255, 255)
    for x in (1470, 1540, 1610):
        assert image.getpixel((x, 545)) != white
        assert image.getpixel((x, 552)) == white
    assert image.getpixel((1115, 360)) == ImageColor.getrgb("#faf7fd")


@pytest.mark.parametrize("recorded", [0, 70, 100])
def test_old_and_mixed_records_have_distinct_cache_display(recorded):
    raw = dict(model="m", prompt_tokens=100, completion_tokens=5,
               cached_tokens=0, cache_prompt_tokens=recorded)
    image = _render(build_report(raw, [raw]))
    # Only an actual cache measurement should have a hit marker and a percentage pill.
    has_swatch = image.getpixel((1172, 834)) == ImageColor.getrgb(PALETTE[0][0])
    has_rate = ImageColor.getrgb("#ffdee5") in set(image.crop((100, 450, 490, 495)).get_flattened_data())
    assert has_swatch == has_rate == bool(recorded)
    note = image.crop((100, 502, 800, 538))
    assert (note.getextrema()[0][0] < 200) == (recorded == 70)

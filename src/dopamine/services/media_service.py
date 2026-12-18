from __future__ import annotations

import ctypes
import io
import os

import aiohttp
import discord
import pyvips

try:
    fontconfig = ctypes.CDLL("libfontconfig.so.1")
except OSError:
    fontconfig = None


def register_font(font_path: str):
    font_path_str = str(font_path)
    if fontconfig and font_path_str:
        fontconfig.FcConfigAppFontAddFile(None, font_path_str.encode("utf-8"))


def get_ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


async def fetch_image(session: aiohttp.ClientSession, url: str) -> bytes | None:
    try:
        async with session.get(url) as resp:
            if resp.status == 200:
                return await resp.read()
    except Exception:
        return None


def get_background_image(
    guild_id: int, local_image_path: str | None, default_path: str, image_bytes_cache: dict
) -> pyvips.Image:
    if guild_id in image_bytes_cache:
        return pyvips.Image.new_from_buffer(image_bytes_cache[guild_id], "")

    try:
        if local_image_path and os.path.exists(local_image_path):
            img = pyvips.Image.new_from_file(local_image_path)
        else:
            img = pyvips.Image.new_from_file(default_path)

        img = img.thumbnail_image(686, height=291, crop="centre")
        image_bytes_cache[guild_id] = img.write_to_buffer(".png")
        return img
    except Exception as e:
        print(f"Error processing Background: {e}")
        return pyvips.Image.new_from_file(default_path).thumbnail_image(
            686, height=291, crop="centre"
        )


def generate_card_image(
    member: discord.Member | discord.User,
    data: dict,
    guild: discord.Guild,
    avatar_bytes: bytes | None,
    default_path: str,
    filename: str,
    position: int | None = None,
    default_line1: str = "Welcome {member.display_name}",
    default_line2: str = "You are our {position} member!",
) -> discord.File:
    local_path = data.get("local_image_path")

    pos_str = get_ordinal(position) if position is not None else ""

    line1_text = (data.get("image_line1") or default_line1).format(
        member=member, server=guild, position=pos_str
    )
    line2_text = (data.get("image_line2") or default_line2).format(
        member=member, server=guild, position=pos_str
    )
    hex_color = data.get("embed_color") or "#FFFFFF"
    rgb = [int(hex_color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]

    bg_opacity_setting = str(data.get("text_bg_opacity") or "none").lower()
    border_setting = str(data.get("text_border") or "none").lower()

    # We need image_bytes_cache passed or managed; but here we can use a temporary lookup or pass cache dict if needed.
    # To keep it self-contained, let's load/cache directly or accept cache.
    try:
        if local_path and os.path.exists(local_path):
            base_img = pyvips.Image.new_from_file(local_path)
        else:
            base_img = pyvips.Image.new_from_file(default_path)
        base_img = base_img.thumbnail_image(686, height=291, crop="centre")
    except Exception:
        base_img = pyvips.Image.new_from_file(default_path).thumbnail_image(
            686, height=291, crop="centre"
        )

    if not base_img.hasalpha():
        base_img = base_img.addalpha()

    avatar_size = 100
    avatar_radius = avatar_size // 2

    card_width = 686
    x_pos = (card_width - avatar_size) // 2
    y_pos = 102 - avatar_radius

    if avatar_bytes:
        if not local_path:
            ring_offset = 10
            ring_thickness = 4
            outer_radius = avatar_radius + ring_offset
            inner_radius = outer_radius - ring_thickness

            ring_box_size = outer_radius * 2
            ring_center = outer_radius

            ring_mask = pyvips.Image.black(ring_box_size, ring_box_size)
            ring_mask = ring_mask.draw_circle(
                255, ring_center, ring_center, outer_radius - 1, fill=True
            )

            inner_mask = pyvips.Image.black(ring_box_size, ring_box_size)
            inner_mask = inner_mask.draw_circle(
                255, ring_center, ring_center, inner_radius - 1, fill=True
            )
            ring_alpha = ring_mask - inner_mask

            ring_color_rgba = [127, 37, 201, 255]
            ring_colored = pyvips.Image.new_from_image(ring_mask, ring_color_rgba[:3]).copy(
                interpretation="srgb"
            )
            ring_colored = ring_colored.bandjoin((ring_alpha / 255) * ring_color_rgba[3])

            ring_x = (card_width - ring_box_size) // 2
            ring_y = 102 - ring_center
            base_img = base_img.composite2(ring_colored, "over", x=ring_x, y=ring_y)

        avatar = pyvips.Image.new_from_buffer(avatar_bytes, "").thumbnail_image(
            avatar_size, height=avatar_size, crop="centre"
        )
        if not avatar.hasalpha():
            avatar = avatar.addalpha()

        mask = pyvips.Image.black(avatar_size, avatar_size)
        mask = mask.draw_circle(255, avatar_radius, avatar_radius, avatar_radius - 1, fill=True)
        mask = mask.gaussblur(0.7)

        original_alpha = avatar.extract_band(avatar.bands - 1)
        final_alpha = (original_alpha / 255) * (mask / 255) * 255
        avatar = avatar.extract_band(0, n=3).bandjoin(final_alpha)

        base_img = base_img.composite2(avatar, "over", x=x_pos, y=y_pos)

    def get_text_mask(text, size, font_name, weight, max_width=638, min_size=10):
        curr_size = size
        while curr_size > min_size:
            mask = pyvips.Image.text(
                f'<span font_family="{font_name}" weight="{weight}" size="{curr_size * 1024}">{text}</span>'
            )
            if mask.width <= max_width:
                break
            curr_size -= 2

        return pyvips.Image.text(
            f'<span font_family="{font_name}" weight="{weight}" size="{curr_size * 1024}">{text}</span>'
        )

    font_weight1 = "Bold" if "welcome" in filename else "Bold"
    size1 = 30 if "welcome" in filename else 24
    mask1 = get_text_mask(line1_text, size1, font_name="gg sans", weight=font_weight1)
    mask2 = get_text_mask(line2_text, 22, font_name="gg sans Medium", weight="Normal")

    line1_y = 178
    line2_y = 223

    opacity_alpha = 0
    if "25" in bg_opacity_setting:
        opacity_alpha = 64
    elif "50" in bg_opacity_setting:
        opacity_alpha = 128
    elif "75" in bg_opacity_setting:
        opacity_alpha = 191

    def draw_line_bg(base, mask, y_pos_text):
        padding_x = 16
        padding_y = 6
        bg_w = min(card_width - 20, mask.width + padding_x * 2)
        bg_h = mask.height + padding_y * 2
        bg_x = (card_width - bg_w) // 2
        bg_y = y_pos_text - padding_y

        radius = min(8, bg_w // 2, bg_h // 2)
        bg_mask = pyvips.Image.black(bg_w, bg_h)
        bg_mask = bg_mask.draw_rect(255, radius, 0, bg_w - 2 * radius, bg_h, fill=True)
        bg_mask = bg_mask.draw_rect(255, 0, radius, bg_w, bg_h - 2 * radius, fill=True)
        bg_mask = bg_mask.draw_circle(255, radius, radius, radius, fill=True)
        bg_mask = bg_mask.draw_circle(255, bg_w - radius, radius, radius, fill=True)
        bg_mask = bg_mask.draw_circle(255, radius, bg_h - radius, radius, fill=True)
        bg_mask = bg_mask.draw_circle(255, bg_w - radius, bg_h - radius, radius, fill=True)

        if not base.hasalpha():
            base = base.addalpha()

        if bg_opacity_setting == "blur":
            crop_region = base.crop(bg_x, bg_y, bg_w, bg_h)
            blurred_region = crop_region.gaussblur(5)

            alpha_channel = bg_mask
            if blurred_region.bands == 3:
                blurred_region = blurred_region.bandjoin(alpha_channel)
            elif blurred_region.bands == 4:
                rgb_bands = blurred_region.extract_band(0, n=3)
                orig_alpha = blurred_region.extract_band(3)
                new_alpha = (orig_alpha / 255.0) * (bg_mask / 255.0) * 255.0
                blurred_region = rgb_bands.bandjoin(new_alpha)

            return base.composite2(blurred_region, "over", x=bg_x, y=bg_y)
        else:
            alpha_channel = (bg_mask / 255.0) * opacity_alpha
            black_3band = pyvips.Image.black(bg_w, bg_h).bandjoin([0, 0])
            bg_image = black_3band.copy(interpretation="srgb").bandjoin(alpha_channel)
            return base.composite2(bg_image, "over", x=bg_x, y=bg_y)

    if opacity_alpha > 0 or bg_opacity_setting == "blur":
        base_img = draw_line_bg(base_img, mask1, line1_y)
        base_img = draw_line_bg(base_img, mask2, line2_y)

    border_rgb = None
    if border_setting == "white":
        border_rgb = [255, 255, 255]
    elif border_setting == "black":
        border_rgb = [0, 0, 0]
    elif border_setting == "opposite":
        border_rgb = [255 - rgb[0], 255 - rgb[1], 255 - rgb[2]]

    def draw_text_on_image(base, mask, y_pos_text, color_rgb, border_color_rgb=None):
        text_x_pos = (card_width - mask.width) // 2

        if border_color_rgb is not None:
            pad = 2
            padded_mask = mask.embed(pad, pad, mask.width + 2 * pad, mask.height + 2 * pad)
            kernel = pyvips.Image.new_from_array([[255] * 2] * 2)
            dilated_mask = padded_mask.morph(kernel, "dilate")

            border_colored = dilated_mask.new_from_image(border_color_rgb).copy(
                interpretation="srgb"
            )
            border_img = border_colored.bandjoin(dilated_mask)
            base = base.composite2(border_img, "over", x=text_x_pos - pad, y=y_pos_text - pad)

        text_colored = mask.new_from_image(color_rgb).copy(interpretation="srgb")
        text_img = text_colored.bandjoin(mask)
        return base.composite2(text_img, "over", x=text_x_pos, y=y_pos_text)

    base_img = draw_text_on_image(base_img, mask1, line1_y, rgb, border_rgb)
    base_img = draw_text_on_image(base_img, mask2, line2_y, rgb, border_rgb)

    png_buffer = base_img.write_to_buffer(".png")
    return discord.File(io.BytesIO(png_buffer), filename=filename)

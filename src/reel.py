"""1枚目（写真）→2枚目（手書きの料理名）を、ゆっくり寄りながら切り替える縦長の短い動画を作る。

リールはフォロワー以外にも届きやすいので、カルーセルと比べる実験の軸（format）として使う。
- 9:16（1080×1920）。4:5 の写真の上下は、同じ写真をぼかして敷く（黒帯にしない）
- 約8秒：写真 0〜3.6秒（ゆっくりズーム）→ 0.6秒で切り替え → 料理名 4.2〜8秒
- 動画自体は音なし。曲は投稿するときに Instagram の音源から付ける（post.pick_audio）
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = str(__import__("pathlib").Path(__file__).resolve().parent.parent / "fonts" / "Yomogi-Regular.ttf")

W, H, FPS = 1080, 1920, 30


def _canvas(img: Image.Image) -> tuple[Image.Image, Image.Image]:
    """（背景, 前景）。前景は幅いっぱいの 4:5。"""
    img = img.convert("RGB")
    fg = img.resize((W, round(W * img.height / img.width)), Image.LANCZOS)
    bg = img.resize((W, H * img.height // img.height), Image.LANCZOS)
    scale = max(W / img.width, H / img.height)
    bg = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    left, top = (bg.width - W) // 2, (bg.height - H) // 2
    bg = bg.crop((left, top, left + W, top + H)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (20, 16, 12)), 0.35)
    return bg, fg


def _frame(bg: Image.Image, fg: Image.Image, zoom: float) -> Image.Image:
    w, h = round(fg.width * zoom), round(fg.height * zoom)
    z = fg.resize((w, h), Image.BILINEAR)
    cx, cy = (w - W) // 2, (h - fg.height) // 2
    z = z.crop((cx, cy, cx + W, cy + fg.height))
    out = bg.copy()
    out.paste(z, (0, (H - fg.height) // 2))
    return out


def _ffmpeg() -> str:
    """ffmpeg の場所。GitHub の実行環境には入っていないので、pip の imageio-ffmpeg に同梱のものを使う。"""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"ffmpeg がありません（{e}）") from e


def _hook_layer(fg_h: int, lines: list[str]) -> Image.Image:
    """リールの最初に出す見出し（写真の上の帯に、白い手書き風の文字）。"""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    band = (H - fg_h) // 2
    sizes = [46, 84][-len(lines):] if len(lines) <= 2 else [46] * len(lines)
    fonts = [ImageFont.truetype(FONT, sz) for sz in sizes]
    heights = [f.getbbox(t)[3] - f.getbbox(t)[1] for f, t in zip(fonts, lines)]
    gap = 18
    y = max(24, (band - sum(heights) - gap * (len(lines) - 1)) // 2)
    for f, t, h in zip(fonts, lines, heights):
        w = d.textlength(t, font=f)
        x = (W - w) / 2
        for dx, dy in ((3, 3), (2, 2)):                       # うっすら影
            d.text((x + dx, y + dy - f.getbbox(t)[1]), t, font=f, fill=(0, 0, 0, 110))
        d.text((x, y - f.getbbox(t)[1]), t, font=f, fill=(255, 255, 255, 255))
        y += h + gap
    return layer


def render(photo_jpeg: bytes, label_jpeg: bytes, seconds: float = 8.0, hook: list[str] | None = None) -> bytes:
    """hook: 最初の約2.5秒に出す見出し（例: ["在宅の旦那に作る", "今日の唐揚げ弁当"]）。"""
    ffmpeg = _ffmpeg()
    a_bg, a_fg = _canvas(Image.open(io.BytesIO(photo_jpeg)))
    b_bg, b_fg = _canvas(Image.open(io.BytesIO(label_jpeg)))
    layer = _hook_layer(a_fg.height, hook) if hook else None
    h_end, h_fade = int(2.6 * FPS), int(0.4 * FPS)
    n = int(seconds * FPS)
    t1, t2 = int(3.6 * FPS), int(4.2 * FPS)
    with tempfile.TemporaryDirectory() as d:
        out = f"{d}/reel.mp4"
        p = subprocess.Popen(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-profile:v", "high", out],
            stdin=subprocess.PIPE)
        for i in range(n):
            za = 1.0 + 0.06 * i / n                      # 写真はゆっくり寄る
            zb = 1.0                                     # 手書きの面は寄らない（端の文字が切れるため）
            if i < t1:
                f = _frame(a_bg, a_fg, za)
                if layer is not None and i < h_end:
                    k = 1.0 if i < h_end - h_fade else (h_end - i) / h_fade
                    lay = layer if k >= 1 else Image.fromarray(
                        (__import__("numpy").asarray(layer) * [1, 1, 1, k]).astype("uint8"), "RGBA")
                    f = Image.alpha_composite(f.convert("RGBA"), lay).convert("RGB")
            elif i >= t2:
                f = _frame(b_bg, b_fg, zb)
            else:
                k = (i - t1) / (t2 - t1)
                f = Image.blend(_frame(a_bg, a_fg, za), _frame(b_bg, b_fg, zb), k)
            p.stdin.write(f.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise RuntimeError("動画の書き出しに失敗しました")
        return open(out, "rb").read()

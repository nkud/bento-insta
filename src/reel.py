"""1枚目（写真）→2枚目（手書きの料理名）を、ゆっくり寄りながら切り替える縦長の短い動画を作る。

リールはフォロワー以外にも届きやすいので、カルーセルと比べる実験の軸（format）として使う。
- 9:16（1080×1920）。4:5 の写真の上下は、同じ写真をぼかして敷く（黒帯にしない）
- 約8秒：写真 0〜3.6秒（ゆっくりズーム）→ 0.6秒で切り替え → 料理名 4.2〜8秒
- 音なし（API では Instagram の音源を付けられないため。アプリで後から付けることはできる）
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile

from PIL import Image, ImageFilter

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


def render(photo_jpeg: bytes, label_jpeg: bytes, seconds: float = 8.0) -> bytes:
    ffmpeg = _ffmpeg()
    a_bg, a_fg = _canvas(Image.open(io.BytesIO(photo_jpeg)))
    b_bg, b_fg = _canvas(Image.open(io.BytesIO(label_jpeg)))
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
            zb = 1.0 + 0.03 * max(0, i - t1) / n
            if i < t1:
                f = _frame(a_bg, a_fg, za)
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

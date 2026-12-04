"""お弁当写真 → 下書き（GitHub Issue）→ 承認されたら Instagram に投稿。

定期実行（post.yml）でやること:
  1. 予約時刻を過ぎた下書きを投稿する
  2. Drive の新しい写真から下書き Issue を作る（ここでは投稿しない）

承認・修正はIssueのコメントで行う（approve.py）:
  /post            今すぐ投稿
  /post 19:30      時刻を指定して予約（「明日 8:00」も可）
  /redo [メモ]     作り直し（メモを足すとキャプションに反映）
  /skip            投稿しない

手元で試す:
  python src/post.py --local a.jpg --memo "..."   # out/ に画像とキャプションを書き出す
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import pathlib
import random
import re
import sys
import traceback
import zlib

from PIL import Image, ImageOps

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import annotate  # noqa: E402
import caption  # noqa: E402
import color  # noqa: E402
import dslr  # noqa: E402
import memo  # noqa: E402
import strategy as strat  # noqa: E402
import vision  # noqa: E402
from common import OUT, POSTS_FILE, env, load_config, load_json, now_jst, save_json  # noqa: E402

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()                       # iPhone の HEIC に対応
except ImportError:
    pass

DRAFT_LABEL = "下書き"
SCHEDULED_LABEL = "予約済み"


# ------------------------------------------------------------------ 画像とキャプションを作る
def open_image(raw: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img)           # スマホ写真の向きを補正
    return img.convert("RGB")


def to_jpeg(img: Image.Image, q: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
    return buf.getvalue()


def render_images(img: Image.Image, analysis: dict, variant: dict, cfg: dict, seed: int) -> list[bytes]:
    """切り出し・色補正 → 手書き風画像（→ 作り置きメモ）。解析結果は使い回せる。"""
    W, H = cfg["image"]["width"], cfg["image"]["height"]
    photo, to_px = annotate.crop_portrait(img, analysis["bento_bbox"], W, H)
    # 仕上げ：none=元の画質のまま / color=色補正だけ / pop=色補正＋弁当箱の中を美味しそうに
    finish = variant.get("finish") or cfg["image"].get("finish", "none")
    if finish in ("color", "pop"):
        photo = color.enhance(photo, cfg["image"].get("color"))
    if finish == "pop":
        try:
            photo = dslr.enhance(photo, cfg["image"].get("dslr") or {})
        except Exception as e:             # 失敗しても投稿は止めない
            print(f"美味しそう加工をスキップ: {e}")
    b = analysis["bento_bbox"]
    bx0, by0 = to_px(b["x0"], b["y0"])
    bx1, by1 = to_px(b["x1"], b["y1"])
    dishes_px = [{**d, "px": to_px(d["x"], d["y"])[0], "py": to_px(d["x"], d["y"])[1]}
                 for d in analysis["dishes"] if not d.get("hidden")]
    drawn = annotate.render(photo, analysis["title"], dishes_px, (bx0, by0, bx1, by1),
                            variant, date=now_jst().date(), seed=seed,
                            show_notes=cfg["image"].get("show_notes", False),
                            uniform_ink=cfg["image"].get("uniform_ink", True))
    q = cfg["image"]["jpeg_quality"]
    images = [to_jpeg(photo, q), to_jpeg(drawn, q)]
    if cfg["image"].get("memo_slide") and analysis.get("prep"):
        images.append(to_jpeg(memo.render(photo, analysis["title"], analysis["prep"], (W, H), seed=seed), q))
    return images


def make_post(img: Image.Image, note: str, cfg: dict, strategy: dict, seed: int,
              variant_override: dict | None = None) -> dict:
    """解析 → 画像 → キャプション。"""
    analysis = vision.analyze(img, note, cfg["claude"]["model"])
    if not analysis.get("is_bento", True):
        raise ValueError("お弁当の写真ではないと判定されました")
    planned = strat.choose_variant(cfg, strategy, random.Random(seed))
    planned["finish"] = cfg["image"].get("finish", "none")
    variant = {**planned, **{k: v for k, v in (variant_override or {}).items() if v}}
    images = render_images(img, analysis, variant, cfg, seed)
    text = caption.build(analysis, note, variant, strategy, cfg)
    return {"analysis": analysis, "variant": variant, "variant_planned": planned, "caption": text, "images": images}


# ------------------------------------------------------------------ 下書き Issue
FINISH_JA = {"none": "元の画質のまま", "color": "色補正", "pop": "色補正＋美味しそう加工"}


def issue_body(rec: dict, strategy: dict) -> str:
    urls = rec["image_urls"]
    heads = ["1枚目", "2枚目", "3枚目（作り置きメモ）"][: len(urls)]
    hint = ""
    hours = (strategy.get("insights") or {}).get("best_posting_hours") or []
    if strategy.get("learning_active") and hours:
        hint = f"\n> 📈 これまでのデータでは **{'・'.join(f'{h}時' for h in sorted(hours))}** ごろの投稿が伸びやすいです\n"
    memo_line = f"\n**メモ:** {rec['memo']}\n" if rec.get("memo") else ""
    v = rec.get("variant", {})
    fmt_line = ""
    collab = rec.get("collaborators")
    collab_line = (f"\n**🤝 共同投稿者：** {'、'.join('@' + c for c in collab)}（相手が承認すると、相手のプロフィールにも載ります）\n"
                   if collab else "")
    if v.get("format") == "reel" and rec.get("video_url"):
        au = rec.get("audio") or {}
        song = (f"🎵 曲：{au.get('title')}" + (f" / {au['artist']}" if au.get("artist") else "")
                + (f"（[試聴]({au['preview']})）" if str(au.get("preview", "")).startswith("http") else "")
                + "　変えたいときは「曲を変えて」とコメント") if au.get("id") else "🎵 曲なし"
        fmt_line = (f"\n**🎬 この投稿はリール（動画）で出します**（2枚の写真から作った8秒の動画）： "
                    f"[動画を見る]({rec['video_url']})　カルーセルにしたいときは「カルーセルで出して」とコメント\n"
                    f"{song}\n")
    return f"""## 🍱 {rec['title']}

| {" | ".join(heads)} |
|{"---|" * len(urls)}
| {" | ".join(f'<img src="{u}" width="260">' for u in urls)} |
{memo_line}{fmt_line}{collab_line}
### ✏️ キャプション
下の枠の中を編集すると、そのまま投稿されます（右上の「…」→ Edit）。

<!-- caption:start -->
```text
{rec['caption']}
```
<!-- caption:end -->

### ✅ ワンタップ操作（チェックを入れるだけ）
- [ ] この内容で今すぐ投稿する <!-- quick:post -->
- [ ] 次の空いている平日の 12:00 に予約する <!-- quick:slot12 -->
- [ ] 次の空いている平日の 18:00 に予約する <!-- quick:slot18 -->
- [ ] この写真は投稿しない <!-- quick:skip -->

### 💬 コメントで指示（ふつうの言葉でOK）
- 「いいね、出して」→ 今すぐ投稿
- 「今夜8時に」「明日の朝7時半に」→ 予約
- 「最後の一文いらない」「#唐揚げ を足して」→ キャプションを直す（「直して8時に出して」も一度にできる）
- 「エビじゃなくてホタテ」「文字を太くして作り直して」→ 画像から作り直す
- 「これはやめとく」→ 投稿しない
{hint}
<sub>写真の仕上げ: {FINISH_JA.get(v.get('finish', 'none'), v.get('finish'))}（「元の画質で」「色補正して」「美味しそうに」とコメントで変更）</sub><br>
<sub>パターン: 形式={v.get('format', 'carousel')} / タイトル={v.get('title_style')} / ペン={v.get('pen')} / コメント={v.get('caption_length')} / タグ数={v.get('hashtag_count')}</sub>
<!-- drive_file_id: {rec['drive_file_id']} -->
"""


def parse_caption(body: str) -> str | None:
    m = re.search(r"<!-- caption:start -->\s*```[a-z]*\n(.*?)\n```\s*<!-- caption:end -->", body or "", re.S)
    return m.group(1).strip() if m else None


def replace_caption(body: str, caption: str) -> str:
    """Issue 本文のキャプション枠だけを書き換える。"""
    new = f"<!-- caption:start -->\n```text\n{caption.strip()}\n```\n<!-- caption:end -->"
    return re.sub(r"<!-- caption:start -->.*?<!-- caption:end -->", lambda _: new, body, flags=re.S)


def pick_audio(rec: dict, cfg: dict, posts: list | None = None) -> None:
    """リールに付ける曲を Meta の音源ライブラリから選ぶ（最近使った曲は避ける）。失敗したら曲なし。"""
    import random

    from instagram import IG
    a = (cfg.get("reel") or {}).get("audio") or {}
    rec.pop("audio", None)
    if not a.get("enabled", True):
        return
    used = {(p.get("audio") or {}).get("id") for p in (posts or load_json(POSTS_FILE, []))}
    queries = list(a.get("queries") or ["cozy", "lunch", "acoustic"])
    random.shuffle(queries)
    try:
        ig = IG(cfg["instagram"]["graph_version"], cfg["instagram"].get("host", "graph.facebook.com"))
        for q in queries + [None]:
            tracks = [t for t in ig.search_audio(q) if (t.get("duration_in_ms") or 0) >= 8000]
            fresh = [t for t in tracks if (t.get("audio_id") or t.get("id")) not in used] or tracks
            if fresh:
                t = random.choice(fresh[:10])
                rec["audio"] = {"id": t.get("audio_id") or t.get("id"), "title": t.get("title"),
                                "artist": t.get("display_artist"), "query": q,
                                "preview": t.get("on_platform_audio_preview_link")}
                return
    except Exception as e:  # noqa: BLE001
        print(f"曲を選べませんでした（曲なしで投稿します）: {e}")


def attach_reel(rec: dict, images: list[bytes], stamp: str) -> None:
    """パターンがリールなら、1枚目→2枚目の短い動画を作って置き場に上げる。"""
    import hosting
    rec.pop("video_url", None)
    if (rec.get("variant") or {}).get("format") != "reel":
        return
    import reel
    try:
        video = reel.render(images[0], images[1])
        rec["video_url"] = hosting.upload(f"media/{stamp}-{rec['drive_file_id'][:8]}-reel.mp4", video)
        if not rec.get("audio"):
            pick_audio(rec, load_config())
    except Exception as e:  # noqa: BLE001  動画が作れなければカルーセルで出す
        print(f"リール動画を作れませんでした（カルーセルで投稿します）: {e}")
        rec["variant"] = {**rec["variant"], "format": "carousel"}


def set_format(rec: dict, fmt: str) -> None:
    """カルーセル⇔リールを切り替える（画像は作り直さない）。"""
    import requests
    rec["variant"] = {**(rec.get("variant") or {}), "format": fmt}
    if fmt == "reel":
        imgs = [requests.get(u, timeout=60).content for u in rec["image_urls"][:2]]
        attach_reel(rec, imgs, now_jst().strftime("%Y%m%d-%H%M%S"))
    else:
        rec.pop("video_url", None)


def build_draft(svc, folder: str, rec: dict, cfg: dict, strategy: dict, extra_memo: str = "",
                variant_override: dict | None = None) -> None:
    """Drive の写真から画像・キャプションを作り、公開 URL に置いて rec に書き込む。"""
    import drive
    import hosting
    f = {"id": rec["drive_file_id"], "name": rec["drive_name"], "description": rec.get("drive_description")}
    note = drive.find_memo(svc, folder, f)
    if extra_memo:
        note = (note + "\n" + extra_memo).strip()
    img = open_image(drive.download(svc, f["id"]))
    rec["attempts"] = rec.get("attempts", 0) + 1
    seed = zlib.crc32(f"{f['id']}-{rec['attempts']}".encode())
    p = make_post(img, note, cfg, strategy, seed=seed, variant_override=variant_override)
    stamp = now_jst().strftime("%Y%m%d-%H%M%S")
    urls = [hosting.upload(f"media/{stamp}-{f['id'][:8]}-{i}.jpg", b) for i, b in enumerate(p["images"], 1)]
    rec.update({"memo": note, "title": p["analysis"]["title"], "analysis": p["analysis"],
                "variant": p["variant"], "variant_planned": p["variant_planned"], "caption": p["caption"],
                "image_urls": urls, "error": None})
    attach_reel(rec, p["images"], stamp)


def rerender_draft(svc, rec: dict, cfg: dict, title: str | None = None, dish_edits: list | None = None,
                   variant_override: dict | None = None) -> None:
    """写真の解析はそのままで、お弁当名・おかず名・置き場所・文字の太さだけ変えて2枚目を描き直す。"""
    import copy
    import drive
    import hosting
    analysis = copy.deepcopy(rec["analysis"])
    if title:
        analysis["title"] = title
    dishes = analysis["dishes"]
    for e in dish_edits or []:
        i = e.get("index")
        if not isinstance(i, int) or not (0 <= i < len(dishes)):
            continue
        d = dishes[i]
        if e.get("remove"):
            d["hidden"] = True
            continue
        d.pop("hidden", None)
        if e.get("name"):
            d["name"] = e["name"]
        if "note" in e and e["note"] is not None:
            d["note"] = e["note"]
        if e.get("place") in ("T", "B", "L", "R", "auto"):
            d["place"] = None if e["place"] == "auto" else e["place"]
    variant = {**(rec.get("variant") or {}), **{k: v for k, v in (variant_override or {}).items() if v}}
    img = open_image(drive.download(svc, rec["drive_file_id"]))
    seed = zlib.crc32(f"{rec['drive_file_id']}-{rec.get('attempts', 1)}".encode())
    images = render_images(img, analysis, variant, cfg, seed)
    stamp = now_jst().strftime("%Y%m%d-%H%M%S")
    urls = [hosting.upload(f"media/{stamp}-{rec['drive_file_id'][:8]}-{i}.jpg", b) for i, b in enumerate(images, 1)]
    rec.update({"analysis": analysis, "title": analysis["title"], "variant": variant, "image_urls": urls, "error": None})
    attach_reel(rec, images, stamp)


# ------------------------------------------------------------------ 投稿
def publish(rec: dict, cfg: dict) -> None:
    """Issue 上の（編集済みかもしれない）キャプションで Instagram に投稿する。"""
    import github_api as gh
    from instagram import IG
    issue = gh.get_issue(rec["issue_number"])
    text = parse_caption(issue.get("body", "")) or rec["caption"]
    ig = IG(cfg["instagram"]["graph_version"], cfg["instagram"].get("host", "graph.facebook.com"))
    collab = rec.get("collaborators") or (cfg["instagram"].get("collaborators") or [])
    if (rec.get("variant") or {}).get("format") == "reel" and rec.get("video_url"):
        audio_id = (rec.get("audio") or {}).get("id")
        try:
            info = ig.publish_reel(rec["video_url"], text, cover_url=rec["image_urls"][0],
                                   audio_id=audio_id, collaborators=collab)
        except RuntimeError as e:
            if not (audio_id or collab):
                raise
            print(f"曲・共同投稿者つきで投稿できなかったので、外してやり直します: {e}")
            info = ig.publish_reel(rec["video_url"], text, cover_url=rec["image_urls"][0])
            rec["publish_note"] = f"曲・共同投稿者なしで投稿（{str(e)[:120]}）"
    else:
        try:
            info = ig.publish_carousel(rec["image_urls"], text, collaborators=collab)
        except RuntimeError as e:
            if not collab:
                raise
            print(f"共同投稿者つきで投稿できなかったので、外してやり直します: {e}")
            info = ig.publish_carousel(rec["image_urls"], text)
            rec["publish_note"] = f"共同投稿者なしで投稿（{str(e)[:120]}）"
    posted = now_jst()
    if rec.get("scheduled_at"):              # 予約とのずれ（分）を記録する
        rec["scheduled_for"] = rec["scheduled_at"]
        rec["delay_min"] = round((posted - dt.datetime.fromisoformat(rec["scheduled_at"])).total_seconds() / 60, 1)
    rec.update({"status": "posted", "ig_media_id": info["id"], "permalink": info.get("permalink"),
                "posted_at": posted.isoformat(), "caption_edited": text != rec["caption"],
                "caption_posted": text,
                "caption": text, "hashtags": caption.hashtags_of(text), "scheduled_at": None})
    try:
        rec["followers_at_post"] = ig.account().get("followers_count")
    except RuntimeError:
        pass
    gh.comment(rec["issue_number"], f"✅ 投稿しました！ {rec.get('permalink') or ''}")
    gh.set_labels(rec["issue_number"], ["投稿済み"])
    gh.update_issue(rec["issue_number"], state="closed")


def publish_due(posts: list, cfg: dict) -> None:
    import time

    import github_api as gh
    now = now_jst()
    # 時刻合わせ（timer.yml）は予約の3分前に起こすので、5分以内の予約は時刻ちょうどまで待つ
    soon = [dt.datetime.fromisoformat(r["scheduled_at"]) for r in posts
            if r.get("status") == "scheduled" and r.get("scheduled_at")
            and 0 < (dt.datetime.fromisoformat(r["scheduled_at"]) - now).total_seconds() <= 300]
    if soon:
        wait = (min(soon) - now).total_seconds() + 2
        print(f"予約の時刻まで {int(wait)} 秒待ちます")
        time.sleep(wait)
        now = now_jst()
    for rec in posts:
        if rec.get("status") == "scheduled" and rec.get("scheduled_at") \
                and dt.datetime.fromisoformat(rec["scheduled_at"]) <= now:
            try:
                publish(rec, cfg)
                print(f"予約投稿しました: {rec.get('permalink')}")
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                rec.update({"status": "draft", "error": str(e)[:500], "scheduled_at": None})
                gh.comment(rec["issue_number"], "⚠️ 予約投稿に失敗しました。原因を直したら「出して」とコメントしてください。"
                                                f"\n```\n{e}\n```")
                gh.set_labels(rec["issue_number"], [DRAFT_LABEL])
            save_json(POSTS_FILE, posts)


def prepare_drafts(posts: list, cfg: dict, strategy: dict) -> int:
    import drive
    import github_api as gh
    folder = env("DRIVE_FOLDER_ID") or cfg["drive"]["folder_id"]
    if not folder:
        raise SystemExit("DRIVE_FOLDER_ID が未設定です")
    svc = drive.service()
    by_id = {p["drive_file_id"]: p for p in posts}
    max_retry = cfg["posting"]["max_retries"]
    todo = [f for f in drive.list_images(svc, folder)
            if f["id"] not in by_id
            or (by_id[f["id"]].get("status") == "failed" and by_id[f["id"]].get("attempts", 0) < max_retry)]
    print(f"新しい写真: {len(todo)} 枚")
    if not todo and not by_id:
        sa = json.loads(env("GOOGLE_SERVICE_ACCOUNT_JSON"))["client_email"]
        print(f"※ 写真が見つかりません。Drive フォルダ（ID: {folder}）が {sa} に共有されているか確認してください")
    failed = 0
    for f in todo[: cfg["posting"]["max_drafts_per_run"]]:
        rec = by_id.get(f["id"]) or {"drive_file_id": f["id"], "drive_name": f["name"],
                                     "drive_created": f["createdTime"], "attempts": 0}
        rec["drive_description"] = f.get("description")
        if rec not in posts:
            posts.append(rec)
        try:
            build_draft(svc, folder, rec, cfg, strategy)
            rec["issue_number"] = gh.create_issue(f"🍱 下書き：{rec['title']}", issue_body(rec, strategy),
                                                  [DRAFT_LABEL])
            rec["status"] = "draft"
            print(f"下書きを作りました: #{rec['issue_number']} {rec['title']}")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            rec.update({"status": "failed", "error": str(e)[:500]})
            failed += 1
        finally:
            save_json(POSTS_FILE, posts)
    return failed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", help="手元の画像ファイルで試す（out/ に書き出すだけ）")
    ap.add_argument("--memo", default="", help="--local 用のメモ")
    args = ap.parse_args()
    cfg = load_config()
    strategy = strat.load()

    if args.local:
        raw = pathlib.Path(args.local).read_bytes()
        p = make_post(open_image(raw), args.memo, cfg, strategy, seed=int(now_jst().timestamp()))
        OUT.mkdir(exist_ok=True)
        for i, b in enumerate(p["images"], 1):
            (OUT / f"local-{i}.jpg").write_bytes(b)
        (OUT / "local-caption.txt").write_text(p["caption"], encoding="utf-8")
        print(f"out/ に書き出しました\n---\n{p['caption']}\n---\nパターン: {p['variant']}")
        return

    posts = load_json(POSTS_FILE, [])
    publish_due(posts, cfg)
    failed = prepare_drafts(posts, cfg, strategy)
    import approve
    approve.sweep()          # 返事をしていないコメントが残っていれば対応する
    if failed:
        sys.exit(f"{failed} 枚の処理に失敗しました（上のエラーを確認）")


if __name__ == "__main__":
    main()

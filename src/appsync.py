"""アプリから直接出した投稿を見つけて記録し、使われなかった下書きを片付ける。

- sync(): Instagram の投稿一覧と記録を突き合わせ、記録にない投稿を source="app" として足す
- tidy(): アプリで投稿済みのお弁当の下書き、長く放置の下書きを閉じる（コメントすればまた使える）
"""
from __future__ import annotations

import datetime as dt
import re

import caption
from common import now_jst, parse_ts

FORMAT = {"REELS": "reel", "CAROUSEL_ALBUM": "carousel"}
OPEN = ("draft", "idea")
CLOSED = ("expired", "used_app")          # コメントすれば下書きに戻せる状態


def is_app(p: dict) -> bool:
    return p.get("source") == "app"


def title_of(text: str) -> str:
    """アプリで書いたキャプションから、一覧に出す短い名前を作る。"""
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
    body = [l for l in lines if not l.startswith("#")]
    for l in body:
        m = re.search(r"([^\s、。！!？?「」]{1,12}弁当)", l)
        if m and not re.search(r"(お|旦那)弁当$", m.group(1)):          # 「旦那に送るお弁当」は料理名ではない
            return re.sub(r"^(今日は|今日の|簡単)", "", m.group(1))
    for l in body:                         # 「✳︎肉巻き野菜」のような料理名の行
        m = re.match(r"^[✳*☆★・●◎\-]\ufe0e?\ufe0f?\s*(\S{2,14})", l)
        if m:
            return m.group(1)
    for l in body:                         # 「今日はオムライス！」
        m = re.search(r"今日(?:は|の)([^\s、。！!？?はもお]{2,12})", l)
        if m:
            return m.group(1)
    generic = {"#わっぱ弁当", "#お弁当記録", "#旦那弁当", "#在宅だんな弁当", "#お弁当", "#クリスマス"}
    for t in caption.hashtags_of(text or ""):
        if t not in generic and "繋がりたい" not in t and "嫁入り" not in t:
            return t[1:15]
    return (body[0][:14] if body else "アプリの投稿")


def known_ids(posts: list) -> set:
    ids = {p.get("ig_media_id") for p in posts}
    for p in posts:
        ids |= {e.get("ig_media_id") for e in p.get("extra_media") or []}
    return ids - {None}


def sync(ig, posts: list) -> list[dict]:
    """記録にない投稿を posts に足し、足したものを返す。"""
    known, links = known_ids(posts), {p.get("permalink") for p in posts} - {None}
    new = []
    for m in ig.recent_media():
        if m["id"] in known or m.get("permalink") in links:
            continue
        text = m.get("caption") or ""
        new.append({
            "source": "app", "status": "posted", "ig_media_id": m["id"], "permalink": m.get("permalink"),
            "posted_at": parse_ts(m["timestamp"]).isoformat(), "title": title_of(text),
            "caption": text, "caption_posted": text, "hashtags": caption.hashtags_of(text),
            "variant": {"format": FORMAT.get(m.get("media_product_type")) or FORMAT.get(m.get("media_type"), "photo")},
            "thumb_src": m.get("thumbnail_url") or (m.get("media_url") if m.get("media_type") != "VIDEO" else None),
        })
    new.sort(key=lambda p: p["posted_at"])
    posts.extend(new)
    return new


def _kana(t: str) -> str:
    """ひらがなをカタカナにそろえる（「えびマヨ」と「エビマヨ」を同じとみなす）。"""
    return re.sub(r"[ぁ-ん]", lambda m: chr(ord(m.group()) + 0x60), t)


def _words(rec: dict) -> list[str]:
    """下書きが指す料理名（「エビマヨ弁当」→「エビマヨ」）。"""
    t = re.sub(r"(弁当|お弁当)$", "", rec.get("title") or "").strip()
    return [t] if len(t) >= 2 else []


def match_app_post(rec: dict, posts: list) -> dict | None:
    """この下書きと同じお弁当を、写真を入れてから3日以内にアプリで投稿していれば、その投稿。"""
    if not rec.get("drive_created"):
        return None
    t0 = dt.datetime.fromisoformat(rec["drive_created"].replace("Z", "+00:00"))
    for p in posts:
        if not is_app(p) or not p.get("posted_at"):
            continue
        gap = dt.datetime.fromisoformat(p["posted_at"]) - t0
        if dt.timedelta(0) <= gap <= dt.timedelta(days=3) \
                and any(_kana(w) in _kana(p.get("caption") or "") for w in _words(rec)):
            return p
    return None


def tidy_plan(posts: list, cfg: dict, now: dt.datetime | None = None) -> list[tuple[dict, str, str]]:
    """閉じる下書きと、その状態・理由。"""
    now = now or now_jst()
    days = (cfg.get("posting") or {}).get("close_after_days", 7)
    out = []
    for rec in posts:
        if rec.get("status") not in OPEN or not rec.get("issue_number") or not rec.get("drive_created"):
            continue
        since = rec.get("reopened_at") or rec["drive_created"].replace("Z", "+00:00")
        hit = None if rec.get("reopened_at") else match_app_post(rec, posts)
        if hit:
            out.append((rec, "used_app", f"📱 アプリで投稿済みのようなので閉じました（{hit.get('permalink')}）。"))
        elif days and now - dt.datetime.fromisoformat(since) >= dt.timedelta(days=days):
            out.append((rec, "expired", f"🗂 {days}日たったので閉じました。"))
    return out


def tidy(posts: list, cfg: dict) -> int:
    import approve
    import github_api as gh
    n = 0
    for rec, status, msg in tidy_plan(posts, cfg):
        num = rec["issue_number"]
        if approve.pending_text(num):       # 返事を待っているコメントがあれば触らない
            continue
        gh.comment(num, msg + "使うときは、ここに「出して」や「直して」とコメントすれば、また開きます。")
        gh.update_issue(num, state="closed")
        rec["status"] = status
        n += 1
    return n

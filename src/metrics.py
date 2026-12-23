"""投稿済みのいいね数・保存数・リーチなどを集める（毎日実行）。"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from common import ACCOUNT_FILE, DATA, POSTS_FILE, load_config, load_json, now_jst, save_json  # noqa: E402
from instagram import IG  # noqa: E402
import appsync  # noqa: E402
import datetime as dt  # noqa: E402

DAILY_FILE = DATA / "account_daily.json"   # アカウント全体の日ごとの数字
CHECKPOINTS = (24, 72, 168)    # 1日後・3日後・7日後のスナップショットを残す
CP_SLACK = 48                  # この時間より遅れて取った数字は「その時点の数字」として残さない
FEED_METRICS = ("reach", "views", "saved", "shares", "likes", "comments", "total_interactions", "follows",
                "profile_visits")
REEL_METRICS = ("reach", "views", "saved", "shares", "likes", "comments", "total_interactions",
                "ig_reels_avg_watch_time", "ig_reels_video_view_total_time")
STOP_AFTER_DAYS = 45           # これより古い投稿は更新しない


def save_thumb(p: dict) -> None:
    """アプリ投稿の表紙を画像置き場に残す（Instagram の URL は数日で切れるため）。"""
    src = p.pop("thumb_src", None)
    if not src or p.get("thumb_url"):
        return
    try:
        import io

        import requests
        from PIL import Image

        import hosting
        im = Image.open(io.BytesIO(requests.get(src, timeout=30).content)).convert("RGB")
        im.thumbnail((400, 700))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        p["thumb_url"] = hosting.upload(f"media/app-{p['ig_media_id']}.jpg", buf.getvalue())
    except (Exception, SystemExit) as e:  # noqa: BLE001  表紙がなくても記録は続ける
        print(f"表紙を保存できませんでした: {type(e).__name__}")


def add_snapshots(p: dict, m: dict, age_h: float) -> None:
    snaps = p.setdefault("snapshots", {})
    for cp in CHECKPOINTS:
        if cp <= age_h <= cp + CP_SLACK and str(cp) not in snaps:
            snaps[str(cp)] = m


def main():
    cfg = load_config()
    ig = IG(cfg["instagram"]["graph_version"], cfg["instagram"].get("host", "graph.facebook.com"))
    posts = load_json(POSTS_FILE, [])
    now = now_jst()

    acc = ig.account()
    hist = load_json(ACCOUNT_FILE, [])
    hist.append({"at": now.isoformat(), "followers": acc.get("followers_count"),
                 "media_count": acc.get("media_count")})
    save_json(ACCOUNT_FILE, hist[-400:])
    print(f"@{acc.get('username')} フォロワー {acc.get('followers_count')}")

    # アカウント全体：直近7日分を毎回取り直す（集計の時刻がずれても抜けないように）
    daily = {r["date"]: r for r in load_json(DAILY_FILE, [])}
    for i in range(1, 8):
        day = (now - dt.timedelta(days=i)).date()
        try:
            v = ig.account_day(day)
        except Exception as e:  # noqa: BLE001
            print(f"アカウントの数字を取れませんでした {day}: {e}")
            continue
        errs = v.pop("_errors", None)
        if errs and i == 1:
            print("取れなかった指標: " + "; ".join(f"{k}: {m}" for k, m in errs.items()))
        daily[day.isoformat()] = {"date": day.isoformat(), **v, "followers": acc.get("followers_count") if i == 1
                                  else (daily.get(day.isoformat()) or {}).get("followers")}
    save_json(DAILY_FILE, [daily[k] for k in sorted(daily)][-400:])

    # アプリから直接出した投稿を見つけて記録に足す
    try:
        new = appsync.sync(ig, posts)
        for p in new:
            save_thumb(p)
            print(f"アプリの投稿を記録しました: {p['posted_at'][:16]} {p['title']}")
        save_json(POSTS_FILE, posts)
    except RuntimeError as e:
        print(f"投稿の一覧を取れませんでした: {e}")

    for p in posts:
        if p.get("status") != "posted":
            continue
        age_h = (now - dt.datetime.fromisoformat(p["posted_at"])).total_seconds() / 3600
        if age_h > STOP_AFTER_DAYS * 24 and p.get("metrics"):
            continue
        if p.get("ig_missing"):         # Instagram 側で削除された投稿は取りに行かない
            continue
        is_reel = (p.get("variant") or {}).get("format") in ("reel", "both")
        try:
            f = ig.media_fields(p["ig_media_id"])
            ins = ig.media_insights(p["ig_media_id"], metrics=REEL_METRICS if is_reel else FEED_METRICS)
        except RuntimeError as e:
            print(f"取得失敗 {p['ig_media_id']}: {e}")
            if "does not exist" in str(e) and "'error_subcode': 33" in str(e):
                p["ig_missing"] = True   # 削除済み。分析からも外す
            continue
        m = {"likes": ins.get("likes", f.get("like_count")),
             "comments": ins.get("comments", f.get("comments_count")),
             "saved": ins.get("saved"), "shares": ins.get("shares"),
             "reach": ins.get("reach"), "views": ins.get("views"),
             "total_interactions": ins.get("total_interactions"),
             "follows": ins.get("follows"), "profile_visits": ins.get("profile_visits"),
             # リールの見られ方（平均視聴秒数・合計視聴秒数）。最初で離脱されていないかを見る
             "avg_watch_s": round(ins["ig_reels_avg_watch_time"] / 1000, 1)
             if isinstance(ins.get("ig_reels_avg_watch_time"), (int, float)) else None,
             "total_watch_s": round(ins["ig_reels_video_view_total_time"] / 1000)
             if isinstance(ins.get("ig_reels_video_view_total_time"), (int, float)) else None,
             "age_hours": round(age_h, 1), "collected_at": now.isoformat()}
        p["metrics"] = m
        if p.get("followers_at_post") is None:
            p["followers_at_post"] = acc.get("followers_count")
        add_snapshots(p, m, age_h)
        # 「両方」で一緒に出したカルーセルの数字も取っておく（比較用）
        for e in p.get("extra_media") or []:
            try:
                ei = ig.media_insights(e["ig_media_id"], metrics=FEED_METRICS)
                e["metrics"] = {k: ei.get(k) for k in ("reach", "views", "likes", "saved", "shares", "comments", "follows")}
                e["metrics"]["collected_at"] = now.isoformat()
            except RuntimeError as err:
                print(f"取得失敗（一緒に出した{e.get('format')}） {e.get('ig_media_id')}: {err}")
    save_json(POSTS_FILE, posts)
    print(f"{sum(1 for p in posts if p.get('metrics'))} 件の指標を更新")


if __name__ == "__main__":
    main()

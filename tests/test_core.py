"""投稿・記録・通知の大事な動きを確かめる（Instagram や GitHub には接続しない）。"""
import datetime as dt
import random

import pytest
from PIL import Image

import analyze
import annotate
import appsync
import approve
import board
import caption
import export_artifact
import github_api
import instagram
import metrics
import post
import stats
import strategy
from common import JST, load_config

NOW = dt.datetime(2026, 12, 23, 10, 0, tzinfo=JST)


def media(i, text="今日はオムライス！🍅\n\n#わっぱ弁当 #お弁当記録 #旦那弁当", ts="2026-12-15T03:38:34+0000", **k):
    return {"id": str(i), "caption": text, "media_type": "VIDEO", "media_product_type": "REELS",
            "permalink": f"https://x/{i}", "timestamp": ts, **k}


class FakeIG:
    def __init__(self, items):
        self.items = items

    def recent_media(self):
        return self.items


def app_post(i, text, reach=100, days=1, **m):
    return {"source": "app", "status": "posted", "ig_media_id": str(i), "permalink": f"https://x/{i}", "caption": text,
            "title": "x", "posted_at": (NOW - dt.timedelta(days=days)).isoformat(), "variant": {"format": "reel"},
            "metrics": {"reach": reach, "comments": 0, **m}}


# ---- アプリの投稿の記録
def test_sync_adds_only_unknown_posts_once():
    posts = [{"status": "posted", "ig_media_id": "1"},
             {"status": "posted", "ig_media_id": "2", "extra_media": [{"ig_media_id": "3"}]}]
    ig = FakeIG([media(1), media(2), media(3), media(4)])
    assert [p["ig_media_id"] for p in appsync.sync(ig, posts)] == ["4"]
    assert posts[-1]["variant"]["format"] == "reel" and posts[-1]["posted_at"].startswith("2026-12-15T12:38")
    assert appsync.sync(ig, posts) == []


@pytest.mark.parametrize("text,want", [
    ("簡単チャーハン弁当🦐\n\n朝が寒すぎて起きれない\n#わっぱ弁当 #", "チャーハン弁当"),
    ("今日はオムライス！🍅\n早く今週終われ〜\n#わっぱ弁当", "オムライス"),
    ("在宅旦那に送るお弁当記録\nみんなのオススメお弁当メニュー教えて\n\n✳︎肉巻き野菜\n\n#わっぱ弁当", "肉巻き野菜"),
    ("もうすぐクリスマス🎄\nたくさん食べて午後も頑張ろう\n\n#わっぱ弁当 #クリスマス #ハンバーグ", "ハンバーグ"),
    ("", "アプリの投稿"),
])
def test_title_of(text, want):
    assert appsync.title_of(text) == want


def test_late_backfill_does_not_fake_early_snapshots():
    p = {}
    metrics.add_snapshots(p, {"reach": 5}, 24 * 6)
    assert "24" not in p["snapshots"] and "72" not in p["snapshots"]
    metrics.add_snapshots(p, {"reach": 6}, 24 * 7 + 1)
    assert list(p["snapshots"]) == ["168"]


def test_records_without_photo_do_not_break_export_and_analysis():
    cfg = load_config()
    p = {**app_post(9, "今日はオムライス！\n#わっぱ弁当", days=5), "hashtags": ["#わっぱ弁当"]}
    row = export_artifact.post_rows([p], cfg)[0]
    assert row["id"] == "9" and row["source"] == "app" and row["main"] == ""
    assert "main" not in analyze.post_view(p)["groups"]


# ---- 片付け
def draft(n, title="エビマヨ弁当", days=1, **k):
    t = (NOW - dt.timedelta(days=days)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"status": "draft", "issue_number": n, "title": title, "drive_created": t, "drive_file_id": str(n), **k}


def test_tidy_closes_used_and_old_but_not_fresh_or_scheduled():
    posts = [draft(1, days=2), draft(2, "唐揚げ弁当", days=8), draft(3, "鮭弁当", days=2),
             draft(4, "鮭弁当", days=9, status="scheduled"),
             draft(5, "鮭弁当", days=9, reopened_at=(NOW - dt.timedelta(days=1)).isoformat()),
             app_post(7, "エビマヨ美味しい", days=1)]
    got = {r["issue_number"]: s for r, s, _ in appsync.tidy_plan(posts, load_config(), NOW)}
    assert got == {1: "used_app", 2: "expired"}


# ---- 通知
def test_alert_key_ignores_changing_numbers():
    a = "💤 #16 エビマヨ弁当 が 4 日間確認待ちのままです（7日で…）"
    assert board.alert_key(a) == board.alert_key(a.replace("4 日間", "12 日間"))
    assert board.alert_key(a) != board.alert_key(a.replace("#16", "#17"))


def test_good_news_is_told_once():
    posts = [app_post(i, "a", reach=120, days=20 - i) for i in range(5)] + [app_post(9, "b", reach=6449, comments=1)]
    st = {}
    first = board.good_news(posts, st)
    assert len(first) == 2 and "6,449" in first[0]
    assert board.good_news(posts, st) == []
    posts[-1]["metrics"]["comments"] = 2
    assert len(board.good_news(posts, st)) == 1


def test_digest_counts_app_posts():
    mon = dt.datetime(2026, 12, 28, 8, tzinfo=JST)
    text = board.week_digest([app_post(1, "a", days=1, avg_watch_s=12.0)], mon)
    assert "投稿：1件（アプリから 1・自動 0" in text and "12.0秒" in text


# ---- キャプション
def test_strip_list_removes_duplicate_dishes():
    text = "在宅の旦那さんへ、エビマヨ弁当\n☆白ご飯\n☆エビマヨ\n\nぷりぷりエビマヨだよ🍱"
    assert caption.strip_list(text) == "ぷりぷりエビマヨだよ🍱"
    assert caption.strip_list("朝が寒い\n起きれない") == "朝が寒い\n起きれない"


def test_style_is_learned_from_app_posts():
    posts = [app_post(i, f"寒いね{i}\n\n#わっぱ弁当 #お弁当記録 #旦那弁当 #その{i}") for i in range(4)]
    assert set(caption.usual_tags(posts)) == {"#わっぱ弁当", "#お弁当記録", "#旦那弁当"}
    assert caption.writes_list(posts) is False and caption.writes_list(posts[:2]) is None


def test_build_follows_style(monkeypatch):
    monkeypatch.setattr(caption, "call_tool", lambda *a, **k: {
        "comment": "エビマヨ弁当\n☆白ご飯\n\n寒いね❄️", "hashtags": ["#エビマヨ弁当", "#わっぱ弁当", "#a", "#b", "#c"]})
    an = {"title": "エビマヨ弁当", "dishes": [{"name": "白ご飯"}, {"name": "エビマヨ"}]}
    cfg = load_config()
    listed = caption.build(an, "", {}, {}, cfg)
    assert listed.count("☆白ご飯") == 1 and len(caption.hashtags_of(listed)) <= 5
    short = caption.build(an, "", {}, {"caption_style": {"dish_list": False, "usual_tags": ["#旦那弁当"]}}, cfg)
    assert "☆" not in short and short.startswith("寒いね") and "#旦那弁当" in short


# ---- 投稿（二重に出さない）
class PublishIG:
    log: list = []
    fail_reel = True

    def __init__(self, *a):
        pass

    def publish_carousel(self, *a, **k):
        self.log.append("carousel")
        return {"id": "c1", "permalink": "https://x/c1"}

    def publish_reel(self, *a, **k):
        if PublishIG.fail_reel:
            raise TimeoutError("動画の処理が終わらない")
        self.log.append("reel")
        return {"id": "r1", "permalink": "https://x/r1"}

    def account(self):
        return {"followers_count": 4}


def test_both_does_not_repost_carousel_on_retry(monkeypatch):
    PublishIG.log, PublishIG.fail_reel = [], True
    monkeypatch.setattr(instagram, "IG", PublishIG)
    for name in ("comment", "set_labels", "update_issue"):
        monkeypatch.setattr(github_api, name, lambda *a, **k: None)
    monkeypatch.setattr(github_api, "get_issue", lambda n: {"body": ""})
    rec = {"issue_number": 1, "caption": "a #b", "image_urls": ["u1", "u2"], "video_url": "v", "variant": {"format": "both"}}
    with pytest.raises(TimeoutError):
        post.publish(rec, load_config())
    PublishIG.fail_reel = False
    post.publish(rec, load_config())
    assert PublishIG.log == ["carousel", "reel"] and rec["status"] == "posted"


def test_published_post_is_not_an_error_when_link_lookup_fails(monkeypatch):
    ig = instagram.IG.__new__(instagram.IG)
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)

    def boom(*a, **k):
        raise RuntimeError("一時的なエラー")
    ig.get = boom
    assert ig._published("m1") == {"id": "m1"}


# ---- 予約・案・実験
def test_next_slot_is_a_free_weekday():
    t = approve.next_slot([], load_config(), "12:00")
    assert t.weekday() < 5 and (t.hour, t.minute) == (12, 0) and t > dt.datetime.now(JST)
    assert approve.next_slot([{"posted_at": t.isoformat()}], load_config(), "12:00").date() > t.date()


@pytest.mark.parametrize("text,want", [("下書き作って", "make"), ("リールで出して", "make"), ("これは使わない", "skip"),
                                       ("もっと短く", "again"), ("クリスマスっぽく", "again")])
def test_idea_action(text, want):
    assert approve.idea_action(text) == want


def test_support_mode_makes_ideas_unless_asked():
    cfg = load_config()
    cfg["posting"]["mode"] = "support"
    assert not post.wants_draft({"description": "旦那が喜んだ"}, cfg)
    assert post.wants_draft({"description": "下書き お願い"}, cfg)
    cfg["posting"]["mode"] = "auto"
    assert post.wants_draft({}, cfg)


def test_idea_body_has_checkboxes_the_bot_reads():
    b = post.idea_body({"title": "鮭弁当", "ideas": {"ideas": ["a", "b", "c"], "hashtags": ["#x"], "shot_tip": "湯気"},
                        "drive_name": "IMG.HEIC", "drive_file_id": "f"})
    assert "<!-- quick:make -->" in b and "<!-- quick:skip -->" in b and "make" in approve.QUICK


def test_experiments_stop_and_ignore_app_posts():
    cfg = load_config()
    cfg["experiment"]["enabled"] = False
    p = app_post(1, "a")
    p["snapshots"] = {"72": {"reach": 6449, "likes": 22}, "24": {"reach": 6000}}
    ev = stats.evaluate([p], cfg)
    assert ev["paused"] and ev["n_posts"] == 0
    v = strategy.choose_variant(cfg, ev, random.Random(0), posts=[])
    assert v["format"] == "reel" and v["cta"] == "none"


# ---- 手書きの配置
def test_labels_do_not_overlap_each_other_or_food():
    bento, W, H = (200, 250, 880, 1130), 1080, 1350
    names = ["白ご飯", "エビマヨ", "レタス", "卵焼き", "ウインナー", "豆苗とちくわ", "ミニトマト"]
    xy = [(540, 380), (540, 540), (710, 620), (380, 720), (670, 870), (330, 930), (620, 1000)]
    seen = {}
    real = annotate._search

    def spy(items, *a, **k):
        r = real(items, *a, **k)
        seen.setdefault("all", []).append([dict(i) for i in items])
        return r
    annotate._search = spy
    try:
        out = annotate.render(Image.new("RGB", (W, H), (90, 80, 70)), "エビマヨ弁当",
                              [{"name": n, "px": x, "py": y} for n, (x, y) in zip(names, xy)], bento,
                              {"pen": "marker", "title_style": "plain"}, seed=3)
    finally:
        annotate._search = real
    assert out.size == (W, H)

    def clash(items):
        b = [annotate._box(i) for i in items]
        return sum(annotate._overlap(b[i], b[j]) for i in range(len(b)) for j in range(i)) \
            + sum(annotate._on_food(x, bento) for x in b)
    assert min(clash(i) for i in seen["all"]) == 0


# ---- 運用ボード
def test_board_issue_survives_temporary_errors(monkeypatch):
    import requests
    calls = []

    def get_issue(n):
        calls.append(n)
        if len(calls) == 1:
            raise requests.ConnectionError("一時的")
        return {"state": "open"}
    monkeypatch.setattr(github_api, "get_issue", get_issue)
    monkeypatch.setattr(github_api, "create_issue", lambda *a: pytest.fail("作り直してはいけない"))
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    assert board.find_or_create({"issue": 8}) == 8
    monkeypatch.setattr(github_api, "get_issue", lambda n: (_ for _ in ()).throw(requests.ConnectionError("落ちている")))
    with pytest.raises(requests.ConnectionError):
        board.find_or_create({"issue": 8})


def test_week_numbers_do_not_invent_zero(monkeypatch):
    day = dt.date(2026, 12, 23)
    rows = [{"date": (day - dt.timedelta(days=i)).isoformat(), "reach": 10, "followers": 4 if i < 3 else 2} for i in range(1, 8)]
    monkeypatch.setattr(analyze, "load_json", lambda *a: rows)
    w = analyze.week_numbers(day)["this_week"]
    assert w["reach"] == 70 and w["followers_change"] == 2 and "follows_and_unfollows" not in w

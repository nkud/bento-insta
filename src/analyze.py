"""集めた指標を分析して、①レポート（HTML/Markdown）②次回以降の方針 strategy.json を作る。

スコア = (いいね + 保存×2 + シェア×2 + コメント×3) ÷ リーチ × 100
  → フォロワーが増えても公平に比べられるよう、リーチあたりで評価します。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import statistics as st
import sys
from collections import defaultdict

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from common import DATA, POSTS_FILE, STRATEGY_FILE, load_config, load_json, now_jst, save_json  # noqa: E402
import stats  # noqa: E402

WEEK = "月火水木金土日"
MAIN_JA = {"meat": "肉", "fish": "魚", "egg": "卵", "tofu_veg": "豆腐・野菜", "rice_dish": "ご飯もの",
           "noodle": "麺", "other": "その他"}
TONE_JA = {"brown": "茶色", "colorful": "カラフル", "green": "緑多め", "white": "白っぽい", "other": "その他"}
DIM_JA = {"title_style": "タイトルの書き方", "pen": "ペンの太さ", "caption_length": "コメントの長さ",
          "hashtag_count": "ハッシュタグ数", "main": "主菜", "tone": "色味", "dish_count": "品数",
          "weekday": "曜日", "hour": "投稿時間帯"}
ARM_JA = {"kakko": "＼〇〇弁当／", "plain": "〇〇弁当", "date": "日付＋〇〇弁当",
          "marker": "マーカー", "thin": "細ペン", "short": "短め", "long": "長め"}


def _num(v):
    return float(v) if isinstance(v, (int, float)) else 0.0


def _band(h: int) -> str:
    """件数が少ないうちは1時間単位だとバラつくので、時間帯でまとめる。"""
    for lo, hi, name in ((5, 9, "朝 5-9時"), (10, 13, "昼 10-13時"), (14, 17, "夕方 14-17時"), (18, 21, "夜 18-21時")):
        if lo <= h <= hi:
            return name
    return "深夜 22-4時"


def post_view(p: dict) -> dict:
    m = p.get("snapshots", {}).get("72") or p["metrics"]
    reach = _num(m.get("reach"))
    likes, saved, shares, com = (_num(m.get(k)) for k in ("likes", "saved", "shares", "comments"))
    score = (likes + 2 * saved + 2 * shares + 3 * com) / reach * 100 if reach else 0.0
    t = dt.datetime.fromisoformat(p["posted_at"])
    a = p.get("analysis", {})
    n = len(a.get("dishes", []))
    return {
        "id": p["ig_media_id"], "title": p.get("title", ""), "permalink": p.get("permalink"),
        "posted_at": t, "likes": likes, "saved": saved, "comments": com, "shares": shares,
        "reach": reach, "score": round(score, 2), "caption": p.get("caption", ""),
        "hashtags": p.get("hashtags", []),
        "groups": {**{k: str(v) for k, v in p.get("variant", {}).items()},
                   "source": "アプリ" if p.get("source") == "app" else "自動",
                   # 料理の中身は、写真を読み取った投稿だけで比べる
                   **({"main": a.get("main", "other"), "tone": a.get("tone", "other"),
                       "dish_count": "3品以下" if n <= 3 else ("4〜5品" if n <= 5 else "6品以上")} if n else {}),
                   "weekday": WEEK[t.weekday()], "hour": _band(t.hour)},
    }


def group_stats(views: list[dict]) -> dict:
    g = defaultdict(lambda: defaultdict(list))
    for v in views:
        for dim, arm in v["groups"].items():
            g[dim][arm].append(v)
    out = {}
    for dim, arms in g.items():
        out[dim] = {arm: {"n": len(vs), "mean": round(st.mean(x["score"] for x in vs), 2),
                          "likes_mean": round(st.mean(x["likes"] for x in vs), 1)}
                    for arm, vs in arms.items()}
    return out


def hashtag_stats(views, min_uses=3):
    g = defaultdict(list)
    for v in views:
        for t in v["hashtags"]:
            g[t].append(v["score"])
    base = st.mean(v["score"] for v in views) if views else 0
    rows = [{"tag": t, "n": len(s), "mean": round(st.mean(s), 2), "lift": round(st.mean(s) - base, 2)}
            for t, s in g.items() if len(s) >= min_uses]
    return sorted(rows, key=lambda r: -r["lift"])


# ------------------------------------------------------------------ Claude による考察
TOOL = {
    "name": "report_insights",
    "description": "投稿データから分かったことと次回への方針",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "全体の傾向を3〜4文で"},
            "findings": {"type": "array", "items": {"type": "string"}, "description": "根拠つきの発見 3〜6個"},
            "caption_tips": {"type": "array", "items": {"type": "string"},
                             "description": "次のキャプション生成に渡す具体的な指示 2〜5個"},
            "recommended_hashtags": {"type": "array", "items": {"type": "string"}},
            "avoid_hashtags": {"type": "array", "items": {"type": "string"}},
            "content_ideas": {"type": "array", "items": {"type": "string"},
                              "description": "次に作ると伸びそうなお弁当・撮り方のアイデア 2〜4個"},
            "best_posting_hours": {"type": "array", "items": {"type": "integer"},
                                   "description": "データ上よさそうな投稿時刻（JST, 3〜6個）。根拠が弱ければ空"},
            "vs_last_week": {"type": "string", "description": "先週と比べてどう変わったか1〜2文（数字つき）。比べられなければその旨"},
            "last_actions_review": {"type": "string",
                                    "description": "前回の『今週やること』がどうなったか1〜2文。前回がなければ空"},
            "actions": {"type": "array", "description": "今週やること3つ（多くても4つ）。誰がやるかつき",
                        "items": {"type": "object", "properties": {
                            "who": {"type": "string", "enum": ["奥さん", "Naoki", "自動"]},
                            "what": {"type": "string", "description": "具体的な行動（1文）"},
                            "why": {"type": "string", "description": "理由（1文、根拠の数字や調べたこと）"}},
                            "required": ["who", "what", "why"]}},
        },
        "required": ["summary", "findings", "caption_tips", "recommended_hashtags", "avoid_hashtags",
                     "content_ideas", "best_posting_hours", "vs_last_week", "last_actions_review", "actions"],
    },
}


def week_numbers(today) -> dict:
    """アカウント全体の数字を、直近7日と、その前の7日で合計する。"""
    rows = {r["date"]: r for r in load_json(DATA / "account_daily.json", [])}
    keys = ("reach", "reach_non_follower", "reach_follower", "views", "profile_views", "accounts_engaged",
            "follows_and_unfollows_follower_gains", "follows_and_unfollows")

    def tot(days):
        got = [rows[d] for d in days if d in rows]
        if not got:
            return None
        out = {"days": len(got)}
        for k in keys:                     # 取れていない指標は 0 にせず、載せない
            vals = [r[k] for r in got if isinstance(r.get(k), (int, float))]
            if vals:
                out[k] = sum(vals)
        f = [r["followers"] for r in got if isinstance(r.get("followers"), (int, float))]
        if f:                              # days は新しい順
            out["followers_end"], out["followers_change"] = f[0], f[0] - f[-1]
        return out
    this = [(today - dt.timedelta(days=i)).isoformat() for i in range(1, 8)]
    prev = [(today - dt.timedelta(days=i)).isoformat() for i in range(8, 15)]
    return {"this_week": tot(this), "last_week": tot(prev)}


def posts_per_week(posts: list) -> dict:
    """直近7日とその前の7日の投稿数（アプリからと自動の内訳）。"""
    now = now_jst()
    out = {"this_week": {"アプリ": 0, "自動": 0}, "last_week": {"アプリ": 0, "自動": 0}}
    for p in posts:
        if p.get("status") != "posted" or not p.get("posted_at"):
            continue
        d = (now - dt.datetime.fromisoformat(p["posted_at"])).total_seconds() / 86400
        k = "this_week" if d < 7 else ("last_week" if d < 14 else None)
        if k:
            out[k]["アプリ" if p.get("source") == "app" else "自動"] += 1
    return out


def llm_insights(views, groups, tags, model, ev=None, posts=None, old=None, cfg=None) -> dict:
    from llm import call_tool
    posts = posts or []
    cfg = cfg or {}
    base = set((cfg.get("caption") or {}).get("base_hashtags") or [])
    recent = sorted((p for p in posts if p.get("status") == "posted" and not p.get("ig_missing")),
                    key=lambda p: p.get("posted_at") or "")[-10:]
    brief = [{"title": p.get("title"), "posted": (p.get("posted_at") or "")[:16],
              "format": (p.get("variant") or {}).get("format", "carousel"),
              "reach": (p.get("metrics") or {}).get("reach"), "views": (p.get("metrics") or {}).get("views"),
              "likes": (p.get("metrics") or {}).get("likes"), "saved": (p.get("metrics") or {}).get("saved"),
              "comments": (p.get("metrics") or {}).get("comments"),
              "avg_watch_s": (p.get("metrics") or {}).get("avg_watch_s"),
              "posted_by": "奥さんがアプリから投稿" if p.get("source") == "app" else "自動（写真2枚から作った8秒の動画など）",
              "caption_head": (p.get("caption") or "")[:80],
              "hashtags": p.get("hashtags"), "edited_by_human": bool(p.get("caption_edited"))} for p in recent]
    prev = (old or {}).get("insights") or {}
    payload = {
        "stage": {"paused": (ev or {}).get("paused"), "recent_median_reach": (ev or {}).get("recent_median_reach"),
                  "phase": (cfg.get("experiment") or {}).get("phase"),
                  "pause_until_reach": (cfg.get("experiment") or {}).get("pause_until_reach")},
        "account_weeks": week_numbers(now_jst().date()),
        "posts_per_week": posts_per_week(posts),
        "recent_posts": brief,
        "experiments": {d: {"status": e.get("status"), "why": e.get("why")} for d, e in ((ev or {}).get("experiments") or {}).items()},
        "groups": groups if not (ev or {}).get("paused") else "（データが少ないので省略）",
        "previous_actions": prev.get("actions"), "previous_summary": prev.get("summary"),
        "always_used_hashtags": sorted(base),
    }
    prompt = (
        "あなたは、共働き夫婦が運営するお弁当の Instagram アカウント（在宅勤務の旦那さんに奥さんが作る平日弁当）の運用アドバイザーです。"
        "下のデータを読んで、今週の考察をまとめてください。\n\n"
        "# 書き方のルール\n"
        "- 数字の言い換えや『データ不足で何も言えない』だけの文は書かない。言えることがなければ短く、その代わり行動を具体的にする。\n"
        "- 投稿の主役は、奥さんがアプリから出すリール（posted_by）。仕組みの役割はその支え（記録・振り返り・キャプション案）。"
        "奥さんの撮り方を尊重し、すでに投稿している本数（posts_per_week）を必ず確かめてから話す。投稿していないかのように書かない。\n"
        "- まず見る数字は、平均視聴秒数（avg_watch_s）と届いた人数（reach）。1本だけ大きく伸びたときは、平均ではなく中央値で話し、"
        "伸びた1本は『何が違ったか』の仮説と、次に確かめる1つの行動を書く。1件から決めつけない。\n"
        "- 届いた人数に対してフォロワーが増えていなければ、プロフィール（固定・名前・自己紹介）やシリーズ化を考える。"
        "規約違反になる自動の いいね・フォロー は勧めない。投稿時刻の固定など、効果の根拠がない指示はしない。\n"
        "- previous_summary と previous_actions は、12/22 まではアプリの投稿を数えずに書かれていて、投稿数などが間違っていることがある。\n"
        "- actions は3つ（多くても4つ）。who は 奥さん / Naoki / 自動 のどれか。奥さんの手間は1日10分以内に収める。\n"
        "- vs_last_week は account_weeks の this_week と last_week を比べて書く（reach_non_follower＝フォロワー以外に届いた数、followers_end＝いまのフォロワー数、followers_change＝その週の増減。載っていない項目には触れない）。\n"
        "- last_actions_review は previous_actions がどうだったかを、データから分かる範囲で書く。\n"
        "- recommended_hashtags には always_used_hashtags を入れない。今のお弁当に合う、具体的で使われていそうな日本語のタグを3〜6個。\n"
        "- experiments の status が decided 以外の軸について、勝ち負けを断定しない。\n\n"
        + json.dumps(payload, ensure_ascii=False, default=str))
    out = call_tool(model, TOOL, prompt, max_tokens=3500)
    out["recommended_hashtags"] = [t for t in out.get("recommended_hashtags", []) if t not in base]
    out["generated_at"] = now_jst().isoformat()
    return out


STYLE_TOOL = {
    "name": "caption_style",
    "description": "奥さんが実際に投稿したキャプションから分かる、書き方の好み",
    "input_schema": {"type": "object", "properties": {
        "rules": {"type": "array", "items": {"type": "string"},
                  "description": "次のキャプション生成で守る具体的なルール 3〜7個（長さ、語尾、絵文字、入れる・入れない内容、タグ数など）"},
        "comment_examples": {"type": "array", "items": {"type": "string"},
                             "description": "お手本にする本文（おかずの☆リストとタグは除いた一言部分）を実際の投稿から2〜3個そのまま"},
    }, "required": ["rules", "comment_examples"]},
}


def learn_from_app(posts: list, model: str, old: dict) -> dict | None:
    """奥さんがアプリで自分で書いたキャプションから好みを学ぶ（3件たまったらこちらを使う）。"""
    import caption
    from llm import call_tool
    app = sorted((p for p in posts if p.get("source") == "app" and (p.get("caption") or "").strip()),
                 key=lambda p: p.get("posted_at") or "")
    if len(app) < 3:
        return None
    key = "app:" + ",".join(str(p.get("ig_media_id")) for p in app[-12:])
    if (old.get("caption_style") or {}).get("key") == key:
        return old["caption_style"]
    data = [{"caption": p["caption"][:500], "reach": (p.get("metrics") or {}).get("reach"),
             "avg_watch_s": (p.get("metrics") or {}).get("avg_watch_s")} for p in app[-12:]]
    out = call_tool(model, STYLE_TOOL,
                    "お弁当の Instagram で、奥さんがアプリで自分で書いて投稿したキャプションです。書き方の好み（長さ、語尾、改行、"
                    "絵文字、書く内容と書かない内容、タグの付け方）をまとめてください。実際に見られる特徴だけを書き、"
                    "一般論やおすすめは書かないでください。反応の数は参考で、件数が少ないので『こう書くと伸びる』とは書かないでください。"
                    "comment_examples には、タグを除いた本文をそのまま入れてください。\n\n"
                    + json.dumps(data, ensure_ascii=False), max_tokens=1500)
    return {**out, "key": key, "source": "app", "from_posts": len(app[-12:]),
            "usual_tags": caption.usual_tags(posts), "dish_list": caption.writes_list(posts),
            "updated_at": now_jst().isoformat()}


def learn_style(posts: list, model: str, old: dict) -> dict | None:
    """生成したキャプションと、奥さんが直して実際に投稿したキャプションの違いから好みを学ぶ。"""
    from llm import call_tool
    from_app = learn_from_app(posts, model, old)
    if from_app:
        return from_app
    pairs = [{"generated": p.get("caption", "")[:600], "posted": p.get("caption_posted", "")[:600]}
             for p in posts if p.get("status") == "posted" and p.get("caption_posted") and p.get("source") != "app"]
    if len(pairs) < 3:
        return old.get("caption_style")
    key = str(len(pairs)) + ":" + str(sum(len(x["posted"]) for x in pairs))
    if (old.get("caption_style") or {}).get("key") == key:
        return old["caption_style"]                 # 新しい投稿がなければ作り直さない
    prompt = ("お弁当の Instagram で、AI が作ったキャプション（generated）を奥さんが直して投稿しました（posted）。"
              "直し方の傾向から、奥さんの書き方の好みをまとめてください。直していない投稿は、その書き方で良いという意味です。"
              "2枚目の画像の説明や作業の話は書かない、というルールも必ず入れてください。\n\n"
              + json.dumps(pairs[-12:], ensure_ascii=False))
    out = call_tool(model, STYLE_TOOL, prompt, max_tokens=1500)
    edited = sum(1 for p in posts if p.get("status") == "posted" and p.get("caption_edited"))
    total = sum(1 for p in posts if p.get("status") == "posted")
    return {**out, "key": key, "edited": edited, "total": total, "updated_at": now_jst().isoformat()}


# ------------------------------------------------------------------ 実行ログ用の要約（Actions の画面に出す）
def render_md(views, ins, active) -> str:
    lines = [f"## お弁当インスタ レポート（{now_jst():%Y/%m/%d}）", f"- 集計対象: {len(views)} 件",
             f"- 反映状態: {'学習中' if active else 'データ収集中'}"]
    if views:
        lines.append(f"- 平均いいね {st.mean(v['likes'] for v in views):.1f} / 平均スコア {st.mean(v['score'] for v in views):.2f}")
    if ins:
        lines += ["", "### 考察", ins["summary"], "", *[f"- {f}" for f in ins["findings"]],
                  "", "### 次に試すこと", *[f"- {c}" for c in ins["content_ideas"]]]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    posts = load_json(POSTS_FILE, [])
    now = now_jst()
    mature = cfg["analysis"]["mature_hours"]
    views = [post_view(p) for p in posts
             if p.get("status") == "posted" and p.get("metrics") and not p.get("ig_missing")
             and isinstance((p.get("snapshots", {}).get("72") or p["metrics"]).get("reach"), (int, float))
             and (now - dt.datetime.fromisoformat(p["posted_at"])).total_seconds() / 3600 >= mature]
    groups = group_stats(views)
    tags = hashtag_stats(views)

    old = load_json(STRATEGY_FILE, {})
    ev = stats.evaluate(posts, cfg, old)
    active = any(e["status"] == "decided" for e in ev["experiments"].values())
    ins = old.get("insights")
    if views and len(views) >= 3 and not args.no_llm and (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")):
        ins = llm_insights(views, groups, tags, cfg["claude"]["model"], ev, posts=posts, old=old, cfg=cfg)
    style = old.get("caption_style")
    if not args.no_llm and (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")):
        try:
            style = learn_style(posts, cfg["claude"]["model"], old)
        except Exception as e:  # noqa: BLE001
            print(f"書き方の好みを更新できませんでした: {e}")

    strategy = {
        "updated_at": now.isoformat(), "n_posts": len(views), "learning_active": active,
        "experiments": ev["experiments"], "prior_rate": ev["prior_rate"],
        "paused": ev.get("paused", False), "recent_median_reach": ev.get("recent_median_reach"),
        "groups": groups, "hashtags": tags[:40], "insights": ins, "caption_style": style,
    }
    save_json(STRATEGY_FILE, strategy)
    # 以前の report.html / report.md は廃止（ダッシュボードと運用ボードの週次まとめに統合）
    md = render_md(views, ins, active)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(md + "\n")
    print(md)


if __name__ == "__main__":
    main()

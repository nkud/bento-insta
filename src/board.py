"""固定 Issue「📋 予定と運用の状態」を更新する。

- 予約の予定、確認待ちの下書き、最近の投稿（リーチ・保存）、運用の状態を1枚にまとめる
- 異常（予約の遅れ・処理の失敗・トークン切れ・長く放置の下書き）が新しく出たらコメントで知らせる
  （本文の書き換えだけだと通知が飛ばないため）
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import time

import requests

import github_api as gh
from common import ACCOUNT_FILE, DATA, POSTS_FILE, STRATEGY_FILE, env, load_config, load_json, now_jst, save_json

BOARD_FILE = DATA / "board.json"
LABEL = "運用ボード"
WD = "月火水木金土日"


def _fmt(t: str | None) -> str:
    if not t:
        return "—"
    d = dt.datetime.fromisoformat(t)
    return f"{d.month}/{d.day}({WD[d.weekday()]}) {d:%H:%M}"


def _link(p: dict) -> str:
    return f"#{p['issue_number']}" if p.get("issue_number") else "—"


def check_token(cfg: dict) -> str | None:
    """Instagram トークンが使えるか、統計の権限があるか。問題があれば説明を返す。"""
    try:
        from instagram import IG
        ig = IG(cfg["instagram"]["graph_version"], cfg["instagram"].get("host", "graph.facebook.com"))
        ig.account()
    except Exception as e:  # noqa: BLE001
        return f"Instagram のトークンが使えません（期限切れ・権限の取り消しなど）: {str(e)[:160]}"
    return None


def failed_runs(hours: int = 24) -> list[dict]:
    """直近の失敗した実行。"""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        r = requests.get(f"{gh.API}/repos/{gh._repo()}/actions/runs", headers=gh._h(), timeout=30,
                         params={"status": "failure", "created": f">={since}", "per_page": 20})
        r.raise_for_status()
        return [{"name": x["name"], "url": x["html_url"], "at": x["created_at"]} for x in r.json()["workflow_runs"]]
    except Exception:  # noqa: BLE001
        return []


def alerts(posts: list, cfg: dict) -> list[str]:
    now = now_jst()
    out = []
    for p in posts:
        if p.get("status") == "scheduled" and p.get("scheduled_at"):
            late = (now - dt.datetime.fromisoformat(p["scheduled_at"])).total_seconds() / 60
            if late > 15:
                out.append(f"⏰ {_link(p)} {p.get('title')} の予約（{_fmt(p['scheduled_at'])}）が {int(late)} 分過ぎても投稿されていません")
        if p.get("status") == "posted" and (p.get("delay_min") or 0) > 15 and p.get("posted_at") \
                and now - dt.datetime.fromisoformat(p["posted_at"]) < dt.timedelta(days=2):
            out.append(f"🐢 {_link(p)} {p.get('title')} は予約より {int(p['delay_min'])} 分遅れて投稿されました")
        if p.get("status") == "failed":
            out.append(f"⚠️ 写真 {p.get('drive_name')} の下書き作成に失敗しています: {str(p.get('error'))[:120]}")
        if p.get("status") == "not_bento":
            out.append(f"🤔 写真 {p.get('drive_name')} はお弁当以外と判定したので、下書きを作っていません。"
                       "お弁当なら、Drive でその写真の「説明」に『弁当』と書いてください（次の実行で作ります）")
        if p.get("status") == "draft" and p.get("drive_created"):
            age = now - dt.datetime.fromisoformat(p["drive_created"].replace("Z", "+00:00"))
            if age > dt.timedelta(days=4):
                out.append(f"💤 {_link(p)} {p.get('title')} が {age.days} 日間確認待ちのままです（7日で自動で閉じます）")
    # 成果の異常：届いていない・フォロワーが増えない（仕組みが動いていても気づけるように）
    done = sorted((p for p in posts if p.get("status") == "posted" and not p.get("ig_missing")
                   and isinstance(((p.get("snapshots") or {}).get("24") or {}).get("reach"), (int, float))),
                  key=lambda p: p.get("posted_at") or "")[-5:]
    if len(done) >= 5 and all(p["snapshots"]["24"]["reach"] <= 1 for p in done):
        out.append("📉 直近5件の投稿が、どれも1人以下にしか届いていません（投稿1日後のリーチ）。"
                   "週次まとめの『今週やること』を試してください")
    hist = [h for h in load_json(ACCOUNT_FILE, []) if h.get("followers") is not None]
    if hist:
        last = hist[-1]
        old = [h for h in hist if now - dt.datetime.fromisoformat(h["at"]) >= dt.timedelta(days=14)]
        if old and old[-1]["followers"] >= last["followers"]:
            out.append(f"🌱 2週間フォロワーが増えていません（{last['followers']}人）")
    tok = check_token(cfg)
    if tok:
        out.append("🔑 " + tok)
    for r in failed_runs():
        out.append(f"❌ 処理「{r['name']}」が失敗しました（{r['url']}）")
    return out


def alert_key(text: str) -> str:
    """同じ異常かどうかの目印。「12 日間」「35 分」のように毎回変わる数字は無視する（同じ通知を繰り返さないため）。"""
    head = re.sub(r"\d+\s*(日間|分)", "", text.split("（")[0])
    return hashlib.sha1(head.encode()).hexdigest()[:12]


def _median(xs: list) -> float:
    xs = sorted(xs)
    n = len(xs)
    return 0.0 if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2)


def good_news(posts: list, state: dict) -> list[str]:
    """伸びた投稿と、新しいコメント。見つけたら1回だけ知らせる。state を更新する。"""
    done = [p for p in posts if p.get("status") == "posted" and not p.get("ig_missing") and p.get("ig_media_id")
            and isinstance((p.get("metrics") or {}).get("reach"), (int, float))]
    done.sort(key=lambda p: p.get("posted_at") or "")
    hits, seen = set(state.get("hits") or []), dict(state.get("comments") or {})
    out = []
    for i, p in enumerate(done):
        m, pid = p["metrics"], str(p["ig_media_id"])
        link = f"[{p.get('title')}]({p.get('permalink')})"
        usual = _median([q["metrics"]["reach"] for q in done[:i][-10:]])
        if m["reach"] >= max(500, usual * 5) and pid not in hits:
            hits.add(pid)
            out.append(f"🔥 {link} が伸びています（{int(m['reach']):,}人、平均視聴 {m.get('avg_watch_s') or '—'}秒）。"
                       "プロフィールに固定して、1週間以内に同じ撮り方で別メニューを出すと、伸びた理由を確かめられます")
        n = int(m.get("comments") or 0)
        if n > int(seen.get(pid, 0)):
            out.append(f"💬 {link} にコメントが付いています（{n}件）。当日中に返事をすると、やりとりが続きやすくなります")
        seen[pid] = n
    state["hits"], state["comments"] = sorted(hits), seen
    return out


def body(posts: list, al: list[str]) -> str:
    now = now_jst()
    sched = sorted((p for p in posts if p.get("status") == "scheduled"), key=lambda p: p.get("scheduled_at") or "")
    drafts = [p for p in posts if p.get("status") in ("draft", "idea")]
    posted = sorted((p for p in posts if p.get("status") == "posted" and not p.get("ig_missing")),
                    key=lambda p: p.get("posted_at") or "", reverse=True)[:7]
    L = [f"_自動で更新しています（最終更新 {_fmt(now.isoformat())}）。異常があるとコメントでお知らせします。_", ""]
    L += ["## 🚦 運用の状態", ""]
    L += [f"- {a}" for a in al] if al else ["- ✅ 問題なし"]
    L += ["", "## ⏰ 予約", ""]
    if sched:
        L += ["| 日時 | お弁当 | Issue |", "|---|---|---|"]
        L += [f"| {_fmt(p['scheduled_at'])} | {p.get('title')} | {_link(p)} |" for p in sched]
    else:
        L += ["予約はありません。"]
    # 来週までの空き（平日で予約がない日）
    days = {dt.datetime.fromisoformat(p["scheduled_at"]).date() for p in sched}
    days |= {dt.datetime.fromisoformat(p["posted_at"]).date() for p in posted if p.get("posted_at")}
    free = [now.date() + dt.timedelta(days=i) for i in range(0, 8)]
    free = [d for d in free if d.weekday() < 5 and d not in days]
    if free and sched:
        L += ["", "空いている平日: " + "、".join(f"{d.month}/{d.day}({WD[d.weekday()]})" for d in free)]
    L += ["", "## 📝 キャプション案・下書き", ""]
    L += [f"- {_link(p)} {p.get('title')}" for p in drafts] or ["ありません。"]
    L += ["", "## 📮 最近の投稿", ""]
    if posted:
        L += ["| 投稿 | お弁当 | 届いた人数 | 平均視聴 | いいね | 保存 | コメント | 出し方 |",
              "|---|---|---:|---:|---:|---:|---:|---|"]
        for p in posted:
            m = p.get("metrics") or {}
            v = lambda k: "—" if m.get(k) is None else str(m.get(k))  # noqa: E731
            how = "アプリ" if p.get("source") == "app" else "自動"
            w = "—" if m.get("avg_watch_s") is None else f"{m['avg_watch_s']}秒"
            link = f"[{p.get('title')}]({p['permalink']})" if p.get("permalink") else p.get("title")
            L += [f"| {_fmt(p['posted_at'])} | {link} | {v('reach')} | {w} | {v('likes')} | {v('saved')} | {v('comments')} | {how} |"]
    else:
        L += ["まだありません。"]
    L += ["", "---", "アプリから出した投稿も自動で記録します。Drive に写真を入れるとキャプション案が届きます。画像つきの下書きがほしいときは、案の Issue に「下書き作って」とコメントしてください。"]
    return "\n".join(L)


def week_digest(posts: list, now: dt.datetime) -> str | None:
    """先週のまとめと今週やること（月曜に1回コメントする）。"""
    strat = load_json(STRATEGY_FILE, {})
    ins = strat.get("insights") or {}
    mon = (now - dt.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    last_mon = mon - dt.timedelta(days=7)
    wk = [p for p in posts if p.get("status") == "posted" and p.get("posted_at")
          and last_mon <= dt.datetime.fromisoformat(p["posted_at"]) < mon]
    reels = sum(1 for p in wk if (p.get("variant") or {}).get("format") == "reel")
    daily = {r["date"]: r for r in load_json(DATA / "account_daily.json", [])}

    def tot(start, key):
        vals = [daily.get((start + dt.timedelta(days=i)).date().isoformat(), {}).get(key) for i in range(7)]
        vals = [v for v in vals if isinstance(v, (int, float))]
        return sum(vals) if vals else None
    hist = [h for h in load_json(ACCOUNT_FILE, []) if h.get("followers") is not None]
    f_now = hist[-1]["followers"] if hist else None
    f_old = next((h["followers"] for h in reversed(hist) if dt.datetime.fromisoformat(h["at"]) < last_mon), None)
    fmt = lambda v: "—" if v is None else str(v)  # noqa: E731
    L = [f"## 🗓 先週のまとめ（{last_mon.month}/{last_mon.day}〜{(mon - dt.timedelta(days=1)).month}/{(mon - dt.timedelta(days=1)).day}）", ""]
    app = sum(1 for p in wk if p.get("source") == "app")
    L += [f"- 投稿：{len(wk)}件（アプリから {app}・自動 {len(wk) - app}／リール {reels}）"]
    r, rn, rp = tot(last_mon, "reach"), tot(last_mon, "reach_non_follower"), tot(last_mon - dt.timedelta(days=7), "reach")
    L += [f"- 届いた人数（アカウント全体）：{fmt(r)}人（うちフォロワー以外 {fmt(rn)}人）　前の週 {fmt(rp)}人"]
    L += [f"- プロフィールを見た人：{fmt(tot(last_mon, 'profile_views'))}人"]
    if f_now is not None:
        diff = "" if f_old is None else f"（{f_now - f_old:+d}）"
        L += [f"- フォロワー：{f_now}人{diff}"]
    best = max(wk, key=lambda p: (p.get("metrics") or {}).get("reach") or 0, default=None)
    watch = [(p.get("metrics") or {}).get("avg_watch_s") for p in wk]
    watch = [w for w in watch if isinstance(w, (int, float))]
    if watch:
        L += [f"- リールの平均視聴：{_median(watch):.1f}秒（中央値）"]
    if best and (best.get("metrics") or {}).get("reach"):
        L += [f"- 一番届いた投稿：[{best.get('title')}]({best.get('permalink')})（{best['metrics']['reach']}人）"]
    if ins.get("vs_last_week"):
        L += ["", ins["vs_last_week"]]
    if ins.get("last_actions_review"):
        L += ["", "**先週やることの振り返り：** " + ins["last_actions_review"]]
    icon = {"奥さん": "👩", "Naoki": "🧑‍💻", "自動": "🤖"}
    if ins.get("actions"):
        L += ["", "## ✅ 今週やること", ""]
        L += [f"- [ ] {icon.get(a.get('who'), '•')} **{a.get('who')}**：{a.get('what')}<br><sub>{a.get('why')}</sub>"
              for a in ins["actions"]]
    if ins.get("summary"):
        L += ["", "<details><summary>Claude の考察</summary>", "", ins["summary"], "",
              *[f"- {x}" for x in ins.get("findings", [])], "", "</details>"]
    L += ["", "_毎週月曜にお届けします。詳しくはダッシュボードへ。_"]
    return "\n".join(L)


def find_or_create(state: dict) -> int:
    n = state.get("issue")
    if n:
        # 読み取りの一時的な失敗で新しい Issue を作ってしまわないよう、「閉じている」「存在しない」と確かめたときだけ作り直す
        for i in range(3):
            try:
                if gh.get_issue(n).get("state") == "open":
                    return n
                break
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code in (404, 410):
                    break
                err = e
            except requests.RequestException as e:
                err = e
            time.sleep(3 * (i + 1))
        else:
            raise err
    n = gh.create_issue("📋 予定と運用の状態", "準備中…", [LABEL])
    state["issue"] = n
    # 固定（ピン留め）は権限によっては失敗するので、失敗しても続ける
    try:
        node = gh.get_issue(n)["node_id"]
        requests.post("https://api.github.com/graphql", headers=gh._h(), timeout=30,
                      json={"query": "mutation($id:ID!){pinIssue(input:{issueId:$id}){issue{number}}}",
                            "variables": {"id": node}})
    except Exception:  # noqa: BLE001
        pass
    return n


def main():
    cfg = load_config()
    posts = load_json(POSTS_FILE, [])
    state = load_json(BOARD_FILE, {})
    al = alerts(posts, cfg)
    n = find_or_create(state)
    gh.update_issue(n, body=body(posts, al))
    seen = set(state.get("alerted", []))
    keys = {alert_key(a): a for a in al}
    new = [a for k, a in keys.items() if k not in seen]
    if new:
        gh.comment(n, "🔔 気になることがあります\n\n" + "\n".join(f"- {a}" for a in new))
    state["alerted"] = sorted(set(keys) | (seen & set(keys)))   # 解消したものは忘れる（再発したらまた知らせる）
    news = good_news(posts, state)
    if news:
        gh.comment(n, "🎉 お知らせ\n\n" + "\n".join(f"- {x}" for x in news))
    # 週次まとめ：月曜（考察が今週できていれば）か、火曜以降でもまだならコメントする
    now = now_jst()
    week = now.strftime("%G-W%V")
    gen = ((load_json(STRATEGY_FILE, {}).get("insights") or {}).get("generated_at") or "")
    fresh = gen and dt.datetime.fromisoformat(gen) >= now - dt.timedelta(days=now.weekday(), hours=now.hour)
    if state.get("digest_week") != week and now.hour >= 7 and (fresh or now.weekday() >= 1):
        gh.comment(n, week_digest(posts, now))
        state["digest_week"] = week
        print("週次まとめをコメントしました")
    state["updated"] = now_jst().isoformat()
    state["alerts"] = al                 # ダッシュボードの「運用の状態」用
    save_json(BOARD_FILE, state)
    print(f"運用ボード #{n} を更新（異常 {len(al)} 件、新規 {len(new)} 件）")


if __name__ == "__main__":
    if not env("GITHUB_TOKEN"):
        raise SystemExit("GITHUB_TOKEN がありません")
    main()

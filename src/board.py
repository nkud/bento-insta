"""固定 Issue「📋 予定と運用の状態」を更新する。

- 予約の予定、確認待ちの下書き、最近の投稿（リーチ・保存）、運用の状態を1枚にまとめる
- 異常（予約の遅れ・処理の失敗・トークン切れ・長く放置の下書き）が新しく出たらコメントで知らせる
  （本文の書き換えだけだと通知が飛ばないため）
"""
from __future__ import annotations

import datetime as dt
import hashlib

import requests

import github_api as gh
from common import DATA, POSTS_FILE, env, load_config, load_json, now_jst, save_json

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
        if p.get("status") == "draft" and p.get("drive_created"):
            age = now - dt.datetime.fromisoformat(p["drive_created"].replace("Z", "+00:00"))
            if age > dt.timedelta(days=4):
                out.append(f"💤 {_link(p)} {p.get('title')} が {age.days} 日間確認待ちのままです")
    tok = check_token(cfg)
    if tok:
        out.append("🔑 " + tok)
    for r in failed_runs():
        out.append(f"❌ 処理「{r['name']}」が失敗しました（{r['url']}）")
    return out


def body(posts: list, al: list[str]) -> str:
    now = now_jst()
    sched = sorted((p for p in posts if p.get("status") == "scheduled"), key=lambda p: p.get("scheduled_at") or "")
    drafts = [p for p in posts if p.get("status") == "draft"]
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
    if free:
        L += ["", "空いている平日: " + "、".join(f"{d.month}/{d.day}({WD[d.weekday()]})" for d in free)]
    L += ["", "## 📝 確認待ちの下書き", ""]
    L += [f"- {_link(p)} {p.get('title')}" for p in drafts] or ["ありません。"]
    L += ["", "## 📮 最近の投稿", ""]
    if posted:
        L += ["| 投稿 | お弁当 | リーチ | いいね | 保存 | シェア | 予約とのずれ |", "|---|---|---:|---:|---:|---:|---:|"]
        for p in posted:
            m = p.get("metrics") or {}
            v = lambda k: "—" if m.get(k) is None else str(m.get(k))  # noqa: E731
            d = "—" if p.get("delay_min") is None else f"{p['delay_min']:+.0f}分"
            link = f"[{p.get('title')}]({p['permalink']})" if p.get("permalink") else p.get("title")
            L += [f"| {_fmt(p['posted_at'])} | {link} | {v('reach')} | {v('likes')} | {v('saved')} | {v('shares')} | {d} |"]
    else:
        L += ["まだありません。"]
    L += ["", "---", "下書きの操作は各 Issue に「出して」「明日7時半に」などとコメントするか、本文のチェック欄を使ってください。"]
    return "\n".join(L)


def find_or_create(state: dict) -> int:
    n = state.get("issue")
    if n:
        try:
            if gh.get_issue(n).get("state") == "open":
                return n
        except Exception:  # noqa: BLE001
            pass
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
    keys = {hashlib.sha1(a.split("（")[0].encode()).hexdigest()[:12]: a for a in al}
    new = [a for k, a in keys.items() if k not in seen]
    if new:
        gh.comment(n, "🔔 気になることがあります\n\n" + "\n".join(f"- {a}" for a in new))
    state["alerted"] = sorted(set(keys) | (seen & set(keys)))   # 解消したものは忘れる（再発したらまた知らせる）
    state["updated"] = now_jst().isoformat()
    state["alerts"] = al                 # ダッシュボードの「運用の状態」用
    save_json(BOARD_FILE, state)
    print(f"運用ボード #{n} を更新（異常 {len(al)} 件、新規 {len(new)} 件）")


if __name__ == "__main__":
    if not env("GITHUB_TOKEN"):
        raise SystemExit("GITHUB_TOKEN がありません")
    main()

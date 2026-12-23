"""パターン比較の統計（件数が少なくても振り回されない推定と、決着のルール）。

考え方
- 1投稿の成果 = 反応の重みつき合計（いいね＋保存×2＋シェア×2＋コメント×3＋フォロー×5）、
  見られた量 = リーチ。率 = 反応 ÷ リーチ。
- 各パターンの率を「ガンマ・ポアソン」の事後分布で推定する。事前分布は全体の平均率を
  リーチ PRIOR_REACH 人分の重さで置く（件数が少ないパターンは全体平均に寄る）。
- 事後分布から乱数を引いて「そのパターンが一番良い確率」を出す。
- 決着ルール：一番良い確率が DECIDE_P 以上（各パターン MIN_N 件以上）なら勝ち。
  各パターン MAX_N 件まで試しても決まらなければ「差は小さい」として平均が高い方に決めて次へ。
- 人が直した投稿（予定と違うパターンになった・キャプションを直した）は、その軸の比較から外す。
"""
from __future__ import annotations

import random
from collections import defaultdict

WEIGHTS = {"likes": 1, "saved": 2, "shares": 2, "comments": 3, "follows": 5}
CAPTION_DIMS = {"caption_length", "hashtag_count"}


def outcome(m: dict) -> tuple[float, float] | None:
    reach = m.get("reach")
    if not isinstance(reach, (int, float)):
        return None
    act = sum(w * (m.get(k) or 0) for k, w in WEIGHTS.items() if isinstance(m.get(k) or 0, (int, float)))
    return float(act), float(reach)


def usable(p: dict, dim: str) -> bool:
    """この投稿をこの軸の比較に使ってよいか（人の修正でパターンがずれていないか）。"""
    plan = p.get("variant_planned")
    if plan and str(plan.get(dim)) != str((p.get("variant") or {}).get(dim)):
        return False
    if dim in CAPTION_DIMS and p.get("caption_edited"):
        return False
    return True


def arm_stats(rows: list[tuple[str, float, float]], options: list, prior_rate: float,
              prior_reach: float, draws: int = 4000, seed: int = 0, overdispersion: float = 2.0,
              scale: float = 100) -> dict:
    """rows: (パターン, 反応, リーチ)。各パターンの推定値・90%区間・一番良い確率。

    overdispersion: 投稿ごとのばらつき（料理の魅力・その日の調子）がある分、
    データの重みを割り引く（準ポアソンの考え方）。2 なら「半分の量のデータ」として扱う。"""
    rng = random.Random(seed)
    agg = defaultdict(lambda: [0, 0.0, 0.0])
    for arm, act, reach in rows:
        a = agg[str(arm)]
        a[0] += 1
        a[1] += act
        a[2] += reach
    a0, b0 = prior_rate * prior_reach + 0.5, prior_reach + 1e-9
    post = {}
    for o in map(str, options):
        n, act, reach = agg[o]
        post[o] = (a0 + act / overdispersion, b0 + reach / overdispersion, n, act, reach)
    raw = {o: [rng.gammavariate(al, 1 / be) for _ in range(draws)] for o, (al, be, *_r) in post.items()}
    wins = defaultdict(int)
    for i in range(draws):                                    # 各パターンから独立に1つずつ引いて比べる
        wins[max(post, key=lambda o: raw[o][i])] += 1
    samples = {o: sorted(v) for o, v in raw.items()}
    out = {}
    for o, (al, be, n, act, reach) in post.items():
        s = samples[o]
        out[o] = {"n": n, "reach": reach, "actions": act,
                  "rate": round(al / be * scale, 2),                     # 100リーチあたり（reach 指標は1投稿あたり）
                  "lo": round(s[int(draws * 0.05)] * scale, 2), "hi": round(s[int(draws * 0.95)] * scale, 2),
                  "p_best": round(wins[o] / draws, 3)}
    return out


def decide(arms: dict, min_n: int, max_n: int, p_need: float) -> tuple[str, str | None, str]:
    """('active'|'decided', 勝ち, 理由)。"""
    if not arms:
        return "active", None, "まだデータがありません"
    best = max(arms, key=lambda o: arms[o]["p_best"])
    ns = [a["n"] for a in arms.values()]
    if min(ns) >= min_n and arms[best]["p_best"] >= p_need:
        return "decided", best, f"一番良い確率 {arms[best]['p_best']:.0%}"
    if min(ns) >= max_n:
        top = max(arms, key=lambda o: arms[o]["rate"])
        return "decided", top, f"各{max_n}件試しても差がはっきりしないため（差は小さい）"
    need = max(0, min_n - min(ns))
    return "active", None, (f"判定まで各パターンあと{need}件以上" if need else
                            f"一番良い確率 {arms[best]['p_best']:.0%}（{p_need:.0%} で決着）")


def evaluate(posts: list, cfg: dict, old: dict | None = None) -> dict:
    """全投稿から、軸ごとの状態（試行中・決着・順番待ち）と各パターンの推定を作る。"""
    exp = cfg["experiment"]
    old = old or {}
    posts = [p for p in posts if p.get("source") != "app"]   # アプリの投稿はパターンを割り当てていないので比べない
    rules = exp.get("rules", {})
    min_n, max_n = rules.get("min_n", 6), rules.get("max_n", 20)
    p_need, prior_reach = rules.get("decide_p", 0.95), rules.get("prior_reach", 200)
    snap = str(cfg["analysis"]["mature_hours"])          # 投稿から72時間後の数字で比べる
    views = [(p, outcome(p["snapshots"][snap])) for p in posts
             if p.get("status") == "posted" and not p.get("ig_missing") and (p.get("snapshots") or {}).get(snap)]
    views = [(p, o) for p, o in views if o]
    tot_a = sum(o[0] for _, o in views)
    tot_r = sum(o[1] for _, o in views)
    prior_rate = (tot_a / tot_r) if tot_r else 0.05
    prev = (old.get("experiments") or {})
    order = exp.get("order") or list(exp["dimensions"])
    n_active = exp.get("max_active", 2)
    out = {}
    active_count = 0
    legacy = exp.get("legacy_defaults") or {}            # 軸を追加する前の投稿の値（例: 形式はカルーセルだった）
    reach_posts = [p for p in posts if p.get("status") == "posted" and not p.get("ig_missing")
                   and isinstance(((p.get("snapshots") or {}).get(snap) or {}).get("reach"), (int, float))]
    mean_reach = (sum(p["snapshots"][snap]["reach"] for p in reach_posts) / len(reach_posts)) if reach_posts else 1.0

    def val(p, dim):
        v = (p.get("variant") or {}).get(dim)
        return str(legacy.get(dim) if v is None and dim in legacy else v)

    manual = exp.get("decided") or {}
    for dim in order:
        options = exp["dimensions"][dim]
        metric = (exp.get("metrics") or {}).get(dim, "engagement")
        if metric == "reach":
            # 形式など「どれだけ届くか」を変える軸は、1投稿あたりのリーチで比べる
            rows = [(val(p, dim), float(p["snapshots"][snap]["reach"]), 1.0) for p in reach_posts
                    if usable(p, dim) and val(p, dim) in map(str, options)]
            arms = arm_stats(rows, options, mean_reach, rules.get("prior_posts", 2),
                             overdispersion=rules.get("reach_overdispersion", 20.0), scale=1)
        else:
            rows = [(val(p, dim), o[0], o[1]) for p, o in views
                    if usable(p, dim) and val(p, dim) in map(str, options)]
            arms = arm_stats(rows, options, prior_rate, prior_reach, overdispersion=rules.get("overdispersion", 2.0))
        if dim in manual:                                       # 人が決めた軸（明らかな差が出たもの）
            out[dim] = {"status": "decided", "winner": str(manual[dim]["winner"]), "why": manual[dim].get("why", ""),
                        "arms": arms, "metric": metric}
            continue
        was = prev.get(dim, {})
        if was.get("status") == "decided":                      # 一度決まった軸はそのまま
            out[dim] = {**was, "arms": arms, "metric": metric}
            continue
        status, winner, why = decide(arms, min_n, max_n, p_need)
        if status == "decided":
            out[dim] = {"status": "decided", "winner": winner, "why": why, "arms": arms, "metric": metric}
        elif active_count < n_active:
            out[dim] = {"status": "active", "winner": None, "why": why, "arms": arms, "metric": metric}
            active_count += 1
        else:
            out[dim] = {"status": "waiting", "winner": None, "why": "順番待ち（同時に試すのは2つまで）",
                        "arms": arms, "metric": metric}
    # 届いている量が少なすぎるあいだは、パターンを比べても差は出ないので実験を止める
    pause_at = exp.get("pause_until_reach")
    recent = sorted((p for p in posts if p.get("status") == "posted" and not p.get("ig_missing")
                     and isinstance(((p.get("snapshots") or {}).get("24") or {}).get("reach"), (int, float))),
                    key=lambda p: p.get("posted_at") or "")[-5:]
    reaches = sorted(p["snapshots"]["24"]["reach"] for p in recent)
    median = reaches[len(reaches) // 2] if reaches else None
    paused = bool(pause_at) and (median is None or median < pause_at)
    off = exp.get("enabled", True) is False          # 人が止めた
    paused = paused or off
    if off:
        why = "今の反応の数では差を見分けられないので止めています。「平均視聴秒数」と「届いた人数」の変化を見ます。"
    elif paused:
        why = (f"1投稿のリーチ（投稿1日後、直近{len(reaches)}件の中央値）が {median} で、{pause_at} に届くまで実験は止めています。"
               if reaches else f"1投稿のリーチが {pause_at} に届くまで実験は止めています。")
    if paused:
        for e in out.values():
            if e["status"] != "decided":
                e.update({"status": "paused", "why": why})
    return {"experiments": out, "prior_rate": round(prior_rate * 100, 2), "n_posts": len(views),
            "paused": paused, "recent_median_reach": median}

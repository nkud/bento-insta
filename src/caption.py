"""キャプション（内容・ひとことコメント・ハッシュタグ）を Claude で作る。"""
from __future__ import annotations

import re

from llm import call_tool

TOOL = {
    "name": "write_caption",
    "description": "Instagram のお弁当投稿キャプションを返す",
    "input_schema": {
        "type": "object",
        "properties": {
            "comment": {"type": "string", "description": "ひとことコメント（本文）"},
            "hashtags": {"type": "array", "items": {"type": "string"},
                         "description": "# 付きのハッシュタグ。重複なし"},
        },
        "required": ["comment", "hashtags"],
    },
}

PROMPT = """あなたはお弁当アカウントの中の人です。下の情報から Instagram 投稿のコメントとハッシュタグを作ってください。

# 今日のお弁当
お弁当名: {title}
おかず: {dishes}
弁当箱: {box}
見どころ: {highlights}
作った人のメモ: {memo}

# 書き方
- 口調: {voice}
- コメントの長さ: {length}
- メモがあれば、その内容（エピソード）を必ず自然に入れる。メモに無い事実は作らない。\n{memo_slide}
{cta}- おかずの一覧（☆の行）やお弁当名の見出しは書かない（別に付けるため）。一言だけを書く。
- ハッシュタグは必ず含めるタグを含めてちょうど {n_tags} 個（Instagram の上限は5個）。残りは今日のおかずや内容に合う具体的なタグにする。
- 必ず含めるタグ: {base_tags}
{learned}"""

LENGTH = {
    "short": "1〜2文（40〜70文字程度）",
    "long": "3〜5文（120〜200文字程度）。作り方のちょっとしたコツや工夫を1つ入れる",
}


def _learned_block(strategy: dict) -> str:
    parts = []
    style = strategy.get("caption_style") or {}
    if style.get("rules"):
        # 奥さんが実際に投稿したキャプションから学んだ好み（いちばん優先する）
        parts.append("# 奥さんの書き方の好み（実際に投稿したキャプションから。最優先で守る）")
        parts += [f"- {r}" for r in style["rules"][:7]]
        if style.get("comment_examples"):
            parts.append("お手本（一言の部分）:")
            parts += [f"「{e}」" for e in style["comment_examples"][:3]]
    ins = strategy.get("insights") or {}
    if ins:
        tips = ins.get("caption_tips", [])[:4]
        if tips or ins.get("recommended_hashtags"):
            parts.append("# これまでの考察から（合うものだけ反映）")
            parts += [f"- {t}" for t in tips]
            if ins.get("recommended_hashtags"):
                parts.append(f"- 候補のタグ（今日のお弁当に合うものだけ）: {' '.join(ins['recommended_hashtags'][:10])}")
            if ins.get("avoid_hashtags"):
                parts.append(f"- 使わないタグ: {' '.join(ins['avoid_hashtags'][:10])}")
    return "\n".join(parts)


def _norm_tag(t: str) -> str:
    t = re.sub(r"\s+", "", t.strip())
    return t if t.startswith("#") else "#" + t


# 画像の作業やシステムの説明がキャプションに混ざるのを防ぐ（読者には意味がない）
_META = re.compile(r"[^。！!？?\n]*(2枚目|２枚目|1枚目|１枚目|手書き|画像では|画像の|タイトルは|（）|\(\)|の説明は入れず|を外して|に直し|作り直し)[^。！!？?\n]*[。！!？?]?")


def strip_meta(text: str) -> str:
    """キャプション本文から「2枚目の手書きは〜にしたよ」のような作業の説明文を取り除く。"""
    out = []
    for line in text.split("\n"):
        if line.startswith("☆") or line.startswith("#"):
            out.append(line)
            continue
        out.append(re.sub(r"\s{2,}", " ", _META.sub("", line)).strip())
    return "\n".join(out)


def strip_list(text: str) -> str:
    """一言の中に紛れこんだおかず一覧（☆の行）と、その見出しの行を取り除く。一覧は別に付けるため。"""
    lines = text.split("\n")
    bullet = [bool(re.match(r"^\s*[☆★✳]", l)) for l in lines]
    out = []
    for i, l in enumerate(lines):
        if bullet[i] or (i + 1 < len(lines) and bullet[i + 1] and l.strip()):
            continue
        out.append(l)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def usual_tags(posts: list, share: float = 0.6, top: int = 3) -> list[str]:
    """アプリの投稿で毎回のように使われているタグ。"""
    app = [set(hashtags_of(p.get("caption") or "")) for p in posts if p.get("source") == "app"][-12:]
    if len(app) < 3:
        return []
    count: dict = {}
    for tags in app:
        for t in tags:
            count[t] = count.get(t, 0) + 1
    return [t for t, c in sorted(count.items(), key=lambda x: (-x[1], x[0])) if c / len(app) >= share][:top]


def writes_list(posts: list) -> bool | None:
    """アプリの投稿に、おかずの一覧（3行以上）を書いているか。投稿が少なければ None。"""
    app = [p.get("caption") or "" for p in posts if p.get("source") == "app"][-12:]
    if len(app) < 3:
        return None
    n = sum(1 for c in app if len(re.findall(r"^\s*[☆★✳・]", c, re.M)) >= 3)
    return n * 2 >= len(app)


def base_tags(strategy: dict, cfg: dict) -> list[str]:
    learned = (strategy.get("caption_style") or {}).get("usual_tags") or []
    return [_norm_tag(t) for t in (learned or cfg["caption"]["base_hashtags"])]


IDEAS_TOOL = {
    "name": "caption_ideas",
    "description": "アプリで投稿するときに使うキャプションの案",
    "input_schema": {"type": "object", "properties": {
        "ideas": {"type": "array", "items": {"type": "string"},
                  "description": "本文の案をちょうど3つ。タグとおかず一覧は入れない。互いに切り口を変える"},
        "hashtags": {"type": "array", "items": {"type": "string"}, "description": "今日のお弁当に合う具体的なタグ 2〜3個"},
        "shot_tip": {"type": "string", "description": "このお弁当を動画で撮るときの、最初の2秒に映すとよいもの（1文・30文字以内）"}},
        "required": ["ideas", "hashtags", "shot_tip"]},
}


def ideas(analysis: dict, memo: str, strategy: dict, cfg: dict) -> dict:
    """アプリで投稿するとき用の、キャプション案3つとタグ。"""
    base = base_tags(strategy, cfg)[:3]
    out = call_tool(cfg["claude"]["model"], IDEAS_TOOL, f"""お弁当アカウントの中の人（在宅勤務の旦那さんに平日のお弁当を作る奥さん）が、Instagram アプリでリールを投稿します。
そのまま貼れるキャプションの本文を3案ください。

お弁当: {analysis['title']}
おかず: {"、".join(d["name"] for d in analysis["dishes"])}
メモ: {memo or "（なし）"}

- 1案は1〜2行、20〜60文字。口調は下の好みに合わせる
- 3案の切り口: ①今日の気持ち・季節のひとこと ②料理のひとこと ③答えやすい質問で終わる
- メモにも写真にもない事実（天気、出来事、手順）は作らない
{_learned_block(strategy)}""", max_tokens=1200)
    tags = []
    for t in base + [_norm_tag(t) for t in out.get("hashtags", [])]:
        if t not in tags and len(t) > 1:
            tags.append(t)
    return {"ideas": [strip_meta(strip_list(x.strip())) for x in out.get("ideas", [])][:3],
            "hashtags": tags[:5], "shot_tip": (out.get("shot_tip") or "").strip()}


def build(analysis: dict, memo: str, variant: dict, strategy: dict, cfg: dict) -> str:
    cap = cfg["caption"]
    n_tags = min(int(variant.get("hashtag_count", 5)), 5)
    base = base_tags(strategy, cfg)
    out = call_tool(cfg["claude"]["model"], TOOL, PROMPT.format(
            title=analysis["title"],
            dishes="、".join(d["name"] for d in analysis["dishes"]),
            box=analysis.get("box", ""),
            highlights="、".join(analysis.get("highlights", [])),
            memo=memo or "（なし）",
            voice=cap["voice"],
            length=LENGTH.get(variant.get("caption_length", "short"), LENGTH["short"]),
            n_tags=n_tags,
            base_tags=" ".join(base),
            learned=_learned_block(strategy),
            cta=("- 一言の最後に、読んだ人がコメントしたくなる短い問いかけを1つだけ入れる（例：「みなさんの定番おかずは何ですか？」"
                 "「卵焼きは甘い派？しょっぱい派？」）。今日のお弁当にちなんだ、答えやすいものにする。\n"
                 if variant.get("cta") == "question" else ""),
            memo_slide=("- 3枚目に作り置きの段取りメモの画像がある。保存したくなるよう、最後に『段取りは3枚目にメモしました』のような一言を自然に入れる。" if cfg["image"].get("memo_slide") else ""),
    ), max_tokens=1500)

    tags = []
    for t in base + [_norm_tag(t) for t in out["hashtags"]]:
        if t not in tags and len(t) > 1:
            tags.append(t)
    tags = tags[:min(max(n_tags, len(base)), 5)]   # Instagram は1投稿5個まで

    comment = strip_meta(strip_list(out["comment"].strip()))
    if (strategy.get("caption_style") or {}).get("dish_list") is False:   # 一覧を書かない書き方なら、一言だけ
        lines = [comment]
    else:
        lines = [analysis["title"]]
        lines += [f"☆{d['name']}" for d in analysis["dishes"]]
        lines += ["", comment]
    if cap.get("signature"):
        lines += ["", cap["signature"]]
    lines += ["", "\n".join(tags)]
    text = "\n".join(lines)
    return text[:2200]


def hashtags_of(caption: str) -> list[str]:
    return re.findall(r"#[^\s#]+", caption)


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
{cta}- ハッシュタグは必ず含めるタグを含めてちょうど {n_tags} 個（Instagram の上限は5個）。残りは今日のおかずや内容に合う具体的なタグにする。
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


def build(analysis: dict, memo: str, variant: dict, strategy: dict, cfg: dict) -> str:
    cap = cfg["caption"]
    n_tags = min(int(variant.get("hashtag_count", 5)), 5)
    base = [_norm_tag(t) for t in cap["base_hashtags"]]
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

    lines = [analysis["title"]]
    lines += [f"☆{d['name']}" for d in analysis["dishes"]]
    lines += ["", strip_meta(out["comment"].strip())]
    if cap.get("signature"):
        lines += ["", cap["signature"]]
    lines += ["", "\n".join(tags)]
    text = "\n".join(lines)
    return text[:2200]


def hashtags_of(caption: str) -> list[str]:
    return re.findall(r"#[^\s#]+", caption)


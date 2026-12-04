"""どのパターン（上げ方）を使うか決める。

- 試行中の軸：各パターンを均等にランダムで割り当てる（これまでの割り当て数が少ないものから）。
  勝ちパターンに寄せると偶然の差で決まってしまうので、決着までは寄せない。
- 決着した軸：勝ちパターンを使う。
- 順番待ちの軸：config の default を使う（比較に混ざらないよう固定）。
"""
from __future__ import annotations

import random
from collections import Counter

from common import POSTS_FILE, STRATEGY_FILE, load_json


def load() -> dict:
    return load_json(STRATEGY_FILE, {})


def choose_variant(cfg: dict, strategy: dict, rng: random.Random | None = None,
                   posts: list | None = None) -> dict:
    rng = rng or random.Random()
    exp = cfg["experiment"]
    states = strategy.get("experiments") or {}
    defaults = exp.get("defaults", {})
    if posts is None:
        posts = load_json(POSTS_FILE, [])
    live = [p for p in posts if p.get("status") in ("draft", "scheduled", "posted")]
    order = exp.get("order") or list(exp["dimensions"])
    n_active = exp.get("max_active", 2)
    active_dims = [d for d in order if (states.get(d) or {}).get("status") == "active"]
    if not states:                                   # 初回（まだ評価がない）は先頭から2つを試行中に
        active_dims = [d for d in order if d in exp["dimensions"]][:n_active]
    if strategy.get("paused"):
        # 実験を止めているあいだは、いまの「段階」の上げ方で全部そろえる（前後で比べるため）
        phase = (exp.get("phase") or {}).get("variant") or {}
        out = {}
        for dim, options in exp["dimensions"].items():
            st = states.get(dim) or {}
            if st.get("status") == "decided" and st.get("winner") is not None:
                out[dim] = next((o for o in options if str(o) == str(st["winner"])), options[0])
            else:
                out[dim] = phase.get(dim, defaults.get(dim, options[0]))
        return out
    variant = {}
    for dim, options in exp["dimensions"].items():
        st = states.get(dim) or {}
        if st.get("status") == "decided" and st.get("winner") is not None:
            pick = next((o for o in options if str(o) == str(st["winner"])), options[0])
        elif dim in active_dims:
            used = Counter(str((p.get("variant_planned") or p.get("variant") or {}).get(dim)) for p in live)
            low = min(used.get(str(o), 0) for o in options)
            pick = rng.choice([o for o in options if used.get(str(o), 0) == low])
        else:
            pick = defaults.get(dim, options[0])
        variant[dim] = pick
    return variant

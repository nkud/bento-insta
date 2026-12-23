"""Instagram API でカルーセル投稿・指標取得（統合ログイン / Instagram ログイン両対応）。"""
from __future__ import annotations

import json
import time

import requests

from common import env


class IG:
    def __init__(self, version: str = "v26.0", host: str = "graph.facebook.com"):
        # 統合ログインのシステムユーザートークン（EAA...）は graph.facebook.com、
        # Instagram ログインのトークン（IGAA...）は graph.instagram.com を使う
        self.token = env("IG_ACCESS_TOKEN", required=True)
        self.base = f"https://{host}/{version}"
        self.user_id = env("IG_USER_ID")
        if not self.user_id:
            if host != "graph.instagram.com":
                raise SystemExit("IG_USER_ID（Instagram のユーザーID）を Secrets に登録してください")
            self.user_id = self.get("me", fields="user_id")["user_id"]

    # ---- 低レベル
    def _check(self, r: requests.Response) -> dict:
        data = r.json()
        if r.status_code >= 400 or "error" in data:
            raise RuntimeError(f"Instagram API エラー: {data.get('error', data)}")
        return data

    def get(self, path: str, **params) -> dict:
        params["access_token"] = self.token
        return self._check(requests.get(f"{self.base}/{path}", params=params, timeout=60))

    def post(self, path: str, **params) -> dict:
        params["access_token"] = self.token
        return self._check(requests.post(f"{self.base}/{path}", data=params, timeout=120))

    # ---- 投稿
    def _wait(self, container_id: str, timeout: int = 300):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.get(container_id, fields="status_code,status")
            if st.get("status_code") == "FINISHED":
                return
            if st.get("status_code") in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"コンテナ処理失敗: {st}")
            time.sleep(5)
        raise TimeoutError("コンテナ処理がタイムアウトしました")

    def publish_carousel(self, image_urls: list[str], caption: str, collaborators: list[str] | None = None) -> dict:
        children = []
        for url in image_urls:
            c = self.post(f"{self.user_id}/media", image_url=url, is_carousel_item="true")
            self._wait(c["id"])
            children.append(c["id"])
        extra = {"collaborators": json.dumps(collaborators)} if collaborators else {}
        parent = self.post(f"{self.user_id}/media", media_type="CAROUSEL",
                           children=",".join(children), caption=caption, **extra)
        self._wait(parent["id"])
        media = self.post(f"{self.user_id}/media_publish", creation_id=parent["id"])
        return self._published(media["id"])

    def _published(self, media_id: str) -> dict:
        """公開できた投稿の情報。リンクの取得に失敗しても投稿は済んでいるので、エラーにしない（二重投稿を防ぐ）。"""
        for _ in range(3):
            try:
                return self.get(media_id, fields="id,permalink,timestamp")
            except Exception as e:  # noqa: BLE001
                print(f"投稿のリンクを取得できませんでした: {e}")
                time.sleep(3)
        return {"id": media_id}

    def reel_container(self, video_url: str, caption: str, cover_url: str | None = None,
                       audio_id: str | None = None, collaborators: list[str] | None = None,
                       audio_volume: int = 70) -> str:
        """リールの入れ物を作って、動画の処理が終わるまで待つ（まだ公開しない）。"""
        params = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true"}
        if cover_url:
            params["cover_url"] = cover_url
        if audio_id:                       # Meta の音源ライブラリの曲（動画は無音なので動画側の音量は0）
            params["audio_configuration"] = json.dumps({"audio_id": audio_id, "audio_volume": audio_volume,
                                                        "video_volume": 0})
        if collaborators:
            params["collaborators"] = json.dumps(collaborators)
        c = self.post(f"{self.user_id}/media", **params)
        self._wait(c["id"], timeout=600)
        return c["id"]

    def publish_reel(self, video_url: str, caption: str, cover_url: str | None = None,
                     audio_id: str | None = None, collaborators: list[str] | None = None) -> dict:
        cid = self.reel_container(video_url, caption, cover_url, audio_id=audio_id, collaborators=collaborators)
        media = self.post(f"{self.user_id}/media_publish", creation_id=cid)
        return self._published(media["id"])

    # ---- 音源（Meta の Sound Collection など、第三者の利用が許可された曲）
    def search_audio(self, query: str | None = None, audio_type: str = "music") -> list[dict]:
        params = {"audio_type": audio_type, "user_id": self.user_id}
        if query:
            params["search_query"] = query
        res = self.get("ig_audio", **params)
        return res.get("audio") or res.get("data") or []

    # ---- 指標
    def recent_media(self, limit: int = 50) -> list[dict]:
        """最近の投稿（アプリから出したものも含む）。"""
        return self.get(f"{self.user_id}/media", limit=limit,
                        fields="id,caption,media_type,media_product_type,permalink,timestamp,"
                               "thumbnail_url,media_url").get("data", [])

    def media_fields(self, media_id: str) -> dict:
        return self.get(media_id, fields="like_count,comments_count,timestamp,permalink")

    def media_insights(self, media_id: str,
                       metrics=("reach", "views", "saved", "shares", "likes", "comments",
                                "total_interactions", "follows", "profile_visits")) -> dict:
        def fetch(ms):
            data = self.get(f"{media_id}/insights", metric=",".join(ms))
            return {d["name"]: d["values"][0]["value"] for d in data.get("data", [])}
        try:
            return fetch(metrics)
        except RuntimeError:          # 一部の指標が非対応のときは1つずつ
            out, errs = {}, {}
            for m in metrics:
                try:
                    out.update(fetch([m]))
                except RuntimeError as e:
                    errs[m] = str(e)[:200]
            if errs:   # 取れなかった指標は理由をログに残す（黙って null にしない）
                print(f"インサイト取得できず {media_id}: " + "; ".join(f"{k}: {v}" for k, v in errs.items()))
            return out

    def account_day(self, day) -> dict:
        """アカウント全体のその日の数字（日本時間の1日）。取れない指標は入れない。

        reach / views はフォロワーかどうかの内訳つき（follow_type）。"""
        import datetime as dt
        start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone(dt.timedelta(hours=9)))
        since, until = int(start.timestamp()), int((start + dt.timedelta(days=1)).timestamp())
        out = {}
        specs = [("reach", "follow_type"), ("views", "follow_type"), ("profile_views", None),
                 ("accounts_engaged", None), ("follows_and_unfollows", "follow_type"), ("profile_links_taps", None)]
        for metric, bd in specs:
            params = {"metric": metric, "period": "day", "metric_type": "total_value", "since": since, "until": until}
            if bd:
                params["breakdown"] = bd
            try:
                d = self.get(f"{self.user_id}/insights", **params).get("data", [])
            except RuntimeError as e:
                out.setdefault("_errors", {})[metric] = str(e)[:160]
                continue
            for row in d:
                tv = row.get("total_value") or {}
                out[metric] = tv.get("value")
                for b in tv.get("breakdowns") or []:
                    for r in b.get("results") or []:
                        key = "_".join(r.get("dimension_values") or []).lower()
                        out[f"{metric}_{key}"] = r.get("value")
        return out

    def account(self) -> dict:
        return self.get(self.user_id, fields="username,followers_count,media_count")

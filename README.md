# お弁当 Instagram 自動投稿

奥さんが Instagram アプリで投稿するのを、GitHub Actions と Claude が**記録・振り返り・キャプション案**で支えます（12/23〜）。
写真から画像つきの下書きを作って自動で投稿することも、頼めばできます。

```
アプリでリールを投稿 ──→ 毎日の集計が見つけて記録（届いた人数・視聴秒数・反応）
                              ├→ 書き方の好みを学ぶ（data/strategy.json）
                              ├→ 伸びた投稿・新しいコメントを知らせる（運用ボード）
                              └→ 毎週月曜に振り返りと「今週やること」
Drive に写真を入れる ──→ Issue「✍️ キャプション案」（3案＋タグ＋最初の2秒の案）
                              └→「下書き作って」とコメント → Issue「🍱 下書き」→「出して」で自動投稿
```

## アプリで投稿するとき

- **何もしなくて大丈夫です。** 次の集計（1日1回）で自動的に記録されます
- キャプションに迷ったら、先に写真を Drive に入れると案が3つ届きます。「もっと短く」などとコメントすれば作り直します
- 案や下書きは、同じお弁当がアプリで投稿されるか、7日たつと自動で閉じます。閉じたあとでもコメントすれば、また開きます
- 写真から毎回下書きを作る動きに戻すには `config.yaml` の `posting.mode` を `auto` にします

## 自動投稿を使うとき（写真から下書きを作る）

1. Google Drive の「お弁当」フォルダに写真をアップロード（HEIC もOK）
   - エピソードを入れたいときは、写真の「説明」欄か同名の `.txt` に書く
   - 説明に『下書き』と書くと、案を飛ばしてすぐ下書きを作ります
2. キャプション案の Issue に「下書き作って」とコメントすると、「🍱 下書き：〇〇弁当」になる（写真を見つけるのは GitHub の定期実行しだいで数分〜数時間）。**ここでは投稿されません**
3. 画像とキャプションを確認して、Issue にコメント。または本文のチェック欄（ワンタップ操作）にチェック

ふつうの言葉で書けば、Claude が意図を読み取って動きます（従来の `/post` `/post 19:30` `/redo` `/skip` も使えます）。

| コメントの例 | 動き |
|---|---|
| いいね、出して | 今すぐ投稿 |
| 今夜8時に／明日の朝7時半に | 予約 |
| 最後の一文いらない／#唐揚げ を足して | キャプションを直す（「直して8時に出して」も一度にできる） |
| エビじゃなくてホタテ／文字を太くして作り直して | 画像から作り直す |
| これはやめとく | 投稿しない |
| リールで出して／カルーセルで | 投稿の形式を切り替える |
| 元の画質で／色補正して／美味しそうに | 1枚目の写真の仕上げを変える（既定は元の画質のまま） |
| 曲を変えて | リールの曲を選び直す |
| @xxx を共同投稿に | 共同投稿者にする（相手が承認すると相手のプロフィールにも載る） |
| （本文のチェック欄） | 今すぐ投稿／次の空いている平日の12:00か18:00に予約／見送り |
| 美味しそう！（指示ではない） | 何もせず、どう書けばいいか返事する |

- キャプションを直したいときは、Issue 本文の枠の中を編集（右上「…」→ Edit）。投稿時に編集後の内容が使われます
- コマンドはリポジトリの持ち主と、Settings → Collaborators で招待した人のコメントだけ受け付けます（👀 が付いたら受付済み）
- 分析で「伸びる時間帯」が分かってくると、下書きにおすすめ時刻が表示されます
- 予約は「予約の時刻合わせ」（`timer.yml`）が時刻まで待って投稿するので、時刻どおりに出ます（6時間を超える予約は待機をつなぎます）
- 固定 Issue「📋 予定と運用の状態」に、予定・確認待ち・最近の投稿・異常が自動でまとまります。予約の遅れ・処理の失敗・トークン切れ・長く放置の下書きがあると、そこにコメントが付いて通知が届きます

## 学習のしくみ

> **いまは実験を止めています**（`experiment.enabled: false`）。反応率が約0.45%なので、2倍の差を見抜くにも各41件ほど要るためです。
> 当面は「平均視聴秒数」と「届いた人数」の変化を見ます。アプリの投稿は、パターンを割り当てていないので実験の比較には入れません。

再開すると、自動投稿ごとに「上げ方」を変えて、どれが新しい人に届き、反応されるかを試します（`config.yaml` の `experiment`）。

| 試すこと（試す順） | 選択肢 |
|---|---|
| 投稿の形式 | カルーセル（写真2枚） / リール（1枚目→2枚目の8秒動画） |
| ハッシュタグ数 | 3 / 5 |
| タイトルの書き方 | `＼ 〇〇弁当 ／` / `〇〇弁当` / `11.21 〇〇弁当` |
| コメントの長さ | 短め / 長め |
| 手書き文字のペン | 太め / 細め |

- 比べる数字は、投稿から72時間後の **100リーチあたりの反応**（いいね＋保存×2＋シェア×2＋コメント×3＋フォロー×5）。
- 件数が少ないうちは全体平均に寄せて推定し、90% の範囲（幅）と「一番良い確率」を出します（`src/stats.py`）。投稿ごとのばらつきの分だけ確信度を割り引きます。
- **同時に試すのは2つまで**。試行中のあいだは各パターンを **均等にランダム** に割り当て、勝ちに寄せません（偶然の差で決まるのを防ぐため）。順番待ちの軸は固定値（`defaults`）。
- 各パターン6件以上で「一番良い確率」が95%を超えたら決着し、以後は勝ちパターンを使って次の軸へ。各20件で決まらなければ「差は小さい」として次へ進みます。
- 人が直してパターンが予定とずれた投稿、キャプションを直した投稿は、その軸の比較から外します。
- 毎週月曜に Claude がデータを読んで考察し、「キャプションのコツ」「伸びるタグ」「伸びる時間帯」「次に作ると良さそうなお弁当」をまとめます。
- 1枚目の仕上げは `config.yaml` の `image.finish`（既定は元の画質のまま。`color`＝色補正、`pop`＝色補正＋弁当箱の中を美味しそうに）。
- **1投稿のリーチ（投稿1日後、直近5件の中央値）が10に届くまでは実験を止め**、`experiment.phase` の上げ方（いまは「リール＋曲」）で全投稿をそろえます。大きな変更は phase を変えて、アカウント全体の週のリーチを前後で比べます。
- リールには Meta の音源ライブラリから曲を自動で付けます（`reel.audio`）。
- 奥さんがアプリで書いたキャプション（3件以上）から書き方の好みを学び、次の生成で最優先に守ります（`strategy.json` の `caption_style`）。
- 毎週月曜、運用ボードに「先週のまとめ（届いた人数・フォロワー外・プロフィール訪問）」と「今週やること（担当つき）」をコメントします。

運用状況と分析は claude.ai のダッシュボード（Artifact）にまとまっています。`src/export_artifact.py` が書き出したデータを、Claude の定期タスクが毎朝取り込みます。

---

## セットアップ

### 1. Instagram 側

1. Instagram アカウントを **プロアカウント（クリエイター or ビジネス）** に切り替える
2. [Meta for Developers](https://developers.facebook.com/) でアプリを作成 → ユースケースで「Instagram の API」を追加
3. 「Instagram ログインによる API 設定」で自分のアカウントを追加し、**アクセストークンを生成**
   - 権限：`instagram_business_basic` / `instagram_business_content_publish` / `instagram_business_manage_insights`
   - 自分のアカウントにだけ投稿する用途なので、アプリは開発モードのままで使えるはずです（アカウントにアプリのテスター等の役割が付いていること）
4. 統合ログイン（Unified login）の場合はビジネスポートフォリオを紐づけ、ステップ1でテンプレートから設定を作成 → ステップ2でトークン生成。システムユーザートークン（`EAA...`）は期限なし
   - Instagram ログインのトークン（`IGAA...`、60日）を使う場合は `config.yaml` の `instagram.host` を `graph.instagram.com` に

### 2. Google Drive 側

1. [Google Cloud Console](https://console.cloud.google.com/) でプロジェクトを作成し、**Google Drive API を有効化**
2. 「IAM と管理 → サービスアカウント」で作成 → 「鍵 → JSON」でダウンロード
3. Drive に「お弁当」フォルダを作り、サービスアカウントのメールアドレス（`xxx@xxx.iam.gserviceaccount.com`）に **閲覧者** で共有
4. フォルダ URL の `folders/` の後ろが **フォルダ ID**

### 3. Claude

Claude のサブスク（Pro/Max）で動かすのがおすすめです。手元で `claude setup-token` を実行し、出てきたトークンを Secrets の `CLAUDE_CODE_OAUTH_TOKEN` に入れます（API クレジット不要）。
代わりに API で動かす場合は [console.anthropic.com](https://console.anthropic.com/) でキーを発行して `ANTHROPIC_API_KEY` に。

### 4. GitHub 側

1. このフォルダを **公開リポジトリ** として push
   - Instagram API は「誰でも見られる URL の画像」しか受け付けないため、加工後の画像を `media` ブランチに置いてその URL を渡しています
   - 非公開にしたい場合：画像置き場用の公開リポジトリを別に作り、Secrets に `MEDIA_REPO`（`owner/name`）と `MEDIA_REPO_TOKEN` を追加
   - 公開リポジトリだと `data/posts.json`（キャプション・メモ・反応の数字）も見える点に注意。気になる場合は上の分離構成に
2. Settings → Actions → General → Workflow permissions を **Read and write** に
3. Settings → Secrets and variables → Actions に登録：

| Secret | 内容 |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | おすすめ。Claude のサブスク（Pro/Max）で動かすトークン。手元で `claude setup-token` を実行して発行。API クレジット不要 |
| `ANTHROPIC_API_KEY` | 代わりに Claude API（従量課金）で動かす場合のキー。上のトークンがあればそちらが優先 |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | サービスアカウントの JSON（ファイルの中身をそのまま） |
| `DRIVE_FOLDER_ID` | お弁当フォルダの ID |
| `IG_ACCESS_TOKEN` | Instagram のアクセストークン |
| `IG_USER_ID` | Instagram のユーザーID（トークン生成画面に出る `1784...` の数字） |

### 5. 動作確認

1. Drive に写真を1枚入れる
2. Actions → 「お弁当の下書きを作成・予約投稿」→ Run workflow（または15分待つ）
3. Issues に下書きが届くので、確認して `/post`

手元で試す場合：
```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...
python src/post.py --local 写真.jpg --memo "お隣さんから手羽元をもらった"
# → out/ に画像2枚とキャプション
```

## Apps Script で写真の取り込みを速くする（任意）

予約投稿は `timer.yml` が時刻どおりに出すので不要ですが、写真を上げてから下書きが届くまでを速くしたいときは、Google Apps Script のタイマーから起動します（`tools/apps-script/Code.gs`）。

1. GitHub で Fine-grained トークンを作る：Settings → Developer settings → Fine-grained tokens → Generate new token
   - Repository access: Only select repositories → `nkud/bento-insta`
   - Permissions: **Actions: Read and write**
2. https://script.google.com で新しいプロジェクトを作り、`Code.gs` の中身を貼り付けて保存
3. 歯車（プロジェクトの設定）→ スクリプト プロパティに追加
   - `GITHUB_TOKEN` … 1 のトークン
   - `FOLDER_ID` … お弁当フォルダの ID
4. 関数 `setup` を選んで実行 → 権限を許可（Drive の閲覧・外部への接続）
5. 以後、5分ごとに新しい写真と予約を確認し、毎日4時に集計を起動します。`runNow` で手動起動もできます

## カスタマイズ

- `config.yaml`
  - `caption.voice` / `signature` / `base_hashtags`：口調・毎回の署名・必ず付けるタグ
  - `experiment.dimensions`：試すパターンを増減
- 手書きの見た目：`src/annotate.py`（文字サイズ・線の太さ・影など）

## 構成

```
config.yaml               設定
src/appsync.py            アプリの投稿を見つけて記録／使われなかった下書きを閉じる
src/post.py               Drive → 解析 → キャプション案・下書きIssue／予約投稿
src/approve.py            Issue コメント（ふつうの言葉）とチェック欄の処理
src/stats.py              パターン比較の統計（幅つきの推定・決着ルール）
src/reel.py               リール用の8秒動画を作る
src/dslr.py               1枚目を美味しそうに整える
src/board.py              固定 Issue「予定と運用の状態」と異常の通知
src/vision.py             Claude で写真解析
src/annotate.py           手書き風の2枚目を作成（レイアウト・引き出し線）
src/handwriting.py        書き順データで文字を手書きする
src/caption.py            キャプション生成（学習結果を反映）
src/strategy.py           どのパターンで投稿するか選ぶ
src/metrics.py            反応の集計
src/analyze.py            分析・レポート・方針の更新
src/export_artifact.py    claude.ai のダッシュボード用データの書き出し
tests/                    自動テスト（python -m pytest -q）
data/                     投稿記録・方針（Actions が自動更新）
fonts/                    手書き風フォント よもぎ（OFL）。書き順データ KanjiVG（CC BY-SA 3.0, © Ulrich Apel）と Yusei Magic（OFL）は src/annotate.py の LETTERING を "strokes" にしたとき用
.github/workflows/        定期実行（post: 下書き・投稿 / approve: コメント / metrics: 集計 / timer: 予約の時刻合わせ / test: 自動テスト）
```

## 注意

- GitHub Actions の定期実行は混雑時に数分〜数十分遅れることがあります
- Instagram の投稿上限は24時間で50件（カルーセルは1件扱い）
- 下書き作成に失敗した写真は最大3回まで再挑戦し、それでもダメなら `data/posts.json` の `error` に理由が残ります

# インフラ構成

本番は Oracle Cloud の VM 1 台で 24 時間動かし、配備の一式は `deploy/` にある。手元の Mac での起動（`scripts/play.sh`）は、本番が止まっているときの予備で、本番が動いている間は起動を断る。手順は [deploy/setup.md](../deploy/setup.md)（VM の設定・作り直した後の確認・定期点検）、[deploy/human-steps.md](../deploy/human-steps.md)（画面操作と現在の値）、[README](../README.md)（Mac）。

## 結論

| | 構成 | 費用 |
|---|---|---|
| 本番 | Oracle Cloud の A1 1 台（`https://insidergame.fyi`）。Caddy と systemd。`deploy/` の一式で配備する。アカウントは Pay As You Go で、無料枠の範囲なら請求は $0。月 $1 の予算を超えるとメールが届く | 0 円の見込み（アイドル回収への対策を持つ） |
| 予備 | 本番が止まっているときだけ手元の Mac で起動する（`scripts/play.sh`）。Tailscale Funnel で公開 | 0 円（電気代のみ） |
| 採らない | Google Cloud、AWS、スリープする無料枠 | 下記 |

どの構成でも、TypeSafe（Jev）の利用料は別にかかる。

## 本番: Oracle Cloud の 1 台

```
                  Caddy（TLS 終端、独自ドメインの 1 ホスト名）
                             │ 127.0.0.1:8080
   ┌─────────────────────────▼─────────────────────────┐   ┌─────────────────────┐
   │ insider-web.service（aiohttp 1 プロセス）           │   │ insider-bot.service │
   │   /               お題当て Web 版                   │   │   Discord ボット      │
   │   /village/…      配役ツール                       │   │   村の状態は持たない   │
   │   /api/village/…  配役ツールの API                 │   └─────────────────────┘
   │   /line/callback  LINE webhook                     │   ┌─────────────────────┐
   │   /healthz        ヘルスチェック                   │   │ insider-memfloor    │
   └───────────────────────────────────────────────────┘   │   3GB の tmpfs      │
                                                           └─────────────────────┘
```

- **VM は A1 を 1 台**（VM.Standard.A1.Flex 2 OCPU / 12GB、ap-tokyo-1、Ubuntu 24.04、ブート 50GB）。Always Free の枠（1,500 OCPU 時間／月）は A1 を 2 台並べた瞬間に超えるので、Web＋LINE と Discord の同居は好みではなく枠の帰結。
- **ホスト名は 1 つ**で、Web 版の URL と LINE の webhook を兼ねる。Cloudflare なら Proxy OFF（Caddy が直接 TLS を終端する）。
- **Caddy**（`deploy/Caddyfile`）が TLS を終端し、すべてのパスを `127.0.0.1:8080` の aiohttp へ流す。`/api/village/*` は IP ごとに 2 段で制限する: 村を作る操作（`create`、`special`、`werewords`、`text`）は **30 回／分**、全体は **300 回／分**（無認証の作成を繰り返して村の FIFO を押し出すのを遅らせる。配役ツールの画面が配布状況を 5 秒ごとに取るので、全体の枠は同じ Wi-Fi の 20 画面ぶんで、実際のブラウザでは 429 は出ない。防止はできない）。お題当てのルームも IP ごとに制限する: ルームの作成（`/api/rooms`）は **10 回／分**、WebSocket の接続（`/r/<番号>/ws`）は **120 回／分**（作成の連打とルーム番号の総当たりを遅らせる。画面は切れると 1〜10 秒の間隔で張り直すので、再起動の直後に同じ Wi-Fi の 20 人が張り直しても通す）。近さ判定のテストページの判定（`/api/near/judge`）は有料の Jev を認証なしで呼べるので **30 回／分**（[近さ判定](near.md)）。`/line/callback` は署名があるので制限しない。応答には HSTS を付ける（ほかのセキュリティヘッダーは aiohttp が付ける）。**本文上限は 2MiB**（2×1024×1024 バイト）で、aiohttp 側の `client_max_size` と同じ値（特殊村の最大 100 通×5,000 文字が約 1.5MB）。超過は Caddy が下流の読み取りの時点で打ち切るので、クライアントへの応答は 413 とは限らず 502 にもなる。要求は aiohttp に届いていて、本文の途中で切れた要求を aiohttp は 400 で終える。
- **プロセスは 2 つ**（`deploy/insider-web.service`、`deploy/insider-bot.service`）。片方の不具合がもう片方に及ばないようにするため。専用の非 root ユーザー `insider`、`/etc/insider.env`（root:root 0600）、`Restart=always`、`NoNewPrivileges`、`PrivateTmp`、`ProtectSystem=full`、`ProtectHome`。Web は `127.0.0.1:8080` だけで待つ。
- **停止**: 停止の合図の後、WebSocket をすべて同時に閉じ、送りかけの LINE の返信（タイムアウト 10 秒）を待つ。受信待ちの WebSocket は相手の応答を待たずに閉じ、操作の処理中の接続だけが相手の応答を最長 10 秒待つ（1 本ずつ閉じるとこの 10 秒が積み上がる）。続いて aiohttp が、合図の後に届いた本文を捨て、受信中の要求を最大 2×20 秒待ってから取り消す（終わるのを待ち、取り消してもう一度待つ）。長く続きうる要求は送信中の静的ファイルだけなので、既定の 60 秒から縮めている。その間に始まった返信をもう一度待ってから閉じる。最悪 10＋10＋40＋10＝70 秒で、`TimeoutStopSec=90` に収まる。Discord ボットは `KillSignal=SIGINT` で、asyncio が主タスクを取り消してゲートウェイを閉じてから終わる。
- **ランタイム**: uv が `.python-version` の Python を取得・固定する。apt の Python に依存しない。依存は `uv sync --locked --no-dev --no-editable` で入れる（編集可能インストールは世代のディレクトリを動かすと import できなくなるため）。
- **外向き通信**: api.line.me、api.typesafe.ai（Jev）、Discord のゲートウェイだけ。Gemini TTS は手元で音声を作るときだけで、本番からは呼ばない（`GEMINI_API_KEY` は本番に置かない）。
- **Tailscale Funnel は本番で使わない。** Mac のローカル遊びにだけ使う。
- SSH は公開鍵のみ。80/443 は security list と OS の iptables の両方で開ける。journald の上限は 200MB。
- Oracle の無料枠は「契約」ではなく「予告なく変わる好意」として扱い、VM は失われ得るものとして再作成手順（setup.md §15）と秘密情報の復元手段（パスワードマネージャ）を持つ。**戻し先はない**: VM が失われたら、作り直すまで LINE・Web・Discord は止まる。Mac の `scripts/play.sh` で Discord と Web は代わりに動かせるが、LINE の webhook は公開 URL が固定でないので受けられない。
- 無料枠がさらに半減（1 OCPU / 6GB）しても Python のプロセスは小さいので動き続ける。そのときは memfloor の量を見直す。

### アイドル回収のメモリ床（memfloor）

Always Free のアカウントの A1 は、7 日間 CPU・ネットワーク・メモリの 3 つすべてが 20% 未満だと回収の通知が来る。このシステムの CPU とネットワークは届かないので、外せるのはメモリ条件だけ。アカウントは Pay As You Go なので本来は回収の対象外だが、判定の変更や誤判定に備えて床は保つ。`deploy/insider-memfloor.service` が起動時に 3GB（12GB の 25%）の tmpfs を確保して埋める。コードに依存せず、アプリの大きさと無関係に床を保てる。

- OCI の `MemoryUtilization` が tmpfs を「使用中」に数えなければ、`deploy/insider-memfloor-process.service`（`deploy/memfloor.py` が 3GB を確保してページを触り、眠り続ける）に差し替える。両方を同時に有効にしない。**本番は tmpfs 方式**。OCI の `MemoryUtilization` は tmpfs を使用中に数え、memfloor なしの約 5% が起動後は約 30% になる。
- これは設計上の成立であって保証ではない。回収の通知が届いたら（猶予は 1 週間）、memfloor が指標に出ているかを見直す。

### 監視

- OCI Alarm 2 本: `MemoryUtilization` が 20% 未満（Trigger delay 30 分）、および指標が欠測（Absent）。通知先はメール。
- 外形監視: `GET https://<host>/healthz` を 5 分ごと、本文のキーワード `ok` で判定する無料サービス。
- `/healthz` は Web プロセスが HTTP を受け付けていることだけを示す。Discord の生死は journald で見る（長期の切断はそこでしか気づけない。問題になったら Discord のゲートウェイ接続状態を `/healthz` に含める）。

### 秘密情報

`/etc/insider.env` に `DISCORD_TOKEN`、`TYPESAFE_API_KEY`、`LINE_CHANNEL_TOKEN`、`LINE_CHANNEL_SECRET`、`PUBLIC_BASE_URL`、任意で `LINE_API_BASE_URL`（検証でスタブへ向けるときだけ）。値はパスワードマネージャに保管する。GitHub Secrets には `DEPLOY_HOST`、`DEPLOY_SSH_KEY`、`DEPLOY_HOST_KEY` の 3 つだけを置く。

### デプロイ

`main` への push で GitHub Actions（`.github/workflows/ci.yml`）が配備する。手動の承認ステップは設けない。

1. **build**: `uv sync --locked` → pytest → node のテスト → 更新スクリプトのテスト → リポジトリをその SHA で tar に固め、sha256 を添えて成果物にする
2. **deploy**（main への push のみ）: Secrets が 3 つとも未登録のあいだ、deploy job は配備を飛ばして成功で終わる（`::notice::` を出す）。一部だけなら失敗する。`concurrency` で直列化（`cancel-in-progress: false`）。排他を取った後に `git ls-remote` で main の最新 SHA を確認し、違えば何もせず成功終了。ホスト鍵を固定した SSH で `/opt/insider/incoming/<sha>/` へ転送し、`sudo /usr/local/bin/insider-release.sh <sha>` を呼ぶ。job は 20 分で打ち切り、SSH は `ConnectTimeout` と `ServerAlive` で繋がらない・止まった接続を見切る（止まった job が group を塞ぎ続けないため。runner 側が切れても、VM 上の更新スクリプトは完走する）
3. **VM 上の更新スクリプト**（`deploy/insider-release.sh`。root で呼ばれるが、ファイルの操作（検証・展開・`uv sync`・削除・リンク）はすべて `insider` として行い、root がするのは systemctl と排他とヘルスチェックの要求だけ。排他は root 所有のスクリプト自身への `flock` で取る。SIGHUP と SIGPIPE を無視するので、SSH が途中で切れても戻しまで完走する）: sha256 検証 → 稼働中の世代と同じ SHA なら健康を 1 回確かめ、健康なら何もせず成功、そうでなければその世代のまま再起動して同じ契約で確かめる（通らなければ、自分の確認が通らないユニットだけを止めて job を落とす）→ `releases/.staging-<sha>/` に展開して `uv sync --locked --no-dev --no-editable`（失敗なら `current` を変えずに終わる）→ `releases/<sha>/` へ移し、2 つの入口（`insider_bot.__main__` と `insider_bot.web.__main__`）を import できることを確かめる（失敗なら `current` を変えずに終わる）→ `current` のシンボリックリンクを原子的に差し替え（それまでの `current` のリンク先が実在するときだけ `previous` をそこへ向け直す。壊れた世代を戻し先にしないため）→ 2 ユニットを再起動（それぞれ直前に `reset-failed` する。落ちて自動再起動を待っているユニットへの restart では `NRestarts` が 0 に戻らないため）→ `/healthz` が 200 で本文 `ok`、かつ `insider-bot` が active で `NRestarts` が 0 になるまで 2 秒間隔で最長 60 秒、通ったら 10 秒置いてもう一度 → 失敗なら `previous` に戻して再起動し同じ契約で再確認する。戻せても job は落とす（exit 1。push した commit は動いていない）。戻し先がない、または戻しても通らなければ、自分の確認が通らないユニットだけを止めて job を落とす（`/healthz` が通る Web と、active で `NRestarts` が 0 の bot は動かしたままにする。Discord の障害で bot だけが落ちても Web と LINE を止めないため）。世代は 5 つ残す（`current`／`previous` が指す世代は残す）。revision は 40 桁の小文字 hex に限る（sudoers は引数を制限できないため）
4. 再起動で進行中のルームと村は消える。利用者が少ないので受け入れる

振る舞いは `deploy/test/release_test.sh` が systemctl・curl・uv を偽物に差し替えて確かめる（CI の build で走る）。

## ローカル: Mac で遊ぶときだけ起動する

- `scripts/play.sh` がボットと Web 版を起動し、Web 版が応答してから Tailscale Funnel で `https://<マシン名>.<tailnet名>.ts.net` として公開する。マイクに HTTPS が要るため。Funnel は無料で、URL が固定され、ドメインが要らない。
- Ctrl+C か、どれか 1 つが止まったときに全部を止め、公開も終える。前回の公開の設定が持ち主のプロセスなしで残っていると公開できないので、起動のはじめに消す。`--bg` で常時公開している設定は消さない。
- 動いている間は `caffeinate` で Mac のスリープを防ぐ。ノートの蓋を閉じると止まる。
- 止めるとルームと進行中のゲームは消える（状態を保存しない仕様のため）。
- **Discord ボットは 1 か所でだけ動かす。** 本番の VM が動いている間は `scripts/play.sh` を使わない（2 か所で動くと質問に 2 回返信する）。`.env` に `PRODUCTION_URL` を書いておくと、play.sh は起動の前に本番の `/healthz` を見て、`ok` なら何も起動せずに終わる。届かなければ本番が止まっていると見なして起動する。

## 採らない構成

- **Google Cloud**: e2-micro と標準ディスク 30GB は無料枠だが、外部 IPv4 の無料分はアカウントあたり月 1 時間だけで、24 時間動かすと月 約 $3.6 かかる。IPv6 だけにもできない（Discord と GitHub が IPv6 に対応していない）。IPv4 なしで外に出る Cloud NAT はさらに高い。
- **AWS**: 無料なのは最初の 6 か月のクレジットだけで、その後は公開 IPv4 が Google Cloud と同じく有料。
- **スリープする無料枠（Render など）**: 一定時間使わないと止まり、常時接続の Discord ボットを動かせない。
- **A1 を 2 台**: Always Free の OCPU 時間の枠を超える。

## 出典

- [Oracle Cloud: Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [Oracle Cloud: Idle Compute Instances（アイドル回収の条件）](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm#compute__idleinstances)
- [Google Cloud: VPC network pricing（外部 IP）](https://cloud.google.com/vpc/network-pricing)
- [Google Cloud: Free Program](https://docs.cloud.google.com/free/docs/free-cloud-features)

# CHITOSE News Watch

「ちとせ研究所」「ちとせ」を主な検索語として、ちとせ研究所・
ちとせグループ（CHITOSE GROUP）と、MATSURI、微細藻類、
バイオものづくり等の事業、不正受給・補助金返還等に関する報道を集約するサイトです。

- 公開ページ: <https://yagiharuka.github.io/kumamoto/>
- 更新: GitHub Actionsから毎時13分・43分（30分間隔、Cloudflare Cronは補助経路）
- カテゴリ: ちとせ研究所、ちとせグループ、事業・プロジェクト、公的資金・不正受給
- 対象: Google Newsで確認できる報道・業界紙・プレスリリース・公式発表・X投稿
- 掲載内容: 見出し、媒体名、公開時刻、元記事リンクのみ

記事本文や画像は転載しません。Google News RSSを記事発見のために利用し、
ちとせ研究所・グループとの関係を本文抜粋または見出しで確認できる記事だけを
保存します。主要媒体に加えて業界紙、Yahoo!ニュース、ちとせ公式、NEDO、X等を
媒体別にも1媒体につき1回検索し、同名の地名・人名・別組織は除外します。

XはGoogle Newsの公開RSSに表示される公開投稿のみを対象とします。
XのAPIやログインが必要な投稿にはアクセスしません。
X投稿は公開サイトには追加しますが、メール通知の対象外です。

GitHub Actionsが毎時13分・43分に直接更新します。Cloudflare Workerは
手動更新と予備の起動経路として残していますが、定期更新はCloudflareの
GitHubトークンに依存しません。RSSが全面的に応答しない場合は、間隔を空けて
最大3回再試行します。Google News RSSが全面的に応答しない場合も
NEDO公式の直接確認は続け、公開データの `collection_status` を
`degraded` として検索範囲が一時的に限定されたことを示します。

## メール通知の設定

毎時の新着メール通知を受け取るには、リポジトリの
`Settings` → `Secrets and variables` → `Actions` に次のRepository secretsを
登録します。

- `SMTP_USERNAME`: 送信元Gmailアドレス
- `SMTP_APP_PASSWORD`: 送信元Googleアカウントのアプリパスワード
- `ALERT_EMAIL_TO`: 通知先メールアドレス

メールは直前1時間に未通知の新着記事がある場合だけ送信されます。
新着がない場合やサイト内ボタンからの更新では送信しません。
秘密情報はリポジトリには保存しません。

## GitHub Pagesの設定

最初の1回だけ、`Settings` → `Pages` → `Build and deployment` の
`Source` を `GitHub Actions` に設定してください。その後は
`.github/workflows/update.yml` が収集・公開を自動で行います。

## ローカル確認

```bash
python -m unittest discover -s tests -v
python scripts/collect.py
python -m http.server 8000 --directory docs
```

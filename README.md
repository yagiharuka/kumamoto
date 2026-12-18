# CHITOSE News Watch

「ちとせ研究所」「ちとせ」を主な検索語として、ちとせ研究所・
ちとせグループ（CHITOSE GROUP）と、MATSURI、微細藻類、
バイオものづくり等の事業、不正受給・補助金返還等に関する報道を集約するサイトです。

- 公開ページ: <https://yagiharuka.github.io/kumamoto/>
- 更新: Cloudflare Cronから30分ごと（GitHub Actionsによる遅延検知・補完あり）
- カテゴリ: ちとせ研究所、ちとせグループ、事業・プロジェクト、公的資金・不正受給
- 対象: Google Newsで確認できる報道・業界紙・プレスリリース・公式発表
- 掲載内容: 見出し、媒体名、公開時刻、元記事リンクのみ

記事本文や画像は転載しません。Google News RSSを記事発見のために利用し、
ちとせ研究所・グループとの関係を本文抜粋または見出しで確認できる記事だけを
保存します。主要媒体に加えて業界紙、Yahoo!ニュース、ちとせ公式、NEDO等を
媒体別にも検索し、同名の地名・人名・別組織は除外します。

Cloudflareは毎時00分・30分に通常更新を起動します。GitHub Actionsは
毎時10分・40分に、担当する直前の00分・30分枠が更新済みかを確認し、
その枠が欠けている場合だけ補完更新を行います。GitHub側の起動が遅れても、
経過時間ではなく対象枠で判定します。RSSが全面的に応答しない場合は、
間隔を空けて最大3回再試行します。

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

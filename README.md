# CHITOSE News Watch

「ちとせ研究所」「ちとせ」を主な検索語として、ちとせ研究所・
ちとせグループ（CHITOSE GROUP）と、MATSURI、微細藻類、
バイオものづくり等の事業、不正受給・補助金返還等に関する報道を集約するサイトです。

- 公開ページ: <https://yagiharuka.github.io/kumamoto/>
- 更新: GitHub Actionsから毎時13分・43分（30分間隔、Cloudflare Cronは補助経路）
- カテゴリ: ちとせ研究所、ちとせグループ、事業・プロジェクト、公的資金・不正受給
- 期間: 2026年12月18日17:29 JST以降
- 対象: 許可リストに登録した公式発表、主要報道、信用調査、経済・専門媒体、週刊誌・調査報道、X投稿
- 掲載内容: 見出し、媒体名、公開時刻、元記事リンクのみ

記事本文や画像は転載しません。Google News RSSを記事発見のために利用し、
ちとせ研究所・グループとの関係を本文抜粋または見出しで確認できる記事だけを
保存します。熊本ニュース時代と同じ厳格な許可リスト方式で、主要紙・テレビ・
通信社、行政・監査、信用調査、経済・専門媒体、週刊誌・調査報道、
東京新聞、日刊ゲンダイDIGITAL、47NEWS、Yahoo!ニュース、ライブドアニュース、PR TIMES、ちとせ公式、NEDO、X等を検索します。
未登録媒体、個人ブログ、まとめサイトは掲載せず、同名の地名・人名・別組織も除外します。

XはGoogle Newsの公開RSSに表示される公開投稿のみを対象とします。
XのAPIやログインが必要な投稿にはアクセスしません。
X投稿は「SNS反応（内容未確認）」として報道とは別枠で表示し、メール通知の対象外です。

GitHub Actionsが毎時13分・43分に直接更新します。Cloudflare Workerは
手動更新と予備の起動経路として残していますが、定期更新はCloudflareの
GitHubトークンに依存しません。RSSが全面的に応答しない場合は、間隔を空けて
最大3回再試行します。Google News RSSが全面的に応答しない場合も
NEDO公式の直接確認は続け、公開データの `collection_status` を
`degraded` として検索範囲が一時的に限定されたことを示します。
一部の検索・直接確認が失敗した場合は `partial`、すべて成功した場合は `ok` とし、
失敗の内容は `collection_warnings` に記録します。
社名のカタカナ・英語表記と本件固有の検索語を追加し、Google Newsの媒体名の
表記揺れは許可済みドメインとの照合で補います。許可リスト自体は変更していません。

GitHub ActionsからGoogle News RSSを取得できない場合は、既存の
Cloudflare Workerの認証付きRSS取得経路を使って同じ検索を再試行します。
両方が失敗した場合はNEDOの直接確認と既存記事の保存を継続し、
従来どおり収集状態を表示します。媒体許可リストは両経路で共通です。

## メール通知

新着メールは、世界イノベーション朝刊と同じ接続済みGmailから、
毎時00分・30分に確認して送信します。GitHub ActionsからSMTP接続は行いません。
前回メールのデータ確認時刻以後に追加された未送信記事を1通にまとめ、
新着がない場合は送信しません。X投稿はメール通知の対象外です。
メール監視タスクはGoogle News RSSとは独立したウェブ検索でも主要媒体・公式発表を
確認し、未掲載の許可済み記事を検出した場合は収集漏れとしてチャットに通知します。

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

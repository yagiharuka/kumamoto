from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collect  # noqa: E402


def rss_item(
    *,
    title: str = "ちとせ研究所が微細藻類の実証を開始 - 時事通信",
    source: str = "時事通信",
    link: str = "https://news.google.com/rss/articles/example",
    published: str = "Sat, 19 Dec 2026 12:00:00 GMT",
    description: str = "株式会社ちとせ研究所が新たな研究開発を始めた",
    source_url: str = "",
) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><item>
<title>{title}</title>
<link>{link}</link>
<guid>{link}</guid>
<pubDate>{published}</pubDate>
<description>{description}</description>
<source url="{source_url}">${source}</source>
</item></channel></rss>""".replace("$", "").encode()


class OutletTests(unittest.TestCase):
    def test_all_aliases_resolve_exactly(self) -> None:
        for outlet in collect.OUTLETS:
            for alias in outlet.aliases:
                self.assertEqual(collect.resolve_outlet(alias), outlet)

    def test_unknown_sources_are_not_mapped_to_an_allowlisted_outlet(self) -> None:
        for label in ("coki", "NOVAIST", "神奈川新聞", "北海道新聞", ""):
            self.assertIsNone(collect.resolve_outlet(label))
        self.assertIsNone(collect.resolve_outlet("時事通信を引用した別媒体"))

    def test_specialist_source_gets_approved_metadata(self) -> None:
        first = collect.source_metadata("化学工業日報")
        second = collect.source_metadata(" 化学工業日報 ")
        self.assertEqual(first, second)
        self.assertEqual(first, ("chemicaldaily", "化学工業日報", "専門紙"))

    def test_chemicaldaily_electronic_edition_uses_same_outlet(self) -> None:
        expected = ("chemicaldaily", "化学工業日報", "専門紙")
        for host in ("chemicaldaily.co.jp", "chemicaldaily.com", "www.chemicaldaily.com"):
            self.assertEqual(
                collect.source_metadata("別表記", f"https://{host}/archives/899144"),
                expected,
            )
        for domain in ("chemicaldaily.co.jp", "chemicaldaily.com"):
            self.assertIn(domain, collect.DISCOVERY_DOMAINS)
        self.assertIsNone(collect.source_metadata("別媒体", "https://chemicaldaily.com.example.org/"))
        self.assertIsNone(collect.source_metadata("別媒体", "https://chill-times.chemicaldaily.com/"))
        self.assertIsNone(collect.source_metadata("時事通信", "https://chemicaldaily.com/archives/899144"))

    def test_unknown_nonempty_source_is_rejected(self) -> None:
        self.assertIsNone(collect.source_metadata("coki"))

    def test_livedoor_is_approved_for_news_distribution(self) -> None:
        self.assertEqual(
            collect.source_metadata("ライブドアニュース"),
            ("livedoor", "ライブドアニュース", "ニュース配信"),
        )
        self.assertIn("news.livedoor.com", collect.DISCOVERY_DOMAINS)
        self.assertIsNone(collect.resolve_outlet("ライブドアブログ"))

    def test_tokyo_shimbun_is_approved_without_opening_other_local_papers(self) -> None:
        self.assertEqual(
            collect.source_metadata("東京新聞"),
            ("tokyo", "東京新聞", "地方紙"),
        )
        self.assertIn("tokyo-np.co.jp", collect.DISCOVERY_DOMAINS)
        self.assertIsNone(collect.resolve_outlet("神奈川新聞"))

    def test_47news_and_nikkan_gendai_are_approved(self) -> None:
        self.assertEqual(
            collect.source_metadata("47NEWS"),
            ("47news", "47NEWS", "ニュース配信"),
        )
        self.assertEqual(
            collect.source_metadata("日刊ゲンダイDIGITAL"),
            ("nikkan_gendai", "日刊ゲンダイDIGITAL", "週刊誌・調査報道"),
        )
        for domain in ("47news.jp", "nikkan-gendai.com"):
            self.assertIn(domain, collect.DISCOVERY_DOMAINS)

    def test_nikkan_gendai_is_distinct_from_gendai_business(self) -> None:
        self.assertEqual(collect.resolve_outlet("日刊ゲンダイ").id, "nikkan_gendai")
        self.assertEqual(collect.resolve_outlet("現代ビジネス").id, "gendai")

    def test_empty_source_has_no_metadata(self) -> None:
        self.assertIsNone(collect.source_metadata(""))

    def test_nhk_aliases_are_approved(self) -> None:
        for label in ("NHK", "NHK NEWS WEB", "NHKニュース"):
            outlet = collect.resolve_outlet(label)
            self.assertIsNotNone(outlet)
            self.assertEqual(outlet.id, "nhk")
            self.assertEqual(outlet.group, "公共放送")

    def test_english_alias_matching_is_case_insensitive(self) -> None:
        outlet = collect.resolve_outlet("CHITOSE Group")
        self.assertIsNotNone(outlet)
        self.assertEqual(outlet.id, "chitose")

    def test_x_is_classified_as_social_media(self) -> None:
        for label in ("X", "X（旧Twitter）", "Twitter"):
            outlet = collect.resolve_outlet(label)
            self.assertIsNotNone(outlet)
            self.assertEqual(outlet.id, "x")
            self.assertEqual(outlet.group, "SNS")


class ParsingTests(unittest.TestCase):
    def test_allowed_domain_recovers_unknown_publisher_label(self) -> None:
        record = collect.parse_rss(rss_item(source="日経電子版ニュース", source_url="https://www.nikkei.com/"))[0]
        item = collect.to_item(record, datetime(2026, 12, 21, tzinfo=timezone.utc))
        self.assertEqual(item["source_id"], "nikkei")

    def test_domain_spoof_and_conflicting_known_label_are_rejected(self) -> None:
        self.assertIsNone(collect.source_metadata("別媒体", "https://nikkei.com.example.org/"))
        self.assertIsNone(collect.source_metadata("時事通信", "https://www.nikkei.com/"))
        self.assertIsNone(collect.source_metadata("別媒体", "https://nikkei.com@evil.example/"))

    def test_katakana_and_english_company_names(self) -> None:
        self.assertTrue(collect.is_laboratory_report("チトセ研究所の民事再生", ""))
        self.assertTrue(collect.is_laboratory_report("CHITOSE LABORATORY", ""))
        self.assertTrue(collect.is_group_report("CHITOSE BIO EVOLUTION", ""))
        self.assertFalse(collect.is_group_report("チトセ市の観光", ""))

    def test_incident_specific_reference_without_company_name(self) -> None:
        self.assertTrue(collect.is_funding_report("NEDOが89億円返還請求", "民事再生手続"))
        self.assertFalse(collect.is_funding_report("NEDOが89億円の事業に採択", ""))

    def test_47news_and_nikkan_gendai_articles_are_accepted(self) -> None:
        for source, source_id in (("47NEWS", "47news"), ("日刊ゲンダイDIGITAL", "nikkan_gendai")):
            with self.subTest(source=source):
                record = collect.parse_rss(rss_item(
                    source=source,
                    title=f"ちとせ研究所が民事再生手続へ - {source}",
                ))[0]
                item = collect.to_item(record, datetime(2026, 12, 21, tzinfo=timezone.utc))
                self.assertIsNotNone(item)
                self.assertEqual(item["source_id"], source_id)

    def test_relevant_tokyo_shimbun_article_is_accepted(self) -> None:
        record = collect.parse_rss(rss_item(
            source="東京新聞",
            title="バイオ系スタートアップ「ちとせ研究所」が民事再生へ - 東京新聞",
        ))[0]
        item = collect.to_item(record, datetime(2026, 12, 21, tzinfo=timezone.utc))
        self.assertIsNotNone(item)
        self.assertEqual(item["source_id"], "tokyo")

    def test_relevant_livedoor_article_is_accepted(self) -> None:
        record = collect.parse_rss(rss_item(
            source="ライブドアニュース",
            title="ちとせ研究所が民事再生手続へ - ライブドアニュース",
        ))[0]
        item = collect.to_item(record, datetime(2026, 12, 21, tzinfo=timezone.utc))
        self.assertIsNotNone(item)
        self.assertEqual(item["source_id"], "livedoor")
        self.assertEqual(item["source_group"], "ニュース配信")

    def test_parse_and_strip_exact_source_suffix(self) -> None:
        records = collect.parse_rss(rss_item())
        item = collect.to_item(records[0], datetime(2026, 7, 28, tzinfo=timezone.utc))
        self.assertIsNotNone(item)
        self.assertEqual(item["title"], "ちとせ研究所が微細藻類の実証を開始")
        self.assertEqual(item["source"], "時事通信")

    def test_inner_hyphen_is_preserved(self) -> None:
        raw = "ちとせ研究所 - 微細藻類の実証を開始 - 時事通信"
        self.assertEqual(
            collect.clean_title(raw, "時事通信"),
            "ちとせ研究所 - 微細藻類の実証を開始",
        )

    def test_missing_source_is_rejected(self) -> None:
        records = collect.parse_rss(rss_item(source=""))
        self.assertIsNone(
            collect.to_item(records[0], datetime(2026, 7, 28, tzinfo=timezone.utc))
        )

    def test_relevant_article_from_specialist_media_is_accepted(self) -> None:
        records = collect.parse_rss(
            rss_item(
                source="化学工業日報",
                title="ちとせ研究所、川崎に新技術開発拠点 - 化学工業日報",
                description="株式会社ちとせ研究所が研究開発拠点を開設する",
            )
        )
        item = collect.to_item(
            records[0], datetime(2026, 7, 28, tzinfo=timezone.utc)
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["source"], "化学工業日報")
        self.assertEqual(item["source_group"], "専門紙")

    def test_non_article_landing_page_is_rejected(self) -> None:
        records = collect.parse_rss(
            rss_item(
                source="CHITOSE Group",
                title="News - CHITOSE Group",
                description="ちとせグループのニュース一覧",
            )
        )
        self.assertIsNone(
            collect.to_item(
                records[0],
                datetime(2026, 7, 28, tzinfo=timezone.utc),
                "group",
            )
        )

    def test_dates_normalize_to_utc(self) -> None:
        parsed = collect.parse_published_at("Tue, 28 Jul 2026 21:00:00 +0900")
        self.assertEqual(collect.iso_utc(parsed), "2026-07-28T12:00:00Z")

    def test_invalid_date_is_rejected(self) -> None:
        records = collect.parse_rss(rss_item(published="not-a-date"))
        self.assertIsNone(
            collect.to_item(records[0], datetime(2026, 7, 28, tzinfo=timezone.utc))
        )

    def test_article_before_monitoring_start_is_rejected(self) -> None:
        records = collect.parse_rss(
            rss_item(published="Fri, 18 Dec 2026 08:28:59 GMT")
        )
        self.assertIsNone(
            collect.to_item(
                records[0], datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
            )
        )

    def test_article_at_monitoring_start_is_accepted(self) -> None:
        records = collect.parse_rss(
            rss_item(published="Fri, 18 Dec 2026 08:29:00 GMT")
        )
        self.assertIsNotNone(
            collect.to_item(
                records[0], datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
            )
        )

    def test_laboratory_requires_the_company_name(self) -> None:
        self.assertTrue(
            collect.is_laboratory_report(
                "ちとせ研究所が新技術", "株式会社ちとせ研究所が発表した"
            )
        )
        self.assertFalse(
            collect.is_laboratory_report(
                "千歳市に新研究所", "北海道の自治体が計画を公表した"
            )
        )

    def test_bare_chitose_requires_corporate_or_bio_context(self) -> None:
        self.assertTrue(
            collect.has_chitose_organization_reference(
                "ちとせがバイオものづくり事業への投資を発表"
            )
        )
        self.assertFalse(
            collect.has_chitose_organization_reference(
                "ちとせさんが千歳市の観光地を紹介"
            )
        )

    def test_group_item_gets_group_category(self) -> None:
        records = collect.parse_rss(
            rss_item(
                title="ちとせグループが事業計画を発表 - 時事通信",
                description="CHITOSE GROUPがバイオ事業を拡大する",
            )
        )
        item = collect.to_item(
            records[0],
            datetime(2026, 7, 28, tzinfo=timezone.utc),
            "group",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["category_ids"], ["group"])

    def test_project_reports_require_chitose_and_project_topic(self) -> None:
        self.assertTrue(
            collect.is_project_report(
                "MATSURIで微細藻類を量産",
                "ちとせグループがバイオものづくりを進める",
            )
        )
        self.assertFalse(
            collect.is_project_report(
                "微細藻類の研究が進展",
                "大学の研究チームが成果を発表した",
            )
        )

    def test_project_item_gets_project_category(self) -> None:
        records = collect.parse_rss(
            rss_item(
                title="MATSURIで藻類生産を拡大 - 時事通信",
                description="ちとせグループが微細藻類の培養を進める",
            )
        )
        item = collect.to_item(
            records[0],
            datetime(2026, 7, 29, tzinfo=timezone.utc),
            "projects",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["category_ids"], ["projects"])

    def test_funding_reports_require_chitose_and_an_issue_term(self) -> None:
        self.assertTrue(
            collect.is_funding_report(
                "ちとせ研究所に補助金返還を求める",
                "不正受給を理由に交付決定を取り消した",
            )
        )
        self.assertFalse(
            collect.is_funding_report(
                "別会社が補助金を不正受給",
                "自治体が交付決定を取り消した",
            )
        )
        self.assertFalse(
            collect.is_funding_report(
                "ちとせグループが研究成果を発表",
                "微細藻類の培養技術を開発した",
            )
        )

    def test_funding_item_gets_funding_category(self) -> None:
        records = collect.parse_rss(
            rss_item(
                title="ちとせ研究所に補助金返還命令 - 時事通信",
                description="不正受給を理由に交付決定を取り消した",
            )
        )
        item = collect.to_item(
            records[0],
            datetime(2026, 7, 29, tzinfo=timezone.utc),
            "funding",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["category_ids"], ["funding"])

    def test_malformed_xml_raises(self) -> None:
        with self.assertRaises(collect.CollectionError):
            collect.parse_rss(b"<rss><broken>")

    def test_feed_url_contains_japanese_locale(self) -> None:
        url = collect.build_feed_url("ちとせ研究所")
        self.assertIn("hl=ja", url)
        self.assertIn("gl=JP", url)
        self.assertIn("ceid=JP%3Aja", url)
        self.assertIn("%E3%81%A1%E3%81%A8%E3%81%9B", url)

    def test_nedo_index_parser_reads_dated_news_links(self) -> None:
        payload = b'''<ul><li><time datetime="2026-12-18">date</time>
        <a href="/news/other/example.html">Funding action announced</a></li></ul>'''
        self.assertEqual(
            collect.parse_nedo_index(payload),
            [
                (
                    "2026-12-18",
                    "/news/other/example.html",
                    "Funding action announced",
                )
            ],
        )

    def test_nedo_funding_action_is_relevant(self) -> None:
        self.assertTrue(
            collect.is_funding_report(
                "補助金交付等の停止及び契約に係る指名停止措置",
                "株式会社ちとせ研究所による虚偽の報告を確認し、委託費約89億円の返還を請求した",
            )
        )


class CollectionTests(unittest.TestCase):
    def test_x_is_in_targeted_discovery_domains(self) -> None:
        self.assertIn("x.com", collect.DISCOVERY_DOMAINS)

    def test_each_discovery_domain_is_searched_in_batches_and_classified(self) -> None:
        targeted_record = collect.parse_rss(
            rss_item(
                source="毎日新聞",
                title="ちとせ研究所が新技術を発表 - 毎日新聞",
            )
        )[0]
        now = datetime(2026, 7, 29, tzinfo=timezone.utc)

        with (
            patch("collect.collect_category", return_value=([], [])),
            patch(
                "collect.fetch_queries",
                return_value=([targeted_record], [], 1),
            ) as mocked_fetch,
            patch("collect.collect_nedo_candidates", return_value=([], [])),
            patch("collect.collect_nikkei_asia_candidates", return_value=([], [])),
            patch("collect.collect_chitose_candidates", return_value=([], [])),
        ):
            candidates, warnings = collect.collect_candidates(now)

        targeted_queries = list(mocked_fetch.call_args.args[0])
        self.assertEqual(mocked_fetch.call_count, 1)
        expected_query_count = (
            len(collect.DISCOVERY_DOMAINS) + collect.DISCOVERY_DOMAINS_PER_QUERY - 1
        ) // collect.DISCOVERY_DOMAINS_PER_QUERY
        self.assertEqual(len(targeted_queries), expected_query_count)
        for domain in collect.DISCOVERY_DOMAINS:
            self.assertEqual(
                sum(f"site:{domain}" in query for query in targeted_queries),
                1,
            )
        self.assertEqual(warnings, [])
        self.assertEqual({item["category_ids"][0] for item in candidates}, {"laboratory", "group"})

    def test_official_direct_metadata_and_existing_rss_identity(self) -> None:
        link = "https://chitose-bio.com/jp/news/12652/"
        page = '''<meta property="og:title" content="一部報道について（続報） - CHITOSE BIO EVOLUTION official site">
        <meta property="article:published_time" content="2026-12-28T02:51:43+00:00">
        <p>株式会社ちとせ研究所</p>'''.encode()
        now = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)
        direct = collect.to_item(collect.parse_chitose_record(page, link), now, "group")
        rss = {**direct, "id": "existing", "url": "https://news.google.com/rss/articles/example", "published_at": "2026-12-28T06:08:33Z", "first_seen": "2026-12-28T08:30:49Z"}
        merged, new = collect.merge_items([rss], [direct, rss])
        self.assertEqual(new, [])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], "existing")
        self.assertEqual(merged[0]["first_seen"], rss["first_seen"])
        self.assertEqual(merged[0]["url"], link)
        self.assertEqual(merged[0]["published_at"], "2026-12-28T02:51:43Z")
        self.assertEqual(collect.merge_items(merged, [rss])[0], merged)
        rss_with_suffix = {**rss, "title": rss["title"] + " - CHITOSE BIO EVOLUTION official site"}
        merged, new = collect.merge_items([rss_with_suffix], [direct])
        self.assertEqual(new, [])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], rss["id"])

    def test_official_index_strict_links_and_independent_sources(self) -> None:
        link = "https://chitose-bio.com/jp/news/12652/"
        index = f'<a href="{link}"></a><a href="https://evil.example/jp/news/1/"></a><a href="/jp/news/"></a>'.encode()
        article = b'<meta property="og:title" content="Announcement"><meta property="article:published_time" content="2026-12-28T02:51:43Z">'
        now = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)
        def fetch(url):
            if url == collect.CHITOSE_INDEXES[0]:
                raise TimeoutError("homepage unavailable")
            return index if url == collect.CHITOSE_INDEXES[1] else article
        with patch("collect.fetch_chitose_html", side_effect=fetch) as mocked:
            items, warnings = collect.collect_chitose_candidates(now)
        self.assertEqual([item["url"] for item in items], [link])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(mocked.call_count, 3)

    def test_official_query_without_company_name(self) -> None:
        now = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)
        record = {"title": "一部報道について（続報）", "link": "https://news.google.com/rss/articles/example", "guid": "example", "pub_date": "Mon, 28 Dec 2026 06:08:33 GMT", "source": "CHITOSE GROUP", "source_url": "https://chitose-bio.com", "description": "", "official_query": "1"}
        self.assertIsNotNone(collect.to_item(record, now, "group"))
        self.assertIsNone(collect.to_item({**record, "official_query": "0"}, now, "group"))
        self.assertIsNone(collect.to_item({**record, "source_url": "https://example.com"}, now, "group"))

    def test_official_missing_original_time(self) -> None:
        page = b'<meta property="og:title" content="Announcement">'
        with self.assertRaises(collect.CollectionError):
            collect.parse_chitose_record(page, "https://chitose-bio.com/jp/news/12652/")

    def test_chemicaldaily_direct_metadata_uses_original_publication_time(self) -> None:
        link = "https://chemicaldaily.com/archives/899144"
        page = """<meta property="og:title" content="ちとせ研究所に民事再生申し立て | 化学工業日報 電子版">
        <meta property="article:published_time" content="2026-12-25T06:00:00+09:00">
        <meta property="article:modified_time" content="2026-12-25T09:00:00+09:00">""".encode()
        record = collect.parse_chemicaldaily_record(page, link)
        item = collect.to_item(record, datetime(2026, 12, 25, tzinfo=timezone.utc))
        self.assertEqual(item["source_id"], "chemicaldaily")
        self.assertEqual(item["url"], link)
        self.assertEqual(item["published_at"], "2026-12-24T21:00:00Z")
        self.assertNotIn("化学工業日報", item["title"])

    def test_chemicaldaily_missing_original_time_does_not_create_item(self) -> None:
        link = "https://chemicaldaily.com/archives/899144"
        for date in ("", "2026-12-25", "2026-12-25T06:00:00"):
            page = f'<meta property="og:title" content="ちとせ研究所"><meta property="article:published_time" content="{date}">'.encode()
            with self.assertRaises(collect.CollectionError):
                collect.parse_chemicaldaily_record(page, link)

    def test_chemicaldaily_direct_jsonld_metadata(self) -> None:
        link = "https://chemicaldaily.com/archives/899144"
        page = """<script type="application/ld+json">
        {"@type":"NewsArticle","headline":"ちとせ研究所に関連する報道","datePublished":"2026-12-25T06:00:00+09:00","dateModified":"2026-12-25T09:00:00+09:00"}
        </script>""".encode()
        self.assertEqual(
            collect.parse_chemicaldaily_record(page, link)["title"],
            "ちとせ研究所に関連する報道",
        )

    def test_chemicaldaily_known_url_is_not_fetched_after_collection(self) -> None:
        link = "https://chemicaldaily.com/archives/899144"
        with patch("collect.urlopen") as fetch:
            self.assertEqual(
                collect.collect_known_chemicaldaily_candidates(
                    [{"url": link}], datetime(2026, 12, 25, tzinfo=timezone.utc)
                ),
                ([], []),
            )
        fetch.assert_not_called()

    def test_chemicaldaily_redirect_to_login_is_rejected(self) -> None:
        with patch("collect.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.geturl.return_value = "https://chemicaldaily.com/user/login"
            candidates, warnings = collect.collect_known_chemicaldaily_candidates(
                [], datetime(2026, 12, 25, tzinfo=timezone.utc)
            )
        self.assertEqual(candidates, [])
        self.assertIn("redirected away", warnings[0])

    def test_chemicaldaily_direct_failure_is_reported(self) -> None:
        with patch("collect.urlopen", side_effect=OSError("unavailable")):
            candidates, warnings = collect.collect_known_chemicaldaily_candidates(
                [], datetime(2026, 12, 25, tzinfo=timezone.utc)
            )
        self.assertEqual(candidates, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("899144", warnings[0])

    def test_nikkei_asia_direct_feed_uses_original_date_and_allowed_domain(self) -> None:
        link = "https://asia.nikkei.com/business/biotechnology/example"
        feed = f'''<rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
        <item><title>Japan state-funded body seeks civil rehabilitation of biotech firm Chitose</title><link>{link}</link></item>
        <item><title>Chitose airport opens new terminal</title><link>https://asia.nikkei.com/airport</link></item>
        <item><title>Biotech firm Chitose</title><link>https://asia.nikkei.com.evil.example/news</link></item>
        </rdf:RDF>'''.encode()
        page = b'''<meta name="description" content="NEDO made an announcement concerning Chitose Laboratory">
        <div class="ArticleTimestamp_articleTimestampCreated__WDqHG"><span>December 21, 2026 13:56 JST</span></div>
        <div class="ArticleTimestamp_articleTimestampUpdated__3hUKK">December 22, 2026 14:56 JST</div>'''
        airport = page.replace(b"NEDO made an announcement concerning Chitose Laboratory", b"Airport terminal expansion")
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        with patch("collect.fetch_bytes", side_effect=[feed, page, airport]) as fetch:
            candidates, warnings = collect.collect_nikkei_asia_candidates(now)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(warnings, ["Nikkei Asia: unexpected article URL"])
        self.assertEqual({item["source_id"] for item in candidates}, {"nikkei"})
        self.assertEqual({item["published_at"] for item in candidates}, {"2026-12-21T04:56:00Z"})
        self.assertEqual({item["url"] for item in candidates}, {link})
        self.assertEqual({item["category_ids"][0] for item in candidates}, {"laboratory", "group", "funding"})
        merged, new = collect.merge_items([], candidates)
        self.assertEqual(len(new), 1)
        self.assertEqual(len(collect.merge_items(merged, candidates)[1]), 0)

    def test_nedo_direct_page_becomes_a_funding_candidate(self) -> None:
        index = '''<time datetime="2026-12-18">2026</time>
        <a href="/news/other/example.html">補助金交付等の停止及び契約に係る指名停止措置</a>'''.encode()
        detail = "株式会社ちとせ研究所が虚偽の報告を行い、委託費約89億円の返還を請求した"
        with patch("collect.fetch_bytes", side_effect=[index, detail.encode()]):
            candidates, warnings = collect.collect_nedo_candidates(
                datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
            )
        self.assertEqual(warnings, [])
        funding = [item for item in candidates if "funding" in item["category_ids"]]
        self.assertEqual(len(funding), 1)
        self.assertEqual(funding[0]["source"], "NEDO")
        self.assertEqual(
            funding[0]["url"],
            "https://www.nedo.go.jp/news/other/example.html",
        )


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = "2026-12-19T12:00:00Z"

    def item(
        self,
        article_id: str,
        source_id: str = "jiji",
        source: str = "時事通信",
        title: str = "ちとせ研究所が新技術を発表",
        url: str | None = None,
    ) -> dict:
        return {
            "id": article_id,
            "title": title,
            "source": source,
            "source_id": source_id,
            "source_group": "通信社" if source_id == "jiji" else "全国紙",
            "published_at": self.now,
            "url": url or f"https://example.com/{article_id}",
            "first_seen": self.now,
            "focus": ["救助・安否"],
        }

    def test_duplicate_link_is_one_new_item(self) -> None:
        candidate = self.item("one")
        merged, new_items = collect.merge_items([], [candidate, dict(candidate)])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(new_items), 1)

    def test_same_source_and_title_deduplicates_different_links(self) -> None:
        first = self.item("one")
        second = self.item("two")
        merged, new_items = collect.merge_items([], [first, second])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(new_items), 1)

    def test_same_title_from_different_sources_is_two_items(self) -> None:
        first = self.item("one")
        second = self.item(
            "two", source_id="mainichi", source="毎日新聞", title=first["title"]
        )
        merged, new_items = collect.merge_items([], [first, second])
        self.assertEqual(len(merged), 2)
        self.assertEqual(len(new_items), 2)

    def test_existing_link_with_changed_title_is_not_new(self) -> None:
        existing = self.item("one", title="旧見出し")
        changed = self.item("different-id", title="新見出し", url=existing["url"])
        merged, new_items = collect.merge_items([existing], [changed])
        self.assertEqual(new_items, [])
        self.assertEqual(merged[0]["id"], "one")
        self.assertEqual(merged[0]["first_seen"], self.now)
        self.assertEqual(merged[0]["title"], "新見出し")

    def test_existing_history_is_preserved(self) -> None:
        old = self.item("old", title="以前の記事")
        new = self.item("new", title="新しい記事")
        merged, new_items = collect.merge_items([old], [new])
        self.assertEqual({item["id"] for item in merged}, {"old", "new"})
        self.assertEqual([item["id"] for item in new_items], ["new"])

    def test_duplicate_article_merges_categories(self) -> None:
        laboratory = {**self.item("one"), "category_ids": ["laboratory"]}
        projects = {**self.item("one"), "category_ids": ["projects"]}

        merged, new_items = collect.merge_items([], [laboratory, projects])

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["category_ids"], ["laboratory", "projects"])
        self.assertEqual(len(new_items), 1)


class StorageTests(unittest.TestCase):
    def test_corrupt_history_is_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.json"
            path.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(collect.CollectionError):
                collect.load_snapshot(path)

    def test_atomic_write_is_valid_json_with_terminal_newline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.json"
            payload = collect.empty_snapshot()
            collect.atomic_write(path, collect.serialized(payload))
            content = path.read_text(encoding="utf-8")
            self.assertTrue(content.endswith("\n"))
            self.assertEqual(json.loads(content)["schema_version"], 1)

    def test_snapshot_reports_thirty_minute_cadence(self) -> None:
        self.assertEqual(collect.empty_snapshot()["cadence_minutes"], 30)

    def test_snapshot_lists_all_categories(self) -> None:
        category_ids = [
            category["id"]
            for category in collect.empty_snapshot()["tracked_categories"]
        ]
        self.assertEqual(
            category_ids, ["laboratory", "group", "projects", "funding"]
        )

    def test_existing_items_are_migrated_to_laboratory_category(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.json"
            helper = MergeTests()
            helper.setUp()
            item = helper.item("old")
            payload = collect.empty_snapshot()
            payload["items"] = [item]
            path.write_text(collect.serialized(payload), encoding="utf-8")

            snapshot, first_run = collect.load_snapshot(path)

            self.assertFalse(first_run)
            self.assertEqual(snapshot["items"][0]["category_ids"], ["laboratory"])

    def test_non_article_landing_pages_are_removed_from_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.json"
            helper = MergeTests()
            helper.setUp()
            payload = collect.empty_snapshot()
            payload["items"] = [helper.item("old", title="News")]
            path.write_text(collect.serialized(payload), encoding="utf-8")

            snapshot, _ = collect.load_snapshot(path)

            self.assertEqual(snapshot["items"], [])

    def test_unapproved_history_is_removed_and_approved_sources_are_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "news.json"
            helper = MergeTests()
            helper.setUp()
            payload = collect.empty_snapshot()
            payload["items"] = [
                helper.item("coki", source_id="publisher-old", source="coki"),
                helper.item(
                    "chemical",
                    source_id="publisher-old",
                    source="化学工業日報 電子版",
                ),
            ]
            path.write_text(collect.serialized(payload), encoding="utf-8")

            snapshot, _ = collect.load_snapshot(path)

            self.assertEqual([item["id"] for item in snapshot["items"]], ["chemical"])
            self.assertEqual(snapshot["items"][0]["source_id"], "chemicaldaily")
            self.assertEqual(snapshot["items"][0]["source"], "化学工業日報")
            self.assertEqual(snapshot["items"][0]["source_group"], "専門紙")


if __name__ == "__main__":
    unittest.main()


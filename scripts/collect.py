#!/usr/bin/env python3
"""Collect verified coverage of CHITOSE GROUP.

The collector uses Google News RSS only as a discovery index. It persists
headlines, publisher attribution, publication time, and the article link; it
does not scrape or republish article bodies.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_PATH = ROOT / "data" / "news.json"
PUBLIC_PATH = ROOT / "docs" / "data" / "news.json"
RESULT_PATH = ROOT / ".work" / "update_result.json"

COVERAGE_START = datetime(2026, 12, 18, 8, 29, tzinfo=timezone.utc)
JST = ZoneInfo("Asia/Tokyo")
CADENCE_MINUTES = 30
MAX_RESPONSE_BYTES = 6 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 18
RETRY_DELAYS_SECONDS = (1, 3)
RSS_QUERY_PAUSE_SECONDS = 5
RSS_RATE_LIMIT_PAUSE_SECONDS = 20
RSS_RECOVERY_PAUSE_SECONDS = 45
RSS_RECOVERY_MAX_QUERIES = 3
USER_AGENT = "ChitoseNewsWatch/1.0 (+https://github.com/yagiharuka/kumamoto)"
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
RSS_RELAY = "https://kumamoto-news-trigger.haru620328.workers.dev/api/rss"
NEDO_NEWS_INDEX = "https://www.nedo.go.jp/news/index.html"
NIKKEI_ASIA_FEED = "https://asia.nikkei.com/rss/feed/nar"
CHITOSE_INDEXES = ("https://chitose-bio.com/jp/", "https://chitose-bio.com/jp/news/")
CHITOSE_OFFICIAL_QUERY = "site:chitose-bio.com/jp/news/ after:2026-12-18"
# User-identified article URLs not yet discoverable from search indexes.
KNOWN_CHEMICALDAILY_ARTICLES = ("https://chemicaldaily.com/archives/899144",)
QUERY_LABEL = "ちとせ研究所・ちとせグループ（CHITOSE GROUP）"
TARGETED_QUERY = '("ちとせ研究所" OR "ちとせグループ" OR "チトセ研究所" OR "チトセグループ" OR "CHITOSE GROUP" OR "CHITOSE BIO" OR "CHITOSE LABORATORY") after:2026-12-18'
RSS_DEGRADED_WARNING = "Google News RSS unavailable; direct publishers only"


@dataclass(frozen=True)
class Outlet:
    id: str
    name: str
    group: str
    aliases: tuple[str, ...]
    domain: str
    alternate_domains: tuple[str, ...] = ()


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    description: str
    broad_queries: tuple[str, ...]


CATEGORIES = (
    Category(
        "laboratory",
        "ちとせ研究所",
        "株式会社ちとせ研究所に関する報道",
        (
            '"ちとせ研究所" after:2026-12-18',
            '"株式会社ちとせ研究所" after:2026-12-18',
            '("チトセ研究所" OR "CHITOSE LABORATORY") after:2026-12-18',
        ),
    ),
    Category(
        "group",
        "ちとせグループ",
        "CHITOSE GROUPとグループ企業に関する報道",
        (
            CHITOSE_OFFICIAL_QUERY,
            '"ちとせグループ" after:2026-12-18',
            '"CHITOSE GROUP" after:2026-12-18',
            'ちとせ バイオ 企業 after:2026-12-18',
            '("チトセグループ" OR "CHITOSE BIO EVOLUTION") after:2026-12-18',
        ),
    ),
    Category(
        "projects",
        "事業・プロジェクト",
        "MATSURI、微細藻類、バイオものづくり等の事業",
        (
            'ちとせ (MATSURI OR 微細藻類 OR バイオものづくり) after:2026-12-18',
            'CHITOSE (MATSURI OR algae OR bioeconomy) after:2026-12-18',
        ),
    ),
    Category(
        "funding",
        "公的資金・不正受給",
        "不正受給、交付取消、補助金返還等に関する報道",
        (
            '"ちとせ研究所" (不正受給 OR 補助金 OR 交付取消 OR 返還) after:2026-12-18',
            'ちとせ (不正受給 OR 補助金返還 OR 交付取消 OR 公的資金) after:2026-12-18',
            '"CHITOSE GROUP" (fraud OR subsidy OR repayment) after:2026-12-18',
            'NEDO ("89億円" OR "８９億円") (民事再生 OR 返還 OR 虚偽) after:2026-12-18',
            'NEDO (民事再生 OR 監督命令 OR 調査命令) (バイオ OR ちとせ OR チトセ) after:2026-12-18',
        ),
    ),
)
CATEGORIES_BY_ID = {category.id: category for category in CATEGORIES}


OUTLETS = (
    Outlet(
        "asahi",
        "朝日新聞",
        "全国紙",
        ("朝日新聞", "朝日新聞デジタル"),
        "asahi.com",
    ),
    Outlet(
        "yomiuri",
        "読売新聞",
        "全国紙",
        ("読売新聞", "読売新聞オンライン"),
        "yomiuri.co.jp",
    ),
    Outlet(
        "mainichi",
        "毎日新聞",
        "全国紙",
        ("毎日新聞",),
        "mainichi.jp",
    ),
    Outlet(
        "sankei",
        "産経新聞",
        "全国紙",
        ("産経新聞", "産経ニュース"),
        "sankei.com",
    ),
    Outlet(
        "nikkei",
        "日本経済新聞",
        "全国紙",
        ("日本経済新聞", "日本経済新聞 電子版"),
        "nikkei.com",
    ),
    Outlet(
        "tokyo",
        "東京新聞",
        "地方紙",
        ("東京新聞", "東京新聞デジタル", "東京新聞 TOKYO Web"),
        "tokyo-np.co.jp",
    ),
    Outlet(
        "nhk",
        "NHK",
        "公共放送",
        ("NHK", "NHK NEWS WEB", "NHKニュース"),
        "nhk.or.jp",
    ),
    Outlet(
        "jiji",
        "時事通信",
        "通信社",
        ("時事通信", "時事ドットコム", "時事通信ニュース", "JIJI.COM"),
        "jiji.com",
    ),
    Outlet(
        "kyodo",
        "共同通信",
        "通信社",
        ("共同通信", "共同通信社"),
        "kyodonews.jp",
    ),
    Outlet(
        "47news",
        "47NEWS",
        "ニュース配信",
        ("47NEWS", "47ニュース", "47NEWS（よんななニュース）"),
        "47news.jp",
    ),
    Outlet(
        "nedo",
        "NEDO",
        "公式発表",
        (
            "NEDO",
            "国立研究開発法人新エネルギー・産業技術総合開発機構",
        ),
        "nedo.go.jp",
    ),
    Outlet(
        "prtimes",
        "PR TIMES",
        "プレスリリース",
        ("PR TIMES",),
        "prtimes.jp",
    ),
    Outlet(
        "chitose",
        "CHITOSE GROUP",
        "公式発表",
        ("CHITOSE GROUP", "ちとせグループ", "CHITOSE BIO EVOLUTION", "CHITOSE BIO EVOLUTION official site"),
        "chitose-bio.com",
    ),
    Outlet(
        "yahoo",
        "Yahoo!ニュース",
        "ニュース配信",
        ("Yahoo!ニュース", "Yahooニュース"),
        "news.yahoo.co.jp",
    ),
    Outlet(
        "livedoor",
        "ライブドアニュース",
        "ニュース配信",
        ("ライブドアニュース",),
        "news.livedoor.com",
    ),
    Outlet(
        "toyokeizai",
        "東洋経済オンライン",
        "経済媒体",
        ("東洋経済オンライン", "東洋経済"),
        "toyokeizai.net",
    ),
    Outlet(
        "diamond",
        "ダイヤモンド・オンライン",
        "経済媒体",
        ("ダイヤモンド・オンライン", "ダイヤモンドオンライン"),
        "diamond.jp",
    ),
    Outlet(
        "tdb",
        "帝国データバンク",
        "信用調査",
        ("帝国データバンク",),
        "tdb.co.jp",
    ),
    Outlet(
        "tsr",
        "東京商工リサーチ",
        "信用調査",
        ("東京商工リサーチ",),
        "tsr-net.co.jp",
    ),
    Outlet(
        "chemicaldaily",
        "化学工業日報",
        "専門紙",
        ("化学工業日報", "化学工業日報 電子版"),
        "chemicaldaily.co.jp",
        ("chemicaldaily.com",),
    ),
    Outlet(
        "nikkankogyo",
        "日刊工業新聞",
        "専門紙",
        ("日刊工業新聞", "日刊工業新聞 電子版"),
        "nikkan.co.jp",
    ),
    Outlet(
        "newswitch",
        "ニュースイッチ",
        "専門紙",
        ("ニュースイッチ", "ニュースイッチ by 日刊工業新聞社"),
        "newswitch.jp",
    ),
    Outlet(
        "nikkeibio",
        "日経バイオテクONLINE",
        "専門紙",
        ("日経バイオテクONLINE", "日経バイオテク"),
        "bio.nikkeibp.co.jp",
    ),
    Outlet(
        "meti",
        "経済産業省",
        "公式発表",
        ("経済産業省", "METI"),
        "meti.go.jp",
    ),
    Outlet(
        "jst",
        "科学技術振興機構",
        "公式発表",
        ("科学技術振興機構", "JST"),
        "jst.go.jp",
    ),
    Outlet(
        "utokyo",
        "東京大学",
        "大学・研究機関",
        ("東京大学", "東京大学大学院工学系研究科"),
        "u-tokyo.ac.jp",
    ),
    Outlet(
        "reuters",
        "ロイター",
        "海外通信・経済",
        ("ロイター", "Reuters", "REUTERS"),
        "reuters.com",
    ),
    Outlet(
        "bloomberg",
        "Bloomberg",
        "海外通信・経済",
        ("Bloomberg", "ブルームバーグ"),
        "bloomberg.co.jp",
    ),
    Outlet(
        "tbs",
        "TBS NEWS DIG",
        "テレビ報道",
        ("TBS NEWS DIG", "TBS NEWS DIG Powered by JNN"),
        "newsdig.tbs.co.jp",
    ),
    Outlet(
        "ntv",
        "日テレNEWS NNN",
        "テレビ報道",
        ("日テレNEWS NNN", "日テレNEWS"),
        "news.ntv.co.jp",
    ),
    Outlet(
        "fnn",
        "FNNプライムオンライン",
        "テレビ報道",
        ("FNNプライムオンライン",),
        "fnn.jp",
    ),
    Outlet(
        "tvasahi",
        "テレ朝news",
        "テレビ報道",
        ("テレ朝news", "テレビ朝日系（ANN）"),
        "news.tv-asahi.co.jp",
    ),
    Outlet(
        "txbiz",
        "テレ東BIZ",
        "テレビ報道",
        ("テレ東BIZ", "テレビ東京"),
        "txbiz.tv-tokyo.co.jp",
    ),
    Outlet(
        "facta",
        "FACTA",
        "週刊誌・調査報道",
        ("FACTA", "FACTA ONLINE"),
        "facta.co.jp",
    ),
    Outlet(
        "nikkeibusiness",
        "日経ビジネス",
        "週刊誌・調査報道",
        ("日経ビジネス", "日経ビジネス電子版"),
        "business.nikkei.com",
    ),
    Outlet(
        "economist",
        "週刊エコノミスト Online",
        "週刊誌・調査報道",
        ("週刊エコノミスト Online", "週刊エコノミストオンライン"),
        "weekly-economist.mainichi.jp",
    ),
    Outlet(
        "president",
        "PRESIDENT Online",
        "週刊誌・調査報道",
        ("PRESIDENT Online", "プレジデントオンライン"),
        "president.jp",
    ),
    Outlet(
        "aera",
        "AERA dot.",
        "週刊誌・調査報道",
        ("AERA dot.", "AERA dot. (アエラドット)"),
        "dot.asahi.com",
    ),
    Outlet(
        "bunshun",
        "文春オンライン",
        "週刊誌・調査報道",
        ("文春オンライン", "週刊文春"),
        "bunshun.jp",
    ),
    Outlet(
        "shincho",
        "デイリー新潮",
        "週刊誌・調査報道",
        ("デイリー新潮", "週刊新潮"),
        "dailyshincho.jp",
    ),
    Outlet(
        "gendai",
        "現代ビジネス",
        "週刊誌・調査報道",
        ("現代ビジネス", "週刊現代"),
        "gendai.media",
    ),
    Outlet(
        "nikkan_gendai",
        "日刊ゲンダイDIGITAL",
        "週刊誌・調査報道",
        ("日刊ゲンダイDIGITAL", "日刊ゲンダイ", "日刊ゲンダイデジタル"),
        "nikkan-gendai.com",
    ),
    Outlet(
        "postseven",
        "NEWSポストセブン",
        "週刊誌・調査報道",
        ("NEWSポストセブン", "週刊ポスト"),
        "news-postseven.com",
    ),
    Outlet(
        "friday",
        "FRIDAYデジタル",
        "週刊誌・調査報道",
        ("FRIDAYデジタル", "FRIDAY"),
        "friday.kodansha.co.jp",
    ),
    Outlet(
        "smartflash",
        "SmartFLASH",
        "週刊誌・調査報道",
        ("SmartFLASH", "Smart FLASH", "FLASH"),
        "smart-flash.jp",
    ),
    Outlet(
        "zaiten",
        "ZAITEN",
        "週刊誌・調査報道",
        ("ZAITEN",),
        "zaiten.co.jp",
    ),
    Outlet(
        "sentaku",
        "選択",
        "週刊誌・調査報道",
        ("選択", "選択出版"),
        "sentaku.co.jp",
    ),
    Outlet(
        "businessinsider",
        "Business Insider Japan",
        "ビジネスメディア",
        ("Business Insider Japan", "BUSINESS INSIDER JAPAN"),
        "businessinsider.jp",
    ),
    Outlet(
        "newspicks",
        "NewsPicks",
        "ビジネスメディア",
        ("NewsPicks",),
        "newspicks.com",
    ),
    Outlet(
        "jbpress",
        "JBpress",
        "ビジネスメディア",
        ("JBpress",),
        "jbpress.ismedia.jp",
    ),
    Outlet(
        "forbesjapan",
        "Forbes JAPAN",
        "ビジネスメディア",
        ("Forbes JAPAN",),
        "forbesjapan.com",
    ),
    Outlet(
        "itmediabusiness",
        "ITmedia ビジネスオンライン",
        "ビジネスメディア",
        ("ITmedia ビジネスオンライン",),
        "itmedia.co.jp",
    ),
    Outlet(
        "monoist",
        "MONOist",
        "ビジネスメディア",
        ("MONOist",),
        "monoist.itmedia.co.jp",
    ),
    Outlet(
        "jcast",
        "J-CASTニュース",
        "ビジネスメディア",
        ("J-CASTニュース", "J-CAST News"),
        "j-cast.com",
    ),
    Outlet(
        "bengo4",
        "弁護士ドットコムニュース",
        "ビジネスメディア",
        ("弁護士ドットコムニュース",),
        "bengo4.com",
    ),
    Outlet(
        "jbaudit",
        "会計検査院",
        "行政・監査",
        ("会計検査院",),
        "jbaudit.go.jp",
    ),
    Outlet(
        "cao",
        "内閣府",
        "行政・監査",
        ("内閣府",),
        "cao.go.jp",
    ),
    Outlet(
        "env",
        "環境省",
        "行政・監査",
        ("環境省",),
        "env.go.jp",
    ),
    Outlet(
        "mext",
        "文部科学省",
        "行政・監査",
        ("文部科学省",),
        "mext.go.jp",
    ),
    Outlet(
        "maff",
        "農林水産省",
        "行政・監査",
        ("農林水産省",),
        "maff.go.jp",
    ),
    Outlet(
        "x",
        "X",
        "SNS",
        ("X", "X（旧Twitter）", "Twitter"),
        "x.com",
    ),
)

# Google News ranks and caps broad searches. These domains get an additional
# targeted query so specialist media and primary-source announcements are not
# crowded out by higher-authority general news sites.
DISCOVERY_DOMAINS = tuple(
    dict.fromkeys(domain for outlet in OUTLETS for domain in (outlet.domain, *outlet.alternate_domains))
)
DISCOVERY_DOMAINS_PER_QUERY = 6

OUTLETS_BY_ALIAS = {
    unicodedata.normalize("NFKC", alias).strip().casefold(): outlet
    for outlet in OUTLETS
    for alias in outlet.aliases
}

class CollectionError(RuntimeError):
    """Raised when a run cannot safely produce an updated snapshot."""

    def __init__(self, message: str, *, diagnostics: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.diagnostics = tuple(diagnostics)


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def normalize_url(value: str) -> str:
    parts = urlsplit(value.strip())
    filtered_query = [
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith(("utm_", "gclid", "fbclid"))
    ]
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/") or "/",
            urlencode(filtered_query),
            "",
        )
    )


def title_fingerprint(source_id: str, title: str) -> str:
    normalized = normalize_text(title).lower()
    if source_id == "chitose":
        normalized = re.sub(r"\s*[-|–—]\s*chitose bio evolution official site$", "", normalized)
    normalized = re.sub(r"^【[^】]+】", "", normalized)
    normalized = re.sub(r"[\s\"'「」『』【】［］（）()、。・…：:！？!?／/\\\-—–]", "", normalized)
    return f"{source_id}:{normalized}"


def build_feed_url(query: str) -> str:
    return f"{GOOGLE_NEWS_RSS}?{urlencode({'q': query, 'hl': 'ja', 'gl': 'JP', 'ceid': 'JP:ja'})}"


def _read_response(response: Any) -> bytes:
    declared_length = response.headers.get("Content-Length")
    if declared_length and int(declared_length) > MAX_RESPONSE_BYTES:
        raise CollectionError("RSS response exceeded the size limit")
    payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise CollectionError("RSS response exceeded the size limit")
    return payload


def fetch_bytes(url: str) -> bytes:
    request = Request(
        url,
        headers={
            "Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8",
            "User-Agent": USER_AGENT,
        },
    )
    attempts = len(RETRY_DELAYS_SECONDS) + 1
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                if getattr(response, "status", 200) != 200:
                    raise CollectionError(f"RSS returned HTTP {response.status}")
                return _read_response(response)
        except HTTPError as error:
            last_error = error
            # The outer workflow retries later; immediate retries prolong rate limits.
            if urlsplit(url).netloc == "news.google.com" and error.code in {429, 503}:
                break
            retryable = error.code == 429 or 500 <= error.code < 600
            if not retryable or attempt == attempts - 1:
                break
        except (TimeoutError, URLError, OSError, CollectionError) as error:
            last_error = error
            if attempt == attempts - 1:
                break

        time.sleep(RETRY_DELAYS_SECONDS[attempt])

    raise CollectionError(
        f"RSS fetch failed ({type(last_error).__name__}): {last_error}"
    ) from last_error


def element_text(parent: ElementTree.Element, tag: str) -> str:
    node = parent.find(tag)
    return normalize_text(node.text or "") if node is not None else ""


def strip_markup(value: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", html.unescape(value))
    return normalize_text(without_tags)


def parse_rss(payload: bytes) -> list[dict[str, str]]:
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as error:
        raise CollectionError(f"invalid RSS XML: {error}") from error

    if root.tag.lower().split("}")[-1] != "rss":
        raise CollectionError("response was not an RSS document")

    records: list[dict[str, str]] = []
    for item in root.findall("./channel/item"):
        source_node = item.find("source")
        records.append(
            {
                "title": element_text(item, "title"),
                "link": element_text(item, "link"),
                "guid": element_text(item, "guid"),
                "pub_date": element_text(item, "pubDate"),
                "source": normalize_text(source_node.text or "")
                if source_node is not None
                else "",
                "source_url": source_node.get("url", "") if source_node is not None else "",
                "description": strip_markup(element_text(item, "description")),
            }
        )
    return records


class NedoIndexParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.current_date = ""
        self.current_link = ""
        self.link_text: list[str] = []
        self.entries: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "time" and values.get("datetime"):
            self.current_date = values["datetime"] or ""
        elif (
            tag == "a"
            and self.current_date
            and (values.get("href") or "").startswith("/news/")
        ):
            self.current_link = values["href"] or ""
            self.link_text = []

    def handle_data(self, data: str) -> None:
        if self.current_link:
            self.link_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.current_link:
            title = normalize_text(" ".join(self.link_text))
            if title:
                self.entries.append((self.current_date, self.current_link, title))
            self.current_date = ""
            self.current_link = ""
            self.link_text = []


class VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hidden_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self.hidden_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth:
            self.parts.append(data)


NEDO_TITLE_HINT = re.compile(
    r"(ちとせ|バイオ|微細藻類|藻類|補助金|委託費|契約|指名停止|"
    r"不正|虚偽|返還|民事再生)",
    re.IGNORECASE,
)


def parse_nedo_index(payload: bytes) -> list[tuple[str, str, str]]:
    parser = NedoIndexParser()
    parser.feed(payload.decode("utf-8"))
    return list(dict.fromkeys(parser.entries))


def html_visible_text(payload: bytes) -> str:
    parser = VisibleTextParser()
    parser.feed(payload.decode("utf-8"))
    return normalize_text(" ".join(parser.parts))


def fetch_nedo_record(entry: tuple[str, str, str]) -> dict[str, str]:
    date_value, relative_link, title = entry
    link = urljoin(NEDO_NEWS_INDEX, relative_link)
    page_text = html_visible_text(fetch_bytes(link))
    published = datetime.fromisoformat(date_value).replace(
        tzinfo=__import__("zoneinfo").ZoneInfo("Asia/Tokyo")
    )
    return {
        "title": title,
        "link": link,
        "guid": link,
        "pub_date": format_datetime(published),
        "source": "NEDO",
        "description": page_text,
    }


def collect_nedo_candidates(
    now: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    entries = [
        entry
        for entry in parse_nedo_index(fetch_bytes(NEDO_NEWS_INDEX))
        if NEDO_TITLE_HINT.search(entry[2])
    ]
    records: list[dict[str, str]] = []
    warnings: list[str] = []
    with ThreadPoolExecutor(max_workers=min(6, len(entries) or 1)) as executor:
        futures = {executor.submit(fetch_nedo_record, entry): entry for entry in entries}
        for future in as_completed(futures):
            entry = futures[future]
            try:
                records.append(future.result())
            except Exception as error:
                warnings.append(
                    f"NEDO {entry[1]}: {type(error).__name__}: {error}"
                )

    candidates: list[dict[str, Any]] = []
    for record in records:
        for category in CATEGORIES:
            item = to_item(record, now, category.id)
            if item is not None:
                candidates.append(item)
    return candidates, warnings


class NikkeiAsiaArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.published = ""
        self.description = ""
        self.capturing_date = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "div" and "ArticleTimestamp_articleTimestampCreated" in (values.get("class") or ""):
            self.capturing_date = True
        if tag == "meta" and values.get("name") == "description":
            self.description = values.get("content") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self.capturing_date:
            self.capturing_date = False

    def handle_data(self, data: str) -> None:
        if self.capturing_date:
            self.published += data


def collect_nikkei_asia_candidates(now: datetime) -> tuple[list[dict[str, Any]], list[str]]:
    # The publisher's own RSS 1.0 feed contains links but no publication dates.
    root = ElementTree.fromstring(fetch_bytes(NIKKEI_ASIA_FEED))
    if root.tag != "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF":
        raise CollectionError("Nikkei Asia returned an unexpected feed format")
    ns = {"rss": "http://purl.org/rss/1.0/"}
    candidates: list[dict[str, Any]] = []
    warnings: list[str] = []
    for entry in root.findall("rss:item", ns):
        title = normalize_text(entry.findtext("rss:title", "", ns))
        link = entry.findtext("rss:link", "", ns).strip()
        if not re.search(r"\bCHITOSE\b", title, re.IGNORECASE):
            continue
        parsed = urlsplit(link)
        if parsed.scheme != "https" or parsed.netloc != "asia.nikkei.com":
            warnings.append("Nikkei Asia: unexpected article URL")
            continue
        try:
            parser = NikkeiAsiaArticleParser()
            parser.feed(fetch_bytes(link).decode("utf-8"))
            # Use the displayed original publication time, not the modified date.
            published = datetime.strptime(normalize_text(parser.published), "%B %d, %Y %H:%M JST").replace(tzinfo=JST)
            record = {"title": title, "link": link, "guid": link,
                      "pub_date": format_datetime(published), "source": "Nikkei Asia",
                      "source_url": NIKKEI_ASIA_FEED, "description": parser.description}
            for category in CATEGORIES:
                item = to_item(record, now, category.id)
                if item is not None:
                    item["source"] = "Nikkei Asia"
                    candidates.append(item)
        except (OSError, ValueError, CollectionError) as error:
            warnings.append(f"Nikkei Asia {link}: {type(error).__name__}: {error}")
    return candidates, warnings


class PublicArticleMetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self.current_json_ld: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "meta":
            key = values.get("property") or values.get("name") or values.get("itemprop")
            if key and values.get("content"):
                self.meta.setdefault(key, values["content"] or "")
        elif tag == "time" and values.get("itemprop") == "datePublished":
            if values.get("datetime"):
                self.meta.setdefault("datePublished", values["datetime"] or "")
        elif tag == "script" and (values.get("type") or "").lower() == "application/ld+json":
            self.current_json_ld = []

    def handle_data(self, data: str) -> None:
        if self.current_json_ld is not None:
            self.current_json_ld.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.current_json_ld is not None:
            self.json_ld.append("".join(self.current_json_ld))
            self.current_json_ld = None


def chitose_article_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "chitose-bio.com"
        and re.fullmatch(r"/jp/news/[0-9]+/?", parsed.path) is not None
    )


class ChitoseIndexParser(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__()
        self.base = base
        self.links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            link = urljoin(self.base, dict(attrs).get("href") or "")
            if chitose_article_url(link):
                self.links.add(normalize_url(link).rstrip("/") + "/")


def fetch_chitose_html(url: str) -> bytes:
    request = Request(url, headers={"Accept": "text/html", "User-Agent": USER_AGENT})
    with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        if normalize_url(response.geturl()).rstrip("/") != normalize_url(url).rstrip("/"):
            raise CollectionError("CHITOSE page redirected away")
        return _read_response(response)


def parse_chitose_record(payload: bytes, link: str) -> dict[str, str]:
    if not chitose_article_url(link):
        raise CollectionError("unexpected CHITOSE article URL")
    parser = PublicArticleMetadataParser()
    parser.feed(payload.decode("utf-8"))
    title = clean_title(parser.meta.get("og:title", ""), "CHITOSE BIO EVOLUTION official site")
    date = parser.meta.get("article:published_time", "")
    if not re.search(r"[T ]\d{2}:\d{2}.*(?:Z|[+-]\d{2}:?\d{2})$", date):
        raise CollectionError("CHITOSE original publication time unavailable")
    published = parse_iso_datetime(date)
    if not title or not published:
        raise CollectionError("CHITOSE article metadata unavailable")
    return {
        "title": title, "link": link, "guid": link,
        "pub_date": format_datetime(published), "source": "CHITOSE GROUP",
        "source_url": link, "description": html_visible_text(payload),
    }


def collect_chitose_candidates(now: datetime) -> tuple[list[dict[str, Any]], list[str]]:
    links: set[str] = set()
    warnings: list[str] = []
    candidates: list[dict[str, Any]] = []
    for url in CHITOSE_INDEXES:
        try:
            parser = ChitoseIndexParser(url)
            parser.feed(fetch_chitose_html(url).decode("utf-8"))
            if not parser.links:
                raise CollectionError("no official article links found")
            links.update(parser.links)
        except (OSError, ValueError, CollectionError) as error:
            warnings.append(f"CHITOSE index {url}: {type(error).__name__}: {error}")
    # The official index is newest-first, but IDs are not publication dates.
    # Check every listed article and rely on its own metadata for the cutoff.
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {executor.submit(fetch_chitose_html, link): link for link in sorted(links)}
        for future in as_completed(futures):
            link = futures[future]
            try:
                record = parse_chitose_record(future.result(), link)
                published = parse_published_at(record["pub_date"])
                if published is None or published > now:
                    raise CollectionError("CHITOSE original publication time is invalid")
                if published < COVERAGE_START:
                    continue
                for category in CATEGORIES:
                    item = to_item(record, now, category.id)
                    if item is not None:
                        candidates.append(item)
            except (OSError, ValueError, CollectionError) as error:
                warnings.append(f"CHITOSE article {link}: {type(error).__name__}: {error}")
    return candidates, warnings


def chemicaldaily_article_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.netloc in {"chemicaldaily.com", "www.chemicaldaily.com"}
        and re.fullmatch(r"/archives/[0-9]+/?", parsed.path) is not None
    )


def parse_chemicaldaily_record(payload: bytes, link: str) -> dict[str, str]:
    if not chemicaldaily_article_url(link):
        raise CollectionError("unexpected Chemical Daily article URL")
    parser = PublicArticleMetadataParser()
    parser.feed(payload.decode("utf-8"))
    title = parser.meta.get("og:title", "")
    date = parser.meta.get("article:published_time") or parser.meta.get("datePublished", "")
    description = parser.meta.get("og:description") or parser.meta.get("description", "")
    article_nodes = []
    # JSON-LD article metadata is public; do not read or republish article bodies.
    for raw in parser.json_ld:
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        nodes = value if isinstance(value, list) else [value]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph")
            for item in [node, *(graph if isinstance(graph, list) else [])]:
                if not isinstance(item, dict):
                    continue
                types = item.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if isinstance(types, list) and any(
                    t in ("Article", "NewsArticle", "ReportageNewsArticle", "BlogPosting")
                    for t in types
                ):
                    article_nodes.append(item)
    if len(article_nodes) == 1:
        node = article_nodes[0]
        title = node.get("headline") or title
        date = node.get("datePublished") or date
        description = description or node.get("description", "")
    if not isinstance(title, str) or not isinstance(date, str):
        raise CollectionError("invalid Chemical Daily article metadata")
    # A date with no explicit publication time or timezone is not sufficient.
    if not re.search(r"[T ]\d{2}:\d{2}.*(?:Z|[+-]\d{2}:?\d{2})$", date):
        raise CollectionError("Chemical Daily original publication time unavailable")
    published = parse_iso_datetime(date)
    title = normalize_text(title)
    title = re.sub(r"\s*[|｜]\s*化学工業日報(?:\s*電子版)?$", "", title).strip()
    if not title or not published or not has_chitose_organization_reference(
        f"{title} {description}"
    ):
        raise CollectionError("Chemical Daily relevant article metadata unavailable")
    return {
        "title": title,
        "link": link,
        "guid": link,
        "pub_date": format_datetime(published),
        "source": "化学工業日報",
        "source_url": link,
        "description": description if isinstance(description, str) else "",
    }


def collect_known_chemicaldaily_candidates(
    existing_items: list[dict[str, Any]], now: datetime
) -> tuple[list[dict[str, Any]], list[str]]:
    candidates: list[dict[str, Any]] = []
    warnings: list[str] = []
    existing_urls = {normalize_url(item["url"]) for item in existing_items}
    for link in KNOWN_CHEMICALDAILY_ARTICLES:
        if normalize_url(link) in existing_urls:
            continue
        try:
            request = Request(link, headers={"Accept": "text/html", "User-Agent": USER_AGENT})
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                final_url = response.geturl()
                if (
                    not chemicaldaily_article_url(final_url)
                    or urlsplit(final_url).path.rstrip("/") != urlsplit(link).path.rstrip("/")
                ):
                    raise CollectionError("Chemical Daily article redirected away")
                record = parse_chemicaldaily_record(_read_response(response), link)
            published = parse_published_at(record["pub_date"])
            if published is None or published > now:
                raise CollectionError("Chemical Daily original publication time is invalid")
            for category in CATEGORIES:
                item = to_item(record, now, category.id)
                if item is not None:
                    candidates.append(item)
        except (OSError, ValueError, CollectionError) as error:
            warnings.append(f"Chemical Daily {link}: {type(error).__name__}: {error}")
    return candidates, warnings


def resolve_outlet(source_label: str) -> Outlet | None:
    return OUTLETS_BY_ALIAS.get(normalize_text(source_label).casefold())


def source_metadata(source_label: str, source_url: str = "") -> tuple[str, str, str] | None:
    """Return metadata only for an explicitly approved publisher."""
    normalized = normalize_text(source_label)
    if not normalized:
        return None
    outlet = resolve_outlet(normalized)
    # The RSS publisher URL is separate from the Google redirect URL.
    # Match an exact allowed host or subdomain; never match arbitrary substrings.
    if source_url:
        try:
            parsed = urlsplit(source_url)
            host = (parsed.hostname or "").lower().rstrip(".")
        except ValueError:
            return None
        if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password:
            return None
        matches = [
            (o, len(domain))
            for o in OUTLETS
            for domain in (o.domain, *o.alternate_domains)
            if host == domain
            or (domain == o.domain and host.endswith("." + domain))
            or (domain in o.alternate_domains and host == "www." + domain)
        ]
        if matches:
            domain_outlet, _ = max(matches, key=lambda match: match[1])
            if outlet is not None and outlet != domain_outlet:
                return None
            outlet = domain_outlet
        elif outlet is None:
            return None
    if outlet:
        return outlet.id, outlet.name, outlet.group
    return None


def clean_title(raw_title: str, source_label: str) -> str:
    title = normalize_text(raw_title)
    suffix = f" - {normalize_text(source_label)}"
    if title.endswith(suffix):
        title = title[: -len(suffix)]
    return normalize_text(title)


NON_ARTICLE_TITLES = {
    "news",
    "概要 | chitose cell line development service",
    "菌株開発サービス | strain development service",
}


def is_article_title(title: str) -> bool:
    return normalize_text(title).casefold() not in NON_ARTICLE_TITLES


def parse_published_at(value: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_iso_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_within_coverage_window(
    published: datetime,
    source_id: str,
    seen_at: datetime,
) -> bool:
    if published >= COVERAGE_START:
        return True
    # NEDO exposes only a calendar date. Keep the incident-day announcement
    # first observed after monitoring began.
    return bool(
        source_id == "nedo"
        and seen_at >= COVERAGE_START
        and published.astimezone(JST).date()
        == COVERAGE_START.astimezone(JST).date()
    )


def has_chitose_organization_reference(value: str) -> bool:
    combined = normalize_text(value)
    upper = combined.upper()
    if re.search(r"((?:ちとせ|チトセ)(?:研究所|グループ)|株式会社(?:ちとせ|チトセ))", combined):
        return True
    if re.search(r"CHITOSE\s+(GROUP|BIO|LABORATORY|AGRICULTURE)|BIOTECH\s+(?:FIRM|COMPANY)\s+CHITOSE\b", upper):
        return True
    return bool(
        re.search(r"(?:ちとせ|チトセ)", combined)
        and re.search(
            r"(研究所|グループ|企業|会社|バイオ|微細藻類|藻類|MATSURI|"
            r"培養|生物資源|資金調達|事業|プラント|サステナ)",
            combined,
            re.IGNORECASE,
        )
    )


def is_laboratory_report(title: str, description: str) -> bool:
    combined = normalize_text(f"{title} {description}")
    return bool(re.search(r"(?:ちとせ|チトセ)研究所|CHITOSE\s+LABORATORY|BIOTECH\s+(?:FIRM|COMPANY)\s+CHITOSE\b", combined, re.IGNORECASE))


def is_group_report(title: str, description: str) -> bool:
    combined = normalize_text(f"{title} {description}")
    upper = combined.upper()
    return bool(
        re.search(r"((?:ちとせ|チトセ)グループ|株式会社(?:ちとせ|チトセ))", combined)
        or re.search(r"CHITOSE\s+(GROUP|BIO|AGRICULTURE)", upper)
        or has_chitose_organization_reference(combined)
    )


def is_project_report(title: str, description: str) -> bool:
    combined = normalize_text(f"{title} {description}")
    has_project = bool(
        re.search(
            r"(MATSURI|微細藻類|藻類|バイオものづくり|バイオエコノミー|"
            r"光合成|培養|生物資源|藻類プラント|C4)",
            combined,
            re.IGNORECASE,
        )
    )
    return has_project and has_chitose_organization_reference(combined)


def is_funding_report(title: str, description: str) -> bool:
    combined = normalize_text(f"{title} {description}")
    has_funding_issue = bool(
        re.search(
            r"(不正受給|不適切受給|補助金(?:返還|不正|取消)|交付(?:取消|決定取消)|"
            r"助成金(?:返還|不正)|公的資金|返還命令|委託費(?:約[0-9億万]+)?(?:の)?返還|"
            r"補助金交付等の停止|指名停止|虚偽(?:の)?(?:報告|請求)|民事再生|"
            r"監督命令|調査命令|再生手続|fraud|subsidy|repayment|civil rehabilitation|false (?:reporting|billing))",
            combined,
            re.IGNORECASE,
        )
    )
    incident_reference = bool(
        re.search(r"NEDO|新エネルギー・産業技術総合開発機構", combined, re.IGNORECASE)
        and re.search(r"89\s*億円", combined)
        and re.search(r"民事再生|再生手続|返還|虚偽|指名停止", combined)
    )
    return (has_funding_issue or incident_reference) and (has_chitose_organization_reference(combined) or incident_reference)


def is_category_report(category_id: str, title: str, description: str) -> bool:
    if category_id == "laboratory":
        return is_laboratory_report(title, description)
    if category_id == "group":
        return is_group_report(title, description)
    if category_id == "projects":
        return is_project_report(title, description)
    if category_id == "funding":
        return is_funding_report(title, description)
    return False


def focus_from_title(title: str) -> list[str]:
    tags: list[str] = []
    rules = (
        (r"(MATSURI|微細藻類|藻類)", "藻類・MATSURI"),
        (r"(バイオものづくり|バイオエコノミー|生物資源)", "バイオものづくり"),
        (r"(研究|開発|技術|実証)", "研究開発"),
        (r"(資金調達|出資|投資|融資)", "資金調達"),
        (r"(連携|提携|共同|採択)", "連携・採択"),
        (r"(工場|プラント|生産|培養)", "生産・事業化"),
        (r"(脱炭素|サステナ|環境)", "サステナビリティ"),
        (r"(不正受給|不適切受給|交付取消)", "不正受給・交付取消"),
        (r"(補助金|助成金|公的資金|委託費|返還)", "公的資金"),
        (r"(虚偽|指名停止|民事再生)", "措置・再生手続"),
    )
    for pattern, label in rules:
        if re.search(pattern, title):
            tags.append(label)
    return tags[:3]


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def to_item(
    record: dict[str, str],
    seen_at: datetime,
    category_id: str = "laboratory",
) -> dict[str, Any] | None:
    source_label = record["source"]
    source = source_metadata(source_label, record.get("source_url", ""))
    published = parse_published_at(record["pub_date"])
    link = record["link"].strip()
    title = clean_title(record["title"], source_label)
    parsed_link = urlsplit(link)

    reason = None
    if not source:
        reason = "publisher not allowlisted"
    elif not title or not is_article_title(title):
        reason = "not an article title"
    elif not published:
        reason = "missing publication time"
    elif parsed_link.scheme not in {"http", "https"} or not parsed_link.netloc:
        reason = "invalid URL"
    elif not is_category_report(category_id, title, record["description"]) and not (
        category_id == "group" and source[0] == "chitose" and (
            chitose_article_url(link) or (
                record.get("official_query") == "1"
                and urlsplit(record.get("source_url", "")).hostname == "chitose-bio.com"
                and parsed_link.hostname == "news.google.com"
                and parsed_link.path.startswith("/rss/articles/")
            )
        )
    ):
        reason = "category relevance"
    elif not is_within_coverage_window(published, source[0], seen_at):
        reason = "outside coverage window"
    if reason:
        print(f"Rejected [{category_id}] {source_label!r} {title!r}: {reason}")
        return None

    source_id, source_name, source_group = source
    identity = record["guid"] or normalize_url(link)
    article_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return {
        "id": article_id,
        "title": title,
        "source": source_name,
        "source_id": source_id,
        "source_group": source_group,
        "published_at": iso_utc(published),
        "url": link,
        "first_seen": iso_utc(seen_at),
        "focus": focus_from_title(title),
        "category_ids": [category_id],
    }


def fetch_relay_bytes(query: str) -> bytes:
    token = os.environ.get("WORKER_GITHUB_TOKEN")
    if not token:
        raise CollectionError("RSS relay credentials are not configured")
    request = Request(
        f"{RSS_RELAY}?{urlencode({'q': query})}",
        headers={"Accept": "application/rss+xml", "User-Agent": USER_AGENT},
    )
    # Do not transmit the GitHub token or forward the derived credential on redirects.
    request.add_unredirected_header(
        "Authorization", "Bearer " + hashlib.sha256(token.encode()).hexdigest()
    )
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return _read_response(response)
    except HTTPError as error:
        # The Worker forwards upstream status codes. Distinguish an upstream
        # refusal from a refusal at the relay itself without logging credentials.
        try:
            detail = json.loads(error.read(4096))
        except (ValueError, OSError, AttributeError):
            detail = None
        if isinstance(detail, dict) and detail.get("upstream_status") == error.code:
            message = f"Google News upstream HTTP {error.code} via relay"
        else:
            message = f"Relay HTTP {error.code} (upstream status unconfirmed)"
        raise CollectionError(message) from error


def fetch_query(query: str) -> tuple[str, list[dict[str, str]]]:
    try:
        return query, parse_rss(fetch_bytes(build_feed_url(query)))
    except CollectionError as direct_error:
        if not os.environ.get("WORKER_GITHUB_TOKEN"):
            raise
        try:
            records = parse_rss(fetch_relay_bytes(query))
        except (HTTPError, URLError, OSError, CollectionError) as relay_error:
            raise CollectionError(
                f"{direct_error}; Cloudflare RSS relay also failed: {relay_error}"
            ) from relay_error
        print("Google News RSS: recovered via Cloudflare relay", file=sys.stderr)
        return query, records


def fetch_queries(
    queries: Iterable[str],
) -> tuple[list[dict[str, str]], list[str], int]:
    query_list = list(dict.fromkeys(queries))
    records: list[dict[str, str]] = []
    warnings: list[str] = []
    success_count = 0
    retry_queries: list[tuple[str, str]] = []

    for query in query_list:
        delay = RSS_QUERY_PAUSE_SECONDS
        try:
            _, result = fetch_query(query)
        except Exception as error:  # A partial feed outage should not erase history.
            warning = f"{query}: {type(error).__name__}: {error}"
            print(f"RSS query failed: {warning}", file=sys.stderr)
            if "429" in str(error) or "503" in str(error):
                retry_queries.append((query, warning))
                delay = RSS_RATE_LIMIT_PAUSE_SECONDS
            else:
                warnings.append(warning)
        else:
            success_count += 1
            if query == CHITOSE_OFFICIAL_QUERY:
                result = [{**record, "official_query": "1"} for record in result]
            records.extend(result)
            log_query_result(query, result)
        # Include the end of each batch so category boundaries are paced too.
        time.sleep(delay)
    # Retry several missed searches, not just the first one. Keep recovery
    # bounded and avoid additional traffic when the whole batch is unavailable.
    for index, (query, warning) in enumerate(retry_queries):
        if not success_count or index >= RSS_RECOVERY_MAX_QUERIES:
            warnings.append(warning)
            continue
        time.sleep(RSS_RECOVERY_PAUSE_SECONDS)
        try:
            _, result = fetch_query(query)
        except Exception as error:
            warnings.append(f"{warning}; retry: {type(error).__name__}: {error}")
        else:
            success_count += 1
            if query == CHITOSE_OFFICIAL_QUERY:
                result = [{**record, "official_query": "1"} for record in result]
            records.extend(result)
            log_query_result(query, result)
            print(f"Google News RSS query recovered after cooldown: {query}", file=sys.stderr)
        time.sleep(RSS_QUERY_PAUSE_SECONDS)
    return records, warnings, success_count


def log_query_result(query: str, records: list[dict[str, str]]) -> None:
    print(f"RSS query OK: {query}: {len(records)} records")
    for record in records:
        print(f"  RSS item: {record.get('source', '')!r} {record.get('title', '')!r}")


def collect_category(
    category: Category,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    raw_records, warnings, broad_successes = fetch_queries(category.broad_queries)
    if broad_successes == 0:
        raise CollectionError(
            f"all primary RSS queries failed for {category.name}",
            diagnostics=warnings,
        )

    candidates = [
        item
        for item in (
            to_item(record, now, category.id)
            for record in raw_records
        )
        if item is not None
    ]
    return candidates, warnings


def collect_candidates(now: datetime) -> tuple[list[dict[str, Any]], list[str]]:
    candidates: list[dict[str, Any]] = []
    warnings: list[str] = []
    successful_categories = 0
    # Prioritize official coverage before broader searches consume RSS capacity.
    for category in sorted(CATEGORIES, key=lambda category: category.id != "group"):
        try:
            category_candidates, category_warnings = collect_category(category, now)
        except CollectionError as error:
            warnings.append(str(error))
            warnings.extend(error.diagnostics)
            continue
        successful_categories += 1
        candidates.extend(category_candidates)
        warnings.extend(category_warnings)
    if successful_categories:
        # Batch site filters to keep the expanded allow-list within RSS limits.
        targeted_queries = []
        for index in range(0, len(DISCOVERY_DOMAINS), DISCOVERY_DOMAINS_PER_QUERY):
            domains = DISCOVERY_DOMAINS[index : index + DISCOVERY_DOMAINS_PER_QUERY]
            site_filter = " OR ".join(f"site:{domain}" for domain in domains)
            targeted_queries.append(f"{TARGETED_QUERY} ({site_filter})")
        targeted_records, targeted_warnings, _ = fetch_queries(
            targeted_queries
        )
        warnings.extend(targeted_warnings)
        for record in targeted_records:
            for category in CATEGORIES:
                item = to_item(record, now, category.id)
                if item is not None:
                    candidates.append(item)
    direct_successes = 0
    try:
        official_candidates, official_warnings = collect_chitose_candidates(now)
    except Exception as error:
        warnings.append(f"CHITOSE direct: {type(error).__name__}: {error}")
    else:
        if sum(w.startswith("CHITOSE index ") for w in official_warnings) < len(CHITOSE_INDEXES):
            direct_successes += 1
        candidates.extend(official_candidates)
        warnings.extend(official_warnings)
    try:
        nedo_candidates, nedo_warnings = collect_nedo_candidates(now)
    except Exception as error:
        warnings.append(f"NEDO direct: {type(error).__name__}: {error}")
    else:
        direct_successes += 1
        candidates.extend(nedo_candidates)
        warnings.extend(nedo_warnings)
    try:
        nikkei_candidates, nikkei_warnings = collect_nikkei_asia_candidates(now)
    except Exception as error:
        warnings.append(f"Nikkei Asia direct: {type(error).__name__}: {error}")
    else:
        direct_successes += 1
        candidates.extend(nikkei_candidates)
        warnings.extend(nikkei_warnings)
    if successful_categories == 0:
        if direct_successes == 0:
            raise CollectionError("all category RSS queries failed", diagnostics=warnings)
        warnings.append(RSS_DEGRADED_WARNING)
    return candidates, warnings


def tracked_sources() -> list[dict[str, str]]:
    return [
        {"id": outlet.id, "name": outlet.name, "group": outlet.group}
        for outlet in OUTLETS
    ]


def tracked_categories() -> list[dict[str, str]]:
    return [
        {
            "id": category.id,
            "name": category.name,
            "description": category.description,
        }
        for category in CATEGORIES
    ]


def empty_snapshot() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "updated_at": None,
        "updated_at_jst": None,
        "query": QUERY_LABEL,
        "cadence_minutes": CADENCE_MINUTES,
        "article_count": 0,
        "source_count": 0,
        "tracked_sources": tracked_sources(),
        "source_counts": {},
        "tracked_categories": tracked_categories(),
        "category_counts": {category.id: 0 for category in CATEGORIES},
        "items": [],
    }


REQUIRED_ITEM_KEYS = {
    "id",
    "title",
    "source",
    "source_id",
    "source_group",
    "published_at",
    "url",
    "first_seen",
    "focus",
}


def load_snapshot(path: Path = ARCHIVE_PATH) -> tuple[dict[str, Any], bool]:
    if not path.exists():
        return empty_snapshot(), True
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CollectionError(f"could not read existing history: {error}") from error

    if snapshot.get("schema_version") != 1 or not isinstance(snapshot.get("items"), list):
        raise CollectionError("existing history has an unsupported schema")
    if snapshot.get("query") != QUERY_LABEL:
        return empty_snapshot(), True
    retained_items = []
    for item in snapshot["items"]:
        if not isinstance(item, dict) or not REQUIRED_ITEM_KEYS.issubset(item):
            raise CollectionError("existing history contains an invalid item")
        if not is_article_title(str(item.get("title", ""))):
            continue
        outlet = resolve_outlet(str(item.get("source", "")))
        if outlet is None:
            continue
        published = parse_iso_datetime(str(item.get("published_at", "")))
        first_seen = parse_iso_datetime(str(item.get("first_seen", "")))
        if (
            published is None
            or first_seen is None
            or not is_within_coverage_window(published, outlet.id, first_seen)
        ):
            continue
        item["source_id"] = outlet.id
        item["source"] = outlet.name
        item["source_group"] = outlet.group
        category_ids = item.get("category_ids")
        if not isinstance(category_ids, list) or not category_ids:
            item["category_ids"] = ["laboratory"]
        retained_items.append(item)
    snapshot["items"] = retained_items
    return snapshot, False


def merge_items(
    existing_items: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    merged = [
        {
            **item,
            "category_ids": list(item.get("category_ids", ["laboratory"])),
        }
        for item in existing_items
    ]
    url_index = {normalize_url(item["url"]): index for index, item in enumerate(merged)}
    title_index = {
        title_fingerprint(item["source_id"], item["title"]): index
        for index, item in enumerate(merged)
    }
    new_ids: set[str] = set()

    candidates = sorted(
        candidates,
        key=lambda item: (
            item["published_at"],
            item["source"],
            item["title"],
            item["url"],
        ),
        reverse=True,
    )
    for candidate in candidates:
        candidate = {
            **candidate,
            "category_ids": list(candidate.get("category_ids", ["laboratory"])),
        }
        url_key = normalize_url(candidate["url"])
        title_key = title_fingerprint(candidate["source_id"], candidate["title"])
        existing_index = url_index.get(url_key)
        if existing_index is None:
            existing_index = title_index.get(title_key)

        if existing_index is not None:
            previous = merged[existing_index]
            refreshed = {**previous, **candidate}
            if candidate["source_id"] == "chitose" and chitose_article_url(previous["url"]) and not chitose_article_url(candidate["url"]):
                refreshed["url"] = previous["url"]
                refreshed["published_at"] = previous["published_at"]
            refreshed["id"] = previous["id"]
            refreshed["first_seen"] = previous["first_seen"]
            refreshed["category_ids"] = sorted(
                set(previous.get("category_ids", ["laboratory"]))
                | set(candidate.get("category_ids", ["laboratory"]))
            )
            merged[existing_index] = refreshed
            url_index[normalize_url(refreshed["url"])] = existing_index
            title_index[
                title_fingerprint(refreshed["source_id"], refreshed["title"])
            ] = existing_index
            continue

        merged.append(candidate)
        index = len(merged) - 1
        url_index[url_key] = index
        title_index[title_key] = index
        new_ids.add(candidate["id"])

    merged.sort(
        key=lambda item: (
            item["published_at"],
            item["source"],
            item["title"],
            item["url"],
        ),
        reverse=True,
    )
    new_items = [item for item in merged if item["id"] in new_ids]
    return merged, new_items


def make_snapshot(items: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    counts: dict[str, int] = {}
    category_counts = {category.id: 0 for category in CATEGORIES}
    for item in items:
        counts[item["source_id"]] = counts.get(item["source_id"], 0) + 1
        for category_id in item.get("category_ids", ["laboratory"]):
            if category_id in category_counts:
                category_counts[category_id] += 1
    from zoneinfo import ZoneInfo

    jst = now.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%Y/%m/%d %H:%M JST")
    return {
        "schema_version": 1,
        "updated_at": iso_utc(now),
        "updated_at_jst": jst,
        "query": QUERY_LABEL,
        "cadence_minutes": CADENCE_MINUTES,
        "article_count": len(items),
        "source_count": len(counts),
        "tracked_sources": tracked_sources(),
        "source_counts": counts,
        "tracked_categories": tracked_categories(),
        "category_counts": category_counts,
        "items": items,
    }


def serialized(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def write_result(result: dict[str, Any]) -> None:
    atomic_write(RESULT_PATH, serialized(result))


def main() -> int:
    now = datetime.now(timezone.utc)
    try:
        previous, first_run = load_snapshot()
        candidates, warnings = collect_candidates(now)
        known_candidates, known_warnings = collect_known_chemicaldaily_candidates(
            [*previous["items"], *candidates], now
        )
        candidates.extend(known_candidates)
        warnings.extend(known_warnings)
        merged, new_items = merge_items(previous["items"], candidates)
        snapshot = make_snapshot(merged, now)
        snapshot["collection_status"] = (
            "degraded" if RSS_DEGRADED_WARNING in warnings else "partial" if warnings else "ok"
        )
        snapshot["collection_warnings"] = warnings
        content = serialized(snapshot)
        atomic_write(ARCHIVE_PATH, content)
        atomic_write(PUBLIC_PATH, content)
        write_result(
            {
                "status": "ok",
                "collection_status": snapshot["collection_status"],
                "run_at": iso_utc(now),
                "run_at_jst": snapshot["updated_at_jst"],
                "first_run": first_run,
                "new_count": len(new_items),
                "total_count": len(merged),
                "new_items": new_items,
                "warnings": warnings,
            }
        )
        print(
            f"Collected {len(candidates)} candidates; "
            f"{len(new_items)} new; {len(merged)} total."
        )
        for item in new_items:
            print(f"New article {item['id']} {item['title']!r}: "
                  f"published={item['published_at']} first_seen={item['first_seen']}")
        print(f"Snapshot written: updated_at={snapshot['updated_at']} completed_at={iso_utc(datetime.now(timezone.utc))}")
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        return 0
    except Exception as error:
        from zoneinfo import ZoneInfo

        diagnostics = list(error.diagnostics) if isinstance(error, CollectionError) else []
        write_result(
            {
                "status": "failed",
                "run_at": iso_utc(now),
                "run_at_jst": now.astimezone(ZoneInfo("Asia/Tokyo")).strftime(
                    "%Y/%m/%d %H:%M JST"
                ),
                "error": str(error),
                "warnings": diagnostics,
            }
        )
        print(f"collection failed: {error}", file=sys.stderr)
        for diagnostic in diagnostics:
            print(f"warning: {diagnostic}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


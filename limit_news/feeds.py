from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import trafilatura
from bs4 import BeautifulSoup

from .http import public_url
from .models import utcnow

log = logging.getLogger(__name__)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_url(url: str) -> str:
    parts = urlsplit(public_url(url.strip()))
    tracking = {"fbclid", "gclid", "mc_cid", "mc_eid", "ocid"}
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in tracking
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", urlencode(sorted(query)), ""))


def plain_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for tag in soup.find_all(["p", "div", "br", "li", "h2", "h3"]):
        tag.insert_before("\n")
    return re.sub(r"\n{3,}", "\n\n", soup.get_text(" ")).strip()


@dataclass
class ArticleCandidate:
    url: str
    title: str
    summary: str
    content: str
    language: str
    content_kind: str
    published_at: datetime | None
    entry_id: str
    images: list[dict] = field(default_factory=list)
    blocks: list[dict] = field(default_factory=list)


def image_from_tag(img, base_url):
    description = img.get("alt", "")
    if re.search(r"二维码|公众号|扫码|qrcode|qr_code|avatar|logo", description, re.I):
        return None
    raw = next(
        (
            img.get(key)
            for key in ["data-original", "data-src", "data-lazy-src", "data-actualsrc", "src"]
            if img.get(key) and not str(img.get(key)).startswith("data:")
        ),
        "",
    )
    # Use the largest offered rendition, rather than the tiny RSS/lazy placeholder.
    offered = []
    picture = img.find_parent("picture")
    for tag in [img] + (picture.find_all("source") if picture else []):
        for value in (tag.get("srcset", ""), tag.get("data-srcset", "")):
            for item in value.split(","):
                parts = item.strip().split()
                if len(parts) == 2 and re.fullmatch(r"\d+(?:\.\d+)?[wx]", parts[1]):
                    offered.append((float(parts[1][:-1]), parts[0]))
                elif len(parts) == 1 and parts[0].startswith(("http://", "https://", "/")):
                    query = dict(parse_qsl(urlsplit(parts[0]).query))
                    try:
                        size = float(query.get("width", query.get("w", 1))) * float(query.get("dpr", 1))
                    except ValueError:
                        size = 1
                    offered.append((size, parts[0]))
    if offered:
        raw = max(offered)[1]
    if not raw or "@@" in raw or "{{" in raw:
        return None
    try:
        url = public_url(urljoin(base_url, raw))
    except ValueError:
        return None
    if str(img.get("width", "")).isdigit() and str(img.get("height", "")).isdigit():
        if int(img["width"]) < 140 and int(img["height"]) < 140:
            return None
    container = img.find_parent("figure") or img.parent
    caption_tag = (
        container.select_one(".img_descr, .caption, figcaption, .InlineImage-imageCaption") if container else None
    )
    credit_tag = (
        container.select_one('[class*="credit"], [class*="Credit"], [class*="copyright"], .InlineImage-imageCredit')
        if container
        else None
    )
    caption = plain_text(str(caption_tag)) if caption_tag else description
    credit = plain_text(str(credit_tag)) if credit_tag else ""
    if not credit:
        match = re.search(r"(?:Photograph|Photo|Image|Credit|图片来源|摄影)\s*[:：]\s*(.+)", caption, re.I)
        if match:
            credit = match.group(1).strip()
    return {"url": url, "caption": caption, "credit": credit}


def image_candidates(entry, base_url: str, html: str) -> list[dict]:
    result = []
    for key in ["media_content", "media_thumbnail", "enclosures"]:
        for item in entry.get(key, []):
            url = item.get("url") or item.get("href")
            mime = item.get("type", "")
            if url and (
                key == "media_thumbnail"
                or mime.startswith("image/")
                or (not mime and re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", url, re.I))
            ):
                result.append({"url": urljoin(base_url, url), "caption": item.get("title", ""), "credit": ""})
    soup = BeautifulSoup(html, "html.parser")
    for img in soup.find_all("img"):
        candidate = image_from_tag(img, base_url)
        if candidate:
            result.append(candidate)
    return unique_images(result)


def unique_images(images: list[dict]) -> list[dict]:
    seen, result = set(), []
    for item in images:
        try:
            public_url(item["url"])
        except ValueError:
            continue
        if item["url"] not in seen:
            result.append(item)
            seen.add(item["url"])
    return result


def parse_feed(body: bytes, source: dict) -> list[ArticleCandidate]:
    if source.get("adapter") == "sina_json":
        return parse_sina(body, source)
    feed = feedparser.parse(body)
    if not feed.get("version") or (feed.bozo and not feed.entries):
        raise ValueError("响应不是有效 RSS/Atom（可能为验证页或站点已停用该接口）")
    candidates = []
    for entry in feed.entries:
        try:
            url = canonical_url(urljoin(source["feed_url"], entry.get("link", "")))
            if not entry.get("link"):
                continue
            title = plain_text(entry.get("title", ""))
            if not title:
                continue
            summary_html = entry.get("summary", "")
            content_html = "\n".join(item.get("value", "") for item in entry.get("content", []))
            summary = plain_text(summary_html)
            content = plain_text(content_html) or summary
            raw_date = entry.get("published_parsed") or entry.get("updated_parsed")
            published_at = datetime.utcfromtimestamp(calendar.timegm(raw_date)) if raw_date else None
            candidates.append(
                ArticleCandidate(
                    url=url,
                    title=title,
                    summary=summary,
                    content=content,
                    language=source["language"],
                    content_kind="rss_content" if content_html else "rss_summary",
                    published_at=published_at,
                    entry_id=str(entry.get("id", url)),
                    images=image_candidates(entry, url, content_html + summary_html),
                )
            )
        except (ValueError, TypeError, OverflowError):
            log.warning("跳过格式错误的 RSS 条目：%s", source["key"])
    return sorted(candidates, key=lambda item: item.published_at or datetime.min, reverse=True)


def parse_sina(body: bytes, source: dict) -> list[ArticleCandidate]:
    """新浪财经滚动页使用的公开 JSON 数据，不依赖第三方 RSS 镜像。"""
    result = json.loads(body)["result"]
    if result.get("status", {}).get("code") != 0 or not isinstance(result.get("data"), list):
        raise ValueError("新浪财经接口未返回有效数据")
    candidates = []
    for item in result["data"]:
        try:
            title, url = plain_text(item.get("title", "")), canonical_url(item.get("url", ""))
            if not title:
                continue
            summary = plain_text(item.get("intro") or item.get("summary") or item.get("wapsummary") or "")
            images = [
                {"url": image["u"], "caption": "", "credit": ""}
                for image in item.get("images", [])
                if isinstance(image, dict) and image.get("u")
            ]
            candidates.append(
                ArticleCandidate(
                    url=url,
                    title=title,
                    summary=summary,
                    content=summary,
                    language=source["language"],
                    content_kind="feed_summary",
                    published_at=datetime.utcfromtimestamp(int(item["ctime"])) if item.get("ctime") else None,
                    entry_id=str(item.get("docid") or item.get("oid") or url),
                    images=unique_images(images),
                )
            )
        except (ValueError, TypeError, OverflowError):
            log.warning("跳过格式错误的新浪条目")
    return sorted(candidates, key=lambda item: item.published_at or datetime.min, reverse=True)


def is_recent(candidate: ArticleCandidate, max_age_hours: int) -> bool:
    # 缺少发布时间时保留，但数据库中保持 NULL，不伪造为当前时间。
    return candidate.published_at is None or (
        utcnow() - timedelta(hours=max_age_hours) <= candidate.published_at <= utcnow() + timedelta(minutes=10)
    )


def enrich_article(candidate: ArticleCandidate, source: dict, client) -> ArticleCandidate:
    if not source.get("fetch_fulltext", False):
        return candidate
    host = urlsplit(candidate.url).hostname or ""
    allowed_hosts = source.get("article_hosts", [])
    if not allowed_hosts or not any(host == item or host.endswith("." + item) for item in allowed_hosts):
        return candidate
    try:
        if not client.allowed(candidate.url):
            log.info("robots 禁止正文采集，保留 RSS: %s", candidate.url)
            return candidate
        response = client.get(candidate.url, respect_robots=True)
        soup = BeautifulSoup(response.content, "html.parser")
        if re.search(r'"isAccessibleForFree"\s*:\s*(?:false|"false")', str(soup), re.I):
            return candidate
        root = soup.select_one(
            "#artibody, .left_zw, #articleContent, #article-content, #cont_1_1_2, .ArticleBody-articleBody, article, .article"
        )
        body_images, blocks = [], []
        if root:
            for node in root.select(
                'script, style, noscript, iframe, .appendQr_wrap, .appendQr_normal, .article-editor, .sinaads, .advertisement, .related-news, .recommend, [data-testid="promo"], [data-component="links-block"], [data-component="onward-journeys"], [class*="RelatedContent"], [class*="Recommended"], [data-test="InlineVideo"], [data-test="VideoPlaceHolder"], [aria-label="newsletter promotion"]'
            ):
                node.decompose()
            for node in root.find_all(["p", "h1", "h2", "h3", "h4", "img"]):
                if node.name == "img":
                    picture = image_from_tag(node, candidate.url)
                    if picture and picture["url"] not in {item["url"] for item in body_images}:
                        body_images.append(picture)
                        blocks.append({"type": "image", **picture})
                    continue
                paragraph = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
                if re.match(
                    r"^(责任编辑|VIP课程推荐|APP专享直播|热门推荐|海量资讯|新浪声明|特别声明)[:：\s]?", paragraph
                ):
                    break
                if paragraph:
                    blocks.append({"type": "heading" if node.name.startswith("h") else "paragraph", "text": paragraph})
        extracted = "\n\n".join(block["text"] for block in blocks if "text" in block)
        text = (
            extracted
            if len(extracted) >= 200
            else trafilatura.extract(
                response.content, include_comments=False, include_tables=True, favor_precision=True
            )
        )
        if text and (len(extracted) >= 200 or len(text) > len(candidate.content)):
            candidate.content = text
            candidate.content_kind = "article_text"
            candidate.blocks = blocks if len(extracted) >= 200 else []
        images = []
        for meta in soup.select('meta[property="og:image"], meta[name="twitter:image"]'):
            if meta.get("content"):
                image = {"url": urljoin(candidate.url, meta["content"]), "caption": "", "credit": ""}
                # Some sites render the photo lazily but expose its original caption/credit in the body.
                if root:
                    for embed in root.select(".InlineImage-imageEmbed"):
                        image_id = str(embed.get("id", "")).split("-")[-1]
                        if image_id and image_id in image["url"]:
                            caption = embed.select_one(".InlineImage-imageEmbedCaption")
                            credit = embed.select_one(".InlineImage-imageEmbedCredit")
                            image["caption"] = caption.get_text(" ", strip=True) if caption else ""
                            image["credit"] = credit.get_text(" ", strip=True) if credit else ""
                images.append(image)
        # 正文内有图时只使用正文图，避免分享封面、广告和推荐位图片混入。
        candidate.images = unique_images(body_images if body_images else images + candidate.images)
    except Exception as exc:
        log.warning("正文提取失败，保留 RSS: %s (%s)", candidate.url, type(exc).__name__)
    return candidate

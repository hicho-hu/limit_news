from __future__ import annotations

import html
import json
import shutil
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import NewsArticle, utcnow


def local_time(value, timezone_name):
    return (
        value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m-%d %H:%M %Z")
        if value
        else None
    )


def export_draft(engine, settings, *, hours=24, limit=20, approved_only=False):
    query = select(NewsArticle).where(
        NewsArticle.translation_status.in_(["translated", "not_required"]),
        NewsArticle.review_status != "rejected",
        NewsArticle.published_to_wechat_at.is_(None),
        func.coalesce(NewsArticle.published_at, NewsArticle.fetched_at) >= utcnow() - timedelta(hours=hours),
    )
    if approved_only:
        query = query.where(NewsArticle.review_status == "approved")
    query = query.order_by(NewsArticle.relevance_score.desc(), NewsArticle.published_at.desc(), NewsArticle.id.desc())
    with Session(engine) as session:
        # 同一标题/同一正文只在一份草稿里出现一次，数据库仍保留各媒体归属。
        articles, seen = [], set()
        for article in session.scalars(query):
            key = "".join((article.title_zh or article.title_original).lower().split())
            if key in seen or article.content_hash in seen:
                continue
            seen.update([key, article.content_hash])
            articles.append(article)
            if len(articles) >= limit:
                break
        if not articles:
            raise ValueError("没有符合条件的中文新闻；请先采集/翻译，或增加 --hours")
        stamp = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y%m%d-%H%M%S-%f")
        directory = settings.export_dir / stamp
        directory.mkdir(parents=True, exist_ok=False)
        records, sections = [], []
        esc = html.escape
        for article in articles:
            image_records, images_html = [], []
            for image in article.images:
                exported_path = None
                if image.local_path:
                    original = (settings.data_dir / image.local_path).resolve()
                    if original.is_relative_to(settings.data_dir.resolve()) and original.is_file():
                        target = directory / "assets" / original.name
                        target.parent.mkdir(exist_ok=True)
                        shutil.copyfile(original, target)
                        exported_path = "assets/" + target.name
                        images_html.append(
                            f'<figure style="margin:16px 0"><img src="{esc(exported_path, quote=True)}" alt="{esc(image.caption, quote=True)}" style="width:100%;height:auto"><figcaption style="font-size:12px;color:#777">配图：{esc(image.credit)} · 图片权利待核实</figcaption></figure>'
                        )
                image_records.append(
                    {
                        "url": image.url,
                        "file": exported_path,
                        "caption_original": image.caption,
                        "credit": image.credit,
                        "rights_status": image.rights_status,
                    }
                )
            body = article.content_zh or article.summary_zh or "（原始新闻源未提供正文，请阅读原文）"
            paragraphs = "".join(
                f'<p style="line-height:1.9;margin:12px 0">{esc(p.strip())}</p>' for p in body.splitlines() if p.strip()
            )
            published = local_time(article.published_at, settings.timezone) or "来源未提供发布时间"
            kind = {
                "feed_summary": "公开接口摘要",
                "rss_summary": "RSS 摘要",
                "rss_content": "RSS 提供内容",
                "article_text": "公开正文提取",
            }.get(article.content_kind, article.content_kind)
            sections.append(
                f'<section style="margin:28px 0;padding-bottom:24px;border-bottom:1px solid #ddd"><h2 style="font-size:21px;line-height:1.5">{esc(article.title_zh)}</h2><p style="font-size:13px;color:#666">{esc(article.source.name)} · {esc(published)} · {esc(kind)} · #{article.id}</p><p style="font-size:13px;color:#666">{esc(" / ".join(article.market_tags))} · {esc(article.impact_label)}（关键词初筛，待人工核实）</p>{"".join(images_html)}{paragraphs}<p><a href="{esc(article.canonical_url, quote=True)}">原文：{esc(article.source.name)}</a></p></section>'
            )
            records.append(
                {
                    "id": article.id,
                    "source": article.source.name,
                    "source_url": article.canonical_url,
                    "title_zh": article.title_zh,
                    "summary_zh": article.summary_zh,
                    "content_zh": article.content_zh,
                    "title_original": article.title_original,
                    "original_language": article.original_language,
                    "content_kind": article.content_kind,
                    "translation_status": article.translation_status,
                    "translation_provider": article.translation_provider,
                    "published_at_utc": article.published_at.isoformat() + "Z" if article.published_at else None,
                    "fetched_at_utc": article.fetched_at.isoformat() + "Z",
                    "market_tags": article.market_tags,
                    "entities": article.entities,
                    "impact_label": article.impact_label,
                    "impact_evidence": article.impact_evidence,
                    "review_status": article.review_status,
                    "images": image_records,
                }
            )
        document = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>财经新闻中文草稿</title><body style="max-width:740px;margin:32px auto;padding:0 20px;font-family:system-ui,sans-serif;color:#222"><h1>财经新闻中文草稿</h1><p style="color:#777;font-size:13px">供人工编辑核实。译文可能存在误差；利好/利空仅为关键词线索。新闻及配图权利归原权利人，公开发布前请确认转载和图片授权。此文件未发布到微信公众号。</p>'
            + "".join(sections)
            + "</body></html>"
        )
        (directory / "wechat-draft.html").write_text(document, encoding="utf-8")
        (directory / "articles.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "count": len(records),
        "html": str(directory / "wechat-draft.html"),
        "json": str(directory / "articles.json"),
    }

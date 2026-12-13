from __future__ import annotations

import json
import logging
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from .feeds import ArticleCandidate, digest, enrich_article, is_recent, parse_feed
from .http import HttpClient
from .media import download_image
from .models import CrawlRun, NewsArticle, NewsImage, NewsSource, utcnow
from .relevance import RelevanceFilter
from .translation import TranslationDeferred, Translator

log = logging.getLogger(__name__)


def error_message(exc) -> str:
    # 不记录请求 URL、请求头或完整响应，避免把 API 密钥/查询正文写入日志。
    if getattr(exc, "response", None) is not None:
        return f"{type(exc).__name__}: HTTP {exc.response.status_code}"
    if isinstance(exc, (ValueError, RuntimeError)):
        return f"{type(exc).__name__}: {str(exc)[:300]}"
    return type(exc).__name__


class Pipeline:
    def __init__(self, settings, engine, client=None):
        self.settings = settings
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.client = client or HttpClient(settings)
        self.filter = RelevanceFilter(settings.watchlist_file)
        self.translator = Translator(settings, self.client)

    def collect(self, source_keys=None, *, force=False, translate=True, images=True) -> dict:
        configured = [
            s
            for s in self.settings.sources()
            if s.get("enabled", True) and (not source_keys or s["key"] in source_keys)
        ]
        if source_keys and set(source_keys) - {s["key"] for s in configured}:
            raise ValueError("指定的新闻源不存在或已禁用")
        if not configured:
            raise ValueError("没有启用的新闻源")
        with self.sessions.begin() as session:
            run = CrawlRun(sources_total=len(configured))
            session.add(run)
            session.flush()
            run_id = run.id
        totals = {"fetched": 0, "inserted": 0, "duplicates": 0, "filtered": 0, "translated": 0}
        errors = []
        try:
            for config in configured:
                counters = {"fetched": 0, "inserted": 0, "duplicates": 0, "filtered": 0}
                try:
                    self.collect_source(config, force=force, counters=counters)
                    log.info("%s: %s", config["name"], counters)
                except Exception as exc:
                    message = error_message(exc)
                    errors.append({"source": config["key"], "error": message})
                    log.warning("新闻源失败 %s: %s", config["name"], message)
                    with self.sessions.begin() as session:
                        source = session.scalar(select(NewsSource).where(NewsSource.key == config["key"]))
                        source.last_error = message
                        source.consecutive_failures += 1
                finally:
                    for key, value in counters.items():
                        totals[key] += value
            # 采集先提交数据库，再访问翻译及图片服务；服务失败不会丢失已采集内容。
            if translate:
                result = self.translate_pending()
                totals["translated"] = result["translated"]
                if result["failed"]:
                    errors.append({"stage": "translation", "failed": result["failed"]})
                if result.get("deferred_until_utc"):
                    errors.append({"stage": "translation", "deferred_until_utc": result["deferred_until_utc"]})
            if images and self.settings.download_images:
                result = self.download_pending_images()
                if result["failed"]:
                    errors.append({"stage": "images", "failed": result["failed"]})
        except Exception as exc:
            errors.append({"stage": "pipeline", "error": error_message(exc)})
            raise
        finally:
            source_errors = sum("source" in item for item in errors)
            status = "failed" if source_errors == len(configured) else "partial" if errors else "success"
            if any(item.get("stage") == "pipeline" for item in errors):
                status = "failed"
            with self.sessions.begin() as session:
                run = session.get(CrawlRun, run_id)
                for key, value in totals.items():
                    setattr(run, key, value)
                run.errors = errors
                run.finished_at = utcnow()
                run.status = status
        return {"run_id": run_id, "status": status, **totals, "errors": errors}

    def collect_source(self, config, force=False, counters=None):
        if counters is None:
            counters = {"fetched": 0, "inserted": 0, "duplicates": 0, "filtered": 0}
        with self.sessions() as session:
            source = session.scalar(select(NewsSource).where(NewsSource.key == config["key"]))
        headers = {}
        if not force:
            if source.etag:
                headers["If-None-Match"] = source.etag
            if source.last_modified:
                headers["If-Modified-Since"] = source.last_modified
        if not self.client.allowed(source.feed_url):
            raise ValueError("robots.txt 未允许采集此 RSS，已跳过")
        response = self.client.get(source.feed_url, headers=headers, respect_robots=True)
        candidates = [] if response.status_code == 304 else parse_feed(response.content, config)
        for candidate in candidates[: self.settings.max_items_per_source]:
            counters["fetched"] += 1
            if not is_recent(candidate, self.settings.max_age_hours):
                counters["filtered"] += 1
                continue
            url_hash = digest(candidate.url)
            with self.sessions() as session:
                existing = session.scalar(select(NewsArticle.id).where(NewsArticle.url_hash == url_hash))
            if existing:
                counters["duplicates"] += 1
                continue
            classification = self.filter.classify(candidate.title, candidate.content, source.category)
            if not classification.pop("accepted"):
                counters["filtered"] += 1
                continue
            candidate = enrich_article(candidate, config, self.client)
            # 用已提取正文补充行业和情绪线索。
            classification = self.filter.classify(candidate.title, candidate.content, source.category)
            classification.pop("accepted")
            article = NewsArticle(
                source_id=source.id,
                canonical_url=candidate.url,
                url_hash=url_hash,
                feed_entry_id=candidate.entry_id,
                title_original=candidate.title,
                summary_original=candidate.summary,
                content_original=candidate.content,
                original_language=candidate.language,
                content_kind=candidate.content_kind,
                content_hash=digest(candidate.title + "\n" + candidate.content),
                published_at=candidate.published_at,
                **classification,
            )
            if candidate.language.lower().startswith("zh"):
                article.title_zh, article.summary_zh, article.content_zh = (
                    candidate.title,
                    candidate.summary,
                    candidate.content,
                )
                article.translation_status = "not_required"
                article.translation_provider = "original_zh"
                article.translated_at = utcnow()
            for image in candidate.images[: self.settings.max_images]:
                article.images.append(
                    NewsImage(
                        url=image["url"],
                        url_hash=digest(image["url"]),
                        caption=image["caption"],
                        credit=image.get("credit") or source.name,
                    )
                )
            try:
                with self.sessions.begin() as session:
                    session.add(article)
            except IntegrityError:
                # UNIQUE URL 约束负责最后一道并发去重；其它完整性错误仍需上报。
                with self.sessions() as session:
                    exists = session.scalar(select(NewsArticle.id).where(NewsArticle.url_hash == url_hash))
                if not exists:
                    raise
                counters["duplicates"] += 1
            else:
                counters["inserted"] += 1
                self.save_document(article, candidate)
        with self.sessions.begin() as session:
            row = session.get(NewsSource, source.id)
            if response.status_code != 304:
                row.etag = response.headers.get("ETag")
                row.last_modified = response.headers.get("Last-Modified")
            row.last_success_at, row.last_error, row.consecutive_failures = utcnow(), None, 0
        return counters

    def save_document(self, article, candidate):
        if not candidate.blocks:
            return
        directory = self.settings.data_dir / "articles" / article.url_hash
        directory.mkdir(parents=True, exist_ok=True)
        document = {
            "article_id": article.id,
            "url": article.canonical_url,
            "title": article.title_original,
            "content_hash": article.content_hash,
            "blocks": candidate.blocks,
        }
        temporary = directory / "document.json.part"
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(directory / "document.json")

    def collect_long(self, *, article_id=None, limit=1, min_chars=1500, min_images=1):
        configured = {
            item["key"]: item
            for item in self.settings.sources()
            if item.get("enabled", True) and item.get("fetch_fulltext")
        }
        query = select(NewsArticle.id).join(NewsSource).where(NewsSource.key.in_(configured))
        if article_id:
            query = query.where(NewsArticle.id == article_id)
        query = query.order_by(NewsArticle.published_at.desc(), NewsArticle.id.desc()).limit(max(30, limit * 5))
        with self.sessions() as session:
            ids = list(session.scalars(query))
        accepted, skipped = [], []
        for selected_id in ids:
            with self.sessions() as session:
                article = session.get(NewsArticle, selected_id)
            config = configured[article.source.key]
            candidate = ArticleCandidate(
                url=article.canonical_url,
                title=article.title_original,
                summary=article.summary_original,
                content="",
                language=article.original_language,
                content_kind="rss_summary",
                published_at=article.published_at,
                entry_id=article.feed_entry_id or article.canonical_url,
            )
            candidate = enrich_article(candidate, config, self.client)
            if not candidate.blocks or len(candidate.content.strip()) < min_chars or len(candidate.images) < min_images:
                skipped.append(
                    {"id": article.id, "characters": len(candidate.content), "images": len(candidate.images)}
                )
                continue
            with self.sessions.begin() as session:
                row = session.get(NewsArticle, selected_id)
                changed = row.content_original != candidate.content
                row.content_original, row.content_kind = candidate.content, "article_text"
                row.content_hash = digest(candidate.title + "\n" + candidate.content)
                if row.original_language.lower().startswith("zh"):
                    row.title_zh, row.content_zh = candidate.title, candidate.content
                    row.translation_status, row.translation_provider = "not_required", "original_zh"
                elif changed:
                    row.content_zh = None
                    row.translation_status, row.translation_attempts = "pending", 0
                    row.translation_next_retry_at = None
                classification = self.filter.classify(candidate.title, candidate.content, row.source.category)
                classification.pop("accepted")
                for key, value in classification.items():
                    setattr(row, key, value)
                actual = {item["url"]: item for item in candidate.images[: self.settings.max_images]}
                # 只更新该篇的图片索引；已经落地的缓存文件保留。
                row.images = [image for image in row.images if image.url in actual]
                existing = {image.url for image in row.images}
                for url, image in actual.items():
                    if url not in existing:
                        row.images.append(
                            NewsImage(
                                url=url,
                                url_hash=digest(url),
                                caption=image["caption"],
                                credit=image.get("credit") or row.source.name,
                            )
                        )
                for image in row.images:
                    if (
                        image.download_status == "downloaded"
                        and image.local_path
                        and (self.settings.data_dir / image.local_path).is_file()
                    ):
                        continue
                    image.download_attempts = (image.download_attempts or 0) + 1
                    try:
                        download_image(image, self.settings, self.client)
                    except Exception as exc:
                        image.download_status, image.download_error = "failed", error_message(exc)
                session.flush()
                self.save_document(row, candidate)
                downloaded = sum(image.download_status == "downloaded" for image in row.images)
                result = {
                    "id": row.id,
                    "title": row.title_zh or row.title_original,
                    "characters": len(candidate.content),
                    "images": len(row.images),
                    "downloaded_images": downloaded,
                    "document": str(self.settings.data_dir / "articles" / row.url_hash / "document.json"),
                }
            if downloaded >= min_images:
                accepted.append(result)
                if len(accepted) >= limit:
                    break
            else:
                skipped.append(result)
        if not accepted:
            raise ValueError(
                f"没有采集到满足 {min_chars} 字、至少 {min_images} 张已下载配图的长新闻；检查来源或降低条件"
            )
        return {"articles": accepted, "skipped": skipped}

    def translate_pending(self, *, limit=None, force=False):
        result = {"translated": 0, "failed": 0}
        if self.settings.translation_provider == "none":
            return result
        cooldown = self.translator.cooldown_until()
        if not force and cooldown and cooldown > utcnow():
            return {**result, "deferred_until_utc": cooldown.isoformat()}
        query = select(NewsArticle.id).where(NewsArticle.translation_status.in_(["pending", "failed"]))
        if not force:
            query = query.where(
                NewsArticle.translation_attempts < self.settings.translation_max_attempts,
                or_(NewsArticle.translation_next_retry_at.is_(None), NewsArticle.translation_next_retry_at <= utcnow()),
            )
        query = query.order_by(NewsArticle.translation_attempts, NewsArticle.fetched_at, NewsArticle.id).limit(
            limit or self.settings.translation_batch_size
        )
        with self.sessions() as session:
            ids = list(session.scalars(query))
        for article_id in ids:
            with self.sessions.begin() as session:
                article = session.get(NewsArticle, article_id)
                article.translation_attempts += 1
                try:
                    fields = self.translator.translate_article(article)
                    for key, value in fields.items():
                        setattr(article, key, value)
                    article.translation_status = "translated"
                    article.translation_provider = self.settings.translation_provider + (
                        ":" + self.settings.translation_model if self.settings.translation_provider == "openai" else ""
                    )
                    article.translation_error = None
                    article.translated_at = utcnow()
                    article.translation_next_retry_at = None
                    # 中文译文让英文报道中实体的中文别名也能命中。
                    classification = self.filter.classify(article.title_zh, article.content_zh, article.source.category)
                    article.market_tags = sorted(set(article.market_tags + classification["market_tags"]))
                    article.entities = sorted(set(article.entities + classification["entities"]))
                    result["translated"] += 1
                except TranslationDeferred as exc:
                    article.translation_status = "pending"
                    article.translation_attempts -= 1
                    article.translation_error = str(exc)
                    article.translation_next_retry_at = exc.retry_at
                    result["deferred_until_utc"] = exc.retry_at.isoformat()
                    log.warning("%s", exc)
                    break
                except Exception as exc:
                    article.translation_status = "failed"
                    article.translation_error = error_message(exc)
                    article.translation_next_retry_at = utcnow() + timedelta(
                        minutes=min(360, 2 ** min(article.translation_attempts, 9))
                    )
                    result["failed"] += 1
                    log.warning("翻译失败 article=%s: %s", article.id, article.translation_error)
        return result

    def download_pending_images(self, *, limit=30, force=False):
        result = {"downloaded": 0, "failed": 0}
        query = select(NewsImage.id).where(NewsImage.download_status.in_(["pending", "failed"]))
        if not force:
            query = query.where(NewsImage.download_attempts < 3)
        query = query.order_by(NewsImage.download_attempts, NewsImage.id).limit(limit)
        with self.sessions() as session:
            ids = list(session.scalars(query))
        for image_id in ids:
            with self.sessions.begin() as session:
                image = session.get(NewsImage, image_id)
                image.download_attempts += 1
                try:
                    download_image(image, self.settings, self.client)
                    result["downloaded"] += 1
                except Exception as exc:
                    image.download_status = "failed"
                    image.download_error = error_message(exc)
                    result["failed"] += 1
                    log.info("图片下载失败 image=%s: %s", image.id, image.download_error)
        return result

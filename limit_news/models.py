from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

CONTENT_TEXT = Text().with_variant(LONGTEXT(), "mysql")


def utcnow() -> datetime:
    # MySQL DATETIME 不保存时区；数据库统一保存无时区的 UTC。
    from datetime import timezone

    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class NewsSource(Base):
    __tablename__ = "news_sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    feed_url: Mapped[str] = mapped_column(Text)
    homepage: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(40))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    etag: Mapped[Optional[str]] = mapped_column(Text)
    last_modified: Mapped[Optional[str]] = mapped_column(String(200))
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(default=0)


class NewsArticle(Base):
    __tablename__ = "news_articles"
    __table_args__ = (
        Index("ix_news_article_published", "published_at"),
        Index("ix_news_article_translation", "translation_status", "translation_attempts"),
        Index("ix_news_article_content", "content_hash"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("news_sources.id"))
    canonical_url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True)
    feed_entry_id: Mapped[Optional[str]] = mapped_column(Text)
    title_original: Mapped[str] = mapped_column(Text)
    summary_original: Mapped[str] = mapped_column(CONTENT_TEXT, default="")
    content_original: Mapped[str] = mapped_column(CONTENT_TEXT, default="")
    original_language: Mapped[str] = mapped_column(String(20))
    content_kind: Mapped[str] = mapped_column(String(30))
    content_hash: Mapped[str] = mapped_column(String(64))
    title_zh: Mapped[Optional[str]] = mapped_column(Text)
    summary_zh: Mapped[Optional[str]] = mapped_column(CONTENT_TEXT)
    content_zh: Mapped[Optional[str]] = mapped_column(CONTENT_TEXT)
    translation_status: Mapped[str] = mapped_column(String(24), default="pending")
    translation_provider: Mapped[Optional[str]] = mapped_column(String(100))
    translation_error: Mapped[Optional[str]] = mapped_column(Text)
    translation_attempts: Mapped[int] = mapped_column(default=0)
    translation_next_retry_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    translated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    relevance_score: Mapped[int] = mapped_column(Integer)
    matched_keywords: Mapped[list] = mapped_column(JSON)
    market_tags: Mapped[list] = mapped_column(JSON)
    entities: Mapped[list] = mapped_column(JSON)
    impact_label: Mapped[str] = mapped_column(String(30), default="待研判")
    impact_evidence: Mapped[dict] = mapped_column(JSON)
    review_status: Mapped[str] = mapped_column(String(24), default="pending")
    published_to_wechat_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    source: Mapped[NewsSource] = relationship(lazy="joined")
    images: Mapped[list[NewsImage]] = relationship(
        back_populates="article", cascade="all, delete-orphan", lazy="selectin"
    )


class NewsImage(Base):
    __tablename__ = "news_images"
    __table_args__ = (UniqueConstraint("article_id", "url_hash", name="uq_news_image_article_url"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id"))
    url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64))
    caption: Mapped[str] = mapped_column(Text, default="")
    credit: Mapped[str] = mapped_column(Text, default="")
    local_path: Mapped[Optional[str]] = mapped_column(Text)
    mime_type: Mapped[Optional[str]] = mapped_column(String(100))
    checksum: Mapped[Optional[str]] = mapped_column(String(64))
    download_status: Mapped[str] = mapped_column(String(24), default="pending")
    download_error: Mapped[Optional[str]] = mapped_column(Text)
    download_attempts: Mapped[int] = mapped_column(default=0)
    rights_status: Mapped[str] = mapped_column(String(40), default="unverified")
    article: Mapped[NewsArticle] = relationship(back_populates="images")


class CrawlRun(Base):
    __tablename__ = "news_crawl_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(24), default="running")
    sources_total: Mapped[int] = mapped_column(default=0)
    fetched: Mapped[int] = mapped_column(default=0)
    inserted: Mapped[int] = mapped_column(default=0)
    duplicates: Mapped[int] = mapped_column(default=0)
    filtered: Mapped[int] = mapped_column(default=0)
    translated: Mapped[int] = mapped_column(default=0)
    errors: Mapped[list] = mapped_column(JSON, default=list)


class EditorialArticle(Base):
    __tablename__ = "editorial_articles"
    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    topic_terms: Mapped[list] = mapped_column(JSON)
    source_ids: Mapped[list] = mapped_column(JSON)
    sources: Mapped[list] = mapped_column(JSON)
    report: Mapped[dict] = mapped_column(JSON)
    assets: Mapped[list] = mapped_column(JSON, default=list)
    model: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    review_status: Mapped[str] = mapped_column(String(24), default="pending")
    manifest_path: Mapped[Optional[str]] = mapped_column(Text)
    published_to_wechat_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

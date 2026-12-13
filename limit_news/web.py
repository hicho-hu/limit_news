"""Read-only local news reader, backed by the collector's existing database."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, replace
from datetime import timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, abort, render_template, request, send_file, url_for
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .db import make_engine
from .models import EditorialArticle, NewsArticle, NewsImage, NewsSource, utcnow

PAGE_SIZE = 20
READY = ("translated", "not_required")
CATEGORIES = {"finance": "财经", "world": "国际", "society": "社会", "people": "人物 / 文娱", "technology": "科技"}
TRANSLATIONS = {"all": "全部新闻", "ready": "已有中文", "pending": "待翻译", "failed": "翻译待重试"}
PERIODS = {0: "全部时间", 24: "最近 24 小时", 48: "最近 48 小时", 168: "最近 7 天"}
CONTENT_KINDS = {
    "rss_summary": "新闻摘要",
    "feed_summary": "新闻摘要",
    "rss_content": "来源提供内容",
    "article_text": "新闻正文",
}


def positive_integer(value, default=1):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Filters:
    q: str = ""
    source: str = ""
    category: str = ""
    translation: str = "all"
    hours: int = 0
    page: int = 1

    @classmethod
    def from_args(cls, args):
        period = args.get("hours", "0")
        return cls(
            q=args.get("q", "").strip()[:200],
            source=args.get("source", "").strip()[:80],
            category=args.get("category", "") if args.get("category") in CATEGORIES else "",
            translation=args.get("translation", "all") if args.get("translation") in TRANSLATIONS else "all",
            hours=int(period) if period in {str(item) for item in PERIODS} else 0,
            page=positive_integer(args.get("page")),
        )

    def params(self, **changes):
        values = {
            "q": self.q,
            "source": self.source,
            "category": self.category,
            "translation": self.translation,
            "hours": self.hours,
            "page": self.page,
        }
        values.update(changes)
        return {
            key: value
            for key, value in values.items()
            if value not in ("", 0)
            and not (key == "page" and value == 1)
            and not (key == "translation" and value == "all")
        }


def image_path(settings, image):
    if image.download_status != "downloaded" or not image.local_path:
        return None
    root = (settings.data_dir / "images").resolve()
    candidate = (settings.data_dir / image.local_path).resolve()
    if (
        candidate.is_relative_to(root)
        and candidate.is_file()
        and candidate.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    ):
        return candidate
    return None


def external_url(value):
    try:
        parts = urlsplit(value or "")
        return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username else None
    except ValueError:
        return None


def create_app(settings=None, engine=None):
    settings = settings or Settings.load()
    engine = engine or make_engine(settings.database_url)
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config.update(TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"])
    app.extensions["news_engine"] = engine

    @app.before_request
    def local_access():
        try:
            if not ipaddress.ip_address(request.remote_addr or "").is_loopback:
                abort(403)
        except ValueError:
            abort(403)

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        if response.mimetype in {"text/html", "application/json"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.template_filter("local_time")
    def local_time(value):
        if not value:
            return "未提供发布时间"
        return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d %H:%M")

    @app.context_processor
    def common():
        return {
            "categories": CATEGORIES,
            "translations": TRANSLATIONS,
            "periods": PERIODS,
            "content_kinds": CONTENT_KINDS,
            "ready_statuses": READY,
            "external_url": external_url,
            "timezone_name": settings.timezone,
        }

    def picture_data(article):
        return [
            {
                "src": url_for("image_file", image_id=image.id),
                "credit": image.credit or article.source.name,
                "caption": image.caption,
            }
            for image in article.images
            if image_path(settings, image)
        ]

    @app.get("/")
    def index():
        filters = Filters.from_args(request.args)
        timestamp = func.coalesce(NewsArticle.published_at, NewsArticle.fetched_at)
        conditions = []
        if filters.q:
            conditions.append(
                or_(
                    *(
                        column.icontains(filters.q, autoescape=True)
                        for column in (
                            NewsArticle.title_zh,
                            NewsArticle.title_original,
                            NewsArticle.summary_zh,
                            NewsArticle.content_zh,
                            NewsArticle.content_original,
                        )
                    )
                )
            )
        if filters.source:
            conditions.append(NewsSource.key == filters.source)
        if filters.category:
            conditions.append(NewsSource.category == filters.category)
        if filters.translation == "ready":
            conditions.append(NewsArticle.translation_status.in_(READY))
        elif filters.translation in {"pending", "failed"}:
            conditions.append(NewsArticle.translation_status == filters.translation)
        if filters.hours:
            conditions.append(timestamp >= utcnow() - timedelta(hours=filters.hours))
        with Session(engine) as session:
            total, ready, latest = session.execute(
                select(
                    func.count(NewsArticle.id),
                    func.coalesce(func.sum(case((NewsArticle.translation_status.in_(READY), 1), else_=0)), 0),
                    func.max(NewsArticle.fetched_at),
                )
            ).one()
            sources = list(session.scalars(select(NewsSource).order_by(NewsSource.name)))
            matched = session.scalar(select(func.count(NewsArticle.id)).join(NewsSource).where(*conditions))
            pages = max(1, (matched + PAGE_SIZE - 1) // PAGE_SIZE)
            filters = replace(filters, page=min(filters.page, pages))
            articles = session.scalars(
                select(NewsArticle)
                .join(NewsSource)
                .where(*conditions)
                .order_by(timestamp.desc(), NewsArticle.id.desc())
                .offset((filters.page - 1) * PAGE_SIZE)
                .limit(PAGE_SIZE)
            )
            cards = []
            for article in articles:
                pictures = picture_data(article)
                chinese = article.translation_status in READY and bool(article.title_zh)
                cards.append(
                    {
                        "article": article,
                        "chinese": chinese,
                        "title": article.title_zh if chinese else article.title_original,
                        "summary": (
                            (article.summary_zh or article.content_zh)
                            if chinese
                            else (article.summary_original or article.content_original)
                        )
                        or "点击阅读全文。",
                        "picture": pictures[0] if pictures else None,
                    }
                )
            return render_template(
                "index.html",
                cards=cards,
                filters=filters,
                sources=sources,
                total=total,
                ready=ready,
                latest=latest,
                matched=matched,
                pages=pages,
            )

    @app.get("/articles/<int:article_id>")
    def article_detail(article_id):
        filters = Filters.from_args(request.args)
        with Session(engine) as session:
            article = session.get(NewsArticle, article_id)
            if article is None:
                abort(404)
            chinese = article.translation_status in READY and bool(article.title_zh)
            title = article.title_zh if chinese else article.title_original
            content = (
                (article.content_zh or article.summary_zh)
                if chinese
                else (article.content_original or article.summary_original)
            )
            return render_template(
                "article.html",
                article=article,
                title=title,
                chinese=chinese,
                paragraphs=(content or "来源未提供正文，可通过原文链接阅读。").splitlines(),
                original_paragraphs=(article.content_original or article.summary_original or "").splitlines(),
                pictures=picture_data(article),
                back_url=url_for("index", **filters.params()),
            )

    @app.get("/media/<int:image_id>")
    def image_file(image_id):
        with Session(engine) as session:
            image = session.get(NewsImage, image_id)
            path = image_path(settings, image) if image else None
            if path is None:
                abort(404)
            return send_file(path, conditional=True, max_age=3600)

    @app.get("/health")
    def health():
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/editorials")
    def editorials():
        with Session(engine) as session:
            articles = list(
                session.scalars(select(EditorialArticle).order_by(EditorialArticle.created_at.desc()).limit(100))
            )
            return render_template("editorials.html", articles=articles)

    @app.get("/editorials/<int:article_id>")
    def editorial_detail(article_id):
        with Session(engine) as session:
            article = session.get(EditorialArticle, article_id)
            if article is None:
                abort(404)
            from .editorial import content_blocks

            return render_template(
                "editorial.html",
                article=article,
                report=article.report,
                blocks=content_blocks(article.report, article.assets),
            )

    @app.get("/editorials/<int:article_id>/images/<int:image_index>")
    def editorial_image(article_id, image_index):
        with Session(engine) as session:
            article = session.get(EditorialArticle, article_id)
            if article is None or image_index >= len(article.assets) or not article.manifest_path:
                abort(404)
            path = (Path(article.manifest_path).parent / article.assets[image_index]["file"]).resolve()
            if (
                not path.is_relative_to((settings.export_dir / "editorial").resolve())
                or not path.is_file()
                or path.suffix.lower() not in {".jpg", ".png"}
            ):
                abort(404)
            return send_file(path, conditional=True, max_age=3600)

    @app.errorhandler(SQLAlchemyError)
    def database_error(error):
        app.logger.warning("新闻页面暂时无法读取数据库: %s", type(error).__name__)
        if request.path == "/health":
            return {"status": "unavailable"}, 503
        return render_template(
            "error.html", title="暂时无法读取新闻", message="请确认本地数据库已启动，稍后刷新重试。"
        ), 503

    @app.errorhandler(404)
    def not_found(_error):
        return render_template(
            "error.html", title="内容不存在", message="这条新闻或配图可能已被移除，可以返回列表继续浏览。"
        ), 404

    return app


def serve(settings, engine, port=8765):
    from waitress import serve as serve_wsgi

    if not 1 <= port <= 65535:
        raise ValueError("端口必须在 1–65535 之间")
    app = create_app(settings, engine)
    print(f"本地新闻页面：http://127.0.0.1:{port}（Ctrl+C 停止）", flush=True)
    serve_wsgi(app, host="127.0.0.1", port=port, threads=4)

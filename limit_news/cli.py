from __future__ import annotations

import argparse
import json
import logging
import signal
from dataclasses import replace
from datetime import datetime
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .config import Settings
from .db import initialize, make_engine, process_lock
from .export import export_draft
from .feeds import is_recent, parse_feed
from .http import HttpClient
from .models import CrawlRun, NewsArticle, NewsImage, NewsSource, utcnow
from .pipeline import Pipeline, error_message


def output(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str), flush=True)


def configure_logging(settings):
    folder = settings.data_dir / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(folder / "collector.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
        ],
    )


def upload_editorial_draft(settings, engine, result):
    if not result.get("manifest"):
        return result
    from .wechat import WeChatClient, WeChatPublisher

    client = WeChatClient(settings)
    try:
        with process_lock(settings.data_dir / "wechat"):
            state = WeChatPublisher(settings, engine, client).publish(result["manifest"], draft_only=True)
        return {**result, "wechat_status": state["status"]}
    finally:
        client.close()


def parser():
    root = argparse.ArgumentParser(description="海内外财经新闻采集、中文翻译及公众号草稿导出")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="创建数据库及表，同步新闻源配置")
    collect = commands.add_parser("collect", help="立即采集一轮")
    collect.add_argument("--source", action="append", help="新闻源 key，可重复")
    collect.add_argument("--limit", type=int, help="每源最多检查的新闻数")
    collect.add_argument("--force", action="store_true", help="忽略 RSS 缓存，URL 仍然去重")
    collect.add_argument("--no-translate", action="store_true")
    collect.add_argument("--no-images", action="store_true")
    long_form = commands.add_parser("collect-long", help="从近期已发现的新闻链接补抓长篇正文及真实配图")
    long_form.add_argument("--id", type=int, help="指定新闻 ID，否则从最近新闻中筛选")
    long_form.add_argument("--limit", type=int, default=1)
    long_form.add_argument("--min-chars", type=int, default=1500)
    long_form.add_argument("--min-images", type=int, default=1)
    commands.add_parser("schedule", help="常驻定时采集，启动即执行一轮")
    for name, help_text in [("translate", "处理待翻译/失败新闻"), ("download-images", "补充下载图片")]:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--limit", type=int, default=20)
        command.add_argument("--retry-failed", action="store_true", help="手动绕过重试间隔及次数上限")
    commands.add_parser("status", help="数据库计数、失败来源及最近采集记录")
    commands.add_parser("sources", help="列出配置的新闻源")
    commands.add_parser("check-sources", help="联网检查源的有效性、时效和 robots")
    web = commands.add_parser("serve", help="启动仅供本机访问的新闻浏览页面")
    web.add_argument("--port", type=int, default=8765)
    export = commands.add_parser("export", help="导出中文 HTML 公众号草稿及 JSON，附本地图片")
    export.add_argument("--hours", type=int, default=24)
    export.add_argument("--limit", type=int, default=20)
    export.add_argument("--approved-only", action="store_true")
    review = commands.add_parser("review", help="人工标记审核状态")
    review.add_argument("--id", type=int, action="append", required=True)
    review.add_argument("--status", choices=["pending", "approved", "rejected"], required=True)
    published = commands.add_parser("mark-published", help="人工发布后登记，后续草稿排除这些新闻")
    published.add_argument("--id", type=int, action="append", required=True)
    commands.add_parser("wechat-check", help="检查公众号凭据和草稿/发布接口权限（不发布）")
    wechat_prepare = commands.add_parser("wechat-prepare", help="生成最新中文新闻的公众号简报预览，不发送到微信")
    wechat_prepare.add_argument("--id", type=int)
    wechat_prepare.add_argument("--title")
    wechat_prepare.add_argument("--body-file", help="整理后的 UTF-8 正文文件")
    wechat_publish = commands.add_parser("wechat-publish", help="将已准备的简报发布到公众号，并核对异步结果")
    wechat_publish.add_argument("--manifest", required=True)
    wechat_publish.add_argument("--wait-seconds", type=int, default=30)
    wechat_publish.add_argument("--draft-only", action="store_true", help="仅保存并核对公众号草稿，不提交公开发布")
    wechat_status = commands.add_parser("wechat-status", help="查询固定稿件的微信草稿/发布结果，不提交发布")
    wechat_status.add_argument("--manifest", required=True)
    topics = commands.add_parser("editorial-topics", help="筛选3–4家海外媒体共同报道的相似事件")
    topics.add_argument("--hours", type=int, default=48)
    topics.add_argument("--limit", type=int, default=8)
    bundle = commands.add_parser("editorial-bundle", help="保存3–4篇报道的证据包，不生成或发布文章")
    bundle.add_argument("--id", type=int, action="append", required=True)
    bundle.add_argument("--no-fetch", action="store_true")
    restyle = commands.add_parser("editorial-restyle", help="为既有原创稿下载原报道配图并重新排版")
    restyle.add_argument("--id", type=int, required=True)
    restyle.add_argument("--upload-draft", action="store_true", help="同步更新公众号草稿箱中的原草稿")
    revise = commands.add_parser("editorial-revise", help="按原证据包修订原创文章正文，保留既有配图")
    revise.add_argument("--id", type=int, required=True)
    revise.add_argument("--report-file", required=True)
    revise.add_argument("--upload-draft", action="store_true", help="同步更新公众号草稿箱中的原草稿")
    editorial = commands.add_parser("editorial-generate", help="生成原创中文长文、原报道配图和公众号预览")
    editorial.add_argument("--id", type=int, action="append")
    editorial.add_argument("--report-file", help="载入已整理的原创JSON样稿；未指定时调用写作模型")
    editorial.add_argument("--bundle", help="复用已保存且仍在时效内的证据包")
    editorial.add_argument("--no-fetch", action="store_true")
    editorial.add_argument("--refresh", action="store_true", help="先更新海外新闻，再自动选题")
    editorial.add_argument("--upload-draft", action="store_true", help="生成后上传公众号草稿箱，不公开发布")
    return root


def check_sources(settings):
    client, result = HttpClient(settings), []
    try:
        for config in settings.sources():
            if not config.get("enabled", True):
                continue
            row = {"key": config["key"], "name": config["name"]}
            try:
                if not client.allowed(config["feed_url"]):
                    raise ValueError("robots 未允许采集")
                response = client.get(config["feed_url"], respect_robots=True)
                entries = parse_feed(response.content, config)
                recent = sum(is_recent(item, settings.max_age_hours) for item in entries)
                row.update(
                    {
                        "status": "ok" if recent else "stale_or_empty",
                        "entries": len(entries),
                        "recent_entries": recent,
                        "newest_utc": next((item.published_at for item in entries if item.published_at), None),
                        "with_images": sum(bool(item.images) for item in entries),
                    }
                )
            except Exception as exc:
                row.update({"status": "error", "error": error_message(exc)})
            result.append(row)
            output(row)
    finally:
        client.close()
    return not any(item["status"] != "ok" for item in result)


def run(settings, args):
    if args.command == "sources":
        output(settings.sources())
        return 0
    if args.command == "check-sources":
        return 0 if check_sources(settings) else 1
    engine = make_engine(settings.database_url)
    try:
        if args.command.startswith("wechat-"):
            from .wechat import WeChatClient, WeChatPublisher, prepare_article

            if args.command == "wechat-prepare":
                output(
                    prepare_article(settings, engine, article_id=args.id, title=args.title, body_file=args.body_file)
                )
            else:
                client = WeChatClient(settings)
                try:
                    with process_lock(settings.data_dir / "wechat"):
                        if args.command == "wechat-check":
                            output(client.check())
                        elif args.command == "wechat-status":
                            output(WeChatPublisher(settings, engine, client).inspect(args.manifest))
                        else:
                            result = WeChatPublisher(settings, engine, client).publish(
                                args.manifest, wait_seconds=args.wait_seconds, draft_only=args.draft_only
                            )
                            output(result)
                            return 1 if result["status"] == "publish_failed" else 0
                finally:
                    client.close()
            return 0
        if args.command == "serve":
            from .web import serve

            serve(settings, engine, port=args.port)
            return 0
        initialize(engine, settings.sources())
        if args.command.startswith("editorial-"):
            from .editorial import discover_topics, restyle_editorial, revise_editorial, run_editorial, source_bundle

            if args.command == "editorial-topics":
                output(discover_topics(settings, engine, hours=args.hours)[: args.limit])
            elif args.command in {"editorial-restyle", "editorial-revise"}:
                with process_lock(settings.data_dir):
                    result = (
                        revise_editorial(settings, engine, args.id, args.report_file)
                        if args.command == "editorial-revise"
                        else restyle_editorial(settings, engine, args.id)
                    )
                if args.upload_draft:
                    result = upload_editorial_draft(settings, engine, result)
                output(result)
            elif args.command == "editorial-bundle":
                bundle, path = source_bundle(settings, engine, args.id, fetch=not args.no_fetch)
                output(
                    {
                        "bundle": str(path),
                        "sources": [
                            {
                                "id": item["source_id"],
                                "article_id": item["article_id"],
                                "publisher": item["publisher"],
                                "characters": len(item["content"]),
                                "evidence_kind": item["evidence_kind"],
                            }
                            for item in bundle["sources"]
                        ],
                    }
                )
            else:
                if args.refresh:
                    pipeline = Pipeline(settings, engine)
                    try:
                        with process_lock(settings.data_dir):
                            keys = [
                                source["key"]
                                for source in settings.sources()
                                if not source["language"].startswith("zh") and source.get("enabled", True)
                            ]
                            output({"collection": pipeline.collect(keys, force=True, translate=False, images=False)})
                    finally:
                        pipeline.client.close()
                result = run_editorial(
                    settings,
                    engine,
                    article_ids=args.id,
                    report_file=args.report_file,
                    bundle_file=args.bundle,
                    fetch=not args.no_fetch,
                )
                if args.upload_draft:
                    result = upload_editorial_draft(settings, engine, result)
                output(result)
        elif args.command == "init-db":
            output(
                {
                    "database": engine.url.render_as_string(hide_password=True),
                    "tables": ["news_sources", "news_articles", "news_images", "news_crawl_runs", "editorial_articles"],
                }
            )
        elif args.command == "status":
            with Session(engine) as session:
                session.execute(text("SELECT 1"))
                output(
                    {
                        "articles": session.scalar(select(func.count(NewsArticle.id))),
                        "translations": dict(
                            session.execute(
                                select(NewsArticle.translation_status, func.count()).group_by(
                                    NewsArticle.translation_status
                                )
                            ).all()
                        ),
                        "images": dict(
                            session.execute(
                                select(NewsImage.download_status, func.count()).group_by(NewsImage.download_status)
                            ).all()
                        ),
                        "source_errors": [
                            {"key": s.key, "error": s.last_error, "failures": s.consecutive_failures}
                            for s in session.scalars(select(NewsSource).where(NewsSource.last_error.is_not(None)))
                        ],
                        "recent_runs": [
                            {
                                "id": r.id,
                                "started_at_utc": r.started_at,
                                "status": r.status,
                                "inserted": r.inserted,
                                "errors": r.errors,
                            }
                            for r in session.scalars(select(CrawlRun).order_by(CrawlRun.id.desc()).limit(5))
                        ],
                    }
                )
        elif args.command == "export":
            output(export_draft(engine, settings, hours=args.hours, limit=args.limit, approved_only=args.approved_only))
        elif args.command in {"review", "mark-published"}:
            with Session(engine) as session, session.begin():
                rows = list(session.scalars(select(NewsArticle).where(NewsArticle.id.in_(args.id))))
                if len(rows) != len(set(args.id)):
                    raise ValueError("部分新闻 ID 不存在，未作更改")
                for article in rows:
                    if args.command == "review":
                        article.review_status = args.status
                    else:
                        article.published_to_wechat_at = utcnow()
            output({"updated": sorted(set(args.id))})
        else:
            pipeline = Pipeline(settings, engine)
            try:
                if args.command == "schedule":
                    scheduler = BlockingScheduler(timezone=settings.timezone)

                    def job():
                        try:
                            with process_lock(settings.data_dir):
                                output(pipeline.collect())
                                if settings.editorial_enabled:
                                    from .editorial import run_editorial

                                    result = run_editorial(settings, engine)
                                    output(
                                        upload_editorial_draft(settings, engine, result)
                                        if settings.editorial_upload_drafts
                                        else result
                                    )
                        except Exception as exc:
                            logging.error("本轮任务失败: %s", error_message(exc))

                    scheduler.add_job(
                        job,
                        "interval",
                        minutes=settings.poll_interval_minutes,
                        next_run_time=datetime.now(ZoneInfo(settings.timezone)),
                        max_instances=1,
                        coalesce=True,
                        misfire_grace_time=300,
                        id="collect_news",
                    )

                    def shutdown(*_):
                        if scheduler.running:
                            scheduler.shutdown(wait=True)

                    signal.signal(signal.SIGTERM, shutdown)
                    logging.info("每 %s 分钟采集一次，Ctrl+C 停止", settings.poll_interval_minutes)
                    try:
                        scheduler.start()
                    except (KeyboardInterrupt, SystemExit):
                        shutdown()
                else:
                    with process_lock(settings.data_dir):
                        if args.command == "collect":
                            result = pipeline.collect(
                                args.source,
                                force=args.force,
                                translate=not args.no_translate,
                                images=not args.no_images,
                            )
                            output(result)
                            return 1 if result["status"] == "failed" else 0
                        elif args.command == "translate":
                            output(pipeline.translate_pending(limit=args.limit, force=args.retry_failed))
                        elif args.command == "download-images":
                            output(pipeline.download_pending_images(limit=args.limit, force=args.retry_failed))
                        elif args.command == "collect-long":
                            if args.min_chars <= 0 or args.min_images <= 0:
                                raise ValueError("长文长度和配图数量必须大于 0")
                            output(
                                pipeline.collect_long(
                                    article_id=args.id,
                                    limit=args.limit,
                                    min_chars=args.min_chars,
                                    min_images=args.min_images,
                                )
                            )
            finally:
                pipeline.client.close()
    finally:
        engine.dispose()
    return 0


def main():
    args = parser().parse_args()
    try:
        if any(getattr(args, field, 1) is not None and getattr(args, field, 1) <= 0 for field in ["limit", "hours"]):
            raise ValueError("--limit/--hours 必须大于 0")
        settings = Settings.load()
        if args.command == "collect" and args.limit:
            settings = replace(settings, max_items_per_source=args.limit)
        configure_logging(settings)
        code = run(settings, args)
    except Exception as exc:
        logging.error("执行失败: %s", error_message(exc))
        code = 1
    raise SystemExit(code)

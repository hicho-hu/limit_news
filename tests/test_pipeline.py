from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from limit_news.config import Settings
from limit_news.db import initialize, make_engine, process_lock
from limit_news.export import export_draft
from limit_news.feeds import canonical_url, parse_feed
from limit_news.models import NewsArticle, NewsSource, utcnow
from limit_news.pipeline import Pipeline
from limit_news.relevance import RelevanceFilter, contains
from limit_news.translation import TranslationDeferred, Translator, byte_chunks, chunks


def rss(
    *, url="https://example.com/news/1?utm_source=rss", title="Markets and shares rise", age_hours=0, language="en"
):
    date = format_datetime(datetime.now(timezone.utc) - timedelta(hours=age_hours))
    return f"""<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>News</title><language>{language}</language><item><title>{title}</title><link>{url.replace("&", "&amp;")}</link><guid>1</guid><pubDate>{date}</pubDate><description><![CDATA[<p>Market news about Nvidia earnings.</p><img src="https://example.com/image.png"/>]]></description><media:thumbnail url="https://example.com/image.png"/></item></channel></rss>""".encode()


class FakeClient:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def allowed(self, _url):
        return True

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if "broken" in url:
            raise ValueError("invalid feed")
        return SimpleNamespace(status_code=200, content=self.body, headers={"ETag": '"v1"'})


@pytest.fixture
def setup(tmp_path):
    source = {
        "key": "test",
        "name": "Example",
        "feed_url": "https://example.com/rss",
        "homepage": "https://example.com",
        "language": "en",
        "category": "finance",
        "enabled": True,
    }
    source_file = tmp_path / "sources.json"
    source_file.write_text(json.dumps([source]), encoding="utf-8")
    settings = replace(
        Settings.load(),
        sources_file=source_file,
        data_dir=tmp_path / "data",
        export_dir=tmp_path / "exports",
        database_url="sqlite://",
        request_delay=0,
        translation_provider="google",
    )
    engine = make_engine(settings.database_url)
    initialize(engine, settings.sources())
    yield settings, engine, source
    engine.dispose()


def test_collect_and_url_deduplication(setup):
    settings, engine, _ = setup
    client = FakeClient(rss())
    pipeline = Pipeline(settings, engine, client)
    first = pipeline.collect(translate=False, images=False)
    second = pipeline.collect(force=True, translate=False, images=False)
    assert first["inserted"] == 1 and second["duplicates"] == 1
    with Session(engine) as session:
        article = session.scalar(select(NewsArticle))
        assert article.canonical_url == "https://example.com/news/1"
        assert article.translation_status == "pending"
        assert len(article.images) == 1
        assert article.images[0].rights_status == "unverified"
        assert article.source.etag == '"v1"'


def test_old_news_filtered_and_missing_date_not_fabricated(setup):
    settings, engine, source = setup
    result = Pipeline(settings, engine, FakeClient(rss(age_hours=72))).collect(translate=False, images=False)
    assert result["inserted"] == 0 and result["filtered"] == 1
    entry = parse_feed(
        b'<rss version="2.0"><channel><item><title>Stocks</title><link>https://example.com/n</link></item></channel></rss>',
        source,
    )[0]
    assert entry.published_at is None


def test_failure_of_one_source_does_not_abort_others(setup):
    settings, engine, source = setup
    broken = {**source, "key": "broken", "feed_url": "https://example.com/broken"}
    settings.sources_file.write_text(json.dumps([broken, source]), encoding="utf-8")
    initialize(engine, settings.sources())
    result = Pipeline(settings, engine, FakeClient(rss())).collect(translate=False, images=False)
    assert result["status"] == "partial" and result["inserted"] == 1
    with Session(engine) as session:
        row = session.scalar(select(NewsSource).where(NewsSource.key == "broken"))
        assert row.consecutive_failures == 1 and row.etag is None


def test_translation_failure_preserves_original_and_can_retry(setup):
    settings, engine, _ = setup
    pipeline = Pipeline(settings, engine, FakeClient(rss()))
    pipeline.collect(translate=False, images=False)

    def fail(_article):
        raise ValueError("translation unavailable")

    pipeline.translator.translate_article = fail
    assert pipeline.translate_pending() == {"translated": 0, "failed": 1}
    assert pipeline.translate_pending() == {"translated": 0, "failed": 0}
    with Session(engine) as session:
        article = session.scalar(select(NewsArticle))
        assert article.title_original == "Markets and shares rise"
        assert article.title_zh is None
        assert article.translation_next_retry_at > utcnow()
    pipeline.translator.translate_article = lambda _: {
        "title_zh": "市场与股票上涨",
        "summary_zh": "英伟达财报新闻",
        "content_zh": "英伟达财报新闻",
    }
    assert pipeline.translate_pending(force=True) == {"translated": 1, "failed": 0}
    with Session(engine) as session:
        article = session.scalar(select(NewsArticle))
        assert article.translation_status == "translated" and article.translation_error is None


def test_chinese_news_does_not_call_translation(setup):
    settings, engine, source = setup
    source["language"] = "zh-CN"
    settings.sources_file.write_text(json.dumps([source]), encoding="utf-8")
    initialize(engine, settings.sources())
    pipeline = Pipeline(settings, engine, FakeClient(rss(title="英伟达财报超预期")))
    assert pipeline.collect(images=False)["inserted"] == 1
    with Session(engine) as session:
        article = session.scalar(select(NewsArticle))
        assert article.translation_status == "not_required"
        assert article.title_zh == "英伟达财报超预期"


def test_export_escapes_html_and_excludes_rejected_published(setup):
    settings, engine, source = setup
    source["language"] = "zh-CN"
    settings.sources_file.write_text(json.dumps([source]), encoding="utf-8")
    initialize(engine, settings.sources())
    Pipeline(settings, engine, FakeClient(rss())).collect(translate=False, images=False)
    with Session(engine) as session, session.begin():
        article = session.scalar(select(NewsArticle))
        article.title_zh = '<script>alert("x")</script>'
        article.review_status = "approved"
    result = export_draft(engine, settings, approved_only=True)
    from pathlib import Path

    document = Path(result["html"]).read_text(encoding="utf-8")
    assert "<script>" not in document and "&lt;script&gt;" in document
    with Session(engine) as session, session.begin():
        article = session.scalar(select(NewsArticle))
        article.published_to_wechat_at = utcnow()
    with pytest.raises(ValueError, match="没有符合"):
        export_draft(engine, settings)


def test_relevance_handles_word_boundaries_and_people(setup):
    settings, _, _ = setup
    rules = RelevanceFilter(settings.watchlist_file)
    assert not contains("unfair painting", "ai")
    assert not rules.classify("Actor attends a party", "", "people")["accepted"]
    assert rules.classify("Elon Musk speaks", "", "people")["accepted"]
    assert rules.classify("品牌代言遭抵制", "", "society")["impact_label"] == "利空线索"


def test_process_lock_released_after_failure(setup):
    settings, _, _ = setup
    with pytest.raises(ValueError):
        with process_lock(settings.data_dir):
            with pytest.raises(RuntimeError, match="已有"):
                with process_lock(settings.data_dir):
                    pass
            raise ValueError("crash")
    with process_lock(settings.data_dir):
        pass


def test_invalid_feed_rejected_and_tracking_removed(setup):
    _, _, source = setup
    with pytest.raises(ValueError, match="有效 RSS"):
        parse_feed(b"<html>Captcha</html>", source)
    assert canonical_url("https://example.com/n?id=7&utm_campaign=x#top") == "https://example.com/n?id=7"
    with pytest.raises(ValueError):
        canonical_url("file:///etc/passwd")


def test_chunks_preserve_every_character():
    text = ("Sentence.\n" * 500) + "尾部"
    split = chunks(text, 120)
    assert "".join(split) == text
    assert all(len(chunk) <= 120 for chunk in split)


def test_translation_deduplicates_equal_summary_and_body(setup):
    settings, _, _ = setup
    translator = Translator(settings, None)
    calls = []
    translator.translate_text = lambda text: calls.append(text) or "译文"
    article = SimpleNamespace(title_original="title", summary_original="same", content_original="same")
    translated = translator.translate_article(article)
    assert len(calls) == 2 and translated["summary_zh"] == translated["content_zh"]


def test_sina_json_adapter_preserves_photos_and_utc(setup):
    _, _, source = setup
    source["adapter"] = "sina_json"
    body = json.dumps(
        {
            "result": {
                "status": {"code": 0},
                "data": [
                    {
                        "title": "股市新闻",
                        "url": "https://finance.sina.com.cn/n.html",
                        "ctime": 1700000000,
                        "intro": "摘要",
                        "images": [{"u": "https://example.com/a.jpg"}],
                    }
                ],
            }
        }
    ).encode()
    entry = parse_feed(body, source)[0]
    assert entry.published_at == datetime(2023, 11, 14, 22, 13, 20)
    assert entry.images[0]["url"].endswith("a.jpg")


def test_cached_304_preserves_articles(setup):
    settings, engine, _ = setup
    client = FakeClient(rss())
    pipeline = Pipeline(settings, engine, client)
    pipeline.collect(translate=False, images=False)
    client.get = lambda *a, **k: SimpleNamespace(status_code=304, content=b"", headers={})
    assert pipeline.collect(translate=False, images=False)["inserted"] == 0
    with Session(engine) as session:
        assert session.scalar(select(func.count(NewsArticle.id))) == 1


def test_mymemory_rejects_fuzzy_matches_and_uses_complete_translation(setup):
    settings, _, _ = setup
    settings = replace(settings, translation_provider="mymemory")
    response = {
        "responseStatus": 200,
        "quotaFinished": False,
        "matches": [
            {"segment": "stock markets", "translation": "股票市场"},
            {"segment": "Stock markets rise", "translation": "股市上涨"},
        ],
    }
    client = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(json=lambda: response))
    translator = Translator(settings, client)
    assert translator.translate_text("Stock markets rise") == "股市上涨"
    response["matches"] = [{"segment": "stock markets", "translation": "股票市场"}]
    with pytest.raises(ValueError, match="相似句"):
        translator.translate_text("Stock markets fall")


def test_utf8_chunks_keep_words_and_comply_with_byte_limit():
    original = "中文 Nvidia inflation grows. " * 60
    parts = byte_chunks(original)
    assert "".join(parts) == original
    assert all(len(part.encode("utf-8")) <= 450 for part in parts)


def test_translation_quota_does_not_exhaust_article_attempts(setup):
    settings, engine, _ = setup
    pipeline = Pipeline(settings, engine, FakeClient(rss()))
    pipeline.collect(translate=False, images=False)

    def limited(_article):
        raise TranslationDeferred("quota", utcnow() + timedelta(days=1))

    pipeline.translator.translate_article = limited
    result = pipeline.translate_pending()
    assert result["translated"] == 0 and result.get("deferred_until_utc")
    with Session(engine) as session:
        article = session.scalar(select(NewsArticle))
        assert article.translation_status == "pending"
        assert article.translation_attempts == 0
        assert article.translation_next_retry_at > utcnow()


def test_image_validation_downloads_real_picture_and_rejects_html(setup):
    import io

    from PIL import Image

    from limit_news.media import download_image

    settings, _, _ = setup
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color="blue").save(buffer, format="PNG")
    client = FakeClient(buffer.getvalue())
    image = SimpleNamespace(url="https://example.com/a.png")
    download_image(image, settings, client)
    assert image.download_status == "downloaded"
    assert (settings.data_dir / image.local_path).is_file()
    with pytest.raises(OSError):
        download_image(image, settings, FakeClient(b"<html>challenge</html>"))

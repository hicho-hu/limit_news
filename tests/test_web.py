from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from limit_news.config import Settings
from limit_news.db import make_engine
from limit_news.models import Base, NewsArticle, NewsImage, NewsSource, utcnow
from limit_news.web import create_app


@pytest.fixture
def reader(tmp_path):
    settings = replace(Settings.load(), database_url="sqlite://", data_dir=tmp_path / "data")
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        chinese = NewsSource(
            key="cn",
            name="中文财经",
            feed_url="https://example.com/rss",
            homepage="https://example.com",
            language="zh-CN",
            category="finance",
            enabled=True,
        )
        foreign = NewsSource(
            key="bbc",
            name="BBC",
            feed_url="https://example.org/rss",
            homepage="https://example.org",
            language="en",
            category="technology",
            enabled=True,
        )
        session.add_all([chinese, foreign])
        session.flush()
        for i in range(1, 26):
            english = i in {2, 3, 4}
            ready = i not in {2, 4}
            article = NewsArticle(
                id=i,
                source_id=foreign.id if english else chinese.id,
                canonical_url=f"https://example.com/{i}",
                url_hash=str(i),
                title_original="Nvidia earnings update" if english else f"第{i}条财经报道",
                content_original="Nvidia shares rose. Original content." if english else "国内财经新闻正文。",
                summary_original="Original summary" if english else "财经新闻摘要。",
                title_zh=("英伟达财报更新" if english else f"第{i}条财经报道") if ready else None,
                content_zh="这是一篇包含财报细节的中文新闻。\n第二段内容。" if ready else None,
                summary_zh="中文摘要。" if ready else None,
                original_language="en" if english else "zh-CN",
                content_kind="article_text",
                content_hash=str(i),
                translation_status="translated"
                if i == 3
                else "failed"
                if i == 2
                else "pending"
                if i == 4
                else "not_required",
                published_at=None if i == 5 else utcnow() - timedelta(minutes=i),
                fetched_at=utcnow() - timedelta(minutes=i),
                relevance_score=30,
                matched_keywords=[],
                market_tags=["科技/半导体"] if english else [],
                entities=[],
                impact_label="待研判",
                impact_evidence={},
            )
            session.add(article)
        image_path = settings.data_dir / "images" / "test.png"
        image_path.parent.mkdir(parents=True)
        Image.new("RGB", (8, 8), color="blue").save(image_path)
        session.add(
            NewsImage(
                id=1,
                article_id=1,
                url="https://example.com/test.png",
                url_hash="picture",
                local_path="images/test.png",
                download_status="downloaded",
                mime_type="image/png",
            )
        )
        (tmp_path / "secret.png").write_bytes(b"private content")
        session.add(
            NewsImage(
                id=2,
                article_id=2,
                url="https://example.com/private.png",
                url_hash="private",
                local_path="../../secret.png",
                download_status="downloaded",
                mime_type="image/png",
            )
        )
    app = create_app(settings, engine)
    app.config["TESTING"] = True
    yield app.test_client(), engine
    engine.dispose()


def document(response):
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser")


def test_list_pagination_and_detail_with_local_images(reader):
    client, _ = reader
    page = document(client.get("/"))
    assert len(page.select(".news-item")) == 20
    assert "已收录" in page.get_text() and "25" in page.get_text()
    next_link = page.find("a", string="下一页")["href"]
    assert len(document(client.get(next_link)).select(".news-item")) == 5
    detail = document(client.get("/articles/1"))
    assert "第1条财经报道" in detail.h1.get_text()
    assert "第二段内容。" in detail.get_text()
    picture = client.get(detail.find("img")["src"])
    assert picture.status_code == 200 and picture.mimetype == "image/png"


def test_combined_search_filters_and_filter_preservation(reader):
    client, _ = reader
    page = document(client.get("/?q=财报&source=bbc&category=technology&translation=ready&hours=24"))
    assert len(page.select(".news-item")) == 1
    link = page.select_one(".news-item h2 a")["href"]
    detail = document(client.get(link))
    assert "英伟达财报更新" in detail.get_text()
    assert detail.select_one("details summary").get_text() == "查看原文内容"
    back = detail.select_one(".back-nav a")["href"]
    assert "source=bbc" in back and "translation=ready" in back
    assert len(document(client.get(back)).select(".news-item")) == 1


def test_pending_and_failed_translation_show_original(reader):
    client, _ = reader
    for status, article_id in [("failed", 2), ("pending", 4)]:
        page = document(client.get("/?translation=" + status))
        assert len(page.select(".news-item")) == 1
        detail = document(client.get(f"/articles/{article_id}"))
        assert "中文翻译尚未完成" in detail.get_text()
        assert "Nvidia shares rose" in detail.get_text()


def test_search_treats_sql_wildcards_as_literal_characters(reader):
    client, _ = reader
    page = document(client.get("/", query_string={"q": "%_"}))
    assert not page.select(".news-item")
    assert "没有找到符合条件的新闻" in page.get_text()


def test_hostile_news_text_is_escaped_and_unsafe_links_not_rendered(reader):
    client, engine = reader
    with Session(engine) as session, session.begin():
        article = session.get(NewsArticle, 1)
        article.title_zh = '<script>alert("x")</script>'
        article.content_zh = '<img src=x onerror="alert(1)">'
        article.canonical_url = "javascript:alert(1)"
    detail = document(client.get("/articles/1"))
    assert not detail.find("script")
    assert not detail.select("[onerror]")
    assert not detail.select('a[href^="javascript:"]')
    assert "<script>" in detail.get_text()


def test_only_downloaded_images_inside_images_folder_are_accessible(reader):
    client, _ = reader
    assert client.get("/media/1").status_code == 200
    assert client.get("/media/2").status_code == 404
    assert client.get("/media/99999").status_code == 404
    assert client.get("/articles/99999").status_code == 404


def test_reader_is_read_only_and_loopback_only(reader):
    client, engine = reader
    assert client.post("/articles/1").status_code == 405
    assert client.get("/", environ_overrides={"REMOTE_ADDR": "192.168.1.2"}).status_code == 403
    assert client.get("/", headers={"Host": "attacker.example"}).status_code == 400
    with Session(engine) as session:
        assert len(list(session.scalars(select(NewsArticle.id)))) == 25


def test_invalid_pages_and_missing_timestamps_are_handled(reader):
    client, _ = reader
    assert len(document(client.get("/?page=not-a-number")).select(".news-item")) == 20
    assert len(document(client.get("/?page=999999")).select(".news-item")) == 5
    assert "未提供发布时间" in document(client.get("/articles/5")).get_text()


def test_database_failure_renders_a_readable_error(tmp_path):
    engine = make_engine("sqlite://")
    try:
        app = create_app(replace(Settings.load(), data_dir=tmp_path), engine)
        response = app.test_client().get("/")
        assert response.status_code == 503
        assert "暂时无法读取新闻" in response.get_data(as_text=True)
        assert "SELECT" not in response.get_data(as_text=True)
    finally:
        engine.dispose()

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from limit_news.config import Settings
from limit_news.db import make_engine
from limit_news.models import Base, NewsArticle, NewsSource, utcnow
from limit_news.wechat import WeChatClient, WeChatError, WeChatPublisher, WeChatUncertain, prepare_article


def test_draft_photo_verification_accepts_wechat_lazy_rendition_but_rejects_replacement():
    from limit_news.wechat import draft_matches

    payload = {
        "title": "测试",
        "content_source_url": "",
        "content": '<p>正文</p><img src="http://mmbiz.qpic.cn/mmbiz_jpg/specific-photo/0?from=appmsg">',
    }
    received = {
        **payload,
        "content": '<p>正文</p><img data-src="https://mmbiz.qpic.cn/mmbiz_jpg/specific-photo/640?from=appmsg">',
    }
    assert draft_matches(received, payload, images=True)
    received["content"] = received["content"].replace("specific-photo", "another-photo")
    assert not draft_matches(received, payload, images=True)


def test_investment_notice_requires_bold_and_red():
    from limit_news.wechat import emphasized_investment_notice

    assert emphasized_investment_notice(
        '<p><strong style="color: #c62828; font-weight: 700">不涉及投资建议</strong></p>'
    )
    assert emphasized_investment_notice('<p style="color: rgb(198, 40, 40);"><b>不涉及投资建议</b></p>')
    assert not emphasized_investment_notice('<p style="color:#c62828">不涉及投资建议</p>')
    assert not emphasized_investment_notice("<strong>不涉及投资建议</strong>")


@pytest.fixture
def publication(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setattr(
        "limit_news.wechat.draw_cover",
        lambda title, path: Image.new("RGB", (900, 383), "navy").save(path, format="JPEG"),
    )
    settings = replace(Settings.load(), data_dir=tmp_path / "data", export_dir=tmp_path / "exports")
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        source = NewsSource(
            key="test",
            name="测试新闻源",
            feed_url="https://example.com/rss",
            homepage="https://example.com",
            language="zh-CN",
            category="finance",
        )
        session.add(source)
        session.flush()
        for i in (1, 2):
            session.add(
                NewsArticle(
                    id=i,
                    source_id=source.id,
                    canonical_url=f"https://example.com/{i}",
                    url_hash=str(i),
                    title_original=f"新闻{i}",
                    title_zh=f"新闻{i}",
                    summary_original="原文摘要",
                    summary_zh="中文摘要",
                    content_original="原文",
                    content_zh="中文正文",
                    original_language="zh-CN",
                    content_kind="article_text",
                    content_hash=str(i),
                    translation_status="not_required",
                    published_at=utcnow() - timedelta(minutes=3 - i),
                    relevance_score=20,
                    matched_keywords=[],
                    market_tags=[],
                    entities=[],
                    impact_evidence={},
                )
            )
    body = tmp_path / "brief.txt"
    body.write_text("这是一篇根据公开报道整理的新闻简报。\n第二段保持原文归属。", encoding="utf-8")
    prepared = prepare_article(settings, engine, title="测试新闻简报", body_file=body)
    yield settings, engine, prepared, body
    engine.dispose()


class FakeWeChat:
    app_id = "wx_test_account"

    def __init__(self, manifest, *, publish_status=0, submit_error=None):
        self.manifest = manifest
        self.calls = []
        self.publish_status = publish_status
        self.submit_error = submit_error

    def token(self):
        return "test-token"

    def upload_cover(self, _path):
        self.calls.append("cover")
        return "cover-media-id"

    def upload_inline_image(self, _path):
        self.calls.append("inline")
        return "https://mmbiz.qpic.cn/cover.jpg"

    def request(self, endpoint, *, payload):
        self.calls.append(endpoint)
        if endpoint == "draft/add":
            assert "{{COVER_URL}}" not in payload["articles"][0]["content"]
            assert len(payload["articles"][0]["digest"].encode("utf-8")) <= 120
            assert payload["articles"][0]["thumb_media_id"] == "cover-media-id"
            return {"media_id": "draft-id"}
        if endpoint == "draft/get":
            return {"news_item": [self.manifest["payload"]]}
        if endpoint == "freepublish/submit":
            if self.submit_error:
                raise self.submit_error
            return {"publish_id": "publish-id"}
        if endpoint == "freepublish/get":
            return {
                "publish_status": self.publish_status,
                "article_id": "published-article",
                "article_detail": {"item_list": [{"article_url": "https://mp.weixin.qq.com/s/test"}]},
            }
        raise AssertionError(endpoint)


def test_prepare_freezes_latest_article_and_creates_preview(publication):
    _, _, prepared, _ = publication
    from pathlib import Path

    manifest = json.loads(Path(prepared["manifest"]).read_text(encoding="utf-8"))
    assert manifest["article_id"] == 2
    assert manifest["payload"]["content_source_url"] == "https://example.com/2"
    assert "测试新闻源" in manifest["payload"]["content"]
    assert Path(prepared["preview"]).is_file()
    assert (Path(prepared["manifest"]).parent / "cover.jpg").is_file()


def test_confirmed_publication_records_url_and_does_not_publish_twice(publication):
    settings, engine, prepared, _ = publication
    from pathlib import Path

    manifest = json.loads(Path(prepared["manifest"]).read_text(encoding="utf-8"))
    client = FakeWeChat(manifest)
    publisher = WeChatPublisher(settings, engine, client)
    result = publisher.publish(prepared["manifest"], wait_seconds=0)
    assert result["status"] == "published" and result["urls"] == ["https://mp.weixin.qq.com/s/test"]
    before = list(client.calls)
    assert publisher.publish(prepared["manifest"])["status"] == "published"
    assert client.calls == before
    with Session(engine) as session:
        assert session.get(NewsArticle, 2).published_to_wechat_at is not None
        assert session.get(NewsArticle, 1).published_to_wechat_at is None


def test_accepted_submission_is_not_reported_as_published(publication):
    settings, engine, prepared, _ = publication
    from pathlib import Path

    manifest = json.loads(Path(prepared["manifest"]).read_text(encoding="utf-8"))
    client = FakeWeChat(manifest, publish_status=1)
    publisher = WeChatPublisher(settings, engine, client)
    assert publisher.publish(prepared["manifest"], wait_seconds=0)["status"] == "publishing"
    with Session(engine) as session:
        assert session.get(NewsArticle, 2).published_to_wechat_at is None
    client.publish_status = 0
    assert publisher.publish(prepared["manifest"], wait_seconds=0)["status"] == "published"
    assert client.calls.count("freepublish/submit") == 1


def test_uncertain_submit_is_not_repeated(publication):
    settings, engine, prepared, _ = publication
    from pathlib import Path

    manifest = json.loads(Path(prepared["manifest"]).read_text(encoding="utf-8"))
    client = FakeWeChat(manifest, submit_error=WeChatUncertain("timeout"))
    publisher = WeChatPublisher(settings, engine, client)
    with pytest.raises(WeChatUncertain):
        publisher.publish(prepared["manifest"], wait_seconds=0)
    with pytest.raises(WeChatUncertain, match="未重复"):
        publisher.publish(prepared["manifest"], wait_seconds=0)
    assert client.calls.count("freepublish/submit") == 1


def test_permission_error_preserves_draft_without_marking_published(publication):
    settings, engine, prepared, _ = publication
    from pathlib import Path

    manifest = json.loads(Path(prepared["manifest"]).read_text(encoding="utf-8"))
    client = FakeWeChat(manifest, submit_error=WeChatError(48001, "api unauthorized"))
    with pytest.raises(WeChatError):
        WeChatPublisher(settings, engine, client).publish(prepared["manifest"], wait_seconds=0)
    journal = next((settings.data_dir / "wechat" / client.app_id).glob("*.json"))
    state = json.loads(journal.read_text())
    assert state["status"] == "draft_created" and state["draft_media_id"] == "draft-id"
    with Session(engine) as session:
        assert session.get(NewsArticle, 2).published_to_wechat_at is None


def test_modified_manifest_is_not_uploaded(publication):
    settings, engine, prepared, _ = publication
    from pathlib import Path

    path = Path(prepared["manifest"])
    manifest = json.loads(path.read_text(encoding="utf-8"))
    client = FakeWeChat(manifest)
    manifest["payload"]["title"] = "修改后的标题"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="被修改"):
        WeChatPublisher(settings, engine, client).publish(path)
    assert client.calls == []


def test_api_errors_redact_secret_and_access_token(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_APP_ID", "wx_test_account")
    monkeypatch.setenv("WECHAT_APP_SECRET", "unit-test-secret")
    session = SimpleNamespace(
        headers={},
        proxies={},
        post=lambda *args, **kw: SimpleNamespace(
            status_code=200,
            json=lambda: {"errcode": 40001, "errmsg": "unit-test-secret test-access-token"},
            close=lambda: None,
        ),
    )
    client = WeChatClient(replace(Settings.load(), data_dir=tmp_path), session)
    client.access_token = "test-access-token"
    with pytest.raises(WeChatError) as captured:
        client.request("draft/count", payload={})
    assert "unit-test-secret" not in str(captured.value)
    assert "test-access-token" not in str(captured.value)


def test_digest_preserves_utf8_characters_within_byte_limit():
    from limit_news.wechat import digest_text

    result = digest_text("中文摘要与Gemini动态。" * 20)
    assert len(result.encode("utf-8")) <= 120
    assert "\ufffd" not in result


def test_api_json_is_sent_as_utf8_without_unicode_escape(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_APP_ID", "wx_test_account")
    monkeypatch.setenv("WECHAT_APP_SECRET", "unit-test-secret")
    captured = {}

    def post(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"errcode": 0}, close=lambda: None)

    session = SimpleNamespace(headers={}, proxies={}, post=post)
    client = WeChatClient(replace(Settings.load(), data_dir=tmp_path), session)
    client.access_token = "test-token"
    client.request("draft/add", payload={"title": "中文新闻"})
    assert "中文新闻" in captured["data"].decode("utf-8")
    assert b"\\u" not in captured["data"]
    assert "application/json" in captured["headers"]["Content-Type"]


def test_wechat_plain_text_response_is_decoded_as_utf8(tmp_path, monkeypatch):
    import requests

    monkeypatch.setenv("WECHAT_APP_ID", "wx_test_account")
    monkeypatch.setenv("WECHAT_APP_SECRET", "unit-test-secret")
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"title": "中文新闻"}, ensure_ascii=False).encode("utf-8")
    response._content_consumed = True
    response.encoding = "ISO-8859-1"
    session = SimpleNamespace(headers={}, proxies={}, post=lambda *a, **kw: response)
    client = WeChatClient(replace(Settings.load(), data_dir=tmp_path), session)
    client.access_token = "test-token"
    assert client.request("draft/get", payload={"media_id": "test"})["title"] == "中文新闻"
